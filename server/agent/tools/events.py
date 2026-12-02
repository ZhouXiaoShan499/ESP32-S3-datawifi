# -*- coding: utf-8 -*-
"""闭环事件查询 / 视觉询问回应工具"""
import re
from typing import Dict, Any
from .base import BaseTool, ToolResult, ToolResultStatus, make_evidence, format_time_ago

# 视觉询问的 request_id 是 uuid4().hex（32 位十六进制）；板端闭环事件同形。
# 这里只做形状校验，存在性由 main 的 events 表判定。
_INQUIRY_RID_RE = re.compile(r"^[0-9A-Fa-f]{32}$")


class QueryEventsTool(BaseTool):
    name = "query_events"
    description = "查询闭环事件列表"

    def validate_params(self, params: Dict[str, Any]) -> tuple:
        did = params.get("device_id", "").strip() if params.get("device_id") else ""
        if did and not self.check_permission(did):
            return False, f"设备 {did} 不在授权范围内"
        try: limit = int(params.get("limit", 20))
        except (TypeError, ValueError): limit = 20
        if limit < 1 or limit > 200:
            return False, "limit 范围 1-200"
        return True, None

    def execute(self, params: Dict[str, Any]) -> ToolResult:
        from .. import _import_main
        main = _import_main()
        conn = main._connect()
        did = params.get("device_id", "").strip() or None
        only_active = params.get("active_only", False)
        try: limit = int(params.get("limit", 20))
        except (TypeError, ValueError): limit = 20
        try:
            main._expire_stale_events(conn, did)
            sql = "SELECT * FROM events WHERE 1=1"
            args = []
            if did:
                sql += " AND device_id=?"
                args.append(did)
            if only_active:
                sql += " AND status IN ('pending','ack')"
            sql += " ORDER BY created_at DESC LIMIT ?"
            args.append(limit)
            rows = conn.execute(sql, args).fetchall()
            conn.commit()
        finally:
            conn.close()
        if not rows:
            return ToolResult(status=ToolResultStatus.NOT_FOUND,
                              message="暂无闭环事件。")
        events = []
        for r in rows:
            ev = dict(r)
            ev["status_cn"] = main.EVENT_STATUS_CN.get(
                ev.get("status"), ev.get("status"))
            ev["ago"] = format_time_ago(ev.get("created_at"))
            events.append(ev)
        evidence = make_evidence(device_id=did, count=len(events))
        lines = [f"共 {len(events)} 个事件:"]
        for e in events[:10]:
            lines.append(
                f"- [{e['status_cn']}] "
                f"{e.get('note','') or '事件'}"
                f" · 设备 {e['device_id']} · {e.get('ago','')}")
        return ToolResult(status=ToolResultStatus.SUCCESS,
                          data={"events": events, "count": len(events)},
                          evidence=evidence, message="\n".join(lines))


