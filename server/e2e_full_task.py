# -*- coding: utf-8 -*-
"""中期完整任务测试（第 9 周交付物：原始记录 + 归因清单）。

一条链路把前九周的能力全部串起来跑一遍，**每一次 HTTP 往返都留原始记录**
（时刻 / 耗时 / 方法 / 路径 / 请求要点 / 状态码 / 响应要点），跑完打印两张表：

  1. 原始记录表 —— 可直接贴进 docs/midterm_full_task_test.md，不是事后回忆；
  2. 归因清单   —— 每个阶段覆盖什么能力、归属哪一周、结论是什么。

链路：冷启动空库 → 周期上报 → 按需采集任务 → 暂停/恢复周期 → 按需拍照 →
      视觉推理 → 主动询问（确认重拍 / 问题仍在再问 / 忽略）→ 人工纠正 →
      板端按键闭环 → AI Agent 自然语言采集 → 照片删除与结果联动 → 收尾汇总。

与其余自测的分工：
  · test_receive / test_photos / test_events / test_agent 各自只验一段，用 TestClient；
  · 本脚本走**真实 uvicorn + 真实 HTTP**，验的是「整条链路接起来还成立」；
  · 视觉用**真模型**（需要 torch），不打桩 —— 打桩那一半在 test_vision_inquiry.py。

运行：python server/e2e_full_task.py
  需要 torch（pip install -r server/requirements-vision.txt）；
  独立临时库 server/data/e2e_full_task.db + 临时照片目录，不碰正式库与 server/photos/。
  冷却设为 0（SENSOR_VISION_INQUIRY_COOLDOWN_S=0），让「重拍后问题仍在 → 再问一次」
  能在几秒内复现；冷却本身的口径由 test_vision_inquiry.py 第 9 项覆盖。
"""

import io
import json
import os
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

_HERE = os.path.dirname(os.path.abspath(__file__))
_DB = os.path.join(_HERE, "data", "e2e_full_task.db")
_PHOTOS = os.path.join(_HERE, "data", "e2e_full_task_photos")
DEV = "esp32s3-eye-midterm"


def _remove_db_files(path):
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            os.remove(path + suffix)
        except OSError:
            pass


_remove_db_files(_DB)
if os.path.isdir(_PHOTOS):
    shutil.rmtree(_PHOTOS, ignore_errors=True)

os.environ["SENSOR_DB"] = _DB
os.environ["SENSOR_PHOTO_DIR"] = _PHOTOS
os.environ["SENSOR_HOST"] = "127.0.0.1"
os.environ["SENSOR_PORT"] = "8013"
os.environ["SENSOR_VISION_INQUIRY_COOLDOWN_S"] = "0"
os.environ["AGENT_CAPTURE_TIMEOUT_S"] = "25"
# Agent 只控制白名单内的设备（默认只有 esp32s3-eye-0001），本脚本的设备要显式授权
os.environ["AGENT_ALLOWED_DEVICES"] = DEV
os.environ.pop("SENSOR_TOKEN", None)

sys.path.insert(0, _HERE)

BASE = "http://127.0.0.1:8013"
RECORDS = []
PHASES = []
PASSED = []


def check(name, cond, detail=""):
    if not cond:
        raise AssertionError("[FAIL] %s %s" % (name, detail))
    PASSED.append(name)
    print("    [PASS] %s %s" % (name, detail))


def phase(title, owner, covers):
    PHASES.append({"title": title, "owner": owner, "covers": covers,
                   "start": len(RECORDS) + 1})
    print("\n=== %s（%s）===" % (title, owner))


def _brief(value, limit=150):
    if value is None:
        return "—"
    if isinstance(value, (bytes, bytearray)):
        return "<%d B 二进制>" % len(value)
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + "…"


