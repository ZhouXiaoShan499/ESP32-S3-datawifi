# -*- coding: utf-8 -*-
"""
交互上下文自测（第 11 周）。

第 10 周算清了「每个源现在好不好」，但那仍是一张状态表。本脚本钉住第 11 周的
契约：把状态表背后的证据拼成**可解释的上下文**，并且拼的过程是有限规则、可追溯：

  1. **三层不跳层**：raw（原始观测，带表名+id）→ derived（六源四态，evidence_refs
     指回 raw）→ decision（询问/待办任务，指回 derived）；
  2. **有效时间窗**：各源用自己的 stale_after_s 判 within_window，**不要求设备端
     同时采样** —— 照片 3 分钟前、观测 10 秒前也能进同一份上下文；
  3. **已知事实 + 待确认**：每条事实带来源/更新时间/规则号；缺失与失败变成追问；
  4. **冲突显式化**：四条固定矛盾规则 C1-C4 命中就列出来，并写清按哪条规则取的谁；
  5. **可解释优先**：主动暂停导致的陈旧进 explained，不算冲突；
  6. **留档与边界**：冲突样例落库且去重、规则版本随行存、设备隔离、
     /devices 保持原样（800ms 轮询不能变重）。

**不依赖 torch**：照片用最小 JPEG，视觉询问行直接写库（推理与询问登记本身由
test_vision.py / test_vision_inquiry.py 覆盖），因此本脚本只测上下文组装规则。

用独立临时库与临时照片目录，不污染正式库。运行：python server/test_context.py
"""

import json
import os
import shutil
import sys
import time
import uuid

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

_HERE = os.path.dirname(os.path.abspath(__file__))
_TEST_DB = os.path.join(_HERE, "data", "test_context.db")
_TEST_PHOTO_DIR = os.path.join(_HERE, "data", "test_context_photos")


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
os.environ.pop("SENSOR_TOKEN", None)
os.environ.pop("SENSOR_SOURCE_STALE_S", None)

sys.path.insert(0, _HERE)
from fastapi.testclient import TestClient  # noqa: E402
import main  # noqa: E402

main.init_db()
client = TestClient(main.app)
DEV = "esp32s3-eye-ctx"
OTHER = "esp32s3-eye-ctx-2"

JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


def ctx(dev=DEV):
    r = client.get("/api/v1/context", params={"device_id": dev})
    assert r.status_code == 200, r.text
    body = r.json()
    return body, {d["source"]: d for d in body["derived"]}


def raw_of(body, table, source=None):
    return [r for r in body["raw"]
            if r["table"] == table and (source is None or r["source"] == source)]


def rule_ids(body):
    return {c["rule_id"] for c in body["conflicts"]}


def obs(source, ok, detail=None, ts_ms=None, dev=DEV, expect=201):
    payload = {"device_id": dev, "source": source, "ok": ok}
    if detail is not None:
        payload["detail"] = detail
    if ts_ms is not None:
        payload["ts_ms"] = ts_ms
    r = client.post("/api/v1/observations", json=payload)
    assert r.status_code == expect, r.text
    return r.json()


def upload(dev=DEV, ts_ms=None, n=3):
    payload = {"device_id": dev, "source": "qma6100p", "unit": "m/s^2",
               "ts_ms": int(time.time() * 1000) if ts_ms is None else ts_ms,
               "samples": [{"seq": i, "t_ms": i * 10,
                            "ax": 0.1, "ay": 0.2, "az": 9.8} for i in range(n)]}
    r = client.post("/api/v1/upload", json=payload)
    assert r.status_code == 201, r.text
    return r.json()


def photo(dev=DEV):
    r = client.post("/api/v1/photos",
                    params={"device_id": dev, "ts_ms": int(time.time() * 1000),
                            "w": 640, "h": 480},
                    content=JPEG, headers={"Content-Type": "image/jpeg"})
    assert r.status_code == 201, r.text
    return r.json()["photo_id"]


def new_task(kind="capture", dev=DEV, **kw):
    payload = {"device_id": dev, "kind": kind}
    payload.update(kw)
    r = client.post("/api/v1/tasks", json=payload)
    assert r.status_code == 201, r.text
    return r.json()["task"]["request_id"]


