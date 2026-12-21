# -*- coding: utf-8 -*-
"""sensor_evidence 独立自测：不需要 FastAPI / SQLite / torch。

用法：python personal_migration/test_module.py
"""

import os
import sys

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import sensor_evidence as se  # noqa: E402
import replay_csv  # noqa: E402

T = 1766300000.0
assert "sqlite3" not in sys.modules, "模块不得依赖 sqlite3"
assert "fastapi" not in sys.modules, "模块不得依赖 fastapi"

checks = 0


def check(name, cond, detail=""):
    global checks
    if not cond:
        print("[FAIL] %s %s" % (name, detail))
        sys.exit(1)
    checks += 1
    print("[PASS] %s %s" % (name, detail))


# ---------- 1. 原观测时间口径 observation_clock ----------
check("clock.trusted_device",
      se.observation_clock((T - 10) * 1000, T) == (T - 10, "device"))
check("clock.future_within_tol_clamped_to_recv",
      se.observation_clock((T + 3) * 1000, T) == (T, "device"))
check("clock.future_beyond_tol_falls_back",
      se.observation_clock((T + 6) * 1000, T) == (T, "server"))
check("clock.unsynced_below_sane_falls_back",
      se.observation_clock(12345, T) == (T, "server"))
check("clock.none_ts_falls_back", se.observation_clock(None, T) == (T, "server"))
check("clock.bad_ts_falls_back", se.observation_clock("not-a-number", T) == (T, "server"))
check("clock.none_recv", se.observation_clock((T - 10) * 1000, None) == (None, "server"))
custom = se.observation_clock((T + 8) * 1000, T, clock_skew_tol_s=10.0)
check("clock.custom_skew_tol", custom == (T, "device"))

# ---------- 2. 补传标记 backfill_meta ----------
m = se.backfill_meta((T - 40) * 1000, T)
check("backfill.40s", m["time_basis"] == "device" and m["origin_at"] == T - 40
      and m["backfill_s"] == 40.0 and m["backfilled"] is True
      and m["late_for_task"] is False, str(m))
m = se.backfill_meta((T - 15) * 1000, T)
check("backfill.threshold_strict_gt", m["backfill_s"] == 15.0 and m["backfilled"] is False)
m = se.backfill_meta((T - 10) * 1000, T, backfill_flag_s=5.0)
check("backfill.custom_flag", m["backfilled"] is True)
m = se.backfill_meta((T - 10) * 1000, T, late_for_task=True)
check("backfill.not_backfilled_10s", m["backfill_s"] == 10.0
      and m["backfilled"] is False and m["late_for_task"] is True)
m = se.backfill_meta(500, T)
check("backfill.unsynced_server_basis", m["time_basis"] == "server"
      and m["origin_at"] == T and m["backfill_s"] is None and m["backfilled"] is False
      and m["time_basis_cn"] == "按服务端接收时刻", str(m))

# ---------- 3. msg_id 校验 ----------
check("msg_id.valid", se.parse_msg_id("up-0001_abc") == (True, "up-0001_abc"))
check("msg_id.strip", se.parse_msg_id("  abc123  ") == (True, "abc123"))
check("msg_id.empty_none", se.parse_msg_id(None) == (True, None)
      and se.parse_msg_id("   ") == (True, None))
check("msg_id.too_short", se.parse_msg_id("abc")[0] is False)
check("msg_id.bad_chars", se.parse_msg_id("bad id!")[0] is False)
check("msg_id.unicode_rejected", se.parse_msg_id("中文消息一")[0] is False)
check("msg_id.too_long", se.parse_msg_id("a" * 65)[0] is False
      and se.parse_msg_id("a" * 64) == (True, "a" * 64))
check("msg_id.non_str", se.parse_msg_id(123456)[0] is False)

