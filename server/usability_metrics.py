# -*- coding: utf-8 -*-
"""第 16 周：同伴测试指标计算（只读真实 CSV，缺文件/0 样本一律报错，不造假）。

用法：
  python server/usability_metrics.py
  python server/usability_metrics.py --csv docs/usability/round2/sessions.csv --json
  python server/usability_metrics.py --csv docs/usability/round2/sessions.csv \
      --report docs/usability_week16_report.md --allow-empty

指标口径见 docs/usability_week16_protocol.md 第六节：
  完成率、首次尝试成功率、等待中位数、状态理解正确率、误触发次数/率、
  恢复成功率（仅场景 4），比例类指标带 n 与 95% Wilson 区间。
"""

import argparse
import csv
import datetime
import json
import math
import os
import sys

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
DEFAULT_CSV = os.path.join(_ROOT, "docs", "usability", "round2", "sessions.csv")
DEFAULT_REPORT = os.path.join(_ROOT, "docs", "usability_week16_report.md")

SCENARIOS = (
    "查看状态",
    "按需采集",
    "拍照并回应询问",
    "断网操作与恢复补传",
    "改提醒偏好并恢复默认",
)
RECOVERY_SCENARIO = "断网操作与恢复补传"

REQUIRED_COLUMNS = (
    "participant_id",
    "scenario",
    "attempt",
    "success",
    "wait_s",
    "state_understood",
    "false_trigger",
    "recovery_success",
)
OPTIONAL_COLUMNS = ("evidence_request_id", "evidence_log", "notes")
ALL_COLUMNS = REQUIRED_COLUMNS + OPTIONAL_COLUMNS

Z_95 = 1.959963984540054

# 第 9 周基线来自 docs/midterm_full_task_test.md：自动化脚本 + 模拟设备，非人类参与者样本。
BASELINE_WEEK9 = {
    "source": "docs/midterm_full_task_test.md",
    "is_user_sample": False,
    "participants": 0,
    "what": "自动化脚本 e2e_full_task.py + 模拟设备 esp32s3-eye-midterm",
    "assertions_pass": 35,
    "assertions_total": 35,
    "http_roundtrips": 53,
    "stages": 12,
    "failures": 4,
    "failure_note": "4 项均为测试脚本与契约理解不一致导致（非界面问题），已修正测试口径",
    "timing_note": "首张照片 4267 ms 冷加载，后续 195 ms / 118 ms；Agent 关键词回退 2063 ms 返回 success",
}


class MetricsError(Exception):
    pass


def _parse_bool(value, field, line_no):
    v = (value or "").strip().lower()
    if v == "true":
        return True
    if v == "false":
        return False
    raise MetricsError("第 %d 行 %s 必须是 true/false，实际=%r" % (line_no, field, value))


def _parse_tribool(value, field, line_no):
    v = (value or "").strip().lower()
    if v == "" or v == "na":
        return None
    if v == "true":
        return True
    if v == "false":
        return False
    raise MetricsError("第 %d 行 %s 必须是 true/false/na，实际=%r" % (line_no, field, value))