def call(method, path, body=None, raw=None, ctype=None, expect=200,
         note="", timeout=40):
    """发一次真实 HTTP 请求并留原始记录。expect=None 表示不校验状态码。"""
    data = raw if raw is not None else (
        json.dumps(body).encode("utf-8") if body is not None else None)
    headers = {}
    if raw is not None:
        headers["Content-Type"] = ctype or "image/jpeg"
    elif data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers=headers)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status, payload = resp.status, resp.read()
    except urllib.error.HTTPError as e:
        status, payload = e.code, e.read()
    elapsed = (time.time() - t0) * 1000
    try:
        parsed = json.loads(payload.decode("utf-8"))
    except Exception:
        parsed = payload.decode("utf-8", "replace")
    RECORDS.append({
        "n": len(RECORDS) + 1,
        "t": time.strftime("%H:%M:%S", time.localtime(t0)) + ".%03d" % int(t0 % 1 * 1000),
        "ms": round(elapsed, 1),
        "method": method, "path": path,
        "req": _brief(raw if raw is not None else body),
        "status": status, "resp": _brief(parsed),
        "note": note,
    })
    print("  %2d %-6s %-52s → %s (%.0f ms)%s"
          % (len(RECORDS), method, path[:52], status, elapsed,
             "  " + note if note else ""))
    if expect is not None and status != expect:
        raise AssertionError("[FAIL] %s %s 期望 %s 实得 %s: %s"
                             % (method, path, expect, status, _brief(parsed, 300)))
    return status, parsed


def jpeg_bytes(img, quality=85):
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def black_jpeg():
    """纯黑平场：v1.2.0 判 blocked 0.994（见 docs/vision_week8.md 第八节）。"""
    from PIL import Image

    return jpeg_bytes(Image.new("RGB", (640, 480), (4, 4, 6)))


def textured_jpeg():
    """有结构的合成图：不在训练分布内，模型多半判 degraded（保守方向）。"""
    from PIL import Image, ImageDraw
    import numpy as np

    w, h = 640, 480
    yy = np.linspace(40, 210, h, dtype=np.float32)[:, None]
    xx = np.linspace(0, 0.35, w, dtype=np.float32)[None, :]
    arr = np.zeros((h, w, 3), dtype=np.float32)
    arr[:, :, 0] = yy + xx * 90
    arr[:, :, 1] = yy * 0.85 + 30
    arr[:, :, 2] = 200 - yy * 0.5
    img = Image.fromarray(np.clip(arr, 0, 255).astype("uint8"), "RGB")
    draw = ImageDraw.Draw(img)
    for i in range(6):
        x0 = 30 + i * 95
        draw.rectangle([x0, 120 + (i % 3) * 70, x0 + 70, 190 + (i % 3) * 70],
                       fill=(30 + i * 30, 200 - i * 20, 120))
    return jpeg_bytes(img)


def samples(n):
    return [{"i": i, "t_ms": i * 10, "ax": 0.01 * i,
             "ay": -0.1 * i, "az": 9.8 + 0.05 * i} for i in range(n)]


def wait_server(deadline_s=25):
    end = time.time() + deadline_s
    while time.time() < end:
        try:
            with urllib.request.urlopen(BASE + "/api/v1/health", timeout=3) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(0.3)
    return False


def board_claim(kind=None):
    """模拟板端领任务：/tasks/next 是板端唯一的入口。"""
    st, body = call("GET", "/api/v1/tasks/next?device_id=" + DEV,
                    note="板端领任务")
    assert body.get("found") is True, body
    task = body["task"]
    if kind:
        assert task["kind"] == kind, task
    return task


