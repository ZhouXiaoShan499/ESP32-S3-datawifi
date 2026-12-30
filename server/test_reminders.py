# -*- coding: utf-8 -*-
"""
主动提醒与用户纠错闭环自测（第 12 周）。

第 9 周让系统会主动问人，第 11 周让它说清楚凭什么问。但用户回答完之后，
下一次提醒**照旧** —— 同一个误判会一直催。本脚本钉住第 12 周的契约：

  1. **五种有限反馈**：确认 / 纠正 / 忽略 / 稍后 / 恢复默认，各自对后续提醒的
     影响是写死的，不是模型现场发挥；
  2. **触发闸门有顺序**：关闭 > 稍后 > 纠正抑制 > 同类型未收口 > 冷却；
  3. **显式偏好可改可查**：只认 enabled / cooldown_s / ttl_s，越界一律 400；
  4. **配置逐版留档、回退不删历史**：回退 = 用旧配置写一个新版本；
  5. **短期上下文更新**：反馈会进第 11 周的已知事实（R7），稍后期间不再追问；
  6. **前后对照**：以某版生效时刻切分、前后等长窗口，比重复提醒次数与任务结果，
     并给出各源证据增量；
  7. **边界**：设备隔离、非 vision_* 事件拒收、终态拒收、/devices 保持原样。

**不依赖 torch**：直接调 main._ask_vision_inquiry 并传一个推理结论字典
（推理本身由 test_vision.py 覆盖），照片用最小 JPEG。

用独立临时库与临时照片目录，不污染正式库。运行：python server/test_reminders.py
"""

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
_TEST_DB = os.path.join(_HERE, "data", "test_reminders.db")
_TEST_PHOTO_DIR = os.path.join(_HERE, "data", "test_reminders_photos")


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
os.environ["SENSOR_VISION_INQUIRY"] = "1"
os.environ["SENSOR_VISION_INQUIRY_COOLDOWN_S"] = "120"
os.environ.pop("SENSOR_TOKEN", None)
os.environ.pop("SENSOR_REMINDER_QUIET_S", None)
os.environ.pop("SENSOR_REMINDER_SNOOZE_S", None)

sys.path.insert(0, _HERE)
from fastapi.testclient import TestClient  # noqa: E402
import main  # noqa: E402

main.init_db()
client = TestClient(main.app)
DEV = "esp32s3-eye-rm"
OTHER = "esp32s3-eye-rm-2"

JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
BLOCKED = {"label": "blocked", "decision": "ok", "score": 0.93, "error": None}


def prefs(dev=DEV):
    r = client.get("/api/v1/reminders/prefs", params={"device_id": dev})
    assert r.status_code == 200, r.text
    return r.json()


def set_prefs(patch, dev=DEV, reason=None, expect=200):
    body = {"device_id": dev, "patch": patch}
    if reason is not None:
        body["reason"] = reason
    r = client.post("/api/v1/reminders/prefs", json=body)
    assert r.status_code == expect, r.text
    return r.json()