def load_sessions(path):
    if not path or not os.path.isfile(path):
        raise MetricsError("CSV 文件不存在：%s（没有真实记录就不能算指标，不会补造数据）" % path)
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        header = [h.strip() for h in (reader.fieldnames or [])]
        missing = [c for c in REQUIRED_COLUMNS if c not in header]
        if missing:
            raise MetricsError("CSV 缺少必需列：%s（当前表头=%s）" % (", ".join(missing), header))
        rows = []
        errors = []
        for idx, raw in enumerate(reader, start=2):
            row = {k.strip(): (v or "").strip() for k, v in raw.items() if k is not None}
            if not any(row.values()):
                continue
            try:
                pid = row.get("participant_id", "")
                if not pid:
                    raise MetricsError("第 %d 行 participant_id 为空" % idx)
                scenario = row.get("scenario", "")
                if scenario not in SCENARIOS:
                    raise MetricsError("第 %d 行 scenario 必须是约定 5 个场景之一，实际=%r" % (idx, scenario))
                try:
                    attempt = int(row.get("attempt", ""))
                except ValueError:
                    raise MetricsError("第 %d 行 attempt 必须是正整数，实际=%r" % (idx, row.get("attempt")))
                if attempt < 1:
                    raise MetricsError("第 %d 行 attempt 必须 >= 1" % idx)
                try:
                    wait_s = float(row.get("wait_s", ""))
                except ValueError:
                    raise MetricsError("第 %d 行 wait_s 必须是数字，实际=%r" % (idx, row.get("wait_s")))
                if not math.isfinite(wait_s) or wait_s < 0:
                    raise MetricsError("第 %d 行 wait_s 必须是非负有限数，实际=%r" % (idx, row.get("wait_s")))
                success = _parse_bool(row.get("success"), "success", idx)
                state_understood = _parse_tribool(row.get("state_understood"), "state_understood", idx)
                false_trigger = _parse_bool(row.get("false_trigger"), "false_trigger", idx)
                recovery = _parse_tribool(row.get("recovery_success"), "recovery_success", idx)
                if scenario == RECOVERY_SCENARIO and recovery is None:
                    raise MetricsError("第 %d 行场景「%s」的 recovery_success 必须是 true/false" % (idx, RECOVERY_SCENARIO))
                if scenario != RECOVERY_SCENARIO and recovery is not None:
                    raise MetricsError("第 %d 行场景「%s」不适用 recovery_success，应为 na" % (idx, scenario))
                rows.append({
                    "line": idx,
                    "participant_id": pid,
                    "scenario": scenario,
                    "attempt": attempt,
                    "success": success,
                    "wait_s": wait_s,
                    "state_understood": state_understood,
                    "false_trigger": false_trigger,
                    "recovery_success": recovery,
                    "evidence_request_id": row.get("evidence_request_id", ""),
                    "evidence_log": row.get("evidence_log", ""),
                    "notes": row.get("notes", ""),
                })
            except MetricsError as exc:
                errors.append(str(exc))
        if errors:
            raise MetricsError("CSV 校验失败（%d 处）：\n  - %s" % (len(errors), "\n  - ".join(errors)))
    return header, rows


def wilson(k, n, z=Z_95):
    """95% Wilson 区间；n=0 返回 (None, None)，不做任何填补。"""
    if n <= 0:
        return None, None
    p = k / n
    denom = 1.0 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = (z / denom) * math.sqrt(p * (1.0 - p) / n + z * z / (4.0 * n * n))
    return max(0.0, center - half), min(1.0, center + half)


def _rate(k, n):
    if n <= 0:
        return {"n": 0, "count": 0, "value": None, "wilson_low": None, "wilson_high": None, "ci": "无样本"}
    lo, hi = wilson(k, n)
    return {
        "n": n,
        "count": k,
        "value": round(k / n, 4),
        "wilson_low": round(lo, 4),
        "wilson_high": round(hi, 4),
        "ci": "[%.3f, %.3f]" % (lo, hi),
    }


def _median(values):
    if not values:
        return None
    s = sorted(values)
    m = len(s)
    mid = m // 2
    if m % 2 == 1:
        return s[mid]
    return (s[mid - 1] + s[mid]) / 2.0