def main_run():
    import main
    import uvicorn

    main.init_db()
    config = uvicorn.Config(main.app, host="127.0.0.1", port=8013,
                            log_level="warning")
    server = uvicorn.Server(config)
    threading.Thread(target=server.run, daemon=True).start()
    assert wait_server(), "服务未就绪"

    # ---- A 冷启动 -------------------------------------------------------
    phase("A 冷启动与空库", "第 5/6 周 · 服务骨架",
          "建表、健康检查、设备列表、模型就绪状态")
    st, health = call("GET", "/api/v1/health")
    check("空库 health 计数为 0", health["total_uploads"] == 0, str(health)[:120])
    st, devs = call("GET", "/api/v1/devices")
    check("空库无设备", devs["devices"] == [], str(devs)[:120])
    st, vst = call("GET", "/api/v1/vision/status")
    check("真模型就绪", vst["ready"] is True,
          "%s %s" % (vst.get("model_version"), vst.get("backend")))

    # ---- B 周期上报 -----------------------------------------------------
    phase("B 周期上报", "第 5/6 周 · 接收与存储",
          "板端定时上报 → 校验 → 落库 → 可按 trigger 取回")
    ts = int(time.time() * 1000)
    st, body = call("POST", "/api/v1/upload", {
        "device_id": DEV, "source": "qma6100p", "unit": "m/s^2",
        "ts_ms": ts, "samples": samples(3)}, expect=201)
    check("周期批次入库", body["trigger"] == "periodic" and body["request_id"] is None,
          "upload_id=%s" % body.get("upload_id"))
    st, latest = call("GET", "/api/v1/latest?device_id=%s&trigger=periodic" % DEV)
    check("周期批次可取回", latest["upload"]["sample_count"] == 3,
          str(latest["upload"])[:120])

    # ---- C 按需采集 -----------------------------------------------------
    phase("C 按需采集任务", "第 6 周 · Web→板端任务闭环",
          "建任务 → 板端领取 → ack → 带号上传 → 任务 completed")
    st, body = call("POST", "/api/v1/tasks",
                    {"device_id": DEV, "sample_count": 5}, expect=201)
    rid_c = body["task"]["request_id"]
    check("任务 submitted", body["task"]["status"] == "submitted", rid_c)
    task = board_claim("capture")
    check("板端领到同一条任务", task["request_id"] == rid_c, rid_c)
    call("POST", "/api/v1/tasks/%s/ack" % rid_c, {})
    st, body = call("POST", "/api/v1/upload", {
        "device_id": DEV, "source": "qma6100p", "unit": "m/s^2", "ts_ms": ts,
        "request_id": rid_c, "trigger": "manual", "samples": samples(5)}, expect=201)
    check("按需批次入库", body["trigger"] == "manual", str(body)[:120])
    st, body = call("GET", "/api/v1/tasks/%s" % rid_c)
    check("上传即收口任务", body["task"]["status"] == "completed"
          and body["upload"]["request_id"] == rid_c, body["task"]["status"])

    # ---- D 暂停 / 恢复 --------------------------------------------------
    phase("D 周期暂停与恢复", "第 6 周 · 控制任务",
          "pause/resume 任务 → 板端 applied → control 状态翻转")
    st, body = call("POST", "/api/v1/tasks",
                    {"device_id": DEV, "kind": "pause", "duration_s": 90}, expect=201)
    rid_p = body["task"]["request_id"]
    board_claim("pause")
    call("POST", "/api/v1/tasks/%s/applied" % rid_p, {})
    st, body = call("GET", "/api/v1/control?device_id=" + DEV)
    ctl = body["control"]
    check("暂停已生效", ctl["periodic_paused"] is True and ctl["remaining_s"] > 0,
          "remaining=%s" % ctl.get("remaining_s"))
    st, body = call("POST", "/api/v1/tasks",
                    {"device_id": DEV, "kind": "resume"}, expect=201)
    rid_r = body["task"]["request_id"]
    board_claim("resume")
    call("POST", "/api/v1/tasks/%s/applied" % rid_r, {})
    st, body = call("GET", "/api/v1/control?device_id=" + DEV)
    check("恢复已生效", body["control"]["periodic_paused"] is False,
          str(body["control"])[:120])

    # ---- E 按需拍照 -----------------------------------------------------
    phase("E 按需拍照", "第 7 周 · camera 任务链",
          "camera 任务 → 板端回传 JPEG → 照片入库并收口任务")
    st, body = call("POST", "/api/v1/tasks",
                    {"device_id": DEV, "kind": "camera"}, expect=201)
    rid_cam = body["task"]["request_id"]
    board_claim("camera")
    st, body = call("POST", "/api/v1/photos?device_id=%s&request_id=%s&ts_ms=%d&w=640&h=480"
                    % (DEV, rid_cam, int(time.time() * 1000)),
                    raw=black_jpeg(), expect=201, note="纯黑平场帧")
    pid1 = body["photo_id"]
    check("照片入库且对时可信", body["clock_synced"] is True, "photo_id=%s" % pid1)
    st, body = call("GET", "/api/v1/tasks/%s" % rid_cam)
    check("照片即收口拍照任务", body["task"]["status"] == "completed"
          and body["photo"]["id"] == pid1, body["task"]["status"])

    # ---- F 视觉推理 -----------------------------------------------------
    phase("F 视觉推理", "第 8 周 · 推理与可理解反馈",
          "入库即推理 → 三档结论 → 人话文案 → 模型版本可追溯")
    st, body = call("GET", "/api/v1/vision/results/%d" % pid1)
    res1 = body["result"]
    check("纯黑帧判为遮挡", res1["label"] == "blocked" and res1["decision"] == "ok",
          "%s %.3f" % (res1["label"], res1["score"]))
    check("结论带人话与版本", bool(res1["feedback"]["text"]) and bool(res1["model_version"]),
          res1["feedback"]["title"])
    st, body = call("GET", "/api/v1/vision/results?device_id=" + DEV)
    check("结果列表可见", body["total"] >= 1, "total=%s" % body["total"])

    # ---- G 主动询问 -----------------------------------------------------
    phase("G 视觉事件 → 主动询问", "第 9 周 · 本周新增",
          "判出问题即登记询问 → 确认重拍 → 问题仍在再问 → 忽略不建任务")
    st, body = call("GET", "/api/v1/vision/inquiries?device_id=" + DEV)
    check("遮挡自动登记询问", body["pending"] == 1
          and body["inquiries"][0]["kind"] == "vision_blocked"
          and body["inquiries"][0]["photo_id"] == pid1, str(body)[:160])
    ask1 = body["inquiries"][0]
    st, body = call("POST", "/api/v1/events/respond",
                    {"request_id": ask1["request_id"], "action": "confirm", "by": "web"})
    rid_re = body["recapture_task"]["request_id"]
    check("确认即下发重拍任务", body["event"]["status"] == "completed"
          and body["recapture_task"]["kind"] == "camera", rid_re)
    task = board_claim("camera")
    check("板端领到重拍任务", task["request_id"] == rid_re, rid_re)
    st, body = call("POST", "/api/v1/photos?device_id=%s&request_id=%s&ts_ms=%d&w=640&h=480"
                    % (DEV, rid_re, int(time.time() * 1000)),
                    raw=black_jpeg(), expect=201, note="重拍后镜头仍被挡")
    pid2 = body["photo_id"]
    st, body = call("GET", "/api/v1/vision/inquiries?device_id=" + DEV)
    check("问题仍在 → 再问一次", body["pending"] == 1
          and body["inquiries"][0]["photo_id"] == pid2,
          "count=%s pending=%s" % (body["count"], body["pending"]))
    ask2 = body["inquiries"][0]
    st, tasks_before = call("GET", "/api/v1/tasks?device_id=" + DEV + "&limit=50")
    st, body = call("POST", "/api/v1/events/respond",
                    {"request_id": ask2["request_id"], "action": "cancel", "by": "web"})
    check("忽略不建任何任务", body["event"]["status"] == "cancelled"
          and body["recapture_task"] is None, str(body)[:140])
    st, tasks_after = call("GET", "/api/v1/tasks?device_id=" + DEV + "&limit=50")
    check("忽略前后任务数不变", tasks_before["count"] == tasks_after["count"],
          "%s → %s" % (tasks_before["count"], tasks_after["count"]))
    st, body = call("POST", "/api/v1/photos?device_id=%s&ts_ms=%d&w=640&h=480"
                    % (DEV, int(time.time() * 1000)),
                    raw=textured_jpeg(), expect=201, note="合成纹理帧（无任务号）")
    pid3 = body["photo_id"]
    st, body = call("GET", "/api/v1/vision/results/%d" % pid3)
    res3 = body["result"]
    expect_ask = (res3["label"] in ("blocked", "degraded")
                  or res3["decision"] in ("low", "rejected"))
    st, inq = call("GET", "/api/v1/vision/inquiries?device_id=" + DEV)
    has_ask = any(e["photo_id"] == pid3 for e in inq["inquiries"])
    check("询问与判定口径一致", has_ask == expect_ask,
          "label=%s decision=%s 询问=%s" % (res3["label"], res3["decision"], has_ask))

    # ---- H 人工纠正 -----------------------------------------------------
    phase("H 人工纠正与统计", "第 8 周 · 反馈闭环",
          "人工判错 → UPSERT → 高分误判率随之变化")
    st, body = call("POST", "/api/v1/vision/results/%d/feedback" % pid1,
                    {"verdict": "wrong", "corrected_label": "degraded",
                     "note": "中期测试：其实是欠曝不是遮挡"})
    check("人工纠正入库", body["result"]["human"]["verdict"] == "wrong",
          str(body["result"]["human"])[:120])
    st, summary = call("GET", "/api/v1/vision/summary?device_id=" + DEV)
    hc = summary["high_confidence"]
    check("高分误判率被统计", hc["wrong"] >= 1 and hc["wrong_rate"] is not None,
          "wrong=%s/%s rate=%s" % (hc["wrong"], hc["total"], hc["wrong_rate"]))
    check("询问收口计数可加",
          summary["inquiries"]["confirmed"] == 1 and summary["inquiries"]["ignored"] == 1,
          str(summary["inquiries"])[:160])

    # ---- I 板端按键 -----------------------------------------------------
    phase("I 板端按键闭环", "第 6 周 · 板端→Web 事件",
          "trigger → 板端持号轮询 → 受理 → 确认；alert 不建重拍任务")
    ev_rid = uuid.uuid4().hex
    st, body = call("POST", "/api/v1/events/trigger", {
        "device_id": DEV, "source": "qma6100p", "kind": "alert",
        "request_id": ev_rid, "ts_ms": int(time.time() * 1000)}, expect=201)
    check("按键事件 pending", body["event"]["status"] == "pending", ev_rid)
    st, body = call("GET", "/api/v1/events/status?device_id=%s&request_id=%s"
                    % (DEV, ev_rid), note="板端持号轮询")
    check("板端看到同一条事件", body["found"] is True and body["status"] == "pending",
          body["status"])
    call("POST", "/api/v1/events/respond",
         {"request_id": ev_rid, "action": "accept", "by": "device"})
    st, body = call("POST", "/api/v1/events/respond",
                    {"request_id": ev_rid, "action": "confirm", "by": "web"})
    check("alert 确认不建重拍任务", body["event"]["status"] == "completed"
          and body["recapture_task"] is None, str(body)[:140])

    # ---- J AI Agent -----------------------------------------------------
    phase("J AI Agent 自然语言采集", "第 8 周 · 语音/Agent",
          "一句话 → 建任务 → 板端回证据 → success（无证据不许编造）")
    st, ast = call("GET", "/api/v1/agent/status")
    print("    Agent 解析模式：%s" % ast.get("mode"))
    holder = {}

    def _chat():
        try:
            holder["res"] = call("POST", "/api/v1/agent/chat",
                                 {"message": "帮我采集一次数据", "device_id": DEV},
                                 timeout=45, note="后台线程：Agent 等板端证据")
        except Exception as e:
            holder["err"] = e

    th = threading.Thread(target=_chat, daemon=True)
    th.start()
    rid_agent, agent_count, deadline = None, 100, time.time() + 25
    while time.time() < deadline and rid_agent is None:
        st, body = call("GET", "/api/v1/tasks/next?device_id=" + DEV,
                        expect=None, note="板端轮询 Agent 建的任务")
        if body.get("found"):
            rid_agent = body["task"]["request_id"]
            agent_count = body["task"]["sample_count"]
        else:
            time.sleep(0.4)
    assert rid_agent, "Agent 没有在超时内建出采集任务"
    call("POST", "/api/v1/tasks/%s/ack" % rid_agent, {})
    call("POST", "/api/v1/upload", {
        "device_id": DEV, "source": "qma6100p", "unit": "m/s^2",
        "ts_ms": int(time.time() * 1000), "request_id": rid_agent,
        "trigger": "manual", "samples": samples(agent_count)}, expect=201,
        note="按任务要求的点数回传（%d 点）" % agent_count)
    th.join(timeout=40)
    assert "err" not in holder, holder.get("err")
    st, chat = holder["res"]
    check("Agent 拿到真证据才报成功", chat["status"] == "success"
          and chat.get("evidence") is not None, str(chat)[:180])

    # ---- K 删除联动 -----------------------------------------------------
    phase("K 照片删除与结果联动", "第 7/8 周 · 保留策略",
          "删照片 → 视觉结果跟着从列表消失，不留孤儿行")
    st, body = call("GET", "/api/v1/photos?device_id=" + DEV)
    check("画廊列出三张照片", body["total"] == 3, "total=%s" % body["total"])
    call("DELETE", "/api/v1/photos/%d" % pid3)
    st, body = call("GET", "/api/v1/vision/results?device_id=" + DEV + "&limit=50")
    check("删照片后结果消失",
          all(r["photo_id"] != pid3 for r in body["results"]),
          "total=%s" % body["total"])

    # ---- L 收尾 ---------------------------------------------------------
    phase("L 收尾汇总", "全链路",
          "health / devices / events 三处口径与逐条记录一致")
    st, health = call("GET", "/api/v1/health")
    check("health 计数与链路一致", health["total_uploads"] == 3,
          "uploads=%s tasks=%s" % (health["total_uploads"], health.get("total_tasks")))
    st, devs = call("GET", "/api/v1/devices")
    check("设备列表出现本设备",
          any(d["device_id"] == DEV for d in devs["devices"]), str(devs)[:160])
    st, body = call("GET", "/api/v1/events?device_id=%s&kind=vision_blocked" % DEV)
    check("kind 精确过滤只返回视觉询问",
          body["count"] == 2 and all(e["kind"] == "vision_blocked" for e in body["events"]),
          "count=%s" % body["count"])

    print("\n全部通过：%d 项断言，%d 次 HTTP 往返" % (len(PASSED), len(RECORDS)))


