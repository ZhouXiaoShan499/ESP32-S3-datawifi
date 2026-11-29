# -*- coding: utf-8 -*-
"""交互上下文工具（第 11 周）—— 回答「为什么没有数据 / 现在什么情况」。

与 query_latest / query_health 的区别：那两个报**一个数**（最新一批、总批次数），
这个报**一份可解释的上下文**：六个源各自的状态、凭什么这么判（证据 id + 规则号）、
哪些还缺证据需要人确认、哪两条证据互相矛盾。

解释口径只有一份：直接调用 main._device_context()，与 GET /api/v1/context
和页面共用同一份组装结果，不在工具里另写一套说辞。
"""
from typing import Dict, Any

from .base import BaseTool, ToolResult, ToolResultStatus, make_evidence


class QueryContextTool(BaseTool):
    name = "query_context"
    description = "按多源证据解释设备当前状况，并列出待确认信息与证据冲突"

    def validate_params(self, params: Dict[str, Any]) -> tuple:
        did = params.get("device_id", "").strip() if params.get("device_id") else ""
        if not did:
            return False, "需要 device_id 才能组织上下文（请先说明是哪台设备）"
        if not self.check_permission(did):
            return False, f"设备 {did} 不在授权范围内"
        return True, None

    def execute(self, params: Dict[str, Any]) -> ToolResult:
        from .. import _import_main
        main = _import_main()
        did = params["device_id"].strip()
        conn = main._connect()
        try:
            ctx = main._device_context(conn, did)
        finally:
            conn.close()

        if not ctx["raw"]:
            return ToolResult(
                status=ToolResultStatus.NOT_FOUND,
                data={"device_id": did, "rule_version": ctx["rule_version"],
                      "pending": ctx["pending"]},
                evidence=make_evidence(device_id=did, rule_version=ctx["rule_version"]),
                message=(f"设备 {did} 还没有任何证据，六个源都是「未尝试」。"
                         "未尝试不等于失败：可能没启用，也可能一次都没成功过。"
                         "要不要先建一个采集任务试一次？"),
            )

        lines = [ctx["reply"]]
        lines.append(f"（规则版本 {ctx['rule_version']}，"
                     f"证据 {len(ctx['raw'])} 条，"
                     f"待确认 {len(ctx['pending'])} 条，"
                     f"冲突 {len(ctx['conflicts'])} 条）")
        return ToolResult(
            status=ToolResultStatus.SUCCESS,
            data={
                "device_id": did,
                "rule_version": ctx["rule_version"],
                "states": {d["source"]: d["state"] for d in ctx["derived"]},
                "known_facts": ctx["known_facts"],
                "pending": ctx["pending"],
                "conflicts": ctx["conflicts"],
                "explained": ctx["explained"],
                "raw_count": len(ctx["raw"]),
            },
            evidence=make_evidence(
                device_id=did, source="multi",
                received_at=ctx["generated_at"],
                rule_version=ctx["rule_version"],
                evidence_refs=[r["evidence_id"] for r in ctx["raw"]],
            ),
            message="\n".join(lines),
        )