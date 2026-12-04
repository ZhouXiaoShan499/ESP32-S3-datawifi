# -*- coding: utf-8 -*-
"""
视觉主动询问闭环自测（第 9 周）。

第 8 周的反馈是被动的：人不打开视觉 tab 就不知道镜头被挡住了。第 9 周让服务端
在判出问题时主动登记一条询问，并复用已有的 events 闭环收口。本脚本覆盖：

  1. **触发**：不可用/未知/低分 → 自动登记 pending 询问；正常照片不打扰人；
  2. **抑制**：同类型未终态不催、冷却期内不重问、不同类型各自独立；
  3. **收口**：确认 → completed + 建 camera 重拍任务；忽略 → cancelled 不建任务；
     无人处理 → 超 TTL 惰性判 expired，且过期后允许再问；
  4. **边界**：推理失败不询问（否则缺 torch 时每张照片都会刷一条）、
     开关可关、询问登记失败绝不拖累照片入库与推理结果。

**不依赖 torch**：推理引擎的 predict 被替换成桩件，按指定的 (label, score) 走
真实 decide() 分档，因此断言钉的是「询问闭环」的契约，而不是模型判断本身
（模型判断由 test_vision.py 在装了 torch 的 CI job 里覆盖）。

用独立临时库与临时照片目录，不污染正式库。运行：python server/test_vision_inquiry.py
"""

import os
import shutil
import sys
import time

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

_HERE = os.path.dirname(os.path.abspath(__file__))
_TEST_DB = os.path.join(_HERE, "data", "test_vision_inquiry.db")
_TEST_PHOTO_DIR = os.path.join(_HERE, "data", "test_vision_inquiry")


def _remove_db_files(path):
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            os.remove(path + suffix)
        except OSError:
            pass


_remove_db_files(_TEST_DB)
if os.path.isdir(_TEST_PHOTO_DIR):
    shutil.rmtree(_TEST_PHOTO_DIR)

os.environ["SENSOR_DB"] = _TEST_DB
os.environ["SENSOR_PHOTO_DIR"] = _TEST_PHOTO_DIR
os.environ["SENSOR_HOST"] = "127.0.0.1"
os.environ.pop("SENSOR_TOKEN", None)      # 鉴权链路由 test_receive.py 覆盖

sys.path.insert(0, _HERE)
from fastapi.testclient import TestClient  # noqa: E402
import main  # noqa: E402
from vision.decision import decide  # noqa: E402

main.init_db()
client = TestClient(main.app)
DEV = "esp32s3-eye-inquiry"
OTHER = "esp32s3-eye-inquiry-2"

# 桩件：下一次推理返回什么。None 表示让引擎按真实路径失败（缺 torch）。
_NEXT = {"label": "clear", "score": 0.93}
_REAL_PREDICT = main.vision_engine.predict


def _stub_predict(jpeg_bytes):
    """按 _NEXT 造一份与 engine.predict 同形状的结果，分档仍走真实 decide()。"""
    if _NEXT is None:
        raise main.vision_engine.VisionUnavailable("测试：模型不可用")
    label, score = _NEXT["label"], _NEXT["score"]
    decision = decide(score, {"ok": 0.75, "low": 0.55})
    rejected = decision == "rejected"
    return {
        "label": None if rejected else label,
        "score": round(score, 4),
        "decision": decision,
        "scene_label": None if rejected or label == "blocked" else "indoor",
        "scene_score": 0.0 if rejected else 0.88,
        "probabilities": {"clear": 0.0, "blocked": 0.0, "degraded": 0.0},
        "model_name": "vision-mnv3",
        "model_version": "vision-mnv3-v1.2.0",
        "backend": "stub",
        "latency_ms": 1,
    }


main.vision_engine.predict = _stub_predict
_REAL_COOLDOWN = main.VISION_INQUIRY_COOLDOWN_S
_REAL_TTL = main.EVENT_DEFAULT_TTL_S

# 一张只有 SOI/EOI 的假 JPEG：入库只校验魔数，推理已被桩件接管，不需要真能解码。
JPEG = b"\xff\xd8\xff\xe0" + b"\x11" * 64 + b"\xff\xd9"


def shoot(device=DEV, label="clear", score=0.93):
    """拍一张照片并指定推理结论，返回 photo_id。"""
    global _NEXT
    _NEXT = {"label": label, "score": score}
    r = client.post("/api/v1/photos", params={"device_id": device}, content=JPEG,
                    headers={"Content-Type": "image/jpeg"})
    assert r.status_code == 201, r.text
    return r.json()["photo_id"]


