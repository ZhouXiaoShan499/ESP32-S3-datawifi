# -*- coding: utf-8 -*-
"""
「语音 + 视觉 + 实体」综合协同自测（第 9 周 P1）。

第 9 周已经有了「视觉判出问题 → 主动询问」，但询问只能到网页上点。本脚本钉的
是补齐后的那最后一公里：

  1. **语音回答**：上传一段真 WAV（ASR 用桩件，真 Vosk 由 test_voice.py 覆盖）
     → /voice/latest 拿到文字 → /agent/chat 说「确认重拍」→ 恰好建 1 个
     camera 重拍任务，并能在 /tasks/next 被板端领走；
  2. **同一条状态机**：语音确认写出的 reminder_feedback 记录 by=agent，
     与网页点击走的是同一份 _reminder_feedback_apply，不是第二套逻辑；
  3. **防误触**：没有未终态询问时，「好」「好，查一下昨天的数据」绝不触发重拍；
     NLU 关键词回退也在无上下文时不产出 respond_inquiry；
  4. **忽略 / 稍后**：忽略收口且任务数不变；稍后转 ack、有效期顺延、仍算未收口；
  5. **闭环复原**：确认后的重拍任务回传黑帧 → 再判 blocked → 再问一次；
  6. **实体键契约**：固件里有 15 s 询问轮询、第 188 行 ASK 文本、Button D
     上下文分流（静态断言，真机由 serial_round.py 覆盖）。

用独立临时库与临时照片目录，不碰正式库。运行：python server/test_synergy.py
"""

import io
import os
import shutil
import sys
import time
import wave

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

_HERE = os.path.dirname(os.path.abspath(__file__))
_TEST_DB = os.path.join(_HERE, "data", "test_synergy.db")
_TEST_PHOTO_DIR = os.path.join(_HERE, "data", "test_synergy")
_TEST_VOICE_DIR = os.path.join(_HERE, "data", "test_synergy_voice")


def _remove_db_files(path):
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            os.remove(path + suffix)
        except OSError:
            pass


_remove_db_files(_TEST_DB)
for _d in (_TEST_PHOTO_DIR, _TEST_VOICE_DIR):
    if os.path.isdir(_d):
        shutil.rmtree(_d)

os.environ["SENSOR_DB"] = _TEST_DB
os.environ["SENSOR_PHOTO_DIR"] = _TEST_PHOTO_DIR
os.environ["SENSOR_VOICE_DIR"] = _TEST_VOICE_DIR
os.environ["SENSOR_HOST"] = "127.0.0.1"
os.environ.pop("SENSOR_TOKEN", None)          # 鉴权链路由 test_receive.py 覆盖
# NLU 固定走关键词回退：本脚本验的是「意图 → 工具 → 状态」这条链，
# 不把结果依赖在有没有配 LLM 上。
os.environ["AGENT_NLU_MODE"] = "keyword"
DEV = "esp32s3-eye-synergy"
OTHER = "esp32s3-eye-synergy-2"
os.environ["AGENT_ALLOWED_DEVICES"] = f"{DEV},{OTHER}"

sys.path.insert(0, _HERE)
from fastapi.testclient import TestClient  # noqa: E402
import main  # noqa: E402
from vision.decision import decide  # noqa: E402
from agent.tools.events import RespondInquiryTool  # noqa: E402
from agent.nlu import get_nlu_parser  # noqa: E402

main.init_db()
client = TestClient(main.app)

# 冷却置 0：本脚本要按需制造多条询问，冷却窗口由 test_vision_inquiry.py 覆盖。
main.VISION_INQUIRY_COOLDOWN_S = 0.0

_NEXT = {"label": "clear", "score": 0.93}


def _stub_predict(jpeg_bytes):
    """与 engine.predict 同形状；分档仍走真实 decide()。"""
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

# ASR 桩件：只替换「声音 → 文字」这一步，decode/时长校验/落盘全部走真实路径。
# 真 Vosk 识别由 test_voice.py 在装了模型的机器上覆盖。
_ASR = {"text": "确认重拍"}
main.voice_asr.transcribe = lambda pcm, rate: _ASR["text"]

JPEG = b"\xff\xd8\xff\xe0" + b"\x11" * 64 + b"\xff\xd9"

checks = 0


def check(label, cond, detail=""):
    global checks
    assert cond, f"{label} :: {detail}"
    checks += 1
    print(f"[PASS] {label}" + (f" · {detail}" if detail else ""))