def compute_metrics(rows):
    n_rows = len(rows)
    participants = sorted({r["participant_id"] for r in rows})

    completed = sum(1 for r in rows if r["success"])
    completion_rate = _rate(completed, n_rows)

    first_attempts = {}
    for r in rows:
        key = (r["participant_id"], r["scenario"])
        cur = first_attempts.get(key)
        if cur is None or r["attempt"] < cur["attempt"]:
            first_attempts[key] = r
    first_total = len(first_attempts)
    first_success = sum(1 for r in first_attempts.values() if r["success"])
    first_try_success = _rate(first_success, first_total)

    waits = [r["wait_s"] for r in rows]
    median_wait = {
        "n": len(waits),
        "value": (round(_median(waits), 2) if waits else None),
        "unit": "s",
    }

    understood_rows = [r for r in rows if r["state_understood"] is not None]
    understood_ok = sum(1 for r in understood_rows if r["state_understood"])
    state_accuracy = _rate(understood_ok, len(understood_rows))

    misfire_count = sum(1 for r in rows if r["false_trigger"])
    misfire_rate = _rate(misfire_count, n_rows)

    recovery_rows = [r for r in rows
                     if r["scenario"] == RECOVERY_SCENARIO and r["recovery_success"] is not None]
    recovery_ok = sum(1 for r in recovery_rows if r["recovery_success"])
    recovery_rate = _rate(recovery_ok, len(recovery_rows))
    recovery_rate["scenario_rows"] = sum(1 for r in rows if r["scenario"] == RECOVERY_SCENARIO)

    per_scenario = {}
    for sc in SCENARIOS:
        sc_rows = [r for r in rows if r["scenario"] == sc]
        if not sc_rows:
            per_scenario[sc] = {"rows": 0, "participants": [], "success_rate": None, "median_wait_s": None}
            continue
        sc_pids = sorted({r["participant_id"] for r in sc_rows})
        ok = sum(1 for r in sc_rows if r["success"])
        per_scenario[sc] = {
            "rows": len(sc_rows),
            "participants": sc_pids,
            "success_rate": round(ok / len(sc_rows), 4),
            "median_wait_s": round(_median([r["wait_s"] for r in sc_rows]), 2),
        }

    return {
        "csv_rows": n_rows,
        "participants": participants,
        "participant_count": len(participants),
        "completion_rate": completion_rate,
        "first_try_success": first_try_success,
        "median_wait_s": median_wait,
        "state_understood_accuracy": state_accuracy,
        "false_trigger_count": misfire_count,
        "false_trigger_rate": misfire_rate,
        "recovery_success_rate": recovery_rate,
        "per_scenario": per_scenario,
        "notes_rows": [{"participant_id": r["participant_id"], "scenario": r["scenario"],
                        "attempt": r["attempt"], "notes": r["notes"]}
                       for r in rows if r["notes"]],
    }


def _fmt_rate_cell(rate):
    if rate["n"] == 0:
        return "n=0（无样本）"
    return "%d/%d = %.1f%%（95%% CI %s，n=%d）" % (
        rate["count"], rate["n"], rate["value"] * 100.0, rate["ci"], rate["n"])


def _metric_rows(result):
    return [
        ("完成率", _fmt_rate_cell(result["completion_rate"])),
        ("首次尝试成功率", _fmt_rate_cell(result["first_try_success"])),
        ("等待中位数（秒）", ("%.2f（n=%d）" % (result["median_wait_s"]["value"], result["median_wait_s"]["n"]))
         if result["median_wait_s"]["value"] is not None else "n=0（无样本）"),
        ("状态理解正确率", _fmt_rate_cell(result["state_understood_accuracy"])),
        ("误触发", "%d 次；发生率 %s" % (result["false_trigger_count"],
                                        _fmt_rate_cell(result["false_trigger_rate"]))),
        ("恢复成功率（场景 4）", _fmt_rate_cell(result["recovery_success_rate"])
         + ("；场景 4 行数=%d" % result["recovery_success_rate"]["scenario_rows"])),
    ]


def render_metrics_markdown(result):
    lines = []
    lines.append("| 指标 | 结果（分母 / 比例 / 95% Wilson 区间 / n） |")
    lines.append("|---|---|")
    for name, cell in _metric_rows(result):
        lines.append("| %s | %s |" % (name, cell))
    lines.append("")
    lines.append("分场景：")
    lines.append("")
    lines.append("| 场景 | 行数 | 参与者 | 成功率 | 等待中位数(s) |")
    lines.append("|---|---|---|---|---|")
    for sc in SCENARIOS:
        item = result["per_scenario"][sc]
        if item["rows"] == 0:
            lines.append("| %s | 0 | — | 无样本 | — |" % sc)
        else:
            lines.append("| %s | %d | %s | %.1f%% | %.2f |" % (
                sc, item["rows"], ",".join(item["participants"]),
                item["success_rate"] * 100.0, item["median_wait_s"]))
    return "\n".join(lines)