class RespondInquiryTool(BaseTool):
    """回应一条视觉主动询问：确认重拍 / 忽略 / 稍后。

    这是「语音 → 视觉询问」的最后一公里：说「确认重拍」必须等价于在网页上
    点那个按钮，而不是再走一条独立的重拍链路。因此副作用全部复用第 12 周的
    反馈状态机（main._reminder_feedback_apply）——confirm 建任务、ignore 收口
    并把冷却翻倍、later 转 ack 并顺延有效期，网页与语音不会各说各话。

    防误触有两条：
      1) NLU 只在上下文里确实有未终态询问时才产出本意图（见 nlu/prompt）；
      2) 工具自己再查一次——参数缺 request_id 时取最新未终态询问，一条都没有
         就直接返回「没有待回应的询问」，绝不新建任何东西。
    """

    name = "respond_inquiry"
    description = "回应视觉主动询问（确认重拍 / 忽略 / 稍后）"
    ACTIONS = ("confirm", "ignore", "later")
    ACTION_CN = {"confirm": "确认并重拍", "ignore": "忽略", "later": "稍后处理"}

    def validate_params(self, params: Dict[str, Any]) -> tuple:
        did = params.get("device_id", "").strip() if params.get("device_id") else ""
        if not did:
            return False, "device_id 是必填参数（可从上下文补齐）"
        if not self.check_permission(did):
            return False, f"设备 {did} 不在授权范围内"
        action = str(params.get("action") or "").strip().lower()
        if action not in self.ACTIONS:
            return False, f"action 必须是 {' / '.join(self.ACTIONS)}"
        rid = str(params.get("request_id") or "").strip()
        if rid and not _INQUIRY_RID_RE.match(rid):
            return False, "request_id 形状不合法（32 位十六进制）"
        return True, None

    def execute(self, params: Dict[str, Any]) -> ToolResult:
        from .. import _import_main
        main = _import_main()
        did = params.get("device_id", "").strip()
        action = str(params.get("action") or "").strip().lower()
        request_id = str(params.get("request_id") or "").strip() or None

        # 缺省取该设备最新未终态询问：用户说「确认」时不会念一串 request_id，
        # 而「最新一条」正是屏幕上 / 网页上他刚看到的那条。
        inquiry = None
        if request_id is None:
            inquiry = main.latest_vision_inquiry(did)
            if inquiry is None:
                return ToolResult(
                    status=ToolResultStatus.NOT_FOUND,
                    message=(f"设备 {did} 当前没有待回应的视觉询问，"
                             "本次没有执行任何操作。"))
            request_id = inquiry["request_id"]

        # by=agent：审计上与网页点击（web）/ 板端按键（device）区分开。
        status_code, payload = main._reminder_feedback_apply(
            did, action, request_id=request_id, by="agent")

        if status_code == 404:
            return ToolResult(
                status=ToolResultStatus.NOT_FOUND,
                error="inquiry_not_found",
                message=(f"没有找到询问 {request_id[:8]}（可能已被清理），"
                         "本次没有执行任何操作。"))
        if status_code == 400:
            return ToolResult(
                status=ToolResultStatus.FAILURE,
                error=payload.get("error") or "invalid",
                message=f"回应失败：{payload.get('error') or '参数不合法'}")
        if status_code == 409:
            # 终态重复回答：按幂等处理，不报错、不重复建任务。
            ev = payload.get("event") or {}
            return ToolResult(
                status=ToolResultStatus.SUCCESS,
                data={"idempotent": True, "inquiry_request_id": request_id,
                      "event": ev},
                message=(f"这条询问已经处理过（{ev.get('status_cn') or '已结束'}），"
                         "本次没有再执行重拍。"))
        if status_code != 200:
            return ToolResult(
                status=ToolResultStatus.FAILURE,
                error=payload.get("error") or f"http_{status_code}",
                message=f"回应失败：{payload.get('error') or '服务端错误'}")

        event = payload.get("event") or {}
        task = payload.get("recapture_task")
        detail = payload.get("detail") or self.ACTION_CN[action]

        if action == "confirm":
            if task:
                message = (f"{detail} 已下发重拍任务 {str(task.get('request_id'))[:8]}"
                           f"（设备 {did}），等待照片回传后自动复核。")
            else:
                # 询问已收口但任务没建成：必须如实说，不能报「已重拍」。
                return ToolResult(
                    status=ToolResultStatus.FAILURE,
                    error=payload.get("recapture_error") or "recapture_failed",
                    data={"inquiry": event, "action": action},
                    message=(f"{detail} 但重拍任务创建失败："
                             f"{payload.get('recapture_error') or '未知原因'}。"))
        elif action == "ignore":
            message = f"{detail} 不会重拍。"
        else:
            message = f"{detail} 这条询问仍保持未收口。"

        return ToolResult(
            status=ToolResultStatus.SUCCESS,
            data={"inquiry": event, "action": action,
                  "action_cn": self.ACTION_CN[action],
                  "recapture_task": task},
            evidence=make_evidence(
                device_id=did, inquiry_request_id=request_id,
                task_request_id=(task or {}).get("request_id")),
            message=message)