def shoot(device=DEV, label="clear", score=0.93):
    global _NEXT
    _NEXT = {"label": label, "score": score}
    r = client.post("/api/v1/photos", params={"device_id": device}, content=JPEG,
                    headers={"Content-Type": "image/jpeg"})
    assert r.status_code == 201, r.text
    return r.json()["photo_id"]


def upload_photo(device, request_id):
    r = client.post("/api/v1/photos",
                    params={"device_id": device, "request_id": request_id},
                    content=JPEG, headers={"Content-Type": "image/jpeg"})
    assert r.status_code == 201, r.text
    return r.json()["photo_id"]


def inquiries(device=DEV, active=False):
    params = {"device_id": device, "limit": 50}
    if active:
        params["active"] = "1"
    r = client.get("/api/v1/vision/inquiries", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def latest_open(device=DEV):
    data = inquiries(device, active=True)
    return data["inquiries"][0] if data["inquiries"] else None


def task_count(device=DEV):
    return client.get("/api/v1/tasks", params={"device_id": device}).json()["count"]


def chat(message, session="synergy-s1"):
    r = client.post("/api/v1/agent/chat",
                    json={"message": message, "session_id": session,
                          "device_id": DEV})
    assert r.status_code == 200, r.text
    return r.json()


def wav_bytes(ms=500, rate=16000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * ms / 1000))
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 1) 视觉判出问题 → 主动询问
# ---------------------------------------------------------------------------
check("初始没有待回应询问", latest_open() is None)

shoot(label="blocked", score=0.91)
inq = latest_open()
check("视觉 blocked → 登记主动询问", inq is not None and inq["status"] == "pending")
check("询问类型与照片上下文完整",
      inq["kind"] == "vision_blocked" and inq["kind_cn"] == "镜头被遮挡"
      and inq["label"] == "blocked" and inq["photo_id"] > 0,
      f"kind={inq['kind']} photo={inq['photo_id']}")
RID_BLOCK = inq["request_id"]
check("询问编号是 32 位十六进制（固件按此解析）",
      len(RID_BLOCK) == 32 and all(c in "0123456789abcdef" for c in RID_BLOCK))

# 固件 /vision/inquiries?active=1&limit=1 依赖的字段必须存在
check("板端契约：第一条含 request_id / kind / status",
      all(k in inq for k in ("request_id", "kind", "status")))

# ---------------------------------------------------------------------------
# 2) 真 WAV → ASR → /voice/latest → Agent「确认重拍」→ 重拍任务
# ---------------------------------------------------------------------------
before_tasks = task_count()
r = client.post("/api/v1/voice",
                params={"device_id": DEV, "sample_rate": 16000, "source": "upload"},
                content=wav_bytes(), headers={"Content-Type": "audio/wav"})
check("上传 WAV 识别成功", r.status_code == 200 and r.json()["status"] == "ok",
      r.text[:120])
check("识别文字入库", r.json()["text"] == "确认重拍")

notes = client.get("/api/v1/voice/latest",
                   params={"device_id": DEV, "after_id": 0}).json()["notes"]
check("页面轮询能拿到这条语音", len(notes) == 1 and notes[0]["text"] == "确认重拍",
      f"notes={len(notes)}")

body = chat(notes[0]["text"])
check("语音「确认重拍」→ respond_inquiry/confirm",
      body["status"] == "success" and (body.get("data") or {}).get("action") == "confirm",
      f"status={body['status']} msg={body['message'][:60]}")
task = (body.get("data") or {}).get("recapture_task")
check("恰好建了 1 个 camera 重拍任务",
      task is not None and task["kind"] == "camera" and task["device_id"] == DEV
      and task_count() == before_tasks + 1,
      f"task={str(task)[:80]}")
check("语音回执明确说「已下发重拍任务」", "重拍任务" in body["message"])
check("询问已收口为 completed",
      client.get("/api/v1/vision/inquiries",
                 params={"device_id": DEV}).json()["inquiries"][0]["status"] == "completed")
check("收口后不再有未终态询问", latest_open() is None)

# 板端能领到这条任务（实体执行的前提）
nxt = client.get("/api/v1/tasks/next", params={"device_id": DEV})
check("板端 /tasks/next 能领到重拍任务",
      nxt.status_code == 200 and (nxt.json().get("task") or {}).get("request_id")
      == task["request_id"])

# 同一条状态机：审计里是 by=agent，而不是另造一套
fb = client.get("/api/v1/reminders/feedback",
                params={"device_id": DEV, "limit": 50}).json()["feedback"]