def inquiries(device=DEV, active=False):
    params = {"device_id": device, "limit": 50}
    if active:
        params["active"] = "1"
    r = client.get("/api/v1/vision/inquiries", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def respond(rid, action, by="web"):
    return client.post("/api/v1/events/respond",
                       json={"request_id": rid, "action": action, "by": by})


def main_run():
    checks = 0
    # 默认把冷却设为 0，让「收口后能不能再问」与「冷却闸门」分成两个独立断言
    main.VISION_INQUIRY_COOLDOWN_S = 0.0

    # 1) 正常照片不打扰人：clear + ok 档不该产生任何询问
    pid_ok = shoot(label="clear", score=0.93)
    data = inquiries()
    assert data["count"] == 0 and data["pending"] == 0, data
    r = client.get("/api/v1/vision/results/%d" % pid_ok)
    assert r.json()["result"]["inquiry"] is None, r.text
    print("[PASS] 正常照片（clear/ok）不产生询问：inquiries.count=0，结果 inquiry=null")
    checks += 1

    # 2) 遮挡 → 自动登记 pending 询问，且指回具体照片
    pid_blk = shoot(label="blocked", score=0.91)
    data = inquiries()
    assert data["count"] == 1 and data["pending"] == 1, data
    ev = data["inquiries"][0]
    assert ev["kind"] == "vision_blocked" and ev["status"] == "pending", ev
    assert ev["source"] == "camera" and ev["device_id"] == DEV, ev
    assert ev["photo_id"] == pid_blk, ev
    assert ev["photo_url"] == "/api/v1/photos/%d" % pid_blk, ev
    assert ev["is_vision"] is True and ev["kind_cn"] == "镜头被遮挡", ev
    assert ev["label"] == "blocked" and ev["score_pct"] == 91, ev
    assert "确认并重拍" in ev["note"] and "忽略" in ev["note"], ev
    assert ev["ttl_left_s"] > 0, ev
    rid_blk = ev["request_id"]
    print("[PASS] 遮挡自动询问：kind=vision_blocked pending，指回照片 #%d，正文含两个动作"
          % pid_blk)
    checks += 1

    # 3) 未终态不催：同设备同类型再拍一张，不该刷出第二条
    shoot(label="blocked", score=0.95)
    data = inquiries()
    assert data["count"] == 1, "人还没回答，同类型不该再问：%s" % data
    assert data["inquiries"][0]["request_id"] == rid_blk, data
    print("[PASS] 去重：同类型已有未终态询问时再拍一张，仍只有 1 条（不催人）")
    checks += 1

    # 4) 不同类型各自独立：degraded 不被 blocked 的未终态询问抑制
    pid_deg = shoot(label="degraded", score=0.88)
    data = inquiries()
    assert data["count"] == 2, data
    kinds = {e["kind"] for e in data["inquiries"]}
    assert kinds == {"vision_blocked", "vision_degraded"}, kinds
    rid_deg = [e for e in data["inquiries"] if e["kind"] == "vision_degraded"][0]["request_id"]
    print("[PASS] 类型独立：blocked 未收口时 degraded 照样登记（各自一条冷却线）")
    checks += 1

    # 5) 忽略 = cancel → cancelled，且**不**建重拍任务
    before_tasks = client.get("/api/v1/tasks", params={"device_id": DEV}).json()["count"]
    r = respond(rid_deg, "cancel")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["event"]["status"] == "cancelled", body
    assert body["recapture_task"] is None, "忽略不该建重拍任务"
    after_tasks = client.get("/api/v1/tasks", params={"device_id": DEV}).json()["count"]
    assert after_tasks == before_tasks, (before_tasks, after_tasks)
    print("[PASS] 忽略：cancel → cancelled，任务数不变（%d）" % after_tasks)
    checks += 1

    # 6) 确认 = confirm → completed + 建 kind=camera 重拍任务，板端能领到
    r = respond(rid_blk, "confirm")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["event"]["status"] == "completed", body
    task = body["recapture_task"]
    assert task and task["kind"] == "camera" and task["device_id"] == DEV, body
    assert task["status"] == "submitted", task
    nxt = client.get("/api/v1/tasks/next", params={"device_id": DEV})
    assert nxt.status_code == 200 and nxt.json().get("task"), "重拍任务应能被板端领到"
    print("[PASS] 确认：confirm → completed + camera 重拍任务 %s，/tasks/next 能领到"
          % task["request_id"][:12])
    checks += 1

    # 7) 终态不可回退 + 重复确认幂等（不会重复建重拍任务）
    assert respond(rid_blk, "cancel").status_code == 409
    again = respond(rid_blk, "confirm")
    assert again.status_code == 200 and again.json()["idempotent"] is True, again.text
    assert again.json().get("recapture_task") is None, "幂等命中不该再建一条重拍任务"
    print("[PASS] 收口后不可回退（409）；重复 confirm 幂等且不重复建任务")
    checks += 1

    # 8) 收口后允许再问（冷却=0）：问题持续时按节拍重问，而不是一问定终身
    pid_blk2 = shoot(label="blocked", score=0.90)
    data = inquiries()
    assert data["count"] == 3, data
    newest = data["inquiries"][0]
    assert newest["photo_id"] == pid_blk2 and newest["status"] == "pending", newest
    print("[PASS] 收口后可再问：新照片 #%d 触发新询问（冷却=0）" % pid_blk2)
    checks += 1

    # 9) 冷却闸门：把冷却调大，收口后立刻再拍不该新建。
    #    这一条刻意用 by=device 回答（模拟板端 Button D 长按忽略），
    #    让第 13 节能同时断言「按通道拆分」而不是只有 web。
    main.VISION_INQUIRY_COOLDOWN_S = 3600.0
    rid_cool = newest["request_id"]
    assert respond(rid_cool, "cancel", by="device").status_code == 200
    shoot(label="blocked", score=0.92)
    data = inquiries()
    assert data["count"] == 3, "冷却期内不该重问：%s" % data
    main.VISION_INQUIRY_COOLDOWN_S = 0.0
    print("[PASS] 冷却：cooldown=3600s 时收口后立刻再拍不新建（仍 3 条）")
    checks += 1

    # 10) 低分与拒识各有自己的询问类型
    pid_low = shoot(label="clear", score=0.62)
    pid_unk = shoot(label="clear", score=0.30)
    data = inquiries()
    by_photo = {e["photo_id"]: e for e in data["inquiries"]}
    assert by_photo[pid_low]["kind"] == "vision_low", by_photo[pid_low]
    assert by_photo[pid_unk]["kind"] == "vision_unknown", by_photo[pid_unk]
    assert by_photo[pid_unk]["label"] is None, "拒识时不该给标签"
    assert by_photo[pid_low]["decision"] == "low", by_photo[pid_low]
    print("[PASS] 低分→vision_low、拒识→vision_unknown（拒识不带标签）")
    checks += 1

    # 11) 关键边界：推理失败不询问。缺 torch 时每张照片都会 rejected，
    #     若放行就会把询问队列刷爆 —— 失败只该写在 vision_results.error 里。
    global _NEXT
    _NEXT = None
    before = inquiries()["count"]
    r = client.post("/api/v1/photos", params={"device_id": DEV}, content=JPEG,
                    headers={"Content-Type": "image/jpeg"})
    assert r.status_code == 201, "推理失败时照片必须照样入库"
    pid_err = r.json()["photo_id"]
    res = client.get("/api/v1/vision/results/%d" % pid_err).json()["result"]
    assert res["error"] and res["inquiry"] is None, res
    assert inquiries()["count"] == before, "推理失败不该新增询问"
    _NEXT = {"label": "clear", "score": 0.93}
    print("[PASS] 推理失败：照片 201 入库、error 有值、询问数不变（%d）" % before)
    checks += 1

    # 12) 无人处理 → 超 TTL 惰性判 expired；过期后允许再问
    main.EVENT_DEFAULT_TTL_S = 0.3
    pid_ttl = shoot(device=OTHER, label="degraded", score=0.80)
    data = inquiries(device=OTHER)
    assert data["count"] == 1 and data["pending"] == 1, data
    rid_ttl = data["inquiries"][0]["request_id"]
    time.sleep(0.4)
    data = inquiries(device=OTHER)
    assert data["inquiries"][0]["status"] == "expired", data
    assert data["pending"] == 0 and data["inquiries"][0]["terminal"] is True, data
    main.EVENT_DEFAULT_TTL_S = _REAL_TTL
    main.VISION_INQUIRY_COOLDOWN_S = 0.0
    shoot(device=OTHER, label="degraded", score=0.82)
    data = inquiries(device=OTHER)
    assert data["count"] == 2 and data["pending"] == 1, "过期后应允许再问：%s" % data
    assert data["inquiries"][0]["photo_id"] != pid_ttl, data
    print("[PASS] TTL：无人处理 0.3s 后判 expired，过期后同类型可再问（rid %s…）"
          % rid_ttl[:12])
    checks += 1

    # 13) 结果列表/详情/汇总三处口径一致，且询问计数可加
    r = client.get("/api/v1/vision/results", params={"device_id": DEV, "limit": 50})
    rows = r.json()["results"]
    with_inq = [x for x in rows if x["inquiry"]]
    assert with_inq, "列表里应能看到带询问的结果"
    assert all(x["inquiry"]["is_vision"] for x in with_inq), with_inq
    detail = client.get("/api/v1/vision/results/%d" % pid_blk).json()["result"]
    assert detail["inquiry"]["request_id"] == rid_blk, detail
    s = client.get("/api/v1/vision/summary", params={"device_id": DEV}).json()
    inq = s["inquiries"]
    listed = inquiries()["count"]
    assert inq["total"] == listed, (inq, listed)
    assert sum(inq["by_status"].values()) == inq["total"], inq
    assert inq["confirmed"] >= 1 and inq["ignored"] >= 1, inq
    assert inq["pending"] == inquiries(active=True)["count"], inq
    # 协同证据：谁回的（by_channel）+ 回得多快（avg_response_s）。
    # 本脚本里 web 与 device 各至少一条；agent（语音）由 test_synergy 覆盖。
    assert inq["by_channel"]["web"] >= 1 and inq["by_channel"]["device"] >= 1, inq
    assert inq["responded"] == sum(inq["by_channel"].values()), inq
    assert inq["responded"] >= inq["confirmed"] + inq["ignored"], inq
    assert inq["responded_rate"] is not None and 0 < inq["responded_rate"] <= 1, inq
    assert inq["avg_response_s"] is not None and inq["avg_response_s"] >= 0, inq
    print("[PASS] 口径一致：列表/详情带 inquiry，summary.inquiries 合计=%d 与队列一致"
          % inq["total"])
    print("[PASS] 协同证据：web=%d device=%d agent=%d 平均响应 %.2fs（已回 %d/%d）"
          % (inq["by_channel"]["web"], inq["by_channel"]["device"],
             inq["by_channel"]["agent"], inq["avg_response_s"],
             inq["responded"], inq["total"]))
    checks += 2

    # 14) 与板端按键事件互不干扰：kind 过滤有效，alert 的 confirm 不建重拍任务
    r = client.post("/api/v1/events/trigger",
                    json={"device_id": DEV, "source": "qma6100p",
                          "request_id": "btn-inquiry-0001", "kind": "alert"})
    assert r.status_code == 201, r.text
    btn_rid = r.json()["event"]["request_id"]
    assert r.json()["event"]["is_vision"] is False, r.text
    r = client.get("/api/v1/events", params={"device_id": DEV, "kind": "alert"})
    assert r.status_code == 200, r.text
    assert all(e["kind"] == "alert" for e in r.json()["events"]), r.text
    assert any(e["request_id"] == btn_rid for e in r.json()["events"]), r.text
    r = client.get("/api/v1/events",
                   params={"device_id": DEV, "kind": "vision_blocked"})
    assert all(e["kind"] == "vision_blocked" for e in r.json()["events"]), r.text
    body = respond(btn_rid, "confirm").json()
    assert body["event"]["status"] == "completed", body
    assert body["recapture_task"] is None, "按键事件的 confirm 语义不该被改变"
    print("[PASS] 互不干扰：kind 过滤有效；alert 的 confirm 仍不建重拍任务")
    checks += 1

    # 15) 开关可关 + 询问登记失败绝不拖累推理
    main.VISION_INQUIRY_ENABLED = False
    before = inquiries()["count"]
    shoot(label="blocked", score=0.99)
    assert inquiries()["count"] == before, "关闭开关后不该再登记询问"
    assert inquiries()["enabled"] is False, inquiries()
    main.VISION_INQUIRY_ENABLED = True

    real_ask = main._ask_vision_inquiry

    def _boom(*a, **kw):
        raise RuntimeError("测试：询问登记炸了")

    main._ask_vision_inquiry = _boom
    try:
        r = client.post("/api/v1/photos", params={"device_id": DEV}, content=JPEG,
                        headers={"Content-Type": "image/jpeg"})
        assert r.status_code == 201, "询问登记失败不该让照片上传变 500"
        res = client.get("/api/v1/vision/results/%d" % r.json()["photo_id"]).json()["result"]
        assert res["error"] is None and res["label"] == "blocked", res
        assert res["inquiry"] is None, res
    finally:
        main._ask_vision_inquiry = real_ask
    print("[PASS] 降级：开关关闭不登记；登记抛异常时照片仍 201、推理结果完好")
    checks += 1

    print("\n全部通过：%d 项断言" % checks)


if __name__ == "__main__":
    try:
        main_run()
    finally:
        main.vision_engine.predict = _REAL_PREDICT
        main.VISION_INQUIRY_COOLDOWN_S = _REAL_COOLDOWN
        main.EVENT_DEFAULT_TTL_S = _REAL_TTL
        _remove_db_files(_TEST_DB)
        try:
            shutil.rmtree(_TEST_PHOTO_DIR)
        except OSError:
            pass
        print("[PASS] 临时库/临时照片目录已清理")