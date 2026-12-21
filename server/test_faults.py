# -*- coding: utf-8 -*-
"""
故障注入自测（第 15 周）。

钉住「重复、迟到、过期任务」的确定性用例：

  * 固定 time.time（FixedClock）与固定 id（固定设备号 / request_id / msg_id），
    不依赖随机值与真实时钟，每次运行结果一致；
  * 每个用例输出一行：case_id / 注入 / 期望 / 实际 / 故障环节(firmware|server|web) / 负责方；
  * 覆盖：重复上传、重复事件、乱序回执（ack/fail/applied）、超时后迟到上传、
    取消后 applied、过期后 applied（无可信时钟 / 可信时钟且 ≤ expires_at）、
    503 注入后恢复补传、同一照片提醒重放、语音 msg_id 幂等、
    观测按原观测时间排序（_obs_time_sql 钉住）。

用独立临时库与临时目录，不污染正式库。运行：python server/test_faults.py
"""

import array
import io
import math
import os
import shutil
import sys
import time as _real_time
import wave

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

_HERE = os.path.dirname(os.path.abspath(__file__))
_TEST_DB = os.path.join(_HERE, "data", "test_faults.db")
_TEST_PHOTO_DIR = os.path.join(_HERE, "data", "test_faults_photos")
_TEST_VOICE_DIR = os.path.join(_HERE, "data", "test_faults_voice")
_TEST_MODEL_DIR = os.path.join(_HERE, "data", "test_faults_no_model")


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
os.environ["VOICE_MODEL_DIR"] = _TEST_MODEL_DIR
os.environ["SENSOR_HOST"] = "127.0.0.1"
os.environ["SENSOR_VISION_INQUIRY"] = "1"
os.environ["SENSOR_VISION_INQUIRY_COOLDOWN_S"] = "120"
os.environ["SENSOR_EVENT_TTL_S"] = "300"
os.environ.pop("SENSOR_TOKEN", None)
os.environ.pop("SENSOR_AUTH_MODE", None)
os.environ.pop("SENSOR_BACKFILL_FLAG_S", None)

sys.path.insert(0, _HERE)
from fastapi.testclient import TestClient  # noqa: E402
import main  # noqa: E402

# 确定性时钟：主服务端全部 now 来自 main.time.time()
T0 = 1766300000.0


class FixedClock:
    def __init__(self, start):
        self.now = float(start)

    def advance(self, seconds):
        self.now += float(seconds)

    def time(self):
        return self.now

    def __getattr__(self, name):
        return getattr(_real_time, name)


clock = FixedClock(T0)
main.time = clock

main.init_db()
client = TestClient(main.app)

JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
RESULTS = []


def check(case_id, inject, expect, actual, layer, owner, ok=True):
    assert layer in ("firmware", "server", "web"), layer
    RESULTS.append({
        "case_id": case_id, "注入": inject, "期望": expect,
        "实际": actual, "故障环节": layer, "负责方": owner, "ok": bool(ok),
    })
    print("[%s] case_id=%s | 注入=%s | 期望=%s | 实际=%s | 故障环节=%s | 负责方=%s"
          % ("PASS" if ok else "FAIL", case_id, inject, expect, actual,
             layer, owner))
    if not ok:
        raise AssertionError("%s failed: expect=%s actual=%s"
                             % (case_id, expect, actual))


def db(sql, args=()):
    conn = main._connect()
    try:
        rows = conn.execute(sql, args).fetchall()
        conn.commit()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def insert_task(rid, device, kind="capture", status="submitted", timeout_s=60.0,
                created_at=None, duration_s=None, sample_count=2,
                sample_rate_hz=100):
    now = clock.time() if created_at is None else created_at
    conn = main._connect()
    try:
        conn.execute(
            "INSERT INTO tasks (request_id, device_id, source, unit,"
            " sample_rate_hz, sample_count, trigger, kind, duration_s, status,"
            " created_at, expires_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (rid, device, "qma6100p", "m/s^2", sample_rate_hz, sample_count,
             "manual" if kind == "capture" else "control", kind, duration_s,
             status, now, now + timeout_s),
        )
        conn.commit()
    finally:
        conn.close()