mine = [f for f in fb if f["request_id"] == RID_BLOCK]
check("语音确认与网页确认共用反馈状态机（by=agent）",
      len(mine) == 1 and mine[0]["action"] == "confirm" and mine[0]["by"] == "agent"
      and mine[0]["correction"].get("recapture_request_id") == task["request_id"],
      str(mine[:1])[:160])
check("事件 responded_by 也记为 agent",
      client.get("/api/v1/vision/inquiries",
                 params={"device_id": DEV}).json()["inquiries"][0]["responded_by"] == "agent")

# ---------------------------------------------------------------------------
# 3) 重拍回传 → 再判 blocked → 再问一次（视觉闭环真正合上）
# ---------------------------------------------------------------------------
_NEXT = {"label": "blocked", "score": 0.90}
pid2 = upload_photo(DEV, task["request_id"])
inq2 = latest_open()
check("重拍照片回传后自动复核并再问一次",
      inq2 is not None and inq2["photo_id"] == pid2 and inq2["kind"] == "vision_blocked",
      f"photo={pid2}")
check("重拍任务已 completed",
      client.get(f"/api/v1/tasks/{task['request_id']}").json()["task"]["status"]
      == "completed")

# ---------------------------------------------------------------------------
# 4) 语音「忽略」→ cancelled，任务数不变
# ---------------------------------------------------------------------------
RID_2 = inq2["request_id"]
before_tasks = task_count()
_ASR["text"] = "不用重拍"
r = client.post("/api/v1/voice",
                params={"device_id": DEV, "sample_rate": 16000, "source": "upload"},
                content=wav_bytes(), headers={"Content-Type": "audio/wav"})
assert r.status_code == 200 and r.json()["text"] == "不用重拍", r.text
body = chat("不用重拍", session="synergy-s2")
check("语音「不用重拍」→ respond_inquiry/ignore",
      body["status"] == "success" and (body.get("data") or {}).get("action") == "ignore",
      body["message"][:60])
check("忽略不改任务数", task_count() == before_tasks)
check("忽略后询问为 cancelled",
      [e for e in inquiries()["inquiries"] if e["request_id"] == RID_2][0]["status"]
      == "cancelled")
check("忽略话术明确「不会重拍」", "不会重拍" in body["message"])

# ---------------------------------------------------------------------------
# 5) 语音「稍后」→ ack（不终态）+ 有效期顺延
# ---------------------------------------------------------------------------
shoot(label="clear", score=0.62)          # low → vision_low
inq3 = latest_open()
check("低分照片触发 vision_low", inq3 is not None and inq3["kind"] == "vision_low",
      str(inq3)[:80])
expires_before = inq3["expires_at"]
body = chat("稍后", session="synergy-s3")
check("语音「稍后」→ respond_inquiry/later",
      body["status"] == "success" and (body.get("data") or {}).get("action") == "later",
      body["message"][:60])
inq3_after = [e for e in inquiries()["inquiries"]
              if e["request_id"] == inq3["request_id"]][0]
check("稍后转 ack 且仍算未收口",
      inq3_after["status"] == "ack" and latest_open() is not None)
check("稍后顺延有效期", inq3_after["expires_at"] > expires_before,
      f"{expires_before} -> {inq3_after['expires_at']}")
# 收口，避免影响后面的防误触断言
client.post("/api/v1/reminders/feedback",
            json={"device_id": DEV, "action": "ignore",
                  "request_id": inq3["request_id"], "by": "web"})
check("网页忽略可收口 ack（两入口共用状态机）", latest_open() is None)

# ---------------------------------------------------------------------------
# 6) 防误触：没有未终态询问时，「好」不得触发重拍
# ---------------------------------------------------------------------------
before_tasks = task_count()
body = chat("好", session="synergy-s4")
check("无询问时说「好」不建任务",
      task_count() == before_tasks
      and (body.get("data") or {}).get("action") != "confirm",
      f"status={body['status']} msg={body['message'][:40]}")
check("无询问时「好」进入追问而不是执行", body["status"] == "ambiguous"
      or body["type"] == "clarification", body["status"])

body = chat("好，查一下昨天的数据", session="synergy-s5")
check("「好，查一下昨天的数据」不被判成确认重拍",
      task_count() == before_tasks
      and (body.get("data") or {}).get("action") != "confirm"
      and "重拍" not in body["message"], body["message"][:60])