def report():
    print("\n\n## 原始记录（真实 HTTP，逐条）\n")
    print("| # | 时刻 | 耗时 | 方法 | 路径 | 请求要点 | 状态 | 响应要点 |")
    print("|---|---|---|---|---|---|---|---|")
    for r in RECORDS:
        print("| %d | %s | %.0f ms | %s | `%s` | %s | %d | %s |"
              % (r["n"], r["t"], r["ms"], r["method"], r["path"],
                 r["req"].replace("|", "\\|"), r["status"],
                 r["resp"].replace("|", "\\|")))
    print("\n## 归因清单\n")
    print("| 阶段 | 记录区间 | 归属 | 覆盖能力 |")
    print("|---|---|---|---|")
    for i, p in enumerate(PHASES):
        end = PHASES[i + 1]["start"] - 1 if i + 1 < len(PHASES) else len(RECORDS)
        print("| %s | #%d–#%d | %s | %s |"
              % (p["title"], p["start"], end, p["owner"], p["covers"]))


if __name__ == "__main__":
    code = 0
    try:
        main_run()
    except Exception as exc:
        print("\n[FAIL] %s: %s" % (type(exc).__name__, exc))
        code = 1
    finally:
        try:
            report()
        except Exception as exc:
            print("[WARN] 记录表输出失败: %s" % exc)
        _remove_db_files(_DB)
        shutil.rmtree(_PHOTOS, ignore_errors=True)
        print("\n[PASS] 临时库/临时照片目录已清理")
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)