def versions(dev=DEV, **kw):
    r = client.get("/api/v1/reminders/versions", params={"device_id": dev, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def rollback(version, dev=DEV, expect=200):
    r = client.post("/api/v1/reminders/rollback",
                    json={"device_id": dev, "version": version})
    assert r.status_code == expect, r.text
    return r.json()


def fb(action, rid=None, dev=DEV, expect=200, **kw):
    body = {"device_id": dev, "action": action}
    if rid is not None:
        body["request_id"] = rid
    body.update(kw)
    r = client.post("/api/v1/reminders/feedback", json=body)
    assert r.status_code == expect, r.text
    return r.json()


def fb_list(dev=DEV, **kw):
    r = client.get("/api/v1/reminders/feedback", params={"device_id": dev, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def compare(dev=DEV, expect=200, **kw):
    r = client.get("/api/v1/reminders/compare", params={"device_id": dev, **kw})
    assert r.status_code == expect, r.text
    return r.json()


def photo(dev=DEV):
    r = client.post("/api/v1/photos",
                    params={"device_id": dev, "ts_ms": int(time.time() * 1000),
                            "w": 640, "h": 480},
                    content=JPEG, headers={"Content-Type": "image/jpeg"})
    assert r.status_code == 201, r.text
    return r.json()["photo_id"]


def ask(label="blocked", dev=DEV, photo_id=None):
    """走真实登记路径（含五道闸门）；返回事件视图，被抑制则 None。"""
    pid = photo(dev) if photo_id is None else photo_id
    result = dict(BLOCKED, label=label)
    if label not in ("blocked", "degraded"):
        result.update(decision="low", score=0.4)
    return main._ask_vision_inquiry(pid, dev, result)


def sql(query, args=()):
    conn = main._connect()
    try:
        rows = conn.execute(query, args).fetchall()
        conn.commit()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def backdate_event(rid, seconds):
    sql("UPDATE events SET created_at=created_at-? WHERE request_id=?",
        (seconds, rid))


def clear_reminders(dev=DEV):
    """把历史提醒置终态并回拨，隔离出「本次要测的那道闸门」。

    五道闸门是串行的，不清历史就永远先撞上冷却或「同类型未收口」，
    测不到后面那几道。
    """
    sql("UPDATE events SET status='completed', created_at=created_at-100000,"
        " expires_at=expires_at-100000 WHERE device_id=? AND kind LIKE 'vision_%'",
        (dev,))


def main_run():
    checks = 0

    # 1) 默认偏好 = 环境变量口径，version 0 不落库；缺参/非法一律 400
    p = prefs()
    assert p["version"] == 0 and p["is_default"] is True, p
    assert p["config"]["enabled"] is True, p
    assert p["config"]["cooldown_s"] == 120.0, p
    assert p["config"]["ttl_s"] == main.EVENT_DEFAULT_TTL_S, p
    assert p["versions"] == 0 and p["config"]["quiet"] == [], p
    assert set(p["actions"]) == set(main.REMINDER_ACTIONS), p
    assert client.get("/api/v1/reminders/prefs").status_code == 400
    assert client.get("/api/v1/reminders/prefs",
                      params={"device_id": "bad id!"}).status_code == 400
    print("[PASS] 默认偏好取环境变量口径，version 0 不落库；缺参与非法 device_id 400")
    checks += 1

    # 2) 显式改偏好：只认三个字段，越界与未知键一律 400
    v1 = set_prefs({"cooldown_s": 300.0}, reason="误判太多，拉长冷却")
    assert v1["version_before"] == 0 and v1["version_after"] == 1, v1
    assert v1["diff"] == [{"field": "cooldown_s", "before": 120.0, "after": 300.0}], v1
    assert prefs()["config"]["cooldown_s"] == 300.0
    for bad in ({"cooldown_s": 1}, {"cooldown_s": 99999}, {"ttl_s": 1},
                {"enabled": "false"}, {"cooldown_s": True}, {"quiet_until": {}},
                {"snooze_until": 999}, {}):
        set_prefs(bad, expect=400)
    assert prefs()["version"] == 1, "非法 patch 不该推版本"
    print("[PASS] 显式偏好只认 enabled/cooldown_s/ttl_s，越界与未知键 400 且不推版本")
    checks += 1

    # 3) 五道闸门顺序：冷却挡下 → 回默认后放行 → 同类型未收口挡下
    set_prefs({"cooldown_s": 120.0})
    first = ask()
    assert first is not None and first["kind"] == "vision_blocked", first
    assert ask() is None, "冷却窗内不该重问"
    assert main._reminder_gate(prefs_of(DEV), "vision_blocked", "pending",
                               time.time(), time.time()) == "duplicate"
    backdate_event(first["request_id"], 200)
    assert ask() is None, "同类型还挂着未收口提醒，冷却过了也不该重问"
    print("[PASS] 闸门顺序：冷却 → 同类型未收口，两道都真的挡住重复提醒")
    checks += 1

    # 4) confirm：收口 completed + 真的建了重拍任务，偏好不变
    before_v = prefs()["version"]
    r = fb("confirm", first["request_id"])
    assert r["event"]["status"] == "completed", r
    assert r["recapture_task"] and r["recapture_task"]["kind"] == "camera", r
    assert r["config_changed"] is False and r["version_after"] == before_v, r
    rid_task = r["recapture_task"]["request_id"]
    rows = fb_list(action="confirm")["feedback"]
    assert rows[0]["correction"]["recapture_request_id"] == rid_task, rows
    print("[PASS] 确认：提醒收口并下发重拍任务，任务号记进反馈，偏好不变")
    checks += 1

    # 5) correct：写人工纠正 + 该类型进静默窗；同类型再问被 quiet 挡住
    pid = photo()
    # 照片入库时已自动跑过一次推理（最小 JPEG 解不开，落的是 error 行），
    # 这里改写成「模型判被遮挡」的结论，好让人工纠正有东西可纠。
    sql("INSERT INTO vision_results (photo_id, device_id, label, score, decision,"
        " created_at) VALUES (?,?,?,?,?,?)"
        " ON CONFLICT(photo_id) DO UPDATE SET label=excluded.label,"
        " score=excluded.score, decision=excluded.decision, error=NULL",
        (pid, DEV, "blocked", 0.93, "ok", time.time()))
    ev = ask(photo_id=pid)
    assert ev is not None, ev
    r = fb("correct", ev["request_id"], corrected_label="clear", note="镜头没挡，是逆光")
    assert r["event"]["status"] == "completed", r
    assert r["config_changed"] is True, r
    q = {x["kind"]: x for x in r["config"]["quiet"]}
    assert q["vision_blocked"]["active"] is True, r
    assert sql("SELECT verdict, corrected_label FROM vision_feedback WHERE photo_id=?",
               (pid,))[0] == {"verdict": "wrong", "corrected_label": "clear"}
    assert ask() is None, "用户纠正过的类型在静默窗内不该再提醒"
    assert main._reminder_gate(prefs_of(DEV), "vision_blocked", None, None,
                               time.time()) == "quiet"
    fb("correct", ev["request_id"], corrected_label="clear", expect=409)
    fb("correct", ev["request_id"], expect=400)          # 缺 corrected_label
    print("[PASS] 纠正：写人工纠正 + 该类型静默，静默窗内不再提醒；缺 corrected_label 400")
    checks += 1

    # 5b) 同一事件重放不重复提醒：同一张照片同一类型即使上一条已终态且过了冷却，
    #     重跑推理/重放也不会再登记；换一张新照片才算新事件，仍按正常冷却放行。
    rollback(0)
    clear_reminders()
    pid_evt = photo()
    ev_r = ask(photo_id=pid_evt)
    assert ev_r is not None and ev_r["photo_id"] == pid_evt, ev_r
    fb("confirm", ev_r["request_id"])
    backdate_event(ev_r["request_id"], 500)     # 已终态且远超冷却 120 s
    before_events = sql("SELECT COUNT(*) AS n, MAX(rowid) AS max_rowid FROM events"
                        " WHERE device_id=?", (DEV,))[0]
    before_fb = sql("SELECT COUNT(*) AS n FROM vision_feedback vf"
                    " JOIN photos p ON p.id=vf.photo_id WHERE p.device_id=?",
                    (DEV,))[0]
    assert ask(photo_id=pid_evt) is None, "同一照片同一事件重放不该再提醒"
    after_events = sql("SELECT COUNT(*) AS n, MAX(rowid) AS max_rowid FROM events"
                       " WHERE device_id=?", (DEV,))[0]
    cnt = sql("SELECT COUNT(*) AS n FROM events WHERE device_id=? AND photo_id=?",
              (DEV, pid_evt))[0]["n"]
    assert cnt == 1, cnt
    assert after_events == before_events, \
        "同一照片重放不得新增事件/提醒：%s -> %s" % (before_events, after_events)
    assert sql("SELECT COUNT(*) AS n FROM vision_feedback vf"
               " JOIN photos p ON p.id=vf.photo_id WHERE p.device_id=?",
               (DEV,))[0] == before_fb, "重放不得新增反馈记录"
    assert not sql("SELECT 1 FROM events WHERE device_id=? AND photo_id=?"
                   " AND status IN ('pending','ack')", (DEV, pid_evt)), \
        "重放不得留下新的未收口提醒"
    ev_new = ask()
    assert ev_new is not None and ev_new["photo_id"] != pid_evt, \
        "换一张新照片是新事件，冷却已过应正常提醒"
    print("[PASS] 同一事件幂等：同照片同类型重放不再提醒（即使已终态且过冷却），"
          "事件总数/最大 id/反馈数均不变，新照片仍可新建")
    checks += 1

    # 6) ignore：冷却翻倍（有上限），提醒收口 cancelled
    rollback(0)
    clear_reminders()
    cd = prefs()["config"]["cooldown_s"]
    ev = ask()
    assert ev is not None, ev
    r = fb("ignore", ev["request_id"])
    assert r["event"]["status"] == "cancelled", r
    assert r["config"]["cooldown_s"] == cd * main.REMINDER_IGNORE_BACKOFF, r
    set_prefs({"cooldown_s": main.REMINDER_COOLDOWN_MAX_S})
    ev = ask(label="degraded")
    r = fb("ignore", ev["request_id"])
    assert r["config"]["cooldown_s"] == main.REMINDER_COOLDOWN_MAX_S, "翻倍要有上限"
    print("[PASS] 忽略：提醒收口且冷却翻倍，封顶 3600 s 不无限膨胀")
    checks += 1

    # 7) later：不终态、全局静默、有效期顺延；静默期内任何类型都不提醒
    rollback(0)
    clear_reminders()
    ev = ask()
    old_exp = sql("SELECT expires_at FROM events WHERE request_id=?",
                  (ev["request_id"],))[0]["expires_at"]
    r = fb("later", ev["request_id"], snooze_s=600)
    assert r["event"]["status"] == "ack", r
    assert r["config"]["snoozed"] is True, r
    new_exp = sql("SELECT expires_at FROM events WHERE request_id=?",
                  (ev["request_id"],))[0]["expires_at"]
    assert new_exp > old_exp, (old_exp, new_exp)
    assert ask(label="degraded") is None, "稍后期间别的类型也不该提醒"
    assert main._reminder_gate(prefs_of(DEV), "vision_degraded", None, None,
                               time.time()) == "snoozed"
    fb("later", ev["request_id"], snooze_s=0, expect=400)
    fb("later", ev["request_id"], snooze_s=999999, expect=400)
    print("[PASS] 稍后：保持未收口 + 全局静默 + 有效期顺延，越界 snooze_s 400")
    checks += 1

    # 8) 短期上下文更新：反馈进第 11 周已知事实（R7），稍后期间不再追问那条询问
    body, _ = ctx()
    assert body["rule_version"] == "ctx-3", body["rule_version"]
    assert "R7" in body["rules"], body["rules"]
    assert body["reminders"]["snoozed"] is True, body["reminders"]
    facts = {f["fact_id"]: f for f in body["known_facts"]}
    assert "feedback#snooze" in facts, list(facts)
    assert facts["feedback#snooze"]["rule_id"] == "R7", facts["feedback#snooze"]
    assert "稍后" in body["reply"], body["reply"]
    assert not any(p["pending_id"] == "events#" + ev["request_id"]
                   for p in body["pending"]), body["pending"]
    print("[PASS] 短期上下文：稍后进已知事实（R7），静默窗内不再把同一条询问问第二遍")
    checks += 1

    # 9) reset_default：清静默与稍后、回环境变量口径，且不动任何提醒
    v_before = prefs()["version"]
    r = fb("reset_default")
    assert r["version_after"] == v_before + 1, r
    assert r["config"]["snoozed"] is False and r["config"]["quiet"] == [], r
    assert r["config"]["cooldown_s"] == 120.0, r
    assert r["event"] is None, r
    assert sql("SELECT status FROM events WHERE request_id=?",
               (ev["request_id"],))[0]["status"] == "ack", "恢复默认不该改提醒状态"
    body, _ = ctx()
    assert "feedback#snooze" not in {f["fact_id"] for f in body["known_facts"]}
    print("[PASS] 恢复默认：清掉静默与稍后并回环境变量口径，不动任何提醒状态")
    checks += 1

    # 10) enabled=false 是最高优先级闸门；恢复后又能提醒
    set_prefs({"enabled": False}, reason="今天不想被催")
    assert ask() is None
    assert main._reminder_gate(prefs_of(DEV), "vision_low", None, None,
                               time.time()) == "disabled"
    body, _ = ctx()
    assert "feedback#disabled" in {f["fact_id"] for f in body["known_facts"]}
    set_prefs({"enabled": True})
    clear_reminders()
    assert ask() is not None
    print("[PASS] 关闭提醒优先级最高，关闭状态进已知事实；重新打开后恢复提醒")
    checks += 1

    # 11) 配置变化记录：逐版留档、带 diff 与原因，倒序翻页
    vs = versions(limit=5)
    assert vs["total"] >= 8 and vs["count"] == 5, vs
    assert vs["versions"][0]["version"] == vs["total"], vs["versions"][0]
    assert vs["default_version"] == 0, vs
    assert all(v["changed_at_str"] and v["action_cn"] for v in vs["versions"]), vs
    assert any(v["action"] == "feedback" for v in vs["versions"]), vs
    assert any(v["diff"] for v in vs["versions"]), vs
    assert versions(limit=1)["count"] == 1
    assert client.get("/api/v1/reminders/versions",
                      params={"device_id": DEV, "limit": 0}).json()["count"] == 1
    print("[PASS] 配置变化逐版留档：带 diff / 原因 / 中文动作，倒序且 limit 有边界")
    checks += 1

    # 12) 回退：写新版本、内容等于旧版、历史一行不删
    total = versions()["total"]
    target_cfg = versions(limit=200)["versions"]
    v2 = next(v for v in target_cfg if v["version"] == 2)
    r = rollback(2)
    assert r["rolled_back_to"] == 2, r
    assert r["version_after"] == total + 1, r
    assert versions()["total"] == total + 1, "回退不该删历史"
    newest = versions(limit=1)["versions"][0]
    assert newest["action"] == "rollback", newest
    assert newest["config"] == v2["config"], (newest["config"], v2["config"])
    assert rollback(total + 1)["code"] == "DUPLICATE", "回退到当前版应幂等"
    rollback(9999, expect=404)
    assert client.post("/api/v1/reminders/rollback",
                       json={"device_id": DEV, "version": -1}).status_code == 400
    print("[PASS] 回退 = 用旧配置写新版本，历史不删；同版幂等、未知版 404、负数 400")
    checks += 1

    # 13) 前后对照：等长窗口、重复提醒次数与任务结果、各源证据增量
    assert compare()["split_version"] == versions()["total"], "省略 version 取最新一版"
    cmp = compare(version=1)
    assert cmp["before"]["window_s"] == cmp["after"]["window_s"], cmp
    assert cmp["before"]["end"] == cmp["after"]["start"] == cmp["split_at"], cmp
    for side in ("before", "after"):
        m = cmp[side]
        assert set(m["feedback"]) == set(main.REMINDER_ACTIONS), m
        assert m["reminders"] >= m["repeat_reminders"], m
        assert "by_status" in m["recapture_tasks"], m
    assert len(cmp["by_source"]) == len(main.SOURCE_ORDER), cmp["by_source"]
    live = next(x for x in cmp["by_source"] if x["source"] == "live")
    assert live["after_evidence"] is None and live["delta"] is None, live
    cam = next(x for x in cmp["by_source"] if x["source"] == "camera")
    assert cam["after_evidence"] > 0 and cam["delta"] is not None, cam
    assert "重复提醒" in cmp["reply"] and "重拍任务" in cmp["reply"], cmp["reply"]
    assert compare(version=1)["split_version"] == 1
    compare(version=9999, expect=404)
    assert client.get("/api/v1/reminders/compare",
                      params={"device_id": DEV, "window_s": 0}).status_code == 400
    assert client.get("/api/v1/reminders/compare",
                      params={"device_id": OTHER}).status_code == 400
    print("[PASS] 前后对照：前后等长窗口 + 重复提醒/任务结果 + 六源证据增量（直播无历史给 null）")
    checks += 1

    # 14) 抑制效果可量化：关掉提醒后同样造证据，提醒数不再增长
    set_prefs({"enabled": False}, reason="对照实验：关闭主动提醒")
    v_off = prefs()["version"]
    for _ in range(3):
        photo()
        assert ask() is None
    cmp_off = compare(version=v_off, window_s=3600)
    assert cmp_off["after"]["reminders"] == 0, cmp_off["after"]
    assert cmp_off["after"]["by_source"].get("camera", 0) == 0, cmp_off["after"]
    assert cmp_off["after"]["by_kind"] == {}, cmp_off["after"]
    assert cmp_off["delta"]["reminders"] <= 0, cmp_off["delta"]
    print("[PASS] 关闭提醒后重复提醒次数为 0，前后对照把抑制效果量化出来")
    checks += 1

    # 15) 非 vision_* 事件拒收；未知提醒 404；缺 request_id 400
    rid_key = uuid.uuid4().hex
    sql("INSERT INTO events (request_id, device_id, source, kind, status,"
        " created_at, expires_at) VALUES (?,?,?,?,?,?,?)",
        (rid_key, DEV, "imu", "alert", "pending", time.time(),
         time.time() + 300))
    fb("ignore", rid_key, expect=400)
    fb("ignore", "no-such-rid", expect=404)
    fb("ignore", expect=400)
    fb("nonsense", expect=400)
    assert client.post("/api/v1/reminders/feedback",
                       json={"action": "confirm"}).status_code == 400
    print("[PASS] 只对 vision_* 生效：按键事件 400、未知提醒 404、缺参与未知动作 400")
    checks += 1

    # 16) 设备隔离：另一台设备仍是默认版，反馈与配置互不串味
    assert prefs(OTHER)["version"] == 0 and prefs(OTHER)["is_default"] is True
    assert versions(OTHER)["total"] == 0
    assert fb_list(OTHER)["total"] == 0
    ev_other = ask(dev=OTHER)
    assert ev_other is not None, "别的设备被本机的抑制误伤了"
    assert fb_list()["total"] > 0
    assert all(f["device_id"] == DEV for f in fb_list()["feedback"])
    print("[PASS] 设备隔离：偏好版本 / 反馈记录 / 抑制窗都不跨设备")
    checks += 1

    # 17) /devices 字段集合一字未改（800 ms 轮询接口不能被拖重）
    r = client.get("/api/v1/devices")
    row = next(d for d in r.json()["devices"] if d["device_id"] == DEV)
    assert set(row) == {"device_id", "uploads", "photos", "last_seen",
                        "pending_tasks", "periodic_paused"}, row
    print("[PASS] /devices 字段集合保持原样：提醒明细只走 /reminders/*")
    checks += 1

    # 18) 反馈记录过滤与分页边界
    all_fb = fb_list(limit=200)
    assert all_fb["total"] == all_fb["count"], all_fb
    assert fb_list(action="ignore")["total"] >= 2
    assert all(f["action"] == "ignore" for f in fb_list(action="ignore")["feedback"])
    assert client.get("/api/v1/reminders/feedback",
                      params={"device_id": DEV, "action": "nope"}).status_code == 400
    assert fb_list(limit=1)["count"] == 1
    assert all(f["action_cn"] and f["created_at_str"] for f in all_fb["feedback"])
    print("[PASS] 反馈记录可按动作过滤、limit 有边界，未知动作 400")
    checks += 1

    print("\n全部通过：%d 项断言" % checks)


def prefs_of(dev):
    conn = main._connect()
    try:
        return main._reminder_prefs(conn, dev)
    finally:
        conn.close()


def ctx(dev=DEV):
    r = client.get("/api/v1/context", params={"device_id": dev})
    assert r.status_code == 200, r.text
    body = r.json()
    return body, {d["source"]: d for d in body["derived"]}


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