parser = get_nlu_parser()
with_ctx = parser.parse("确认重拍", {"pending_inquiry": {"request_id": RID_BLOCK}})
without_ctx = parser.parse("确认重拍", {})
check("NLU：有未终态询问时「确认重拍」→ confirm",
      with_ctx["intent"] == "respond_inquiry"
      and with_ctx["parameters"].get("action") == "confirm", str(with_ctx)[:100])
check("NLU：无询问时同一句话不产出 respond_inquiry",
      without_ctx["intent"] != "respond_inquiry", without_ctx["intent"])

# ---------------------------------------------------------------------------
# 7) 工具级边界：幂等 / 无询问 / 非法动作 / 越权 / 跨设备
# ---------------------------------------------------------------------------
tool = RespondInquiryTool()

res = tool.run({"device_id": DEV, "action": "confirm", "request_id": RID_BLOCK})
check("终态再答：幂等「已经处理过」，不重复建任务",
      res.status.value == "success" and "已经处理过" in res.message
      and task_count() == before_tasks, res.message)

res = tool.run({"device_id": DEV, "action": "confirm"})
check("无询问且无 request_id：NOT_FOUND，不执行任何操作",
      res.status.value == "not_found" and "没有待回应" in res.message, res.message)

res = tool.run({"device_id": DEV, "action": "delete"})
check("非法动作被参数校验拦下",
      res.status.value == "failure" and "action" in res.message, res.message)

res = tool.run({"device_id": "esp32s3-eye-intruder", "action": "confirm"})
check("白名单外设备被拒",
      res.status.value == "failure" and "不在授权范围" in res.message, res.message)

shoot(device=OTHER, label="blocked", score=0.9)
other_inq = latest_open(OTHER)
check("其它设备也能登记询问", other_inq is not None)
res = tool.run({"device_id": DEV, "action": "confirm",
                "request_id": other_inq["request_id"]})
check("跨设备回应被拒（NOT_FOUND，不动别人的询问）",
      res.status.value == "not_found", res.message)
client.post("/api/v1/events/respond",
            json={"request_id": other_inq["request_id"], "action": "cancel",
                  "by": "web"})

# ---------------------------------------------------------------------------
# 8) 板端契约（静态）：15 s 轮询、188 行 ASK、Button D 上下文分流
# ---------------------------------------------------------------------------
fw = io.open(os.path.join(_HERE, "..", "main", "main.c"),
             encoding="utf-8", errors="replace").read()
check("固件：询问轮询 15 s 且走 /vision/inquiries",
      "#define INQUIRY_POLL_INTERVAL_MS 15000" in fw
      and '"/api/v1/vision/inquiries"' in fw)
check("固件：第 188 行显示 ASK:<原因> <编号>",
      '"ASK:%s %.4s"' in fw and "s_inquiry_active && s_inquiry_text[0]" in fw)
check("固件：Button D 在有询问时确认 / 长按忽略",
      "s_inquiry_need_confirm = true" in fw and "s_inquiry_need_ignore = true" in fw)
check("固件：询问任务独立创建，不塞进 3 s 的任务轮询",
      'app_task_create(inquiry_task, "inquiry"' in fw)

# 第 9 周补：ASK 必须排在五种动作协议之前。原来协议优先，现场一边跑
# 站立/上下楼一边等回答时，ASK 被压在这行下面 —— 等于没提示。
# 用 index 比较而不是"包含"，否则把顺序调回去这条也不会红。
_idx_ask = fw.find("if (s_inquiry_active && s_inquiry_text[0])")
_idx_fall = fw.find("if (s_fall_protocol_active)")
check("固件：ASK 分支排在五种动作协议之前（跑协议时也看得见）",
      0 <= _idx_ask < _idx_fall, "ask=%d fall=%d" % (_idx_ask, _idx_fall))

# 绿灯：慢闪两下只有 1 秒，人背对板子就错过；改成常亮直到收口，
# 收口用 REST 标志回静息。三条一起断言，避免只改一半。
check("固件：绿灯常亮到询问收口（不再慢闪两下）",
      "LOOP_BLINK_REST_FLAG" in fw and "loop_led_hold(active)" in fw
      and "loop_led_flash(LOOP_BLINK_SLOW_FLAG | 2)" not in fw)

print("\n全部通过：%d 项断言" % checks)

_remove_db_files(_TEST_DB)
for _d in (_TEST_PHOTO_DIR, _TEST_VOICE_DIR):
    if os.path.isdir(_d):
        shutil.rmtree(_d)
print("[PASS] 临时库/临时照片与语音目录已清理")