# ---------- 4. 五态判据 source_state ----------
ss = se.source_state
check("state.never", ss(None, None, 90, T) == "never")
check("state.ok", ss(T - 10, None, 90, T) == "ok")
check("state.edge_equal_ttl_is_ok", ss(T - 90, None, 90, T) == "ok")
check("state.stale", ss(T - 91, None, 90, T) == "stale")
check("state.failed_only", ss(None, T - 5, 90, T) == "failed")
check("state.fail_same_second_beats_ok", ss(T - 10, T - 10, 90, T) == "failed")
check("state.fail_older_than_ok", ss(T - 10, T - 30, 90, T) == "ok")
check("state.fail_newer_than_ok", ss(T - 30, T - 10, 90, T) == "failed")
check("state.no_fix_within_hold", ss(T - 60, None, 300, T, T - 40, 300) == "no_fix")
check("state.no_fix_beyond_hold_is_stale", ss(T - 60, None, 300, T + 400, T - 40, 300) == "stale")
check("state.no_fix_older_than_ok", ss(T - 10, None, 300, T, T - 30, 300) == "ok")
check("state.fail_same_second_beats_no_fix", ss(None, T - 10, 300, T, T - 10, 300) == "failed")
check("state.fail_older_than_no_fix", ss(None, T - 30, 300, T, T - 10, 300) == "no_fix")
check("state.no_fix_without_hold_is_stale", ss(None, None, 300, T, T - 10, None) == "stale")

# ---------- 5. SourceHistory（原观测时间 + 乱序） ----------
h = se.SourceHistory(device_id="d1")
h.add("network", "ok", ts_ms=(T - 10) * 1000, received_at=T - 10)
res = h.add("network", "fail", ts_ms=(T - 30) * 1000, received_at=T)
check("history.old_fail_keeps_ok", h.state("network", T)["state"] == "ok"
      and h.state("network", T)["last_ok_at"] == T - 10
      and h.state("network", T)["last_fail_at"] == T - 30, str(h.state("network", T)))
check("history.old_fail_backfill_basis",
      res["observation_time"] == T - 30 and res["time_basis"] == "device")
h.add("network", "fail", ts_ms=12345, received_at=T + 1)
check("history.unsynced_fail_is_newer", h.state("network", T + 1)["state"] == "failed")
h.add("position", "no_fix", ts_ms=(T - 40) * 1000, received_at=T - 40)
check("history.position_no_fix", h.state("position", T)["state"] == "no_fix")
check("history.position_no_fix_expires", h.state("position", T + 400)["state"] == "stale")
h.add("clock", "ok", ts_ms=(T - 400) * 1000, received_at=T - 400)
check("history.clock_stale", h.state("clock", T)["state"] == "stale")
try:
    h.add("imu", "bogus", ts_ms=(T - 1) * 1000, received_at=T)
    check("history.bad_outcome_raises", False)
except ValueError:
    check("history.bad_outcome_raises", True)
try:
    h.state("nope", T)
    check("history.unknown_source_raises", False)
except KeyError:
    check("history.unknown_source_raises", True)

# ---------- 6. MessageLedger（msg_id 幂等 + 补传标记） ----------
led = se.MessageLedger(backfill_flag_s=15.0)
r1 = led.accept("d1", "msg-000001", {"v": 1}, received_at=T, ts_ms=(T - 40) * 1000)
check("ledger.accept_new", r1["accepted"] is True and r1["duplicate"] is False
      and r1["record"]["id"] == 1 and len(led) == 1)
check("ledger.backfill_meta", r1["record"]["backfill"]["backfill_s"] == 40.0
      and r1["record"]["backfill"]["backfilled"] is True)
r2 = led.accept("d1", "msg-000001", {"v": 999}, received_at=T + 5)
check("ledger.duplicate_same_device", r2["accepted"] is True and r2["duplicate"] is True
      and r2["idempotent"] is True and r2["record"]["id"] == 1
      and r2["record"]["payload"] == {"v": 1} and len(led) == 1)
r3 = led.accept("d2", "msg-000001", {"v": 2}, received_at=T + 6)
check("ledger.same_msg_other_device_isolated", r3["duplicate"] is False
      and r3["record"]["id"] == 2 and len(led) == 2)