def get_task(rid):
    r = client.get("/api/v1/tasks/" + rid)
    assert r.status_code == 200, r.text
    return r.json()["task"]


def upload_payload(device, ts_ms, request_id=None, n=2, msg_id=None):
    body = {
        "device_id": device, "source": "qma6100p", "unit": "m/s^2",
        "ts_ms": int(ts_ms),
        "samples": [{"seq": i, "t_ms": i * 10, "ax": 0.1, "ay": 0.2, "az": 9.8}
                    for i in range(n)],
    }
    if request_id:
        body["request_id"] = request_id
        body["trigger"] = "manual"
    if msg_id:
        body["msg_id"] = msg_id
    return body


def control_state(device, source="qma6100p"):
    rows = db("SELECT * FROM device_control WHERE device_id=? AND source=?",
              (device, source))
    return rows[0] if rows else None


def receipts(rid):
    return db("SELECT action, ok, status_code, code, detail, applied_at_ms"
              " FROM task_receipts WHERE request_id=? ORDER BY id ASC", (rid,))


def make_wav(seconds=1.0, rate=16000, freq=440.0):
    total = int(rate * seconds)
    samples = array.array("h")
    for i in range(total):
        samples.append(int(12000 * math.sin(2 * math.pi * freq * i / rate)))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(samples.tobytes())
    return buf.getvalue()