def ask(kind="vision_blocked", photo_id=None, dev=DEV):
    """直接写一条未终态视觉询问：登记逻辑由 test_vision_inquiry.py 覆盖。"""
    rid = uuid.uuid4().hex
    now = time.time()
    conn = main._connect()
    try:
        conn.execute(
            "INSERT INTO events (request_id, device_id, source, kind, status,"
            " created_at, expires_at, note, photo_id) VALUES (?,?,?,?,?,?,?,?,?)",
            (rid, dev, "camera", kind, "pending", now,
             now + main.EVENT_DEFAULT_TTL_S, "镜头被遮挡：确认并重拍，还是忽略？",
             photo_id))
        conn.commit()
    finally:
        conn.close()
    return rid


def sql(stmt, args):
    conn = main._connect()
    try:
        conn.execute(stmt, args)
        conn.commit()
    finally:
        conn.close()


def conflicts(dev=DEV, **params):
    p = {"device_id": dev}
    p.update(params)
    r = client.get("/api/v1/context/conflicts", params=p)
    assert r.status_code == 200, r.text
    return r.json()


def main_run():
    checks = 0

    # ---- 1 空库：七源未尝试 → 七条追问，无冲突 ---------------------------
    body, by = ctx()
    assert body["rule_version"] == main.CONTEXT_RULE_VERSION == "ctx-3", body
    assert [d["source"] for d in body["derived"]] == list(main.SOURCE_ORDER), body
    assert all(d["state"] == "never" for d in body["derived"]), body
    assert all(d["rule_id"] == "R4" for d in body["derived"]), body
    assert body["raw"] == [] and body["decisions"] == [], body
    assert body["conflicts"] == [] and body["explained"] == [], body
    assert len(body["known_facts"]) == len(main.SOURCE_ORDER), body["known_facts"]
    assert len(body["pending"]) == len(main.SOURCE_ORDER), body["pending"]
    assert all(p["rule_id"] == "R4" for p in body["pending"]), body["pending"]
    assert "已知事实" in body["reply"] and "待确认" in body["reply"], body["reply"]
    assert client.get("/api/v1/context").status_code == 400
    assert client.get("/api/v1/context",
                      params={"device_id": "../etc"}).status_code == 400
    print("[PASS] 空库七源「未尝试」→ 7 条事实 + 7 条追问、零冲突；缺/非法 device_id 均 400")
    checks += 1

    # ---- 2 三层对照：raw → derived 的 evidence_refs 必须指得回去 ----------
    up = upload()
    body, by = ctx()
    ups = raw_of(body, "uploads")
    assert len(ups) == 1, body["raw"]
    ev = ups[0]
    assert ev["layer"] == "raw" and ev["source"] == "imu", ev
    assert ev["evidence_id"] == "uploads#%s" % up["upload_id"], ev
    assert ev["ok"] is True and "周期上报" in ev["text"], ev
    imu = by["imu"]
    assert imu["layer"] == "derived" and imu["state"] == "ok", imu
    assert imu["rule_id"] == "R1" and imu["within_window"] is True, imu
    assert ev["evidence_id"] in imu["evidence_refs"], imu
    fact = next(f for f in body["known_facts"] if f["fact_id"] == "state#imu")
    assert fact["rule_id"] == "R1" and fact["window_s"] == 90.0, fact
    assert fact["updated_at"] is not None and fact["age_text"], fact
    assert ev["evidence_id"] in fact["evidence_refs"], fact
    print("[PASS] 三层不跳层：uploads#id → derived#imu.evidence_refs → 事实，规则号 R1 一致")
    checks += 1

    # ---- 3 有效时间窗：不要求同时采样 -----------------------------------
    pid = photo()
    old_t = time.time() - 400
    sql("UPDATE uploads SET received_at=?, ts_ms=? WHERE device_id=?",
        (old_t, int(old_t * 1000), DEV))
    body, by = ctx()
    assert by["imu"]["state"] == "stale" and by["imu"]["within_window"] is False, by["imu"]
    assert by["camera"]["state"] == "ok" and by["camera"]["within_window"] is True, by["camera"]
    up_raw = raw_of(body, "uploads")[0]
    ph_raw = raw_of(body, "photos")[0]
    assert up_raw["within_window"] is False and ph_raw["within_window"] is True, body["raw"]
    assert up_raw["time_basis"] == "device" and up_raw["observed_at"] is not None, up_raw
    assert up_raw["window_s"] == 90.0 and ph_raw["window_s"] == 86400.0, body["raw"]
    assert abs(up_raw["received_at"] - ph_raw["received_at"]) > 300, body["raw"]
    print("[PASS] 各源用自己的时间窗：照片刚拍算当前、400s 前的批次算窗口外，两者同处一份上下文")
    checks += 1

    # ---- 4 R3 板端未对时：ts_ms 不能当时刻用 -----------------------------
    upload(ts_ms=12345678)
    body, _ = ctx()
    newest = max(raw_of(body, "uploads"), key=lambda r: r["received_at"])
    assert newest["device_ts_usable"] is False, newest
    assert newest["device_ts_str"] is None and newest["device_ts_ms"] == 12345678, newest
    assert newest["time_basis"] == "server", newest
    trust = next(f for f in body["known_facts"] if f["fact_id"] == "clock#trust")
    assert trust["rule_id"] == "R3", trust
    sql("UPDATE uploads SET ts_ms=? WHERE device_id=? AND ts_ms=?",
        (int(time.time() * 1000), DEV, 12345678))
    body, _ = ctx()
    newest = max(raw_of(body, "uploads"), key=lambda r: r["received_at"])
    assert newest["device_ts_usable"] is True and newest["device_ts_str"], newest
    assert newest["time_basis"] == "device", newest
    print("[PASS] R3：ts_ms=12345678 标不可信且不显示时刻，回退接收时刻；换成合理 epoch 后按原观测时间")
    checks += 1

    # ---- 5 C1 板端报摄像头失败 vs 窗口内新照片 ---------------------------
    obs("camera", False, "camera init failed: sensor not detected",
        ts_ms=int(time.time() * 1000))
    body, by = ctx()
    assert "C1" in rule_ids(body), body["conflicts"]
    c1 = next(c for c in body["conflicts"] if c["rule_id"] == "C1")
    assert c1["sources"] == ["camera"], c1
    assert "sensor not detected" in c1["detail"], c1
    assert "R2" in c1["resolution"] and "观测更晚" in c1["resolution"], c1
    assert "observations#" in " ".join(c1["evidence_refs"]), c1
    assert by["camera"]["state"] == "failed", by["camera"]
    print("[PASS] C1：观测失败晚于照片 → 判失败，但矛盾与「按 R2 取较晚」的裁决都摆出来")
    checks += 1

    # ---- 6 C2 网络好却没数据 --------------------------------------------
    old_t2 = time.time() - 400
    sql("UPDATE uploads SET received_at=?, ts_ms=? WHERE device_id=?",
        (old_t2, int(old_t2 * 1000), DEV))
    obs("network", True, "WiFi 已连接 RSSI=-61dBm", ts_ms=int(time.time() * 1000))
    body, by = ctx()
    assert by["network"]["state"] == "ok", by["network"]
    assert by["imu"]["state"] == "stale", by["imu"]
    assert "C2" in rule_ids(body), body["conflicts"]
    c2 = next(c for c in body["conflicts"] if c["rule_id"] == "C2")
    assert set(c2["sources"]) == {"network", "imu"}, c2
    assert "链路通不等于在采" in c2["resolution"], c2
    print("[PASS] C2：网络观测正常但惯性数据陈旧 → 列冲突，且明确不据此判网络故障")
    checks += 1

    # ---- 7 C3 报未对时却带可信 epoch -------------------------------------
    obs("clock", False, "SNTP 未同步（epoch 不可信）", ts_ms=12345678)
    body, _ = ctx()
    assert "C3" in rule_ids(body), body["conflicts"]
    c3 = next(c for c in body["conflicts"] if c["rule_id"] == "C3")
    assert "R3" in c3["resolution"] and "服务端接收时刻" in c3["resolution"], c3
    print("[PASS] C3：观测说未对时、上传却带合理 epoch → 两条都留，新鲜度只认服务端时刻")
    checks += 1

    # ---- 8 C4 询问还挂着但源已恢复 ---------------------------------------
    photo()
    body, by = ctx()
    assert by["camera"]["state"] == "ok", by["camera"]
    c1b = next(c for c in body["conflicts"] if c["rule_id"] == "C1")
    assert "照片更晚" in c1b["resolution"], c1b
    rid_ask = ask(photo_id=pid)
    body, _ = ctx()
    assert "C4" in rule_ids(body), body["conflicts"]
    c4 = next(c for c in body["conflicts"] if c["rule_id"] == "C4")
    assert "忽略" in c4["resolution"], c4
    dec = next(d for d in body["decisions"] if d["decision_id"] == "events#" + rid_ask)
    assert dec["layer"] == "decision" and dec["status"] == "pending", dec
    assert dec["actions"] == ["accept", "cancel", "confirm"], dec
    assert "photos#%s" % pid in dec["evidence_refs"], dec
    assert "derived#camera" in dec["evidence_refs"], dec
    assert any(p["pending_id"] == "events#" + rid_ask for p in body["pending"]), body["pending"]
    print("[PASS] C4：未收口询问 + 源已恢复 → 提示可忽略；决策层指回照片与派生状态")
    checks += 1

    # ---- 9 R6 主动暂停是可解释，不是冲突 ---------------------------------
    rid_p = new_task("pause", duration_s=600)
    client.post("/api/v1/tasks/%s/applied" % rid_p, json={})
    body, by = ctx()
    assert by["imu"]["state"] == "stale", by["imu"]
    assert by["imu"]["extra"]["periodic_paused"] is True, by["imu"]
    assert len(body["explained"]) == 1, body["explained"]
    ex = body["explained"][0]
    assert ex["rule_id"] == "R6" and ex["source"] == "imu", ex
    assert "不是故障" in ex["resolution"], ex
    assert "有正当理由" in body["reply"], body["reply"]
    rid_r = new_task("resume")
    client.post("/api/v1/tasks/%s/applied" % rid_r, json={})
    body, _ = ctx()
    assert body["explained"] == [], body["explained"]
    print("[PASS] R6：暂停导致的陈旧进 explained 并写进回复；恢复后豁免消失")
    checks += 1

    # ---- 10 缺失输入：只有观测 / 只有数据都不报错 -------------------------
    body, by = ctx()
    assert by["voice"]["state"] == "never", by["voice"]
    assert raw_of(body, "observations", "voice") == [], body["raw"]
    assert by["network"]["state"] == "ok", by["network"]
    assert raw_of(body, "uploads", "network") == [], body["raw"]
    assert by["live"]["state"] == "never" and by["live"]["evidence_refs"] == [], by["live"]
    vp = next(p for p in body["pending"] if p["pending_id"] == "src#voice")
    assert "没启用还是没成功过" in vp["question"], vp
    print("[PASS] 缺失输入：只有观测的源、只有数据的源、零证据的源各自成立，缺失只进追问")
    checks += 1

    # ---- 11 规则版本随每条记录走 -----------------------------------------
    body, _ = ctx()
    for item in body["raw"] + body["derived"] + body["decisions"] \
            + body["known_facts"] + body["pending"] + body["conflicts"] \
            + body["explained"]:
        assert item["rule_version"] == "ctx-3", item
        assert item["rule_id"] in main.CONTEXT_RULES or item["rule_id"] in main.CONTEXT_CONFLICT_CN, item
    assert set(body["rules"]) == set(main.CONTEXT_RULES), body["rules"]
    assert body["layer_cn"]["raw"] == "原始观测", body["layer_cn"]
    print("[PASS] 规则版本 ctx-3 落在每条 raw/derived/decision/事实/追问/冲突/豁免上")
    checks += 1

    # ---- 12 冲突留档去重：连查两次不翻倍 ---------------------------------
    before = conflicts(rule_id="C1")["total"]
    assert before >= 1, conflicts(rule_id="C1")
    ctx()
    ctx()
    after = conflicts(rule_id="C1")["total"]
    assert after == before, (before, after)
    print("[PASS] 冲突样例去重：同一矛盾在 300s 窗内连查三次仍只有一条记录（total=%d）" % after)
    checks += 1

    # ---- 13 冲突历史：过滤 / 分页 / 反查 / 参数校验 -----------------------
    all_c = conflicts()
    assert all_c["total"] >= 4, all_c
    assert all_c["rule_version"] == "ctx-3", all_c
    one = conflicts(rule_id="C2", limit=1)
    assert one["count"] == 1 and one["total"] >= 1, one
    rec = one["conflicts"][0]
    assert rec["rule_id"] == "C2" and rec["sources"] == ["network", "imu"], rec
    assert isinstance(rec["evidence_refs"], list) and rec["evidence_refs"], rec
    assert rec["detected_at_str"] and rec["resolution"], rec
    assert client.get("/api/v1/context/conflicts",
                      params={"device_id": DEV, "rule_id": "C9"}).status_code == 400
    assert client.get("/api/v1/context/conflicts").status_code == 400
    print("[PASS] 冲突历史可按 rule_id 过滤/分页，evidence_refs 解析成列表；未知规则与缺参 400")
    checks += 1

    # ---- 14 决策层：待办任务也要露出来 -----------------------------------
    rid_t = new_task("capture", sample_count=5)
    body, _ = ctx()
    dec = next(d for d in body["decisions"] if d["decision_id"] == "tasks#" + rid_t)
    assert dec["kind"] == "capture" and dec["source"] == "imu", dec
    assert "等待板端执行" in dec["text"], dec
    assert dec["actions"] == [], dec
    sql("UPDATE tasks SET expires_at=? WHERE request_id=?",
        (time.time() - 1, rid_t))
    body, by = ctx()
    assert not any(d["decision_id"] == "tasks#" + rid_t for d in body["decisions"]), body["decisions"]
    assert by["imu"]["fail_count"] >= 1, by["imu"]
    assert any(r["table"] == "tasks" and r["ref"] == rid_t for r in body["raw"]), body["raw"]
    print("[PASS] 待办任务进决策层；惰性超时后不再算「正在等板子」，与 /tasks 口径一致")
    checks += 1

    # ---- 15 设备隔离 -----------------------------------------------------
    upload(dev=OTHER)
    obs("network", True, "另一台设备", dev=OTHER, ts_ms=int(time.time() * 1000))
    other, oby = ctx(OTHER)
    assert all(r["evidence_id"] for r in other["raw"]), other["raw"]
    assert oby["imu"]["ok_count"] == 1, oby["imu"]
    mine, _ = ctx()
    other_ids = {r["evidence_id"] for r in other["raw"]}
    mine_ids = {r["evidence_id"] for r in mine["raw"]}
    assert not (other_ids & mine_ids), (other_ids, mine_ids)
    assert conflicts(OTHER)["total"] == 0, conflicts(OTHER)
    print("[PASS] 设备隔离：两台设备的证据 id 无交集，冲突记录也互不串味")
    checks += 1

    # ---- 16 /devices 一字未改（800ms 轮询不能被拖重）---------------------
    row = next(d for d in client.get("/api/v1/devices").json()["devices"]
               if d["device_id"] == DEV)
    assert set(row) == {"device_id", "uploads", "photos", "last_seen",
                        "pending_tasks", "periodic_paused"}, row
    print("[PASS] /devices 字段集合保持原样：上下文明细只走 /context，不压主轮询")
    checks += 1

    # ---- 17 回复文本：已知 / 待确认 / 矛盾 / 豁免四段口径 -----------------
    body, _ = ctx()
    reply = body["reply"]
    assert reply.startswith("已知事实："), reply[:40]
    assert "证据互相矛盾" in reply, reply
    assert "待确认：" in reply, reply
    for c in body["conflicts"]:
        assert c["detail"] in reply, c["rule_id"]
    print("[PASS] reply 一段话含已知事实/矛盾/待确认，且每条冲突原文都在（Agent 与页面共用）")
    checks += 1

    # ---- 18 冲突保留期惰性清理 -------------------------------------------
    kept = conflicts()["total"]
    assert kept >= 4, kept
    # 先让 C1 不再成立（板端补报摄像头正常）：否则清掉老样例后它会被重新检出、
    # 立刻留一条新样例，看起来就像「没清掉」。保留期清理只该管已经过去的矛盾。
    obs("camera", True, "camera ready", ts_ms=int(time.time() * 1000))
    body, _ = ctx()
    assert "C1" not in rule_ids(body), body["conflicts"]
    assert conflicts()["total"] == kept, conflicts()
    sql("UPDATE context_conflicts SET detected_at=? WHERE device_id=? AND rule_id=?",
        (time.time() - main.CONTEXT_CONFLICT_RETENTION_S - 10, DEV, "C1"))
    ctx()
    left = conflicts()
    assert left["total"] == kept - 1, (kept, left["total"])
    assert not any(c["rule_id"] == "C1" for c in left["conflicts"]), left
    assert left["retention_s"] == main.CONTEXT_CONFLICT_RETENTION_S, left
    print("[PASS] 已过去且超保留期的冲突样例惰性清掉，仍在发生的矛盾照常留档")
    checks += 1

    # ---- 19 补传按原观测时间解释（第 10 周时间口径）-----------------------
    dev_t = "esp32s3-eye-ctx-time"
    old_t3 = time.time() - 400
    upload(dev=dev_t, ts_ms=int(old_t3 * 1000))
    sr = client.get("/api/v1/sources", params={"device_id": dev_t})
    assert sr.status_code == 200, sr.text
    imu_s = next(s for s in sr.json()["sources"] if s["source"] == "imu")
    assert imu_s["state"] == "stale" and imu_s["age_s"] >= 390, imu_s
    t_body, t_by = ctx(dev_t)
    assert t_by["imu"]["state"] == "stale", t_by["imu"]
    up_t = raw_of(t_body, "uploads")[0]
    assert up_t["time_basis"] == "device", up_t
    assert up_t["within_window"] is False and up_t["age_s"] >= 390, up_t
    assert abs(up_t["observed_at"] - (up_t["received_at"] - 400)) < 5, up_t
    trust_t = next(f for f in t_body["known_facts"] if f["fact_id"] == "clock#trust")
    assert "按原观测时间" in trust_t["text"], trust_t
    # 板端未对时：ts_ms 是开机秒 → 回退服务端接收时刻，按刚上报解释
    upload(dev=dev_t, ts_ms=12345678)
    t_body, t_by = ctx(dev_t)
    up_t = max(raw_of(t_body, "uploads"), key=lambda x: x["received_at"])
    assert up_t["time_basis"] == "server" and up_t["within_window"] is True, up_t
    assert abs(up_t["age_s"]) < 5, up_t
    assert t_by["imu"]["state"] == "ok", t_by["imu"]
    # 可信但明显超前（超过容差）→ 同样回退接收时刻
    future_ms = int((time.time() + 60) * 1000)
    upload(dev=dev_t, ts_ms=future_ms)
    t_body, t_by = ctx(dev_t)
    up_t = next(r for r in raw_of(t_body, "uploads")
                if r["device_ts_ms"] == future_ms)
    assert up_t["time_basis"] == "server" and abs(up_t["age_s"]) < 5, up_t
    assert up_t["device_ts_usable"] is True, up_t
    print("[PASS] 补传时间口径：可信 ts_ms 按原观测时间（400s 前判陈旧）；未对时/超前回退接收时刻")
    checks += 1

    # ---- 20 模型推断与观测单列（R9）-------------------------------------
    pid2 = photo()
    sql("INSERT OR REPLACE INTO vision_results (photo_id, device_id, label,"
        " score, decision, scene_label, scene_score, probabilities, model_name,"
        " model_version, backend, latency_ms, error, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (pid2, DEV, "blocked", 0.93, "ok", None, None,
         json.dumps({"clear": 0.05, "blocked": 0.93, "degraded": 0.02}),
         "vision", "test-v9", "torchscript", 12, None, time.time()))
    body, by = ctx()
    infer = raw_of(body, "vision_results")
    assert len(infer) == 1 and infer[0]["ref"] == str(pid2), infer
    inf = infer[0]
    assert inf["source"] == "camera" and inf["rule_id"] == "R9", inf
    assert inf["evidence_type"] == "model_inference", inf
    assert inf["evidence_type_cn"] == "模型推断" and inf["is_model_inference"] is True, inf
    assert inf["origin"] == "model_inference", inf
    assert "模型推断" in inf["text"] and "不是观测事实" in inf["text"], inf
    assert "不解释为危险" in inf["text"], inf
    assert inf["rule_version"] == "ctx-3", inf
    # 观测证据仍在且类型不同：推断不替代观测、不改源状态
    obs_raw = [r for r in raw_of(body, "photos") if r["evidence_type"] == "observation"]
    assert obs_raw, body["raw"]
    assert by["camera"]["state"] == "ok", by["camera"]
    inf_fact = next(f for f in body["known_facts"]
                    if f["fact_id"] == "inference#vision_results#%s" % pid2)
    assert inf_fact["rule_id"] == "R9" and "不是观测事实" in inf_fact["text"], inf_fact
    assert "模型推断" in body["reply"], body["reply"]
    assert "R9" in body["rules"] and "R10" in body["rules"], body["rules"]
    print("[PASS] 模型推断单列：vision_results 标 model_inference/R9，不替代观测、不改源状态、不解释为危险")
    checks += 1

    # ---- 21 待确认可回答 + 短期澄清（R10）--------------------------------
    body, _ = ctx()
    vp = next(p for p in body["pending"] if p["pending_id"] == "src#voice")
    assert vp["answerable"] is True and vp["answer_hint"], vp
    pending_dec = next((p for p in body["pending"] if not p["answerable"]), None)
    assert pending_dec is not None and pending_dec["answer_hint"], body["pending"]
    assert ("提醒与纠错" in pending_dec["answer_hint"]
            or "事件闭环" in pending_dec["answer_hint"]), pending_dec
    # 参数校验与不可回答
    assert client.post("/api/v1/context/pending/answer",
                       json={"device_id": DEV, "pending_id": "src#voice"}).status_code == 400
    assert client.post("/api/v1/context/pending/answer",
                       json={"device_id": DEV, "pending_id": "src#voice",
                             "answer": ""}).status_code == 400
    r409 = client.post("/api/v1/context/pending/answer",
                       json={"device_id": DEV,
                             "pending_id": pending_dec["pending_id"],
                             "answer": "确认"})
    assert r409.status_code == 409 and r409.json()["code"] == "NOT_ANSWERABLE", r409.text
    assert r409.json()["hint"], r409.json()
    r404 = client.post("/api/v1/context/pending/answer",
                       json={"device_id": DEV, "pending_id": "src#nope",
                             "answer": "随便"})
    assert r404.status_code == 404, r404.text
    # 回答 → 进 clarified + 回复带已澄清
    r200 = client.post("/api/v1/context/pending/answer",
                       json={"device_id": DEV, "pending_id": "src#voice",
                             "answer": "这个源本来就没启用", "by": "web"})
    assert r200.status_code == 200 and r200.json()["ok"] is True, r200.text
    assert r200.json()["ttl_s"] == main.CONTEXT_ANSWER_TTL_S, r200.json()
    body, _ = ctx()
    assert not any(p["pending_id"] == "src#voice" for p in body["pending"]), body["pending"]
    cl = next(c for c in body["clarified"] if c["pending_id"] == "src#voice")
    assert cl["clarified"] is True and cl["answer"] == "这个源本来就没启用", cl
    assert cl["answered_at_str"] and cl["rule_version"] == "ctx-3", cl
    assert cl["answer_ttl_s"] == main.CONTEXT_ANSWER_TTL_S, cl
    assert body["answers_ttl_s"] == main.CONTEXT_ANSWER_TTL_S, body.get("answers_ttl_s")
    assert "已澄清" in body["reply"] and "这个源本来就没启用" in body["reply"], body["reply"]
    # TTL 内可改答：留最新一条
    r200b = client.post("/api/v1/context/pending/answer",
                        json={"device_id": DEV, "pending_id": "src#voice",
                              "answer": "没启用，先不用管"})
    assert r200b.status_code == 200, r200b.text
    body, _ = ctx()
    cls = [c for c in body["clarified"] if c["pending_id"] == "src#voice"]
    assert len(cls) == 1 and cls[0]["answer"] == "没启用，先不用管", cls
    # 超过 TTL：回答失效，重新列为待确认
    sql("UPDATE context_answers SET answered_at=? WHERE device_id=? AND pending_id=?",
        (time.time() - main.CONTEXT_ANSWER_TTL_S - 10, DEV, "src#voice"))
    body, _ = ctx()
    assert any(p["pending_id"] == "src#voice" for p in body["pending"]), body["pending"]
    assert not any(c["pending_id"] == "src#voice" for c in body["clarified"]), body["clarified"]
    assert "已澄清" not in body["reply"], body["reply"]
    print("[PASS] 待确认可回答（R10）：可回答项带选项/提示，决策项 409；回答进 clarified 与 reply，TTL 后回到待确认")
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