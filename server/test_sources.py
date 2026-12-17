# -*- coding: utf-8 -*-
"""
多源状态区分自测（第 10 周）。

第 9 周解决了「视觉判出问题后主动问人」，但页面仍然只有一个聚合数：uploads=0
到底是没开始采、采失败了、还是采过但很久没更新？本脚本钉住四态模型的契约：

  1. **四态**：未尝试 / 失败 / 成功 / 陈旧 互斥，由「最近一次证据」决定；
  2. **数据年龄**：每个源各自的陈旧阈值（IMU 90s、照片/语音 1 天、直播 5s）；
  3. **归因**：失败必须带原因（任务 error / 语音 status / 板端观测 detail），
     陈旧必须能和「主动暂停」区分开 —— 暂停导致的陈旧不是故障；
  4. **观测**：板端上报 network/clock/imu 健康，校验严格（ok="false" 必须拒），
     观测失败晚于数据成功时不被数据盖掉，反之亦然；
  5. **边界**：/devices 保持原样（800ms 轮询不能变重）、设备之间互不串味、
     观测保留策略惰性生效、鉴权与既有板端接口一致。

**不依赖 torch**：照片用最小 JPEG（入库只校验魔数），语音行直接写库
（语音管线本身由 test_voice.py 覆盖），因此本脚本只测状态判据。

用独立临时库与临时照片目录，不污染正式库。运行：python server/test_sources.py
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
_TEST_DB = os.path.join(_HERE, "data", "test_sources.db")
_TEST_PHOTO_DIR = os.path.join(_HERE, "data", "test_sources_photos")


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
os.environ.pop("SENSOR_TOKEN", None)      # 鉴权在第 17 项里临时打开
os.environ.pop("SENSOR_SOURCE_STALE_S", None)

sys.path.insert(0, _HERE)
from fastapi.testclient import TestClient  # noqa: E402
import main  # noqa: E402

main.init_db()
client = TestClient(main.app)
DEV = "esp32s3-eye-sources"
OTHER = "esp32s3-eye-sources-2"

# 只有 SOI/EOI 的最小 JPEG：照片入库只校验魔数，推理失败不影响状态判据。
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


def sources(dev=DEV):
    r = client.get("/api/v1/sources", params={"device_id": dev})
    assert r.status_code == 200, r.text
    body = r.json()
    return body, {s["source"]: s for s in body["sources"]}


def obs(source, ok, detail=None, metrics=None, ts_ms=None, dev=DEV, expect=201,
        outcome=None):
    payload = {"device_id": dev, "source": source, "ok": ok}
    if outcome is not None:
        payload["outcome"] = outcome
    if detail is not None:
        payload["detail"] = detail
    if metrics is not None:
        payload["metrics"] = metrics
    if ts_ms is not None:
        payload["ts_ms"] = ts_ms
    r = client.post("/api/v1/observations", json=payload)
    assert r.status_code == expect, r.text
    return r.json()


def upload(dev=DEV, n=3, request_id=None, ts_ms=None):
    payload = {"device_id": dev, "source": "qma6100p", "unit": "m/s^2",
               "ts_ms": int(time.time() * 1000) if ts_ms is None else ts_ms,
               "samples": [{"seq": i, "t_ms": i * 10,
                            "ax": 0.1, "ay": 0.2, "az": 9.8} for i in range(n)]}
    if request_id:
        payload["request_id"] = request_id
        payload["trigger"] = "manual"
    r = client.post("/api/v1/upload", json=payload)
    assert r.status_code == 201, r.text
    return r.json()


def new_task(kind="capture", dev=DEV, **kw):
    payload = {"device_id": dev, "kind": kind}
    payload.update(kw)
    r = client.post("/api/v1/tasks", json=payload)
    assert r.status_code == 201, r.text
    return r.json()["task"]["request_id"]


def backdate(sql, args):
    """把已有证据的时间回拨，用来在不 sleep 的前提下触发「陈旧」。"""
    conn = main._connect()
    try:
        conn.execute(sql, args)
        conn.commit()
    finally:
        conn.close()


def main_run():
    checks = 0

    # ---- 1 空库：七源全部「未尝试」 -------------------------------------
    body, by = sources()
    assert [s["source"] for s in body["sources"]] == list(main.SOURCE_ORDER), body
    assert all(s["state"] == "never" for s in body["sources"]), body
    expect_states = {s: 0 for s in main.SOURCE_STATES}
    expect_states["never"] = len(main.SOURCE_ORDER)
    assert body["states"] == expect_states, body
    assert by["imu"]["age_s"] is None and by["imu"]["last_ok_at"] is None, by["imu"]
    assert "未尝试" in by["network"]["note"], by["network"]
    r = client.get("/api/v1/sources")
    assert r.status_code == 400, r.text
    r = client.get("/api/v1/sources", params={"device_id": "../etc"})
    assert r.status_code == 400, r.text
    print("[PASS] 空库七源全「未尝试」，计数 never=7；缺/非法 device_id 均 400")
    checks += 1

    # ---- 2 imu 成功 + /devices 不受影响 ---------------------------------
    up = upload()
    body, by = sources()
    imu = by["imu"]
    assert imu["state"] == "ok" and imu["age_s"] < 5, imu
    assert imu["ok_count"] == 1 and imu["fail_count"] == 0, imu
    assert imu["evidence"] == "uploads" and imu["stale_after_s"] == 90.0, imu
    assert "刚更新" in imu["note"], imu
    dev_row = next(d for d in client.get("/api/v1/devices").json()["devices"]
                   if d["device_id"] == DEV)
    assert set(dev_row) == {"device_id", "uploads", "photos", "last_seen",
                            "pending_tasks", "periodic_paused"}, dev_row
    print("[PASS] 上传一批 → imu「成功」age<5s；/devices 字段集合保持原样（仍轻量）")
    checks += 1

    # ---- 3 imu 陈旧 -----------------------------------------------------
    old_src_t = time.time() - 400
    backdate("UPDATE uploads SET received_at=?, ts_ms=? WHERE device_id=?",
             (old_src_t, int(old_src_t * 1000), DEV))
    body, by = sources()
    imu = by["imu"]
    assert imu["state"] == "stale", imu
    assert 395 < imu["age_s"] < 405, imu
    assert "90s 阈值" in imu["note"], imu
    assert "分" in imu["age_text"], imu
    assert body["states"]["stale"] == 1, body
    print("[PASS] 回拨 400s → imu「陈旧」，age≈400s，文案点明 90s 阈值与人话年龄")
    checks += 1

    # ---- 4 主动暂停导致的陈旧 ≠ 故障 ------------------------------------
    rid_p = new_task("pause", duration_s=600)
    client.post("/api/v1/tasks/%s/applied" % rid_p, json={})
    body, by = sources()
    imu = by["imu"]
    assert imu["state"] == "stale", imu
    assert imu["extra"]["periodic_paused"] is True, imu
    assert "主动暂停" in imu["note"] and "不是故障" in imu["note"], imu
    rid_r = new_task("resume")
    client.post("/api/v1/tasks/%s/applied" % rid_r, json={})
    _, by = sources()
    assert by["imu"]["extra"]["periodic_paused"] is False, by["imu"]
    print("[PASS] 暂停中陈旧 → 文案明确「主动暂停…不是故障」；恢复后标记归零")
    checks += 1

    # ---- 5 imu 失败 → 再成功 --------------------------------------------
    rid_f = new_task("capture", sample_count=5)
    r = client.post("/api/v1/tasks/%s/fail" % rid_f,
                    json={"error": "IMU read failed: I2C timeout"})
    assert r.status_code == 200, r.text
    body, by = sources()
    imu = by["imu"]
    assert imu["state"] == "failed", imu
    assert imu["fail_count"] == 1, imu
    assert "I2C timeout" in imu["fail_reason"], imu
    assert "失败" in imu["note"], imu
    upload()
    _, by = sources()
    assert by["imu"]["state"] == "ok", by["imu"]
    assert by["imu"]["fail_reason"] is None, by["imu"]
    print("[PASS] 采集任务 failed → imu「失败」并带板端原因；新批次入库后回到「成功」")
    checks += 1

    # ---- 6 camera：照片成功 / 任务超时失败 / 失效计数 --------------------
    r = client.post("/api/v1/photos",
                    params={"device_id": DEV, "ts_ms": int(time.time() * 1000),
                            "w": 640, "h": 480},
                    content=JPEG, headers={"Content-Type": "image/jpeg"})
    assert r.status_code == 201, r.text
    pid = r.json()["photo_id"]
    _, by = sources()
    assert by["camera"]["state"] == "ok" and by["camera"]["ok_count"] == 1, by["camera"]
    rid_cam = new_task("camera")
    backdate("UPDATE tasks SET expires_at=? WHERE request_id=?",
             (time.time() - 1, rid_cam))
    _, by = sources()
    cam = by["camera"]
    assert cam["state"] == "failed", cam
    assert cam["fail_count"] == 1 and cam["fail_reason"], cam
    backdate("UPDATE photos SET purged_at=? WHERE id=?", (time.time(), pid))
    _, by = sources()
    assert by["camera"]["extra"]["purged"] == 1, by["camera"]
    print("[PASS] camera：照片入库→成功；任务惰性判 timeout→失败；purged 计数单列")
    checks += 1

    # ---- 7 voice：ok / no_speech ----------------------------------------
    conn = main._connect()
    try:
        now = time.time()
        conn.execute(
            "INSERT INTO voice_notes (request_id, device_id, source, status,"
            " text, created_at) VALUES (?,?,?,?,?,?)",
            ("voice-ok-1", DEV, "device", "ok", "开始采集", now - 60))
        conn.execute(
            "INSERT INTO voice_notes (request_id, device_id, source, status,"
            " error, created_at) VALUES (?,?,?,?,?,?)",
            ("voice-bad-1", DEV, "device", "no_speech", "未检测到语音", now))
        conn.commit()
    finally:
        conn.close()
    _, by = sources()
    v = by["voice"]
    assert v["state"] == "failed", v
    assert v["ok_count"] == 1 and v["fail_count"] == 1, v
    assert "no_speech" in v["fail_reason"], v
    backdate("UPDATE voice_notes SET created_at=? WHERE request_id=?",
             (time.time(), "voice-ok-1"))
    _, by = sources()
    assert by["voice"]["state"] == "ok", by["voice"]
    print("[PASS] voice：no_speech 晚于 ok → 失败并带 status；成功更晚 → 回到成功")
    checks += 1

    # ---- 8 live：内存帧 → 成功 / 陈旧 ------------------------------------
    r = client.post("/api/v1/live",
                    params={"device_id": DEV, "ts_ms": int(time.time() * 1000),
                            "w": 320, "h": 240},
                    content=JPEG, headers={"Content-Type": "image/jpeg"})
    assert r.status_code == 201, r.text
    seq = r.json()["seq"]
    _, by = sources()
    live = by["live"]
    assert live["state"] == "ok", live
    assert live["extra"]["seq"] == seq and live["extra"]["active"] is True, live
    assert live["evidence"] == "memory", live
    with main._live_lock:
        main._live_frames[DEV]["received_at"] = time.time() - 30
    _, by = sources()
    live = by["live"]
    assert live["state"] == "stale", live
    assert live["extra"]["active"] is False, live
    assert "内存" in live["note"] or "阈值" in live["note"], live
    print("[PASS] live：推帧→成功(active/seq)；30s 无帧→陈旧(active=false)，阈值 5s")
    checks += 1

    # ---- 9 观测校验 ------------------------------------------------------
    for bad, why in (
        ({"source": "network", "ok": True}, "缺 device_id"),
        ({"device_id": DEV, "ok": True}, "缺 source"),
        ({"device_id": DEV, "source": "gps", "ok": True}, "未知 source"),
        ({"device_id": DEV, "source": "network", "ok": "false"}, "ok 是字符串"),
        ({"device_id": DEV, "source": "network", "ok": 2}, "ok 非 0/1"),
        ({"device_id": DEV, "source": "network", "ok": True, "metrics": [1]}, "metrics 非对象"),
        ({"device_id": DEV, "source": "network", "ok": True, "ts_ms": "now"}, "ts_ms 非整数"),
        ({"device_id": DEV, "source": "network", "ok": True, "detail": 5}, "detail 非字符串"),
    ):
        r = client.post("/api/v1/observations", json=bad)
        assert r.status_code == 400, (why, r.status_code, r.text)
    long_detail = "x" * 500
    body = obs("network", True, detail=long_detail)
    assert len(body["observation"]["detail"]) == main.OBS_MAX_DETAIL_LEN, body
    print("[PASS] 观测校验：8 种非法 body 全 400（ok=\"false\" 也拒）；detail 截断到 200")
    checks += 1

    # ---- 10 network 观测：成功 → 失败 → 恢复 -----------------------------
    body = obs("network", True, detail="WiFi 已连接",
               metrics={"rssi_dbm": -62, "ip": "192.0.2.31"},
               ts_ms=int(time.time() * 1000))
    st = body["source_state"]
    assert st["state"] == "ok" and st["source"] == "network", st
    o = body["observation"]
    assert o["metrics"]["rssi_dbm"] == -62 and o["clock_synced"] is True, o
    assert o["source_cn"] == "网络连接", o
    obs("network", False, detail="WiFi 掉线：DHCP 无响应")
    _, by = sources()
    net = by["network"]
    assert net["state"] == "failed", net
    assert "DHCP" in net["fail_reason"], net
    assert net["ok_count"] == 2 and net["fail_count"] == 1, net
    assert net["observation"]["ts_ms_str"] is None, net["observation"]
    obs("network", True, detail="WiFi 重连成功")
    _, by = sources()
    assert by["network"]["state"] == "ok", by["network"]
    print("[PASS] network：ok→成功(回执带四态/RSSI/对时)；掉线→失败带原因；重连→恢复")
    checks += 1

    # ---- 11 clock：未对时的 ts_ms 不可信 ----------------------------------
    body = obs("clock", False, detail="SNTP 未同步", ts_ms=12345678)
    assert body["observation"]["clock_synced"] is False, body
    assert body["source_state"]["state"] == "failed", body
    body = obs("clock", True, detail="SNTP 已同步",
               ts_ms=int(time.time() * 1000))
    assert body["observation"]["clock_synced"] is True, body
    assert body["source_state"]["state"] == "ok", body
    _, by = sources()
    assert by["clock"]["stale_after_s"] == 180.0, by["clock"]
    print("[PASS] clock：ts_ms=12345678 判未对时；同步后→成功，阈值 180s")
    checks += 1

    # ---- 12 观测与数据证据互相不盖 ----------------------------------------
    # 照片刚入库（camera 成功），但板端紧接着报摄像头失败 → 必须判失败。
    r = client.post("/api/v1/photos",
                    params={"device_id": DEV, "ts_ms": int(time.time() * 1000)},
                    content=JPEG, headers={"Content-Type": "image/jpeg"})
    assert r.status_code == 201, r.text
    _, by = sources()
    assert by["camera"]["state"] == "ok", by["camera"]
    obs("camera", False, detail="摄像头初始化失败：SCCB 无应答")
    _, by = sources()
    assert by["camera"]["state"] == "failed", by["camera"]
    assert "SCCB" in by["camera"]["fail_reason"], by["camera"]
    # 反过来：板端说 IMU 自检失败，但随后真的上传了数据 → 数据说了算。
    obs("imu", False, detail="IMU 自检失败：WHO_AM_I=0x00")
    _, by = sources()
    assert by["imu"]["state"] == "failed", by["imu"]
    upload()
    _, by = sources()
    assert by["imu"]["state"] == "ok", by["imu"]
    print("[PASS] 归因不被盖掉：观测失败晚于照片成功→失败；数据成功晚于观测失败→成功")
    checks += 1

    # ---- 13 观测保留策略（惰性） ------------------------------------------
    body = obs("network", True, detail="现在")
    keep_id = body["observation"]["id"]
    backdate("UPDATE observations SET received_at=? WHERE device_id=? AND id<>?",
             (time.time() - main.OBS_RETENTION_S - 10, DEV, keep_id))
    conn = main._connect()
    try:
        n_before = conn.execute("SELECT COUNT(*) AS n FROM observations"
                                " WHERE device_id=?", (DEV,)).fetchone()["n"]
    finally:
        conn.close()
    assert n_before > 1, n_before
    obs("network", True, detail="又一次")
    conn = main._connect()
    try:
        rows = conn.execute(
            "SELECT id FROM observations WHERE device_id=? AND source='network'",
            (DEV,)).fetchall()
        others = conn.execute(
            "SELECT COUNT(*) AS n FROM observations"
            " WHERE device_id=? AND source<>'network'", (DEV,)).fetchone()["n"]
    finally:
        conn.close()
    ids = {r["id"] for r in rows}
    assert keep_id in ids, ids
    assert len(ids) == 2, (n_before, ids)
    assert others == 4, others      # 别的源不该被这次写入顺手删掉
    print("[PASS] 保留策略：超龄观测在下次写入时被清掉，只清本源，新行保留（惰性）")
    checks += 1

    # ---- 14 观测历史接口 --------------------------------------------------
    r = client.get("/api/v1/observations", params={"device_id": DEV, "source": "clock"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["count"] == 2 and body["total"] == 2, body
    assert all(o["source"] == "clock" for o in body["observations"]), body
    assert body["observations"][0]["received_at"] >= body["observations"][1]["received_at"]
    assert body["retention_s"] == main.OBS_RETENTION_S, body
    r = client.get("/api/v1/observations", params={"device_id": DEV, "limit": 1})
    assert r.json()["count"] == 1 and r.json()["total"] > 1, r.text
    r = client.get("/api/v1/observations", params={"source": "gps"})
    assert r.status_code == 400, r.text
    print("[PASS] 观测历史：source 过滤 / limit / total / 倒序 / 未知 source 400")
    checks += 1

    # ---- 15 设备隔离 ------------------------------------------------------
    obs("network", False, detail="另一台掉线", dev=OTHER)
    upload(dev=OTHER)
    _, by = sources()
    assert by["network"]["state"] == "ok", by["network"]
    _, by_other = sources(OTHER)
    assert by_other["network"]["state"] == "failed", by_other["network"]
    assert by_other["imu"]["state"] == "ok", by_other["imu"]
    assert by_other["camera"]["state"] == "never", by_other["camera"]
    print("[PASS] 设备隔离：另一台的失败观测/上传不串到本设备，各自六源独立")
    checks += 1

    # ---- 16 四态计数恒等 --------------------------------------------------
    body, _ = sources()
    assert sum(body["states"].values()) == len(main.SOURCE_ORDER), body
    assert body["state_cn"] == main.SOURCE_STATE_CN, body
    assert body["generated_at_str"], body
    for s in body["sources"]:
        assert s["state"] in main.SOURCE_STATES, s
        assert s["state_cn"] == main.SOURCE_STATE_CN[s["state"]], s
        assert s["note"], s
    print("[PASS] 五态计数合计=7，每源都有中文态与归因文案，状态取值都在 SOURCE_STATES 内")
    checks += 1

    # ---- 17 鉴权与既有板端接口一致 ----------------------------------------
    real_token = main.SENSOR_TOKEN
    main.SENSOR_TOKEN = "test-token"
    try:
        r = client.post("/api/v1/observations",
                        json={"device_id": DEV, "source": "network", "ok": True})
        assert r.status_code == 401, r.text
        r = client.post("/api/v1/observations",
                        json={"device_id": DEV, "source": "network", "ok": True},
                        headers={"Authorization": "Bearer test-token"})
        assert r.status_code == 201, r.text
        r = client.get("/api/v1/sources", params={"device_id": DEV})
        assert r.status_code == 200, "Web 读接口不该要 Token"
    finally:
        main.SENSOR_TOKEN = real_token
    print("[PASS] 鉴权：SENSOR_TOKEN 开启后板端观测要 Bearer，/sources 读接口不要")
    checks += 1

    # ---- 18 阈值可配置 ----------------------------------------------------
    real = main.SOURCE_SPECS["imu"]["stale_after_s"]
    main.SOURCE_SPECS["imu"]["stale_after_s"] = 0.001
    try:
        time.sleep(0.01)
        _, by = sources()
        assert by["imu"]["state"] == "stale", by["imu"]
        assert by["imu"]["stale_after_s"] == 0.001, by["imu"]
    finally:
        main.SOURCE_SPECS["imu"]["stale_after_s"] = real
    _, by = sources()
    assert by["imu"]["state"] == "ok", by["imu"]
    print("[PASS] 陈旧阈值可按源调整（SENSOR_SOURCE_STALE_S / 注册表），改回即恢复")
    checks += 1

    # ---- 19 第 13 周：position 源注册 -------------------------------------
    POS = "esp32s3-eye-position"
    _, by = sources(POS)
    assert "position" in by, sorted(by)
    assert by["position"]["state"] == "never", by["position"]
    assert by["position"]["state_cn"] == "未尝试", by["position"]
    assert by["position"]["stale_after_s"] == 300.0, by["position"]
    assert by["position"]["no_fix_hold_s"] == 300.0, by["position"]
    print("[PASS] 第七源 position 已注册：空库「未尝试」，陈旧阈值与无解保鲜期均 300s")
    checks += 1

    # ---- 20 「网络在线但位置未更新」→ no_fix（橙色工况，不是故障） --------
    r = obs("position", False, outcome="no_fix", detail="该 AP 未登记位置", dev=POS)
    assert r["observation"]["outcome"] == "no_fix", r
    assert r["observation"]["ok"] is False, r
    assert r["observation"]["origin"] == "device", r   # 板端自报，不是服务端派生
    assert r["source_state"]["state"] == "no_fix", r["source_state"]
    body, by = sources(POS)
    pos = by["position"]
    assert pos["state"] == "no_fix" and pos["state_cn"] == "无解", pos
    assert "不是设备故障" in pos["note"], pos
    assert "未登记位置" in pos["note"], pos
    assert pos["no_fix_count"] == 1, pos
    assert pos["fail_count"] == 0, pos          # 无解绝不能被算成一次失败
    assert pos["fail_reason"] is None, pos
    assert body["states"]["no_fix"] == 1, body["states"]
    print("[PASS] 网络在线但位置未更新 → 「无解」橙色态；归因写明不是故障，失败计数仍为 0")
    checks += 1

    # ---- 21 后来拿到解 → 成功；再漫游到未登记 AP → 又变无解 --------------
    obs("position", True, detail="3F-A 区", dev=POS)
    _, by = sources(POS)
    pos = by["position"]
    assert pos["state"] == "ok" and pos["age_s"] < 5, pos
    assert pos["no_fix_count"] == 1 and pos["fail_count"] == 0, pos   # 历史无解仍保留
    obs("position", False, outcome="no_fix", detail="漫游到未登记 AP", dev=POS)
    _, by = sources(POS)
    assert by["position"]["state"] == "no_fix", by["position"]
    assert "漫游到未登记 AP" in by["position"]["note"], by["position"]
    print("[PASS] 无解→成功→再无解：状态跟着最近一次尝试走，历史无解次数保留")
    checks += 1

    # ---- 22 无解过了保鲜期 → 降级「陈旧」，而非永远挂着「现在也没解」 -----
    backdate("DELETE FROM observations WHERE device_id=?", (POS,))
    obs("position", True, detail="旧的成功", dev=POS)
    backdate("UPDATE observations SET received_at=? WHERE device_id=?",
             (time.time() - 700, POS))
    obs("position", False, outcome="no_fix", detail="过期无解", dev=POS)
    backdate("UPDATE observations SET received_at=? WHERE device_id=? AND outcome='no_fix'",
             (time.time() - 400, POS))
    _, by = sources(POS)
    pos = by["position"]
    assert pos["state"] == "stale", pos
    assert "最后一次尝试无解" in pos["note"], pos
    assert 395 < pos["no_fix_age_s"] < 405, pos
    assert pos["age_s"] > 695, pos
    print("[PASS] 无解超保鲜期（400s > 300s）→ 降级「陈旧」，文案写明最后一次尝试何时无解")
    checks += 1

    # ---- 23 判据纯函数的边界（不依赖数据库时间精度） ----------------------
    ss = main._source_state
    t = 1000.0
    assert ss(None, None, 90, t) == "never"
    assert ss(None, None, 300, t, last_no_fix_at=None) == "never"
    assert ss(t, t, 90, t) == "failed"                       # 成功与失败同刻 → 失败
    assert ss(t - 1, t, 90, t) == "failed"                   # 成功 1s 前、失败 0s 前
    assert ss(t, t - 5, 90, t) == "ok"                       # 成功更新
    assert ss(t - 10, None, 300, t, last_no_fix_at=t, no_fix_hold_s=300) == "no_fix"
    assert ss(t - 10, None, 300, t, last_no_fix_at=t - 400, no_fix_hold_s=300) == "ok"
    assert ss(None, None, 300, t, last_no_fix_at=t - 400, no_fix_hold_s=300) == "stale"
    assert ss(None, t, 300, t, last_no_fix_at=t - 10, no_fix_hold_s=300) == "failed"
    assert ss(None, t - 10, 300, t, last_no_fix_at=t, no_fix_hold_s=300) == "no_fix"
    assert ss(t - 500, None, 90, t) == "stale"
    print("[PASS] 五态判据边界：同刻判失败、失败优先于无解、无解优先于陈旧、超期降级")
    checks += 1

    # ---- 24 outcome 校验与向后兼容 ----------------------------------------
    r = client.post("/api/v1/observations",
                    json={"device_id": POS, "source": "position", "ok": False,
                          "outcome": "bogus"})
    assert r.status_code == 400, r.text
    r = client.post("/api/v1/observations",
                    json={"device_id": POS, "source": "position", "ok": True,
                          "outcome": "no_fix"})
    assert r.status_code == 400 and "contradicts" in r.text, r.text
    # 只写 outcome、省略 ok：ok 隐含为 0（板端脚本不必同时写两个相关字段）
    r = client.post("/api/v1/observations",
                    json={"device_id": POS, "source": "position",
                          "outcome": "no_fix", "detail": "省略 ok"})
    assert r.status_code == 201, r.text
    assert r.json()["observation"]["ok"] is False, r.text
    # 老固件不写 outcome：由 ok 推导，语义与升级前一致
    r = client.post("/api/v1/observations",
                    json={"device_id": POS, "source": "network", "ok": 0})
    assert r.status_code == 201 and r.json()["observation"]["outcome"] == "fail", r.text
    r = client.post("/api/v1/observations",
                    json={"device_id": POS, "source": "network", "ok": True})
    assert r.json()["observation"]["outcome"] == "ok", r.text
    print("[PASS] outcome 校验：非法值/自相矛盾 400；省略 ok 与不写 outcome 都向后兼容")
    checks += 1

    # ---- 25 观测历史逐行带 outcome（下钻时也能分清失败与无解） -------------
    r = client.get("/api/v1/observations",
                   params={"device_id": POS, "source": "position", "limit": 50})
    assert r.status_code == 200, r.text
    rows = r.json()["observations"]
    assert any(o["outcome"] == "no_fix" for o in rows), rows
    assert all(o["outcome"] in main.OBS_OUTCOMES for o in rows), rows
    print("[PASS] 观测历史逐行带 outcome：失败与无解在流水里也分得开")
    checks += 1

    # ==== 位置源 P1：ap_locations 登记 + network 派生 position 观测 =========
    P1 = "esp32s3-eye-pos-p1"
    P1_NEW = "esp32s3-eye-pos-p1-nobssid"
    P1_LEGACY = "esp32s3-eye-pos-p1-legacy"

    # ---- 26 AP 登记接口：校验 / 归一化 / upsert ---------------------------
    r = client.get("/api/v1/position/ap-locations")
    assert r.status_code == 200 and r.json()["count"] == 0, r.text
    r = client.post("/api/v1/position/ap-locations",
                    json={"bssid": "not-a-bssid", "label": "x"})
    assert r.status_code == 400, r.text
    r = client.post("/api/v1/position/ap-locations",
                    json={"bssid": "00:00:00:00:00:00", "label": "x"})
    assert r.status_code == 400, r.text
    r = client.post("/api/v1/position/ap-locations",
                    json={"bssid": "AA:BB:CC:DD:EE:11", "label": "  "})
    assert r.status_code == 400, r.text
    r = client.post("/api/v1/position/ap-locations",
                    json={"bssid": "AA-BB-CC-DD-EE-11", "label": "3F-A 区",
                          "note": "会议室旁"})
    assert r.status_code == 200, r.text
    loc = r.json()["ap_location"]
    assert loc["bssid"] == "aa:bb:cc:dd:ee:11", loc
    assert loc["label"] == "3F-A 区" and loc["note"] == "会议室旁", loc
    assert loc["updated_by"] == "web:anonymous", loc      # open 模式只记录不拦截
    # 无分隔大写形式也认，且同 BSSID 再登记是更新而非新增
    r = client.post("/api/v1/position/ap-locations",
                    json={"bssid": "AABBCCDDEE11", "label": "3F-B 区"})
    assert r.status_code == 200, r.text
    assert r.json()["ap_location"]["label"] == "3F-B 区", r.text
    r = client.get("/api/v1/position/ap-locations",
                   params={"device_id": P1})
    body_ap = r.json()
    assert body_ap["count"] == 1, body_ap
    assert body_ap["current"] is None and "还没有网络观测" in body_ap["current_hint"], body_ap
    print("[PASS] AP 登记：非法/全零 BSSID 与空区域名 400；大写/短横/无分隔归一化为小写冒号；同 BSSID 更新不重复")
    checks += 1

    # ---- 27 network 观测带已登记 BSSID → 服务端派生 position=ok -----------
    r = obs("network", True, detail="WiFi 已连接 RSSI=-58dBm",
            metrics={"rssi_dbm": -58, "bssid": "AA:BB:CC:DD:EE:11",
                     "ip": "192.168.1.50", "link_up": True}, dev=P1)
    po = r["position_observation"]
    assert po is not None, r
    assert po["origin"] == "server_derived", po
    assert po["outcome"] == "ok" and po["ok"] is True, po
    assert po["detail"] == "3F-B 区", po
    assert r["position_state"]["state"] == "ok", r["position_state"]
    _, by = sources(P1)
    pos = by["position"]
    assert pos["state"] == "ok" and pos["ok_count"] == 1, pos
    assert pos["fail_count"] == 0, pos
    assert pos["observation"]["origin"] == "server_derived", pos["observation"]
    assert by["network"]["state"] == "ok", by["network"]
    print("[PASS] network 观测带已登记 BSSID → 派生 position 观测 ok（区域名、origin=server_derived），/sources 位置源成功")
    checks += 1

    # ---- 28 未登记 BSSID → 派生 no_fix（橙），不算失败、不是故障 ----------
    r = obs("network", True, metrics={"rssi_dbm": -70,
                                      "bssid": "11:22:33:44:55:66"}, dev=P1)
    po = r["position_observation"]
    assert po is not None and po["origin"] == "server_derived", po
    assert po["outcome"] == "no_fix" and po["ok"] is False, po
    assert po["detail"] == main.POSITION_NO_FIX_DETAIL, po
    _, by = sources(P1)
    pos = by["position"]
    assert pos["state"] == "no_fix" and pos["state_cn"] == "无解", pos
    assert "未登记位置" in pos["note"] and "不是设备故障" in pos["note"], pos
    assert pos["fail_count"] == 0 and pos["no_fix_count"] == 1, pos
    print("[PASS] network 观测带未登记 BSSID → 派生 position=no_fix；失败计数仍 0，文案写明未登记位置、不是故障")
    checks += 1

    # ---- 29 没带 bssid / network 失败 → 不派生（不冒充位置证据） ----------
    r = obs("network", True, metrics={"rssi_dbm": -60}, dev=P1_NEW)
    assert r["position_observation"] is None, r
    assert r["position_state"]["state"] == "never", r["position_state"]
    r = obs("network", False, detail="WiFi 未连接",
            metrics={"bssid": "aa:bb:cc:dd:ee:11"}, dev=P1_NEW)
    assert r["position_observation"] is None, r
    _, by = sources(P1_NEW)
    assert by["position"]["state"] == "never", by["position"]
    assert by["network"]["state"] == "failed", by["network"]
    # 老固件：带 IP/RSSI 但没有 bssid → GET 里如实说明，不拿老数据冒充当前位置
    obs("network", True, metrics={"rssi_dbm": -60, "ip": "192.168.1.51"},
        dev=P1_LEGACY)
    r = client.get("/api/v1/position/ap-locations", params={"device_id": P1_LEGACY})
    j = r.json()
    assert j["current"] is None and "bssid" in j["current_hint"], j
    print("[PASS] 无 bssid 或 network 失败不派生（position 保持未尝试）；老固件由 current_hint 如实说明")
    checks += 1

    # ---- 30 对在线未登记 AP 登记 → 立刻重算；注销 → 立刻变 no_fix -------
    r = client.get("/api/v1/position/ap-locations", params={"device_id": P1})
    j = r.json()
    assert j["current"]["bssid"] == "11:22:33:44:55:66", j
    assert j["current"]["registered"] is False and j["current"]["rssi_dbm"] == -70, j
    assert j["position_state"]["state"] == "no_fix", j
    r = client.post("/api/v1/position/ap-locations",
                    json={"bssid": "11:22:33:44:55:66", "label": "2F-会议室"})
    assert r.status_code == 200, r.text
    assert P1 in r.json()["recomputed_for"], r.json()
    _, by = sources(P1)
    assert by["position"]["state"] == "ok", by["position"]
    assert by["position"]["observation"]["detail"] == "2F-会议室", by["position"]
    r = client.delete("/api/v1/position/ap-locations/11:22:33:44:55:66")
    assert r.status_code == 200, r.text
    assert P1 in r.json()["recomputed_for"], r.json()
    _, by = sources(P1)
    assert by["position"]["state"] == "no_fix", by["position"]
    assert "未登记位置" in by["position"]["note"], by["position"]
    r = client.delete("/api/v1/position/ap-locations/11:22:33:44:55:66")
    assert r.status_code == 404, r.text
    print("[PASS] 登记在线未登记 AP → 立刻重算为 ok（recomputed_for 含设备）；注销 → 立刻重算为 no_fix；重复注销 404")
    checks += 1

    # ---- 31 /context 的 L1 证据带 origin=server_derived 与 outcome --------
    r = client.get("/api/v1/context", params={"device_id": P1})
    assert r.status_code == 200, r.text
    ctx = r.json()
    raw_pos = [x for x in ctx["raw"]
               if x["source"] == "position" and x["evidence_id"].startswith("observations#")]
    assert raw_pos, ctx["raw"]
    latest_pos = raw_pos[0]
    assert latest_pos["origin"] == "server_derived", latest_pos
    assert latest_pos["outcome"] == "no_fix", latest_pos
    der_pos = next(d for d in ctx["derived"] if d["source"] == "position")
    assert der_pos["state"] == "no_fix" and der_pos["rule_id"] == "R8", der_pos
    assert der_pos["evidence_refs"] == [latest_pos["evidence_id"]], der_pos
    print("[PASS] /context：位置源 L1 带 origin=server_derived + outcome=no_fix，L2 规则 R8 且 evidence_refs 指回该行")
    checks += 1

    # ---- 32 登记写接口的鉴权：token 模式 401/403/200 ----------------------
    os.environ["SENSOR_AUTH_MODE"] = "token"
    os.environ["SENSOR_OPERATOR_TOKEN"] = "op-secret"
    os.environ["SENSOR_VIEWER_TOKEN"] = "view-secret"
    try:
        payload = {"bssid": "aa:bb:cc:dd:ee:ff", "label": "鉴权区"}
        r = client.post("/api/v1/position/ap-locations", json=payload)
        assert r.status_code == 401, r.text
        r = client.post("/api/v1/position/ap-locations", json=payload,
                        headers={"Authorization": "Bearer view-secret"})
        assert r.status_code == 403, r.text
        r = client.post("/api/v1/position/ap-locations", json=payload,
                        headers={"Authorization": "Bearer op-secret"})
        assert r.status_code == 200, r.text
        assert r.json()["ap_location"]["updated_by"] == "web:operator", r.text
        r = client.delete("/api/v1/position/ap-locations/aa:bb:cc:dd:ee:ff")
        assert r.status_code == 401, r.text
        r = client.delete("/api/v1/position/ap-locations/aa:bb:cc:dd:ee:ff",
                          headers={"Authorization": "Bearer view-secret"})
        assert r.status_code == 403, r.text
        r = client.delete("/api/v1/position/ap-locations/aa:bb:cc:dd:ee:ff",
                          headers={"Authorization": "Bearer op-secret"})
        assert r.status_code == 200, r.text
        # 读接口不要求 token（页面与 /sources 一致）
        r = client.get("/api/v1/position/ap-locations")
        assert r.status_code == 200, r.text
    finally:
        os.environ.pop("SENSOR_AUTH_MODE", None)
        os.environ.pop("SENSOR_OPERATOR_TOKEN", None)
        os.environ.pop("SENSOR_VIEWER_TOKEN", None)
    print("[PASS] 位置登记鉴权：token 模式无 token 401、viewer 403、operator 200/200；读接口不要求 token")
    checks += 1

    # ---- 33 补传按原观测时间解释（第 10 周时间口径）-----------------------
    t_dev = "esp32s3-eye-sources-time"
    old_ms = int((time.time() - 400) * 1000)
    upload(dev=t_dev, ts_ms=old_ms)
    _, by = sources(t_dev)
    imu = by["imu"]
    assert imu["state"] == "stale", imu
    assert 390 < imu["age_s"] < 410, imu
    assert "90s 阈值" in imu["note"], imu
    c = client.get("/api/v1/context", params={"device_id": t_dev}).json()
    up_raw = [x for x in c["raw"] if x["table"] == "uploads"]
    assert len(up_raw) == 1, up_raw
    assert up_raw[0]["time_basis"] == "device", up_raw[0]
    assert up_raw[0]["within_window"] is False, up_raw[0]
    assert abs(up_raw[0]["observed_at"] - (up_raw[0]["received_at"] - 400)) < 5, up_raw[0]
    # 未对时（ts_ms 为开机秒）→ 回退服务端接收时刻，按刚上报算成功
    upload(dev=t_dev, ts_ms=12345678)
    _, by = sources(t_dev)
    assert by["imu"]["state"] == "ok" and by["imu"]["age_s"] < 5, by["imu"]
    c = client.get("/api/v1/context", params={"device_id": t_dev}).json()
    up_raw = max((x for x in c["raw"] if x["table"] == "uploads"),
                 key=lambda x: x["received_at"])
    assert up_raw["time_basis"] == "server" and up_raw["device_ts_usable"] is False, up_raw
    assert up_raw["within_window"] is True and abs(up_raw["age_s"]) < 5, up_raw
    # 观测也按原观测时间：400s 前的 network 观测判陈旧，且不派生位置（旧链路不背书当前位置）
    obs("network", True, detail="WiFi 已连接 RSSI=-63dBm",
        metrics={"rssi_dbm": -63, "bssid": "aa:bb:cc:dd:ee:01"},
        ts_ms=old_ms, dev=t_dev)
    _, by = sources(t_dev)
    net = by["network"]
    assert net["state"] == "stale" and 390 < net["age_s"] < 410, net
    assert net["observation"]["time_basis"] == "device", net["observation"]
    assert net["observation"]["observed_at"] is not None, net["observation"]
    assert abs(net["observation"]["observed_at"] - (net["observation"]["received_at"] - 400)) < 5, net["observation"]
    assert by["position"]["state"] == "never", by["position"]
    # 当前时刻的 network 观测（带 bssid）照常派生 position
    r = obs("network", True, detail="WiFi 已连接 RSSI=-60dBm",
            metrics={"rssi_dbm": -60, "bssid": "aa:bb:cc:dd:ee:01"},
            ts_ms=int(time.time() * 1000), dev=t_dev)
    assert r["position_observation"] is not None, r
    # 可信但明显超前（超过容差）→ 回退服务端接收时刻
    future_ms = int((time.time() + 60) * 1000)
    upload(dev=t_dev, ts_ms=future_ms)
    c = client.get("/api/v1/context", params={"device_id": t_dev}).json()
    up_raw = next(x for x in c["raw"] if x["table"] == "uploads"
                  and x["device_ts_ms"] == future_ms)
    assert up_raw["time_basis"] == "server" and abs(up_raw["age_s"]) < 5, up_raw
    assert up_raw["device_ts_usable"] is True, up_raw
    print("[PASS] 补传时间口径：可信 ts_ms 按原观测时间（400s 前判陈旧/不派生位置）；未对时或超前回退接收时刻")
    checks += 1

    print("\n全部通过：%d 项断言" % checks)


if __name__ == "__main__":
    try:
        main_run()
    finally:
        with main._live_lock:
            main._live_frames.pop(DEV, None)
            main._live_frames.pop(OTHER, None)
        _remove_db_files(_TEST_DB)
        try:
            shutil.rmtree(_TEST_PHOTO_DIR)
        except OSError:
            pass
        print("[PASS] 临时库/临时照片目录/内存帧已清理")