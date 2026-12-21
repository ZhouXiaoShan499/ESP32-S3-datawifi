# -*- coding: utf-8 -*-
"""CSV 时间序列回放：把替代输入喂给 sensor_evidence 模块（第 17 周个人迁移场景）。

示例输入在 `personal_migration/sample_stream.csv`，列为：
  seq,device_id,msg_id,source,outcome,ts_ms,received_at,late_for_task,note

用法：
  python personal_migration/replay_csv.py
  python personal_migration/replay_csv.py --csv personal_migration/sample_stream.csv --json
  python personal_migration/replay_csv.py --now 1766300000

输出：逐条消息的处理决定（接收/重复/拒绝、时间依据、补传延迟、是否迟到）
      + 每台设备各源最终五态（按原观测时间口径）。
"""

import argparse
import csv
import json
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

from sensor_evidence import (  # noqa: E402
    BACKFILL_FLAG_S,
    MessageLedger,
    SOURCE_ORDER,
    SourceHistory,
)

DEFAULT_CSV = os.path.join(_HERE, "sample_stream.csv")


def _parse_int(value):
    v = (value or "").strip()
    if v == "":
        return None
    return int(float(v))


def _parse_float(value):
    v = (value or "").strip()
    if v == "":
        return None
    return float(v)


def replay(csv_path, now=None, backfill_flag_s=BACKFILL_FLAG_S):
    ledger = MessageLedger(backfill_flag_s=backfill_flag_s)
    histories = {}
    decisions = []
    max_recv = None
    with open(csv_path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for raw in reader:
            row = {k.strip(): (v or "").strip() for k, v in raw.items() if k is not None}
            if not any(row.values()):
                continue
            seq = int(row["seq"])
            device_id = row["device_id"]
            msg_id = row.get("msg_id", "")
            source = row.get("source", "")
            outcome = row.get("outcome", "")
            ts_ms = _parse_int(row.get("ts_ms"))
            received_at = _parse_float(row.get("received_at"))
            late = (row.get("late_for_task", "").lower() == "true")
            if received_at is not None and (max_recv is None or received_at > max_recv):
                max_recv = received_at

            res = ledger.accept(device_id, msg_id,
                                {"source": source, "outcome": outcome,
                                 "note": row.get("note", "")},
                                received_at, ts_ms=ts_ms, late_for_task=late)
            decision = {
                "seq": seq,
                "device_id": device_id,
                "msg_id": msg_id,
                "source": source,
                "outcome": outcome,
                "accepted": res["accepted"],
                "duplicate": res["duplicate"],
                "rejected": not res["accepted"],
                "error": res.get("error"),
                "note": row.get("note", ""),
            }
            if res["accepted"]:
                bf = res["record"]["backfill"]
                decision.update({
                    "origin_at": bf["origin_at"],
                    "time_basis": bf["time_basis"],
                    "backfill_s": bf["backfill_s"],
                    "backfilled": bf["backfilled"],
                    "late_for_task": bf["late_for_task"],
                })
                if not res["duplicate"] and outcome in ("ok", "fail", "no_fix"):
                    hist = histories.get(device_id)
                    if hist is None:
                        hist = histories[device_id] = SourceHistory(device_id=device_id)
                    hist.add(source, outcome, ts_ms=ts_ms, received_at=received_at)
            decisions.append(decision)

    eval_now = float(now) if now is not None else (max_recv if max_recv is not None else 0.0)
    states = {}
    for device_id in sorted(histories):
        states[device_id] = histories[device_id].states(eval_now, sources=SOURCE_ORDER)
    # 只出现过消息但没有任何源级证据的设备也列出七源（全 never）
    for d in decisions:
        did = d["device_id"]
        if did not in states:
            states[did] = SourceHistory(device_id=did).states(eval_now, sources=SOURCE_ORDER)

    accepted = [d for d in decisions if d["accepted"]]
    return {
        "csv": os.path.basename(csv_path),
        "rows": len(decisions),
        "accepted_rows": len(accepted),
        "new_records": ledger.__len__(),
        "duplicates": sum(1 for d in decisions if d["duplicate"]),
        "rejected": sum(1 for d in decisions if d["rejected"]),
        "backfilled": sum(1 for d in accepted if d.get("backfilled")),
        "late_for_task": sum(1 for d in accepted if d.get("late_for_task")),
        "evaluated_at": eval_now,
        "decisions": decisions,
        "states": states,
    }


def print_report(result):
    print("CSV 回放：%s（%d 行）→ 接收 %d（新记录 %d，重复 %d），拒绝 %d；"
          "补传 %d，迟到留档 %d；评估时刻 now=%.1f"
          % (result["csv"], result["rows"], result["accepted_rows"],
             result["new_records"], result["duplicates"], result["rejected"],
             result["backfilled"], result["late_for_task"], result["evaluated_at"]))
    print("")
    print("逐条决定：")
    print("| seq | device_id | msg_id | source/outcome | 决定 | time_basis | backfill_s | backfilled | late_for_task |")
    print("|---|---|---|---|---|---|---|---|---|")
    for d in result["decisions"]:
        if d["rejected"]:
            decision = "拒绝（%s）" % d["error"]
            print("| %d | %s | %s | %s/%s | %s | — | — | — | — |"
                  % (d["seq"], d["device_id"], d["msg_id"], d["source"], d["outcome"], decision))
        elif d["duplicate"]:
            print("| %d | %s | %s | %s/%s | 重复（幂等，返回首次记录） | %s | %s | %s | %s |"
                  % (d["seq"], d["device_id"], d["msg_id"], d["source"], d["outcome"],
                     d["time_basis"], d["backfill_s"], d["backfilled"], d["late_for_task"]))
        else:
            print("| %d | %s | %s | %s/%s | 接收 | %s | %s | %s | %s |"
                  % (d["seq"], d["device_id"], d["msg_id"], d["source"], d["outcome"],
                     d["time_basis"], d["backfill_s"], d["backfilled"], d["late_for_task"]))
    print("")
    for device_id, sts in result["states"].items():
        print("设备 %s 最终五态（now=%.1f）：" % (device_id, result["evaluated_at"]))
        print("| 源 | 状态 | 中文 | last_ok_at | last_fail_at | last_no_fix_at | age_s |")
        print("|---|---|---|---|---|---|---|")
        for src in SOURCE_ORDER:
            s = sts[src]
            print("| %s | %s | %s | %s | %s | %s | %s |"
                  % (src, s["state"], s["state_cn"], s["last_ok_at"],
                     s["last_fail_at"], s["last_no_fix_at"], s["age_s"]))
        print("")


def main(argv=None):
    ap = argparse.ArgumentParser(description="CSV 时间序列回放 → sensor_evidence")
    ap.add_argument("--csv", default=DEFAULT_CSV)
    ap.add_argument("--now", type=float, default=None,
                    help="评估时刻（epoch s），默认取 CSV 中最大 received_at")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    result = replay(args.csv, now=args.now)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print_report(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