r4 = led.accept("d1", None, {"v": 3}, received_at=T + 7)
r5 = led.accept("d1", None, {"v": 4}, received_at=T + 8)
check("ledger.none_msg_id_not_deduped", r4["record"]["id"] == 3
      and r5["record"]["id"] == 4 and r5["duplicate"] is False and len(led) == 4)
r6 = led.accept("d1", "bad id!", {"v": 5}, received_at=T + 9)
check("ledger.invalid_rejected", r6["accepted"] is False and "msg_id" in r6["error"]
      and len(led) == 4)
r7 = led.accept("d1", "msg-late-01", {"v": 6}, received_at=T + 10,
                ts_ms=(T - 10) * 1000, late_for_task=True)
check("ledger.late_flag", r7["record"]["late_for_task"] is True
      and r7["record"]["backfill"]["late_for_task"] is True
      and r7["record"]["backfill"]["backfill_s"] == 20.0
      and r7["record"]["backfill"]["backfilled"] is True)
led2 = se.MessageLedger(backfill_flag_s=5.0)
r8 = led2.accept("d1", "msg-custom-1", {}, received_at=T, ts_ms=(T - 10) * 1000)
check("ledger.custom_flag", r8["record"]["backfill"]["backfilled"] is True)

# ---------- 7. CSV 时间序列回放（替代输入） ----------
rep = replay_csv.replay(os.path.join(_HERE, "sample_stream.csv"))
check("replay.counts", rep["rows"] == 12 and rep["accepted_rows"] == 11
      and rep["new_records"] == 10 and rep["duplicates"] == 1
      and rep["rejected"] == 1 and rep["backfilled"] == 1
      and rep["late_for_task"] == 0, str({k: rep[k] for k in (
          "rows", "accepted_rows", "new_records", "duplicates", "rejected",
          "backfilled", "late_for_task")}))
dec = {d["seq"]: d for d in rep["decisions"]}
check("replay.seq5_duplicate", dec[5]["duplicate"] is True)
check("replay.seq6_backfilled", dec[6]["backfilled"] is True
      and dec[6]["backfill_s"] == 70.0 and dec[6]["time_basis"] == "device"
      and dec[6]["origin_at"] == T - 130)
check("replay.seq9_server_basis", dec[9]["time_basis"] == "server"
      and dec[9]["origin_at"] == T - 15 and dec[9]["backfill_s"] is None
      and dec[9]["backfilled"] is False)
check("replay.seq11_rejected", dec[11]["rejected"] is True and dec[11]["accepted"] is False)
check("replay.seq12_cross_device", dec[12]["accepted"] is True and dec[12]["duplicate"] is False)

st1 = {k: v["state"] for k, v in rep["states"]["demo-dev-01"].items()}
expect1 = {"imu": "ok", "camera": "failed", "live": "never", "voice": "ok",
           "network": "ok", "clock": "stale", "position": "no_fix"}
check("replay.states_dev1", st1 == expect1, str(st1))
check("replay.states_dev1_detail_network",
      rep["states"]["demo-dev-01"]["network"]["last_ok_at"] == T - 100
      and rep["states"]["demo-dev-01"]["network"]["last_fail_at"] == T - 130)
st2 = {k: v["state"] for k, v in rep["states"]["demo-dev-02"].items()}
expect2 = {"imu": "never", "camera": "never", "live": "never", "voice": "never",
           "network": "ok", "clock": "never", "position": "never"}
check("replay.states_dev2", st2 == expect2, str(st2))
rep2 = replay_csv.replay(os.path.join(_HERE, "sample_stream.csv"), now=T + 400)
check("replay.custom_now_position_expires",
      rep2["states"]["demo-dev-01"]["position"]["state"] == "stale"
      and rep2["states"]["demo-dev-01"]["clock"]["state"] == "stale")

print("")
print("全部通过：%d 项断言（sensor_evidence 独立自测，无 FastAPI / SQLite 依赖）" % checks)
