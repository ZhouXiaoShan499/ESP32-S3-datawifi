# -*- coding: utf-8 -*-
"""
离线与补传自测（第 14 周）。

钉住第 14 周的契约：

  1. **msg_id 幂等**：uploads / photos / observations 带同一 msg_id 重发不重复入库
     （200 + idempotent，返回原行 id），设备之间互不串；非法 msg_id 400。
  2. **补传元数据**：原观测时间可信时按原观测时间，received_at 是到达时间，
     backfill_s = 到达 − 原观测，超过阈值标 backfilled；未对时退回接收时刻。
  3. **同步报告**：POST /sync/report 落库 + msg_id 幂等 + 保留清理；
     /sync/status 把它们变成队列水位、链路自述与消息流水。
  4. **在线/离线必须带依据**：server_observed / device_reported / injected 不混用；
     没有消息只能说「未知」，不能声称在线。
  5. **故障注入**：offline/reject503/rate429 是真闸门（真拒绝 + X-Injected-Fault），
     清除或到期后放行、同一 msg_id 可补传；queue_full_hint/switching_notice 只是展示，
     不拦请求、不冒充 4G 切换；注入需要 operator+ 权限。
  6. **策略分开**：/sync/policy 把原始数据保留期 与 控制指令有效期 分开列。
  7. **追溯与版本**：/trace 按 msg_id / 行号跨表查；/versions 列各周口径；
     /devices 字段集合保持原样（800ms 轮询不能变重）。

用独立临时库与临时照片目录，不污染正式库。运行：python server/test_sync.py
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
_TEST_DB = os.path.join(_HERE, "data", "test_sync.db")
_TEST_PHOTO_DIR = os.path.join(_HERE, "data", "test_sync_photos")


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
os.environ.pop("SENSOR_TOKEN", None)      # 鉴权在专门一项里临时打开
os.environ.pop("SENSOR_AUTH_MODE", None)
os.environ.pop("SENSOR_BACKFILL_FLAG_S", None)
os.environ.pop("SENSOR_SYNC_ONLINE_WINDOW_S", None)

sys.path.insert(0, _HERE)
from fastapi.testclient import TestClient  # noqa: E402
import main  # noqa: E402

main.init_db()
client = TestClient(main.app)
DEV = "esp32s3-eye-sync"
OTHER = "esp32s3-eye-sync-2"

# 只有 SOI/EOI 的最小 JPEG：照片入库只校验魔数。
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


def now_ms():
    return int(time.time() * 1000)


def upload(dev=DEV, ts_ms=None, msg_id=None, expect=201, request_id=None,
           trigger=None):
    payload = {"device_id": dev, "source": "qma6100p", "unit": "m/s^2",
               "ts_ms": now_ms() if ts_ms is None else ts_ms,
               "samples": [{"seq": i, "t_ms": i * 10,
                            "ax": 0.1, "ay": 0.2, "az": 9.8} for i in range(2)]}
    if msg_id is not None:
        payload["msg_id"] = msg_id
    if request_id:
        payload["request_id"] = request_id
        payload["trigger"] = trigger or "manual"
    r = client.post("/api/v1/upload", json=payload)
    assert r.status_code == expect, (r.status_code, r.text)
    return r.json()


def photo(dev=DEV, ts_ms=None, msg_id=None, expect=201, request_id=None):
    params = {"device_id": dev}
    if ts_ms is not None:
        params["ts_ms"] = str(ts_ms)
    if msg_id is not None:
        params["msg_id"] = msg_id
    if request_id:
        params["request_id"] = request_id
    r = client.post("/api/v1/photos", params=params, content=JPEG,
                    headers={"Content-Type": "image/jpeg"})
    assert r.status_code == expect, (r.status_code, r.text)
    return r.json()


def obs(source="network", ok=True, dev=DEV, ts_ms=None, msg_id=None, expect=201,
        detail=None, metrics=None, outcome=None):
    payload = {"device_id": dev, "source": source, "ok": ok}
    if outcome is not None:
        payload["outcome"] = outcome
    if detail is not None:
        payload["detail"] = detail
    if metrics is not None:
        payload["metrics"] = metrics
    if ts_ms is not None:
        payload["ts_ms"] = ts_ms
    if msg_id is not None:
        payload["msg_id"] = msg_id
    r = client.post("/api/v1/observations", json=payload)
    assert r.status_code == expect, (r.status_code, r.text)
    return r.json()


def report(dev=DEV, event="periodic", expect=201, **fields):
    payload = {"device_id": dev, "event": event}
    payload.update(fields)
    r = client.post("/api/v1/sync/report", json=payload)
    assert r.status_code == expect, (r.status_code, r.text)
    return r.json()


def sync_status(dev=DEV, **params):
    q = {"device_id": dev}
    q.update(params)
    r = client.get("/api/v1/sync/status", params=q)
    assert r.status_code == 200, (r.status_code, r.text)
    return r.json()


def inject(mode, dev=DEV, expect=201, **fields):
    payload = {"device_id": dev, "mode": mode}
    payload.update(fields)
    r = client.post("/api/v1/sync/inject", json=payload)
    assert r.status_code == expect, (r.status_code, r.text)
    return r.json()


def clear_inject(dev=DEV):
    r = client.delete("/api/v1/sync/inject/" + dev)
    assert r.status_code == 200, (r.status_code, r.text)
    return r.json()


def backdate(sql, args):
    conn = main._connect()
    try:
        conn.execute(sql, args)
        conn.commit()
    finally:
        conn.close()


def main_run():
    checks = 0

    # ---- 1 空库状态 / 参数校验 / 策略与版本 ------------------------------
    st = sync_status()
    assert st["link"]["state"] == "unknown", st["link"]
    assert st["link"]["source"] == "none", st["link"]
    assert "不能当作在线" in st["link"]["basis"], st["link"]
    assert st["outbox"]["reported"] is False and st["outbox"]["pending"] is None, st["outbox"]
    assert "未知不等于 0" in st["outbox"]["note"], st["outbox"]
    assert st["messages"] == [] and st["report"] is None, st
    assert st["injection"] is None and st["notices"] == [], st
    assert st["policy"]["version"] == "sync-v1", st["policy"]

    r = client.get("/api/v1/sync/status")
    assert r.status_code == 400, r.text
    r = client.get("/api/v1/sync/status", params={"device_id": "../etc"})
    assert r.status_code == 400, r.text
    r = client.get("/api/v1/sync/status", params={"device_id": DEV, "limit": 0})
    assert r.status_code == 400, r.text
    r = client.get("/api/v1/sync/status", params={"device_id": DEV, "limit": 101})
    assert r.status_code == 400, r.text

    pol = client.get("/api/v1/sync/policy")
    assert pol.status_code == 200, pol.text
    p = pol.json()["policy"]
    kinds = {x["kind"]: x for x in p["raw_retention"]}
    assert kinds["uploads"]["retention_s"] is None, kinds["uploads"]
    assert kinds["photos"]["retention_days"] == main.PHOTO_RETENTION_DAYS, kinds["photos"]
    assert kinds["observations"]["retention_s"] == main.OBS_RETENTION_S, kinds["observations"]
    assert p["control_ttl"]["task_default_timeout_s"] == main.TASK_DEFAULT_TIMEOUT_S, p
    assert p["control_ttl"]["event_default_ttl_s"] == main.EVENT_DEFAULT_TTL_S, p
    assert "raw_retention" in p and "control_ttl" in p, p
    assert p["backfill_flag_s"] == main.BACKFILL_FLAG_S, p
    assert p["link_injection"]["gate_modes"] == ["offline", "reject503", "rate429"], p
    assert p["link_injection"]["hint_modes"] == ["queue_full_hint", "switching_notice"], p

    ver = client.get("/api/v1/versions")
    assert ver.status_code == 200, ver.text
    feats = {f["id"]: f for f in ver.json()["features"]}
    assert feats["offline_sync"]["since"] == "week14", feats
    assert feats["offline_sync"]["detail"]["policy_version"] == "sync-v1", feats
    assert feats["context"]["detail"]["rule_version"] == main.CONTEXT_RULE_VERSION, feats
    print("[PASS] 空库 status 结构（未知不冒充在线、outbox 未上报≠0）+ 参数校验 + policy 分开列 + versions")
    checks += 1

    # ---- 2 upload msg_id 幂等 + 设备隔离 + 非法拒绝 ------------------------
    u1 = upload(msg_id="sync-up-msg-0001")
    assert u1["msg_id"] == "sync-up-msg-0001" and u1["idempotent"] is False, u1
    u2 = upload(msg_id="sync-up-msg-0001", expect=200)
    assert u2["idempotent"] is True and u2["upload_id"] == u1["upload_id"], u2
    u3 = upload(dev=OTHER, msg_id="sync-up-msg-0001")
    assert u3["idempotent"] is False and u3["upload_id"] != u1["upload_id"], u3
    conn = main._connect()
    try:
        cnt = conn.execute(
            "SELECT COUNT(*) FROM uploads WHERE device_id=? AND msg_id=?",
            (DEV, "sync-up-msg-0001")).fetchone()[0]
    finally:
        conn.close()
    assert cnt == 1, cnt
    upload(msg_id="bad id!", expect=400)
    upload(msg_id="x", expect=400)          # 太短（<6）
    print("[PASS] upload msg_id 幂等（重复 200 返回同 id、不重复写样本/tasks）、跨设备隔离、非法 msg_id 400")
    checks += 1

    # ---- 3 photos / observations msg_id 幂等 -----------------------------
    p1 = photo(msg_id="sync-ph-msg-0001")
    assert p1["idempotent"] is False and p1["msg_id"] == "sync-ph-msg-0001", p1
    assert "backfill_s" in p1["photo"] and p1["photo"]["backfilled"] is False, p1["photo"]
    p2 = photo(msg_id="sync-ph-msg-0001", expect=200)
    assert p2["idempotent"] is True and p2["photo_id"] == p1["photo_id"], p2
    conn = main._connect()
    try:
        pcnt = conn.execute(
            "SELECT COUNT(*) FROM photos WHERE device_id=? AND msg_id=?",
            (DEV, "sync-ph-msg-0001")).fetchone()[0]
    finally:
        conn.close()
    assert pcnt == 1, pcnt
    photo(msg_id="bad id!", expect=400)

    o1 = obs("imu", True, detail="IMU 自检通过", msg_id="sync-obs-msg-0001")
    assert o1["idempotent"] is False, o1
    o2 = obs("imu", True, detail="IMU 自检通过", msg_id="sync-obs-msg-0001", expect=200)
    assert o2["idempotent"] is True, o2
    assert o2["observation"]["id"] == o1["observation"]["id"], o2
    o3 = obs("imu", True, detail="IMU 自检通过", msg_id="sync-obs-msg-0002")
    assert o3["idempotent"] is False, o3
    conn = main._connect()
    try:
        ocnt = conn.execute(
            "SELECT COUNT(*) FROM observations WHERE device_id=? AND msg_id=?",
            (DEV, "sync-obs-msg-0001")).fetchone()[0]
    finally:
        conn.close()
    assert ocnt == 1, ocnt
    obs("imu", True, msg_id="bad id!", expect=400)
    print("[PASS] photos / observations msg_id 幂等（重复 200 + 同 id，不同 msg_id 正常入库），非法 400")
    checks += 1

    # ---- 4 补传元数据：原观测时间 / 接收时间 / 补传延迟 ---------------------
    old_upload_ms = int((time.time() - 400) * 1000)
    bf_up = upload(ts_ms=old_upload_ms, msg_id="sync-bf-up-0001")
    bf_photo_ms = int((time.time() - 95) * 1000)
    bf_ph = photo(ts_ms=bf_photo_ms, msg_id="sync-bf-ph-0001")
    assert abs(bf_ph["photo"]["backfill_s"] - 95) < 8, bf_ph["photo"]
    assert bf_ph["photo"]["backfilled"] is True, bf_ph["photo"]
    assert bf_ph["photo"]["time_basis"] == "device", bf_ph["photo"]
    old_obs_ms = int((time.time() - 130) * 1000)
    obs("clock", True, detail="SNTP 已同步（补传）", ts_ms=old_obs_ms,
        msg_id="sync-bf-obs-0001")
    unsynced = upload(ts_ms=12345678, msg_id="sync-bf-unsynced-0001")
    assert unsynced["clock_synced"] is False, unsynced

    st = sync_status(limit=50)
    msgs = st["messages"]
    assert msgs, st
    by_msg = {m["msg_id"]: m for m in msgs if m.get("msg_id")}
    m = by_msg["sync-bf-up-0001"]
    assert m["kind"] == "upload" and m["state"] == "backfilled", m
    assert m["state_cn"] == "补传" and m["backfilled"] is True, m
    assert m["time_basis"] == "device" and m["time_basis_cn"] == "按原观测时间", m
    assert abs(m["backfill_s"] - 400) < 10, m
    assert abs(m["origin_at"] - (m["received_at"] - 400)) < 10, m
    assert m["origin_at_str"] and m["received_at_str"], m
    m = by_msg["sync-bf-ph-0001"]
    assert m["kind"] == "photo" and m["backfilled"] is True, m
    assert abs(m["backfill_s"] - 95) < 8, m
    m = by_msg["sync-bf-obs-0001"]
    assert m["kind"] == "observation" and m["backfilled"] is True, m
    assert abs(m["backfill_s"] - 130) < 8, m
    m = by_msg["sync-bf-unsynced-0001"]
    assert m["time_basis"] == "server" and m["backfilled"] is False, m
    assert m["backfill_s"] is None, m
    m = by_msg["sync-up-msg-0001"]
    assert m["state"] == "received" and m["state_cn"] == "实时", m
    assert m["backfilled"] is False and m["backfill_s"] is not None, m
    assert m["backfill_s"] < main.BACKFILL_FLAG_S, m
    # 流水按接收时间倒序
    recv = [x["received_at"] for x in msgs]
    assert recv == sorted(recv, reverse=True), recv
    assert all(k in msgs[0] for k in (
        "kind", "kind_cn", "state", "state_cn", "origin_at", "origin_at_str",
        "received_at", "received_at_str", "backfill_s", "backfilled",
        "time_basis", "time_basis_cn")), msgs[0]
    # 列表接口同样带补传元数据
    ul = client.get("/api/v1/uploads", params={"device_id": DEV, "limit": 50}).json()
    hit = [x for x in ul["uploads"] if x.get("msg_id") == "sync-bf-up-0001"]
    assert hit and hit[0]["backfilled"] is True and hit[0]["backfill_s"] >= 390, hit
    print("[PASS] 补传元数据：400s 前 upload / 95s 前 photo / 130s 前 obs 标补传并算 backfill_s；未对时回退 server")
    checks += 1

    # ---- 5 同步报告：落库 + 幂等 + outbox / 链路自述 -----------------------
    rep1 = report(event="periodic", link_state="online", pending=3, flushed=12,
                  dropped=1, rejected=2, queue_limit=100, bytes_used=4096,
                  oldest_ts_ms=old_obs_ms, newest_ts_ms=now_ms(),
                  detail="周期报告", ts_ms=now_ms(), msg_id="sync-rep-0001")
    assert rep1["idempotent"] is False, rep1
    assert rep1["report"]["event_cn"] == "周期同步报告", rep1["report"]
    rep1b = report(event="periodic", expect=200, pending=99, msg_id="sync-rep-0001")
    assert rep1b["idempotent"] is True and rep1b["report"]["id"] == rep1["report"]["id"], rep1b
    assert rep1b["report"]["pending"] == 3, rep1b["report"]

    st = sync_status()
    ob = st["outbox"]
    assert ob["reported"] is True and ob["pending"] == 3 and ob["flushed"] == 12, ob
    assert ob["dropped"] == 1 and ob["rejected"] == 2, ob
    assert ob["queue_limit"] == 100 and ob["bytes_used"] == 4096, ob
    assert ob["oldest_str"] and ob["newest_str"], ob
    assert ob["event"] == "periodic" and ob["event_cn"] == "周期同步报告", ob
    assert st["link"]["state"] == "online", st["link"]
    assert st["link"]["source"] == "device_reported", st["link"]
    assert "自述 online" in st["link"]["basis"], st["link"]
    assert st["report"]["id"] == rep1["report"]["id"], st["report"]

    rep_off = report(event="offline", link_state="offline", pending=5,
                     detail="进入离线", ts_ms=now_ms())
    st = sync_status()
    assert st["link"]["state"] == "offline" and st["link"]["source"] == "device_reported", st["link"]
    assert "自述 offline" in st["link"]["basis"], st["link"]
    assert st["outbox"]["event"] == "offline" and st["outbox"]["pending"] == 5, st["outbox"]
    report(event="online", link_state="online", pending=0, detail="恢复在线")
    st = sync_status()
    assert st["link"]["state"] == "online" and st["outbox"]["pending"] == 0, st

    report(event="Bad Event!", expect=400)
    report(event="periodic", pending=-1, expect=400)
    report(event="periodic", link_state="weird", expect=400)
    r = client.post("/api/v1/sync/report", json={"device_id": DEV})
    assert r.status_code == 400, r.text
    print("[PASS] sync/report 落库 + msg_id 幂等；outbox 水位/链路自述（online→offline→online）正确；非法 400")
    checks += 1

    # ---- 6 仅展示注入：不拦请求、不冒充 4G --------------------------------
    before_cnt = len(sync_status(limit=100)["messages"])
    inj = inject("switching_notice", duration_s=60, reason="展示提示")
    assert inj["affects_gate"] is False, inj
    assert inj["injection"]["kind"] == "hint" and inj["injection"]["display_only"] is True, inj
    st = sync_status()
    assert st["injection"]["mode"] == "switching_notice", st["injection"]
    assert st["injection"]["affects_gate"] is False, st["injection"]
    assert len(st["notices"]) == 1, st["notices"]
    nt = st["notices"][0]
    assert nt["source"] == "injected" and nt["display_only"] is True, nt
    assert nt["affects_gate"] is False and nt["mode"] == "switching_notice", nt
    assert "不会发生真实网络切换" in nt["note"] or "不真的切换" in nt["label"], nt
    assert st["link"]["source"] != "injected" and st["link"]["state"] == "online", st["link"]
    # 仅展示注入期间，板端上传 / 报告照常成功
    up_hint = upload(msg_id="sync-hint-up-0001")
    assert up_hint["idempotent"] is False, up_hint
    rep_hint = report(event="periodic", link_state="online", msg_id="sync-rep-hint-0001")
    assert rep_hint["idempotent"] is False, rep_hint

    # 新注入顶掉旧注入（旧行标 superseded）
    inject("queue_full_hint", duration_s=60)
    st = sync_status()
    assert st["injection"]["mode"] == "queue_full_hint", st["injection"]
    assert len(st["notices"]) == 1 and st["notices"][0]["mode"] == "queue_full_hint", st["notices"]
    old = [x for x in st["injections"] if x["mode"] == "switching_notice"][0]
    assert old["active"] is False and old["clear_reason"] == "superseded", old
    assert "队列满" in st["notices"][0]["note"], st["notices"][0]
    cleared = clear_inject()
    assert cleared["cleared"] == 1, cleared
    st = sync_status()
    assert st["injection"] is None and st["notices"] == [], st
    assert clear_inject()["cleared"] == 0        # 幂等
    after_msgs = sync_status(limit=100)["messages"]
    assert len(after_msgs) == before_cnt + 1, (before_cnt, len(after_msgs))
    assert after_msgs[0]["msg_id"] == "sync-hint-up-0001", after_msgs[0]
    print("[PASS] 仅展示注入（switching_notice/queue_full_hint）不拦上传/报告、页面标注仅展示；新注入顶旧；清除幂等")
    checks += 1

    # ---- 7 真闸门：offline / reject503 / rate429 + 清除后同 msg_id 补传 ----
    inject("offline", duration_s=60, reason="模拟断网")
    conn = main._connect()
    try:
        n0 = conn.execute(
            "SELECT COUNT(*) FROM uploads WHERE device_id=? AND msg_id=?",
            (DEV, "sync-gate-up-0001")).fetchone()[0]
    finally:
        conn.close()
    assert n0 == 0, n0
    st = sync_status()
    assert st["link"]["state"] == "offline" and st["link"]["source"] == "injected", st["link"]
    assert st["link"]["injected"] is True and st["link"]["injected_mode"] == "offline", st["link"]
    assert st["injection"]["kind"] == "gate" and st["injection"]["affects_gate"] is True, st["injection"]

    r = client.post("/api/v1/upload", json={
        "device_id": DEV, "source": "qma6100p", "unit": "m/s^2",
        "ts_ms": now_ms(), "msg_id": "sync-gate-up-0001",
        "samples": [{"seq": 0, "t_ms": 0, "ax": 0, "ay": 0, "az": 9.8}]})
    assert r.status_code == 503, (r.status_code, r.text)
    assert r.headers.get("X-Injected-Fault") == "offline", dict(r.headers)
    body = r.json()
    assert body["code"] == "INJECTED_OFFLINE" and body["source"] == "injected", body
    assert body["ok"] is False and body["injected"] == "offline", body
    assert "故障注入" in body["error"], body

    r = client.post("/api/v1/observations", json={
        "device_id": DEV, "source": "network", "ok": True, "msg_id": "sync-gate-obs-0001"})
    assert r.status_code == 503 and r.headers.get("X-Injected-Fault") == "offline", r.text
    r = client.post("/api/v1/photos", params={"device_id": DEV, "msg_id": "sync-gate-ph-0001"},
                    content=JPEG, headers={"Content-Type": "image/jpeg"})
    assert r.status_code == 503 and r.headers.get("X-Injected-Fault") == "offline", r.text
    r = client.post("/api/v1/sync/report", json={
        "device_id": DEV, "event": "periodic", "link_state": "online"})
    assert r.status_code == 503 and r.headers.get("X-Injected-Fault") == "offline", r.text
    r = client.get("/api/v1/tasks/next", params={"device_id": DEV})
    assert r.status_code == 503 and r.headers.get("X-Injected-Fault") == "offline", r.text
    r = client.post("/api/v1/events/trigger", json={
        "device_id": DEV, "source": "button", "request_id": "sync-gate-ev-0001"})
    assert r.status_code == 503 and r.headers.get("X-Injected-Fault") == "offline", r.text
    # 别的设备不受影响
    other_up = upload(dev=OTHER, msg_id="sync-gate-other-0001")
    assert other_up["idempotent"] is False, other_up
    # 被拒的请求一行都没写
    conn = main._connect()
    try:
        n1 = conn.execute(
            "SELECT COUNT(*) FROM uploads WHERE device_id=? AND msg_id=?",
            (DEV, "sync-gate-up-0001")).fetchone()[0]
    finally:
        conn.close()
    assert n1 == 0, n1

    assert clear_inject()["cleared"] == 1
    st = sync_status()
    assert st["injection"] is None and st["link"]["source"] != "injected", st
    # 清除后板端用同一 msg_id 补传成功；再重发幂等
    up_late = upload(ts_ms=old_upload_ms, msg_id="sync-gate-up-0001")
    assert up_late["idempotent"] is False, up_late
    up_late2 = upload(ts_ms=old_upload_ms, msg_id="sync-gate-up-0001", expect=200)
    assert up_late2["idempotent"] is True and up_late2["upload_id"] == up_late["upload_id"], up_late2
    assert obs("network", True, msg_id="sync-gate-obs-0001")["idempotent"] is False
    assert photo(msg_id="sync-gate-ph-0001")["idempotent"] is False

    # reject503
    inject("reject503", duration_s=60)
    r = client.post("/api/v1/upload", json={
        "device_id": DEV, "source": "qma6100p", "unit": "m/s^2",
        "ts_ms": now_ms(), "msg_id": "sync-gate-503-0001",
        "samples": [{"seq": 0, "t_ms": 0, "ax": 0, "ay": 0, "az": 9.8}]})
    assert r.status_code == 503, (r.status_code, r.text)
    assert r.headers.get("X-Injected-Fault") == "reject503", dict(r.headers)
    assert r.json()["code"] == "INJECTED_503", r.json()
    clear_inject()

    # rate429：429 + Retry-After
    inject("rate429", duration_s=60)
    r = client.post("/api/v1/upload", json={
        "device_id": DEV, "source": "qma6100p", "unit": "m/s^2",
        "ts_ms": now_ms(), "msg_id": "sync-gate-429-0001",
        "samples": [{"seq": 0, "t_ms": 0, "ax": 0, "ay": 0, "az": 9.8}]})
    assert r.status_code == 429, (r.status_code, r.text)
    assert r.headers.get("X-Injected-Fault") == "rate429", dict(r.headers)
    assert r.headers.get("Retry-After") == "5", dict(r.headers)
    assert r.json()["code"] == "INJECTED_429" and r.json()["retry_after_s"] == 5, r.json()
    clear_inject()

    # 注入到期自动失效（惰性判定）：把 expires_at 改到过去
    inject("offline", duration_s=1, reason="到期验证")
    backdate("UPDATE link_injections SET expires_at=? WHERE device_id=? AND cleared_at IS NULL",
             (time.time() - 5, DEV))
    st = sync_status()
    assert st["injection"] is None, st["injection"]
    assert st["injections"] and st["injections"][0]["active"] is False, st["injections"]
    assert upload(msg_id="sync-after-expiry-0001")["idempotent"] is False

    # 参数校验
    inject("nope", expect=400)
    inject("offline", duration_s=0, expect=400)
    inject("offline", duration_s=99999, expect=400)
    r = client.post("/api/v1/sync/inject", json={"mode": "offline"})
    assert r.status_code == 400, r.text
    print("[PASS] 真闸门 offline(503)/reject503(503)/rate429(429+Retry-After) 真拒绝且不落库；清除/到期后同 msg_id 补传成功；路径全拦截")
    checks += 1

    # ---- 8 注入权限：operator+ ------------------------------------------
    old_auth = os.environ.get("SENSOR_AUTH_MODE")
    old_op = os.environ.get("SENSOR_OPERATOR_TOKEN")
    old_admin = os.environ.get("SENSOR_ADMIN_TOKEN")
    old_viewer = os.environ.get("SENSOR_VIEWER_TOKEN")
    os.environ["SENSOR_AUTH_MODE"] = "token"
    os.environ["SENSOR_OPERATOR_TOKEN"] = "sync-op-token"
    os.environ["SENSOR_ADMIN_TOKEN"] = "sync-admin-token"
    os.environ["SENSOR_VIEWER_TOKEN"] = "sync-viewer-token"
    try:
        r = client.post("/api/v1/sync/inject", json={"device_id": DEV, "mode": "offline"})
        assert r.status_code == 401, (r.status_code, r.text)
        r = client.post("/api/v1/sync/inject", json={"device_id": DEV, "mode": "offline"},
                        headers={"Authorization": "Bearer sync-viewer-token"})
        assert r.status_code == 403, (r.status_code, r.text)
        r = client.post("/api/v1/sync/inject", json={"device_id": DEV, "mode": "offline"},
                        headers={"Authorization": "Bearer sync-op-token"})
        assert r.status_code == 201, (r.status_code, r.text)
        r = client.delete("/api/v1/sync/inject/" + DEV)
        assert r.status_code == 401, r.text
        r = client.delete("/api/v1/sync/inject/" + DEV,
                          headers={"Authorization": "Bearer sync-admin-token"})
        assert r.status_code == 200 and r.json()["cleared"] == 1, r.text
        # 读接口不要鉴权
        r = client.get("/api/v1/sync/status", params={"device_id": DEV})
        assert r.status_code == 200, r.text
    finally:
        if old_auth is None:
            os.environ.pop("SENSOR_AUTH_MODE", None)
        else:
            os.environ["SENSOR_AUTH_MODE"] = old_auth
        for key, val in (("SENSOR_OPERATOR_TOKEN", old_op),
                         ("SENSOR_ADMIN_TOKEN", old_admin),
                         ("SENSOR_VIEWER_TOKEN", old_viewer)):
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
    print("[PASS] 注入写接口：无凭据 401、viewer 403、operator/admin 放行；status 读接口不鉴权")
    checks += 1

    # ---- 9 设备鉴权：sync/report 跟随 SENSOR_TOKEN ------------------------
    real_token = main.SENSOR_TOKEN
    main.SENSOR_TOKEN = "sync-dev-token"
    try:
        r = client.post("/api/v1/sync/report", json={"device_id": DEV, "event": "periodic"})
        assert r.status_code == 401, (r.status_code, r.text)
        r = client.post("/api/v1/sync/report", json={"device_id": DEV, "event": "periodic"},
                        headers={"Authorization": "Bearer sync-dev-token"})
        assert r.status_code == 201, (r.status_code, r.text)
        r = client.get("/api/v1/sync/status", params={"device_id": DEV})
        assert r.status_code == 200, r.text
    finally:
        main.SENSOR_TOKEN = real_token
    print("[PASS] sync/report 跟随 SENSOR_TOKEN 鉴权；status 读接口不鉴权")
    checks += 1

    # ---- 10 trace 跨表追溯 ------------------------------------------------
    r = client.get("/api/v1/trace", params={"q": "sync-bf-up-0001"})
    assert r.status_code == 200, r.text
    t = r.json()
    assert t["count"] == 1 and t["matches"][0]["_table"] == "uploads", t
    assert t["matches"][0]["msg_id"] == "sync-bf-up-0001", t
    assert t["matches"][0]["received_at_str"] and t["matches"][0]["ts_ms_str"], t
    r = client.get("/api/v1/trace", params={"q": str(u1["upload_id"])})
    assert r.status_code == 200, r.text
    tb = r.json()
    assert any(m["_table"] == "uploads" and m["id"] == u1["upload_id"]
               for m in tb["matches"]), tb
    r = client.get("/api/v1/trace", params={"q": "sync-obs-msg-0001"})
    assert r.status_code == 200, r.text
    assert any(m["_table"] == "observations" for m in r.json()["matches"]), r.json()
    r = client.get("/api/v1/trace", params={"q": "sync-rep-0001"})
    assert r.status_code == 200, r.text
    assert any(m["_table"] == "sync_reports" for m in r.json()["matches"]), r.json()
    # 事件 request_id 也能追到
    r = client.post("/api/v1/events/trigger", json={
        "device_id": DEV, "source": "button", "kind": "alert",
        "request_id": "sync-trace-ev-0001", "ts_ms": old_obs_ms})
    assert r.status_code == 201, r.text
    r = client.get("/api/v1/trace", params={"q": "sync-trace-ev-0001"})
    assert any(m["_table"] == "events" for m in r.json()["matches"]), r.json()
    # 事件补传也进流水（按设备时刻判补传）
    st = sync_status(limit=100)
    ev_msgs = [m for m in st["messages"] if m["kind"] == "event"
               and m["request_id"] == "sync-trace-ev-0001"]
    assert ev_msgs and ev_msgs[0]["backfilled"] is True, ev_msgs
    assert client.get("/api/v1/trace").status_code == 400
    assert client.get("/api/v1/trace", params={"q": "x" * 65}).status_code == 400
    r = client.get("/api/v1/trace", params={"q": "no-such-id-12345"})
    assert r.status_code == 200 and r.json()["count"] == 0, r.json()
    print("[PASS] /trace 按 msg_id / 行号 / request_id 跨表追溯；事件补传进流水；缺参/超长 400；查无 200+0")
    checks += 1

    # ---- 12 E4：创建时链路快照 + 离线未下发超时后仍可解释 ----------------
    # 12.1 无任何链路证据时只能标 unknown；不能为了文案把新设备说成离线。
    e4_unknown = "esp32s3-eye-e4-unknown"
    r = client.post("/api/v1/tasks", json={
        "device_id": e4_unknown, "sample_count": 1, "timeout_s": 5})
    assert r.status_code == 201, r.text
    t_unknown = r.json()["task"]
    d_unknown = t_unknown["dispatch"]
    assert d_unknown["submit_link"]["state"] == "unknown", d_unknown
    assert d_unknown["submit_link"]["source"] == "none", d_unknown
    assert d_unknown["current_link"]["state"] == "unknown", d_unknown
    assert d_unknown["never_dispatched"] is True, d_unknown
    assert d_unknown["expired_without_dispatch"] is False, d_unknown

    # 12.2 离线注入期间创建按需采集：接口同时给出离线快照、当前离线与未下发。
    e4_dev = "esp32s3-eye-e4-offline"
    inject("offline", dev=e4_dev, duration_s=120, reason="E4 断网下发")
    r = client.post("/api/v1/tasks", json={
        "device_id": e4_dev, "sample_count": 1, "timeout_s": 5})
    assert r.status_code == 201, r.text
    t_off = r.json()["task"]
    rid_off = t_off["request_id"]
    d_off = t_off["dispatch"]
    assert d_off["submit_link"]["state"] == "offline", d_off
    assert d_off["submit_link"]["source"] == "injected", d_off
    assert d_off["current_link"]["state"] == "offline", d_off
    assert d_off["current_link"]["source"] == "injected", d_off
    assert d_off["never_dispatched"] is True, d_off
    assert d_off["expired_without_dispatch"] is False, d_off
    # 连点复用旧任务时，返回的仍是创建时的离线证据。
    r = client.post("/api/v1/tasks", json={
        "device_id": e4_dev, "sample_count": 1, "timeout_s": 5})
    assert r.status_code == 200 and r.json()["duplicate"] is True, r.text
    assert r.json()["task"]["request_id"] == rid_off, r.text
    assert r.json()["task"]["dispatch"]["submit_link"]["state"] == "offline", r.text

    # 12.3 任务过期后即使链路已恢复，仍保留「创建时离线 + 未下发即超时」。
    backdate("UPDATE tasks SET expires_at=? WHERE request_id=?",
             (time.time() - 1, rid_off))
    r = client.get("/api/v1/tasks/" + rid_off)
    assert r.status_code == 200, r.text
    t_to = r.json()["task"]
    d_to = t_to["dispatch"]
    assert t_to["status"] == "timeout", t_to
    assert d_to["never_dispatched"] is True, d_to
    assert d_to["expired_without_dispatch"] is True, d_to
    assert d_to["submit_link"]["state"] == "offline", d_to
    assert d_to["submit_link"]["source"] == "injected", d_to
    assert d_to["current_link"]["state"] == "offline", d_to

    clear_inject(e4_dev)
    r = client.get("/api/v1/tasks/" + rid_off)
    assert r.status_code == 200, r.text
    d_after = r.json()["task"]["dispatch"]
    assert d_after["current_link"]["state"] != "offline", d_after
    assert d_after["submit_link"]["state"] == "offline", d_after
    assert d_after["submit_link"]["source"] == "injected", d_after
    assert d_after["expired_without_dispatch"] is True, d_after
    r = client.get("/api/v1/tasks/next", params={"device_id": e4_dev})
    assert r.status_code == 200 and r.json()["found"] is False, r.text
    print("[PASS] E4：任务创建快照/当前链路/未下发与过期字段正确；恢复后不抹掉离线证据，过期任务不再下发")
    checks += 1

    # ---- 11 /devices 字段集合不变 -----------------------------------------
    r = client.get("/api/v1/devices")
    assert r.status_code == 200, r.text
    devs = r.json()["devices"]
    mine = [d for d in devs if d["device_id"] == DEV]
    assert mine, devs
    assert set(mine[0].keys()) == {
        "device_id", "uploads", "photos", "last_seen", "pending_tasks",
        "periodic_paused"}, mine[0].keys()
    print("[PASS] /api/v1/devices 字段集合保持原样（新增列/表不加重 800ms 轮询）")
    checks += 1

    print("\n全部通过：%d 项断言" % checks)


if __name__ == "__main__":
    try:
        main_run()
    finally:
        _remove_db_files(_TEST_DB)
        try:
            shutil.rmtree(_TEST_PHOTO_DIR)
        except OSError:
            pass
        print("[PASS] 临时库/临时照片目录已清理")