ENGINEERING_ISSUES = [
    {
        "id": "E1",
        "issue": "超时任务后到的上传被误判为实时完成（任务仍停在 submitted，未先做惰性超时）",
        "evidence": "server/test_faults.py F08 复现；store_upload/_store_photo_row 入库前无 _expire_stale_tasks",
        "evidence_request_id": "faults-f08-*",
        "suggestion": "入库 BEGIN IMMEDIATE 后先 _expire_stale_tasks，再判定 late_for_task；已修复并回归",
        "status": "已修复",
        "priority": "高",
    },
    {
        "id": "E2",
        "issue": "已取消任务的迟到照片会伪造一个「已完成」的拍照会话（capture_sessions 被写入）",
        "evidence": "server/main.py upload_photo 无条件调用 mark_photo_uploaded；test_faults F08 校验",
        "evidence_request_id": "faults-f08-photo",
        "suggestion": "late 照片只归档为历史数据，mark_photo_uploaded 传 None；已修复并回归",
        "status": "已修复",
        "priority": "中",
    },
    {
        "id": "E3",
        "issue": "同伴测试样本 2 位参与者（P01、P02，10 条场景记录，n=2）：只够做描述与排坑，不可外推到总体用户",
        "evidence": "docs/usability/round2/sessions.csv（P01 5 行 + P02 5 行）；docs/usability/round2/obs_P01.md、obs_P02.md；脚本对 0 样本仍按契约拒算（exit 3）",
        "evidence_request_id": "P01,P02",
        "suggestion": "继续按 protocol 招募更多 ≥18 岁自愿同伴补样（建议累计 n≥3–5），补测后重跑 usability_metrics.py --report",
        "status": "已采集 n=2（待扩样）",
        "priority": "中",
    },
    {
        "id": "E4",
        "issue": "断网期间在页面提交按需采集：任务停在「已提交」后「超时」，页面只写「等待板端每 3 s 轮询领取」，未提示设备离线无法下发、恢复后不补执行、任务命令不进 outbox（P01 暴露，12-31 已修复）",
        "evidence": "P01 场景 4（obs_P01.md）：task 11a19ba5f5944d979f52f2b6156fc70b capture timeout（07:54:21 创建→07:55:21），success=false；修复后 P02 复测（obs_P02.md）：task 5d313501d8ba41f4a3（submit_link=offline/injected，08:25:52→08:26:53 超时），页面示「已提交·设备离线」→「超时·未下发」并说明下发失败/不补执行/观测级补传，success=true",
        "evidence_request_id": "11a19ba5f5944d979f52f2b6156fc70b;5d313501d8ba41f4a3",
        "suggestion": "已修复：任务创建时持久化链路快照 submit_link_state/source/at，任务接口返回 dispatch（创建快照 / 当前链路 / never_dispatched / expired_without_dispatch）；页面任务卡按 offline/unknown/online 动态提示，超时区分「超时·未下发」与「超时·已领取未完成」，并明确任务命令不入 outbox、观测级补传不改变任务状态（server/main.py、server/static/app.js、index.html）。P02 复测可读且复述准确",
        "status": "已修复（P02 复测通过）",
        "priority": "高",
    },
    {
        "id": "E5",
        "issue": "断网持久化（注入 1800 s、队列上限 64）下板端自报丢弃 109 条（dropped）；页面已注明该计数为板端自报、服务端无法独立复核",
        "evidence": "P01 场景 4：/api/v1/sync/status outbox pending=0 flushed=65 dropped=109 queue_limit=64 spool_available=true；obs_P01.md",
        "evidence_request_id": "ob-0be59597f9e75ae2",
        "suggestion": "页面在 outbox 丢弃计数 >0 时给出「容量不足导致丢弃」说明与容量建议；固件 dropped 定义写入文档",
        "status": "待评估",
        "priority": "中",
    },
    {
        "id": "E6",
        "issue": "首屏遗留上一轮「超时·未下发」红色告警（12-30 07:55 的旧任务），新参与者需自行判断与本轮无关，容易误以为当前操作出错",
        "evidence": "P02 场景 2 观察（obs_P02.md）：页面唯一红色提示为 2026-12-30 07:55:21 旧任务超时；task 11a19ba5f5944d979f52f2b6156fc70b",
        "evidence_request_id": "11a19ba5f5944d979f52f2b6156fc70b",
        "suggestion": "任务卡/历史表按时间衰减或默认折叠超过 N 小时的旧终态任务，首屏仅突出当前会话或近 1 小时内的异常",
        "status": "待评估",
        "priority": "低",
    },
]