def main_run():
    # ---------------- F01 重复上传（同 msg_id 重放） ----------------
    dev = "esp32s3-eye-faults-up"
    mid = "fault-up-msg-0001"
    r1 = client.post("/api/v1/upload", json=upload_payload(
        dev, clock.time() * 1000, msg_id=mid))
    r2 = client.post("/api/v1/upload", json=upload_payload(
        dev, clock.time() * 1000, msg_id=mid))
    ups = db("SELECT id FROM uploads WHERE device_id=? AND msg_id=?", (dev, mid))
    smp = db("SELECT COUNT(*) AS n FROM samples WHERE device_id=?", (dev,))[0]["n"]
    actual = ("首次 %s idempotent=%s；重放 %s idempotent=%s；uploads=%d samples=%d"
              % (r1.status_code, r1.json().get("idempotent"), r2.status_code,
                 r2.json().get("idempotent"), len(ups), smp))
    check("F01_duplicate_upload",
          "同一 msg_id=%s 连续上传两次" % mid,
          "201→200 idempotent；只落 1 条 upload、2 条 sample",
          actual, "server", "服务端（msg_id 幂等）",
          r1.status_code == 201 and r2.status_code == 200
          and r2.json().get("idempotent") is True
          and len(ups) == 1 and smp == 2)

    # ---------------- F02 重复事件触发 ----------------
    dev_e = "esp32s3-eye-faults-evt"
    erid = "fault-evt-0001"
    body = {"device_id": dev_e, "source": "qma6100p", "kind": "alert",
            "request_id": erid, "ts_ms": int(clock.time() * 1000)}
    t1 = client.post("/api/v1/events/trigger", json=body)
    t2 = client.post("/api/v1/events/trigger", json=body)
    evs = db("SELECT request_id FROM events WHERE device_id=?", (dev_e,))
    check("F02_duplicate_event",
          "同一 request_id=%s 触发事件两次（板端重试）" % erid,
          "201→200 idempotent；只落 1 条事件",
          "首次 %s idempotent=%s；重放 %s idempotent=%s；events=%d"
          % (t1.status_code, t1.json().get("idempotent"), t2.status_code,
             t2.json().get("idempotent"), len(evs)),
          "server", "服务端（request_id 主键幂等）",
          t1.status_code == 201 and t2.status_code == 200
          and t2.json().get("idempotent") is True and len(evs) == 1)

    # ---------------- F03 乱序：旧 ack / fail 不得覆盖已完成任务 ----------------
    dev_o = "esp32s3-eye-faults-ooo"
    orid = "fault-ooo-0001"
    insert_task(orid, dev_o, kind="capture", sample_count=2)
    claimed = client.get("/api/v1/tasks/next", params={"device_id": dev_o})
    assert claimed.json().get("found") is True, claimed.text
    assert client.post("/api/v1/tasks/%s/ack" % orid).status_code == 200
    up = client.post("/api/v1/upload", json=upload_payload(
        dev_o, clock.time() * 1000, request_id=orid, n=2))
    assert up.status_code == 201, up.text
    assert get_task(orid)["status"] == "completed"
    late_ack = client.post("/api/v1/tasks/%s/ack" % orid)
    late_fail = client.post("/api/v1/tasks/%s/fail" % orid,
                            json={"error": "late fail after complete"})
    task_after = get_task(orid)
    rs = receipts(orid)
    ack_audit = [x for x in rs if x["action"] == "ack"]
    fail_audit = [x for x in rs if x["action"] == "fail"]
    check("F03_out_of_order_ack_fail",
          "任务已 completed 后重放旧 ack 与旧 fail",
          "ack→409 CONFLICT；fail 不回改状态（updated=False）；审计记 CONFLICT",
          "late_ack=%s %s；late_fail=%s updated=%s；task=%s error=%s；"
          "ack_audit=%s fail_audit=%s"
          % (late_ack.status_code, late_ack.json().get("code"),
             late_fail.status_code, late_fail.json().get("updated"),
             task_after["status"], task_after.get("error"),
             [(x["ok"], x["code"]) for x in ack_audit],
             [(x["ok"], x["code"]) for x in fail_audit]),
          "server", "服务端（终态保护 + task_receipts 审计）",
          late_ack.status_code == 409 and late_ack.json().get("code") == "CONFLICT"
          and task_after["status"] == "completed" and not task_after.get("error")
          and late_fail.json().get("updated") is False
          and ack_audit and ack_audit[-1]["ok"] == 0
          and ack_audit[-1]["code"] == "CONFLICT"
          and fail_audit and fail_audit[-1]["ok"] == 0
          and fail_audit[-1]["code"] == "CONFLICT")

    # ---------------- F04 取消后 applied → 410 TASK_CANCELLED，不碰 device_control ----------------
    dev_c = "esp32s3-eye-faults-can"
    crid = "fault-can-0001"
    insert_task(crid, dev_c, kind="pause", duration_s=30, timeout_s=60)
    c1 = client.post("/api/v1/tasks/%s/cancel" % crid)
    c2 = client.post("/api/v1/tasks/%s/cancel" % crid)
    nxt = client.get("/api/v1/tasks/next", params={"device_id": dev_c})
    app = client.post("/api/v1/tasks/%s/applied" % crid, json={})
    task_c = get_task(crid)
    ctrl_c = control_state(dev_c)
    aud_c = [x for x in receipts(crid) if x["action"] == "applied"]
    check("F04_applied_after_cancel",
          "pause 任务取消后，板端迟到 applied",
          "cancel 201→200 幂等；/tasks/next 不下发；applied→410 TASK_CANCELLED；"
          "任务仍 cancelled；device_control 不写 paused",
          "cancel=%s/%s cancelled=%s；next found=%s；applied=%s %s late_receipt=%s；"
          "task=%s；control=%s；audit=%s"
          % (c1.status_code, c2.status_code, c2.json().get("idempotent"),
             nxt.json().get("found"), app.status_code, app.json().get("code"),
             app.json().get("late_receipt"), task_c["status"],
             None if ctrl_c is None else ctrl_c.get("periodic_paused"),
             [(x["ok"], x["status_code"], x["code"]) for x in aud_c]),
          "server", "服务端（取消终态 + applied 410 审计）",
          c1.status_code == 200 and c1.json().get("cancelled") is True
          and c2.status_code == 200 and c2.json().get("idempotent") is True
          and nxt.json().get("found") is False
          and app.status_code == 410
          and app.json().get("code") == "TASK_CANCELLED"
          and app.json().get("audit") is True
          and task_c["status"] == "cancelled"
          and (ctrl_c is None or not ctrl_c.get("periodic_paused"))
          and aud_c and aud_c[-1]["ok"] == 0
          and aud_c[-1]["code"] == "TASK_CANCELLED")

    # ---------------- F05 过期后 applied（无可信时钟 → 410） ----------------
    dev_x1 = "esp32s3-eye-faults-exp1"
    xrid1 = "fault-exp-0001"
    insert_task(xrid1, dev_x1, kind="pause", duration_s=30, timeout_s=10)
    clock.advance(20)
    app_x1 = client.post("/api/v1/tasks/%s/applied" % xrid1, json={})
    task_x1 = get_task(xrid1)
    ctrl_x1 = control_state(dev_x1)
    aud_x1 = [x for x in receipts(xrid1) if x["action"] == "applied"]
    check("F05_applied_after_expiry_no_clock",
          "pause 任务过期 10 s 后收到 applied，且未带可信 applied_at_ms",
          "410 TASK_EXPIRED；任务保持 timeout；device_control 不写 paused；仅审计",
          "applied=%s %s audit=%s late_receipt=%s；task=%s；control=%s；audit=%s"
          % (app_x1.status_code, app_x1.json().get("code"),
             app_x1.json().get("audit"), app_x1.json().get("late_receipt"),
             task_x1["status"],
             None if ctrl_x1 is None else ctrl_x1.get("periodic_paused"),
             [(x["ok"], x["status_code"], x["code"]) for x in aud_x1]),
          "server", "服务端（过期回执拒收 + 审计）",
          app_x1.status_code == 410
          and app_x1.json().get("code") == "TASK_EXPIRED"
          and app_x1.json().get("late_receipt") is False
          and task_x1["status"] == "timeout"
          and (ctrl_x1 is None or not ctrl_x1.get("periodic_paused"))
          and aud_x1 and aud_x1[-1]["ok"] == 0
          and aud_x1[-1]["code"] == "TASK_EXPIRED")

    # ---------------- F06 过期后 applied（可信时钟且 applied_at_ms ≤ expires_at → 迟到接受） ----------------
    dev_x2 = "esp32s3-eye-faults-exp2"
    xrid2 = "fault-exp-0002"
    insert_task(xrid2, dev_x2, kind="pause", duration_s=30, timeout_s=10)
    exp2_ms = int((clock.time() + 10) * 1000)
    clock.advance(20)
    ok_at_ms = exp2_ms - 2000        # 有效期内生效，但回执迟到 12 s
    app_x2 = client.post("/api/v1/tasks/%s/applied" % xrid2,
                         json={"applied_at_ms": ok_at_ms})
    task_x2 = get_task(xrid2)
    ctrl_x2 = control_state(dev_x2)
    aud_x2 = [x for x in receipts(xrid2) if x["action"] == "applied"]
    check("F06_applied_after_expiry_late_receipt",
          "pause 任务过期后收到 applied，带可信 applied_at_ms=%d ≤ expires_at" % ok_at_ms,
          "200 late_receipt=True；任务 timeout→completed；device_control 记暂停；审计 ok",
          "applied=%s late_receipt=%s；task=%s；control.paused=%s；audit=%s"
          % (app_x2.status_code, app_x2.json().get("late_receipt"),
             task_x2["status"],
             None if ctrl_x2 is None else ctrl_x2.get("periodic_paused"),
             [(x["ok"], x["status_code"], x["code"]) for x in aud_x2]),
          "server", "服务端（可信时钟迟到回执）",
          app_x2.status_code == 200
          and app_x2.json().get("late_receipt") is True
          and app_x2.json().get("applied_at_ms") == ok_at_ms
          and task_x2["status"] == "completed"
          and ctrl_x2 is not None and ctrl_x2.get("periodic_paused") == 1
          and aud_x2 and aud_x2[-1]["ok"] == 1 and aud_x2[-1]["code"] == "OK")

    # ---------------- F07 过期后 applied（applied_at_ms 超 expires_at → 410） ----------------
    dev_x3 = "esp32s3-eye-faults-exp3"
    xrid3 = "fault-exp-0003"
    insert_task(xrid3, dev_x3, kind="pause", duration_s=30, timeout_s=10)
    exp3_ms = int((clock.time() + 10) * 1000)
    clock.advance(20)
    bad_at_ms = exp3_ms + 3000       # 已过有效期 3 s，仍在可信窗口内
    app_x3 = client.post("/api/v1/tasks/%s/applied" % xrid3,
                         json={"applied_at_ms": bad_at_ms})
    task_x3 = get_task(xrid3)
    ctrl_x3 = control_state(dev_x3)
    check("F07_applied_after_expiry_clock_beyond",
          "applied 带 applied_at_ms=%d > expires_at" % bad_at_ms,
          "410 TASK_EXPIRED；任务保持 timeout；不写 device_control",
          "applied=%s %s late_receipt=%s；task=%s；control=%s"
          % (app_x3.status_code, app_x3.json().get("code"),
             app_x3.json().get("late_receipt"), task_x3["status"],
             None if ctrl_x3 is None else ctrl_x3.get("periodic_paused")),
          "server", "服务端（可信时钟仍超期 → 拒收）",
          app_x3.status_code == 410
          and app_x3.json().get("code") == "TASK_EXPIRED"
          and app_x3.json().get("late_receipt") is False
          and task_x3["status"] == "timeout"
          and (ctrl_x3 is None or not ctrl_x3.get("periodic_paused")))

    # ---------------- F08 超时后迟到上传：照常入库为历史，late_for_task=1，不改任务 ----------------
    dev_l = "esp32s3-eye-faults-late"
    lrid = "fault-late-0001"
    insert_task(lrid, dev_l, kind="capture", timeout_s=10, sample_count=2)
    clock.advance(20)
    late_up = client.post("/api/v1/upload", json=upload_payload(
        dev_l, (clock.time() - 15) * 1000, request_id=lrid, n=2,
        msg_id="fault-late-up-0001"))
    task_l = get_task(lrid)
    up_row = db("SELECT late_for_task, ts_ms, received_at FROM uploads"
                " WHERE device_id=? AND request_id=?", (dev_l, lrid))
    # 相机任务：取消后迟到照片同样作历史
    dev_lp = "esp32s3-eye-faults-lateph"
    lpid = "fault-late-ph-0001"
    insert_task(lpid, dev_lp, kind="camera", timeout_s=60)
    client.post("/api/v1/tasks/%s/cancel" % lpid)
    late_ph = client.post("/api/v1/photos",
                          params={"device_id": dev_lp, "request_id": lpid,
                                  "ts_ms": str(int((clock.time() - 5) * 1000)),
                                  "msg_id": "fault-late-ph-msg-01"},
                          content=JPEG, headers={"Content-Type": "image/jpeg"})
    task_lp = get_task(lpid)
    ph_row = db("SELECT late_for_task FROM photos WHERE device_id=?", (dev_lp,))
    check("F08_late_upload_after_timeout_cancel",
          "采集任务超时 10 s 后补传 2 点；camera 任务取消后补传照片",
          "upload 200/201 late=True；照片 201 late=True；任务保持 timeout/cancelled；"
          "uploads/photos.late_for_task=1",
          "upload=%s late=%s；task=%s；late_for_task=%s；"
          "photo=%s late=%s；camera_task=%s；photo.late_for_task=%s"
          % (late_up.status_code, late_up.json().get("late"), task_l["status"],
             [x["late_for_task"] for x in up_row],
             late_ph.status_code, late_ph.json().get("late"),
             task_lp["status"], [x["late_for_task"] for x in ph_row]),
          "server", "服务端（迟到数据历史留档，不回改任务）",
          late_up.status_code in (200, 201) and late_up.json().get("late") is True
          and task_l["status"] == "timeout"
          and up_row and up_row[0]["late_for_task"] == 1
          and late_ph.status_code == 201 and late_ph.json().get("late") is True
          and task_lp["status"] == "cancelled"
          and ph_row and ph_row[0]["late_for_task"] == 1)

    # ---------------- F09 503 注入 → 拒收不落库 → 清除注入后同 msg_id 补传成功 ----------------
    dev_503 = "esp32s3-eye-faults-503"
    mid_503 = "fault-503-up-0001"
    inj = client.post("/api/v1/sync/inject",
                      json={"device_id": dev_503, "mode": "reject503"})
    assert inj.status_code == 201, inj.text
    blocked = client.post("/api/v1/upload", json=upload_payload(
        dev_503, clock.time() * 1000, msg_id=mid_503))
    pre = db("SELECT id FROM uploads WHERE device_id=? AND msg_id=?",
             (dev_503, mid_503))
    cleared = client.delete("/api/v1/sync/inject/" + dev_503)
    resent = client.post("/api/v1/upload", json=upload_payload(
        dev_503, clock.time() * 1000, msg_id=mid_503))
    post = db("SELECT id FROM uploads WHERE device_id=? AND msg_id=?",
              (dev_503, mid_503))
    check("F09_recovery_after_503",
          "注入 reject503 后上传 msg_id=%s → 清除注入 → 同 msg_id 重发" % mid_503,
          "注入时 503 + X-Injected-Fault 且不落库；恢复后 201 idempotent=False；只落 1 条",
          "inject=%s；blocked=%s header=%s；库内=%d；clear=%s；resend=%s idempotent=%s；"
          "库内=%d"
          % (inj.status_code, blocked.status_code,
             blocked.headers.get("X-Injected-Fault"), len(pre),
             cleared.status_code, resent.status_code,
             resent.json().get("idempotent"), len(post)),
          "server", "服务端注入闸门 + 固件 outbox 重发（本轮由脚本模拟）",
          blocked.status_code == 503
          and blocked.headers.get("X-Injected-Fault") == "reject503"
          and len(pre) == 0
          and cleared.status_code == 200
          and resent.status_code == 201
          and resent.json().get("idempotent") is False
          and len(post) == 1)

    # ---------------- F10 同一照片提醒重放不重复建事件 ----------------
    dev_rm = "esp32s3-eye-faults-rm"
    ph = client.post("/api/v1/photos",
                     params={"device_id": dev_rm,
                             "ts_ms": str(int(clock.time() * 1000))},
                     content=JPEG, headers={"Content-Type": "image/jpeg"})
    assert ph.status_code == 201, ph.text
    pid = ph.json()["photo_id"]
    verdict = {"label": "blocked", "decision": "ok", "score": 0.93, "error": None}
    ev_first = main._ask_vision_inquiry(pid, dev_rm, verdict)
    assert ev_first is not None, "首次 blocked 应登记询问"
    fb = client.post("/api/v1/reminders/feedback",
                     json={"device_id": dev_rm, "action": "confirm",
                           "request_id": ev_first["request_id"]})
    assert fb.status_code == 200, fb.text
    db("UPDATE events SET created_at=created_at-500, expires_at=expires_at-500"
       " WHERE request_id=?", (ev_first["request_id"],))
    ev_replay = main._ask_vision_inquiry(pid, dev_rm, verdict)
    cnt = db("SELECT COUNT(*) AS n FROM events WHERE device_id=? AND photo_id=?",
             (dev_rm, pid))[0]["n"]
    check("F10_reminder_replay_same_photo",
          "同一 photo_id=%s 首次 blocked 提醒已 confirm 且回拨 500 s（远超冷却），"
          "重放同一推理结论" % pid,
          "第二次被抑制（None），events 仍为 1 条",
          "首次=%s；confirm=%s；重放=%s；events=%d"
          % (ev_first["request_id"], fb.status_code, ev_replay, cnt),
          "server", "服务端（同照片同类型只询问一次）",
          ev_replay is None and cnt == 1)

    # ---------------- F11 语音 msg_id 幂等 + 补传元数据 ----------------
    assert main.voice_asr is not None, "voice_asr 模块没有加载"
    dev_v = "esp32s3-eye-faults-voice"
    v_fake_text = {"text": "查看最新数据"}
    main.voice_asr.transcribe = lambda pcm, rate=main.voice_asr.TARGET_RATE: \
        v_fake_text["text"]
    wav = make_wav(1.0)
    v_old_ms = int((clock.time() - 40) * 1000)
    vq = {"device_id": dev_v, "request_id": "fault-voice-0001",
          "msg_id": "fault-voice-msg-01", "ts_ms": str(v_old_ms)}
    v1 = client.post("/api/v1/voice", params=vq, content=wav,
                     headers={"Content-Type": "audio/wav"})
    v2 = client.post("/api/v1/voice", params=vq, content=wav,
                     headers={"Content-Type": "audio/wav"})
    # 同一 msg_id、不同 request_id（板端重试换了 request_id）也命中幂等
    v3 = client.post("/api/v1/voice",
                     params=dict(vq, request_id="fault-voice-0002"),
                     content=wav, headers={"Content-Type": "audio/wav"})
    vrows = db("SELECT id FROM voice_notes WHERE device_id=?", (dev_v,))
    note = v1.json().get("note") or {}
    check("F11_voice_msg_id_idempotent",
          "语音带 msg_id + ts_ms（40 s 前）上传，再重放两次（一次换 request_id）",
          "首次 200 落 1 行并标补传 backfilled=True/backfill_s≈40；重放 200 "
          "idempotent=True 同 note_id；voice_notes 仍 1 行",
          "首次=%s idempotent=%s backfilled=%s backfill_s=%s；重放=%s/%s；"
          "换 rid=%s %s；rows=%d"
          % (v1.status_code, v1.json().get("idempotent"),
             note.get("backfilled"), note.get("backfill_s"),
             v2.status_code, v2.json().get("idempotent"),
             v3.status_code, v3.json().get("idempotent"), len(vrows)),
          "server", "服务端（voice_notes msg_id 幂等 + 原观测时间）",
          v1.status_code == 200 and v1.json().get("idempotent") is False
          and note.get("backfilled") is True
          and note.get("time_basis") == "device"
          and abs((note.get("backfill_s") or 0) - 40) < 3
          and v2.status_code == 200 and v2.json().get("idempotent") is True
          and v3.status_code == 200 and v3.json().get("idempotent") is True
          and v3.json().get("request_id") == "fault-voice-0001"
          and len(vrows) == 1)

    # ---------------- F12 观测乱序到达：状态按原观测时间，不按接收时间 ----------------
    dev_obs = "esp32s3-eye-faults-obs"
    base = clock.time()
    # 先到的是较新的观测（device ts = base-10）
    o_new = client.post("/api/v1/observations", json={
        "device_id": dev_obs, "source": "network", "ok": True,
        "detail": "较新观测", "ts_ms": int((base - 10) * 1000),
        "msg_id": "fault-obs-new-01"})
    assert o_new.status_code == 201, o_new.text
    clock.advance(10)                # 后到的是 20 s 前的旧观测
    o_old = client.post("/api/v1/observations", json={
        "device_id": dev_obs, "source": "network", "ok": False,
        "detail": "旧观测补传", "ts_ms": int((base - 30) * 1000),
        "msg_id": "fault-obs-old-01"})
    assert o_old.status_code == 201, o_old.text
    src = client.get("/api/v1/sources", params={"device_id": dev_obs}).json()
    net = next(s for s in src["sources"] if s["source"] == "network")
    latest_obs = net["observation"]
    check("F12_observation_out_of_order",
          "先到较新观测(device ts=T-10 ok)，后到较旧失败观测(device ts=T-30)",
          "源状态仍 ok（按原观测时间比较：ok_at=T-10 > fail_at=T-30）；"
          "最新观测仍是较新那条；旧观测标补传 backfilled=True",
          "state=%s last_ok_at=%s last_fail_at=%s latest_msg=%s "
          "old.backfilled=%s old.backfill_s=%s"
          % (net["state"], net["last_ok_at"], net["last_fail_at"],
             latest_obs.get("msg_id") if latest_obs else None,
             o_old.json()["observation"].get("backfilled"),
             o_old.json()["observation"].get("backfill_s")),
          "server", "服务端（_obs_time_sql 观察时钟口径）",
          net["state"] == "ok"
          and abs(net["last_ok_at"] - (base - 10)) < 1e-6
          and abs(net["last_fail_at"] - (base - 30)) < 1e-6
          and latest_obs is not None
          and latest_obs.get("msg_id") == "fault-obs-new-01"
          and o_old.json()["observation"].get("time_basis") == "device"
          and o_old.json()["observation"].get("backfilled") is True
          and abs(o_old.json()["observation"].get("backfill_s") - 40) < 3)

    # ---------------- F13 事件重复回应幂等 + 终态不可变（含过期） ----------------
    dev_eri = "esp32s3-eye-faults-evt2"
    rid_i = "fault-evt-0007"
    tr = client.post("/api/v1/events/trigger", json={
        "device_id": dev_eri, "source": "qma6100p", "kind": "alert",
        "request_id": rid_i, "ts_ms": int(clock.time() * 1000)})
    assert tr.status_code == 201, tr.text
    ra1 = client.post("/api/v1/events/respond",
                      json={"request_id": rid_i, "action": "accept",
                            "by": "device"})
    ra2 = client.post("/api/v1/events/respond",
                      json={"request_id": rid_i, "action": "accept",
                            "by": "device"})
    conf = client.post("/api/v1/events/respond",
                       json={"request_id": rid_i, "action": "confirm",
                             "by": "web"})
    rc = client.post("/api/v1/events/respond",
                     json={"request_id": rid_i, "action": "cancel",
                           "by": "web"})
    rid_x = "fault-evt-0008"
    trx = client.post("/api/v1/events/trigger", json={
        "device_id": dev_eri, "source": "qma6100p", "kind": "alert",
        "request_id": rid_x, "ts_ms": int(clock.time() * 1000)})
    assert trx.status_code == 201, trx.text
    clock.advance(main.EVENT_DEFAULT_TTL_S + 5)
    rx1 = client.post("/api/v1/events/respond",
                      json={"request_id": rid_x, "action": "accept",
                            "by": "device"})
    rx2 = client.post("/api/v1/events/respond",
                      json={"request_id": rid_x, "action": "cancel",
                            "by": "web"})
    ev_i = db("SELECT status, responded_at FROM events WHERE request_id=?", (rid_i,))[0]
    ev_x = db("SELECT status FROM events WHERE request_id=?", (rid_x,))[0]
    check("F13_event_repeat_and_terminal_immutable",
          "事件 accept 重放 → confirm 收口后再 cancel；另一条事件过 TTL 后 accept/cancel",
          "重复 accept 200 idempotent；confirm→completed；completed 后 cancel 409；"
          "过期后任何动作 409；终态不变",
          "accept1=%s accept2=%s idem=%s；confirm=%s；cancel_after_completed=%s；"
          "status=%s；expired：accept=%s cancel=%s status=%s"
          % (ra1.status_code, ra2.status_code, ra2.json().get("idempotent"),
             conf.status_code, rc.status_code, ev_i["status"], rx1.status_code,
             rx2.status_code, ev_x["status"]),
          "server", "服务端（事件状态机幂等 + 终态不可变）",
          ra1.status_code == 200 and ra2.status_code == 200
          and ra2.json().get("idempotent") is True
          and conf.status_code == 200 and ev_i["status"] == "completed"
          and rc.status_code == 409
          and rx1.status_code == 409 and rx2.status_code == 409
          and ev_x["status"] == "expired")

    # ---------------- F14 applied 旧回执不覆盖更新的控制任务（stale） ----------------
    dev_st = "esp32s3-eye-faults-stale"
    old_r, new_r = "fault-stale-0001", "fault-stale-0002"
    insert_task(old_r, dev_st, kind="pause", created_at=clock.time(),
                duration_s=30, timeout_s=120)
    insert_task(new_r, dev_st, kind="pause", created_at=clock.time() + 1,
                duration_s=30, timeout_s=120)
    stale_app = client.post("/api/v1/tasks/%s/applied" % old_r, json={})
    ctrl_st = control_state(dev_st)
    check("F14_applied_old_receipt_not_override_newer",
          "同一设备已有更新的 pause 任务 %s 时，旧任务 %s 的 applied 才到"
          % (new_r, old_r),
          "旧任务 applied 200 但 stale=True；device_control 不被旧回执改写（仍无暂停）",
          "applied=%s stale=%s updated=%s；old_task=%s；control=%s"
          % (stale_app.status_code, stale_app.json().get("stale"),
             stale_app.json().get("updated"), get_task(old_r)["status"],
             None if ctrl_st is None else ctrl_st.get("periodic_paused")),
          "server", "服务端（newer 检查：旧回执不翻掉新决定）",
          stale_app.status_code == 200
          and stale_app.json().get("stale") is True
          and (ctrl_st is None or not ctrl_st.get("periodic_paused")))

    # ---------------- 汇总 ----------------
    passed = sum(1 for c in RESULTS if c["ok"])
    print("=" * 78)
    print("[SUMMARY] 故障用例 %d/%d 通过（固定时钟 T0=%s，固定 id，无随机值）"
          % (passed, len(RESULTS), int(T0)))
    for c in RESULTS:
        print("  %s | %s | %s | %s | %s"
              % (c["case_id"], c["故障环节"], c["负责方"], c["期望"], c["实际"]))
    assert passed == len(RESULTS)


if __name__ == "__main__":
    main_run()