def render_report(result, csv_path, zero_sample):
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    rel_csv = os.path.relpath(csv_path, _ROOT).replace("\\", "/") if csv_path else ""
    lines = []
    lines.append("# 第 16 周：任务与运行数据检验体验报告")
    lines.append("")
    lines.append("> 生成时间：%s　生成脚本：`server/usability_metrics.py`" % now)
    lines.append("> 输入：`%s`（%d 行有效记录，%d 位匿名参与者）"
                 % (rel_csv, result["csv_rows"], result["participant_count"]))
    lines.append("> 方案与口径：`docs/usability_week16_protocol.md`")
    lines.append("")
    lines.append("## 一、诚实声明（样本状态）")
    lines.append("")
    if zero_sample:
        lines.append("- **本轮（第 16 周）尚无真实同伴测试数据**：`docs/usability/round2/sessions.csv` 只有表头、0 条数据行。")
        lines.append("- 按协议与脚本契约，**0 样本时不计算任何比率、不生成假指标**；下文第 2 轮各指标均为「n=0（无样本）」。")
        lines.append("- 待按 `docs/usability_week16_protocol.md` 完成自愿成年同伴测试后，填入真实记录并重跑：")
        lines.append("  `python server/usability_metrics.py --csv docs/usability/round2/sessions.csv --report docs/usability_week16_report.md`")
    else:
        lines.append("- 本轮数据来自真实同伴测试记录（`%s`），共 %d 行、%d 位参与者（%s）。"
                     % (rel_csv, result["csv_rows"], result["participant_count"],
                        ", ".join(result["participants"])))
        lines.append("- 数据来自参与者当场操作与观察者整理（`docs/usability/round2/obs_P*.md`），证据按 `evidence_request_id` 与服务端记录核对；未补造、未复制他人数据。")
        lines.append("- 样本量小，只用于改进本界面与流程，**不可外推到总体用户**。")
    lines.append("")
    lines.append("## 二、两轮对比")
    lines.append("")
    lines.append("| 轮次 | 性质 | 参与者 / 样本 | 覆盖 | 关键结果 | 能否算用户指标 |")
    lines.append("|---|---|---|---|---|---|")
    b = BASELINE_WEEK9
    lines.append("| 第 1 轮（第 9 周基线，`%s`） | **非用户样本**：%s | n=0 人类参与者 | %d 阶段 / %d 次 HTTP 往返 / %d 项断言 | 断言 %d/%d 通过；%s；耗时：%s | 否（自动化功能验证，仅作工程对照背景） |"
                 % (b["source"], b["what"], b["stages"], b["http_roundtrips"],
                    b["assertions_total"], b["assertions_pass"], b["assertions_total"],
                    b["failure_note"], b["timing_note"]))
    if zero_sample:
        lines.append("| 第 2 轮（第 16 周，本轮） | 同伴测试（真实用户） | 0 行 / 0 位参与者（**待测**） | 5 个场景方案已定，模板与脚本已就绪 | 未采数据，不计算 | 待测 |")
    else:
        lines.append("| 第 2 轮（第 16 周，本轮） | 同伴测试（真实用户） | %d 行 / %d 位参与者 | 5 个场景（含断网恢复） | 见第三节 | 是（n 小，仅描述） |"
                     % (result["csv_rows"], result["participant_count"]))
    lines.append("")
    lines.append("说明：第 9 周基线来自 `docs/midterm_full_task_test.md`，是自动化脚本 + 模拟设备，**不是用户样本**，不进入任何用户指标分母。")
    lines.append("")
    lines.append("## 三、第 2 轮指标结果（当前 CSV 实际计算）")
    lines.append("")
    if zero_sample:
        lines.append("> 当前 `sessions.csv` 仅表头，脚本按契约拒绝计算并提示「0 条真实样本」，以下表格只反映 n=0 的诚实状态：")
        lines.append("")
    lines.append(render_metrics_markdown(result))
    lines.append("")
    lines.append("## 四、指标计算过程")
    lines.append("")
    lines.append("| 指标 | 定义与公式 | 分母 | 95% 区间 |")
    lines.append("|---|---|---|---|")
    lines.append("| 完成率 | Σ(success=true) / 总行数 | 全部尝试行 | Wilson 区间 |")
    lines.append("| 首次尝试成功率 | 每个 (participant_id, scenario) 取 attempt 最小的行，success=true 的行数 / 该组数 | 参与者×场景 | Wilson 区间 |")
    lines.append("| 等待中位数 | 所有行 wait_s 排序后的中位数（偶数取中间两数均值） | 全部尝试行 | 描述统计，不给区间 |")
    lines.append("| 状态理解正确率 | state_understood=true 的行数 / state_understood∈{true,false} 的行数（na 不计） | 有效判定行 | Wilson 区间 |")
    lines.append("| 误触发 | false_trigger=true 的行数，及占全部尝试行的比例 | 全部尝试行 | 计数 + Wilson 区间 |")
    lines.append("| 恢复成功率 | 场景「断网操作与恢复补传」中 recovery_success=true 的行数 / 场景 4 中 recovery_success∈{true,false} 的行数 | 场景 4 有效判定行 | Wilson 区间 |")
    lines.append("")
    lines.append("Wilson 95% 区间公式（z=1.959963984540054，n 为该指标分母）：")
    lines.append("")
    lines.append("```")
    lines.append("center = (p + z^2/(2n)) / (1 + z^2/n)")
    lines.append("half   = z/(1 + z^2/n) * sqrt( p(1-p)/n + z^2/(4n^2) )")
    lines.append("low, high = clamp(center - half, 0, 1), clamp(center + half, 0, 1)")
    lines.append("```")
    lines.append("")
    if zero_sample:
        lines.append("- 本次运行：`sessions.csv` 校验通过（表头完整、0 数据行）→ 样本数=0 → 不计算、不输出比率。")
        lines.append("- 运行脚本输出示例：`ERR 样本数=0：sessions.csv 只有表头，没有真实参与者记录；不计算指标、不生成假数据`（退出码 3；仅 `--report ... --allow-empty` 允许写出本「待测」报告）。")
    else:
        lines.append("- 本次运行：读取 `%s`，校验列/布尔/数值/场景/尝试序号全部通过；逐行统计结果见第三节（JSON 可用 `--json` 获取）。" % rel_csv)
        lines.append("- 口径备注：本轮 `wait_s` 未用秒表计时，除 P02 场景 1 为估算（原始记录无读取起点时间戳）外，均由页面时间戳差值推算（逐行见 `notes` 列）；`success` / `state_understood` / `false_trigger` / `recovery_success` 按 `docs/usability_week16_protocol.md` 第六节口径由观察者记录。")
        lines.append("- 流程偏差与外部条件（如实）：场景 4 的 `offline` 注入为页面故障注入（真闸门，`source=injected`），**非物理断网**；P01 注入由参与者自行点击（协议要求主持人注入）；`esp32s3-eye-0001` 为正式库真设备号（板端固件写死，场景 2/3 需真板领取）；P02 场景 3 测试时本机视觉推理不可用（缺 `torch`），无视觉询问，回应的是「交互上下文」澄清（`success=true` 按「拍照 + 处理页面询问」目标判定）。")
    lines.append("")
    lines.append("## 五、问题—证据—建议表")
    lines.append("")
    lines.append("| 编号 | 问题 | 证据（request_id / 日志 / 测试） | 建议 | 优先级 | 状态 |")
    lines.append("|---|---|---|---|---|---|")
    for it in ENGINEERING_ISSUES:
        lines.append("| %s | %s | %s（%s） | %s | %s | %s |" % (
            it["id"], it["issue"], it["evidence"], it["evidence_request_id"],
            it["suggestion"], it["priority"], it["status"]))
    lines.append("")
    lines.append("> 说明：E1/E2 来自第 15 周确定性故障测试（`server/test_faults.py`，模拟请求）中工程自测暴露并修复的小问题，**不是同伴测试样本**；")
    lines.append("> E4/E5 来自 2026-12-30 同伴测试 P01（`docs/usability/round2/obs_P01.md`）真实暴露的页面提示缺口与 outbox 容量口径；E4 已修复并经 2026-12-31 P02 复测通过（`obs_P02.md`）；E6 来自 P02；")
    lines.append("> 同伴测试暴露的问题须按观察表与 `sessions.csv` 的 `evidence_request_id` 补入本表，并记录修复前后对照。")
    lines.append("")
    lines.append("## 六、小样本 / 不可外推声明")
    lines.append("")
    lines.append("- 第 16 周目标以建方法与留证为主，同伴测试为自愿成年同伴的小样本便利抽样，**不代表总体用户**。")
    lines.append("- 所有比例指标附 n 与 95% Wilson 区间；n 很小时区间很宽，只作改进线索，不作效果定论。")
    lines.append("- 不记录真实位置、人脸、健康判断；无板模拟的恢复场景不得计为板端恢复成功。")
    lines.append("- 任何未实际完成的项目（如无板、无真实断网）在记录与结论中如实标注「待补」。")
    lines.append("")
    lines.append("## 七、复现命令")
    lines.append("")
    lines.append("```bash")
    lines.append("python server/usability_metrics.py --csv docs/usability/round2/sessions.csv")
    lines.append("python server/usability_metrics.py --csv docs/usability/round2/sessions.csv --json")
    lines.append("python server/usability_metrics.py --csv docs/usability/round2/sessions.csv --report docs/usability_week16_report.md")
    lines.append("```")
    lines.append("")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="第 16 周同伴测试指标计算（不造假）")
    ap.add_argument("--csv", default=DEFAULT_CSV, help="sessions.csv 路径")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--report", nargs="?", const=DEFAULT_REPORT, default=None,
                    help="写出 Markdown 报告（默认 docs/usability_week16_report.md）")
    ap.add_argument("--allow-empty", action="store_true",
                    help="允许 0 样本：仅输出 n=0 待测报告，不计算任何比率")
    args = ap.parse_args(argv)

    try:
        header, rows = load_sessions(args.csv)
    except MetricsError as exc:
        print("ERR %s" % exc, file=sys.stderr)
        return 2

    if not rows:
        if not args.allow_empty:
            print("ERR 样本数=0：%s 只有表头，没有真实参与者记录；不计算指标、不生成假数据。"
                  % args.csv, file=sys.stderr)
            return 3
        result = compute_metrics([])
        zero_sample = True
    else:
        result = compute_metrics(rows)
        zero_sample = False

    if zero_sample:
        for key in ("completion_rate", "first_try_success", "state_understood_accuracy",
                    "false_trigger_rate", "recovery_success_rate"):
            assert result[key]["value"] is None, "0 样本不得产生数值指标"
        assert result["median_wait_s"]["value"] is None
        assert result["false_trigger_count"] == 0

    if args.report:
        report_path = args.report
        os.makedirs(os.path.dirname(os.path.abspath(report_path)), exist_ok=True)
        with open(report_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(render_report(result, args.csv, zero_sample))
        print("REPORT_WRITTEN %s（样本行数=%d，%s）"
              % (report_path, result["csv_rows"], "0 样本待测报告" if zero_sample else "真实样本计算"))

    if args.json:
        out = dict(result)
        out["zero_sample"] = zero_sample
        out["baseline_week9"] = BASELINE_WEEK9
        print(json.dumps(out, ensure_ascii=False, indent=2))
    elif not args.report:
        print("样本行数=%d 参与者=%d" % (result["csv_rows"], result["participant_count"]))
        print(render_metrics_markdown(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
