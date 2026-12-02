# -*- coding: utf-8 -*-
"""拍照工具 —— 创建 camera 任务并等待照片上传。"""
import time
from typing import Dict, Any
from .base import (
    BaseTool, ToolResult, ToolResultStatus, make_evidence,
    cancellation_requested, cancelled_result, mark_device_task_cancelled,
)


class TakePhotoTool(BaseTool):
    name = "take_photo"
    description = "拍摄一张照片"

    def validate_params(self, params: Dict[str, Any]) -> tuple:
        did = params.get("device_id", "").strip() if params.get("device_id") else ""
        if not did:
            return False, "device_id 是必填参数"
        if not self.check_permission(did):
            reason = f"设备 {did} 不在授权范围内"
            # 第 7 周：在工具执行前就被白名单挡下，也要落一条 denied 审计；
            # 否则「被拒绝的拍照尝试」在 Web/Agent 两条路径上只有一条可查。
            try:
                from .. import _import_main
                _import_main().record_agent_denied(did, reason)
            except Exception:
                pass
            return False, reason
        return True, None

    def execute(self, params: Dict[str, Any]) -> ToolResult:
        from .. import _import_main
        from ..config import PHOTO_POLL_TIMEOUT_S, PHOTO_POLL_INTERVAL_S, ALLOWED_DEVICES
        main = _import_main()
        did = params.get("device_id", "").strip()
        agent_request_id = params.get("_agent_request_id", "")
        cancel_event = params.get("_cancel_event")
        if cancellation_requested(params):
            return cancelled_result(agent_request_id)

        # 走 main.create_agent_camera_task：鉴权依据 = AGENT_ALLOWED_DEVICES，
        # 并写 capture_sessions / capture_audit（不再直接 INSERT tasks）。
        try:
            task_row, duplicate = main.create_agent_camera_task(did, ALLOWED_DEVICES)
            task = main._task_view(task_row)
            request_id = task_row["request_id"]
        except PermissionError as e:
            return ToolResult(status=ToolResultStatus.FAILURE,
                              error="forbidden", message=f"权限不足: {e}")
        except ValueError as e:
            return ToolResult(status=ToolResultStatus.FAILURE,
                              error=str(e), message=f"参数错误: {e}")
        except Exception as e:
            return ToolResult(status=ToolResultStatus.FAILURE,
                              error=str(e), message=f"创建失败: {e}")

        if duplicate:
            # 同 capture.py：任务被接受 ≠ 拍到了照片，不能算成功
            return ToolResult(
                status=ToolResultStatus.NO_EVIDENCE,
                data={"task": task, "duplicate": True,
                      "task_accepted": True},
                message=(f"设备 {did} 已有待执行的拍照任务"
                         f"（状态 {task.get('status')}），本次未重复创建；"
                         f"该任务尚未回传照片，还不能算拍照完成。"))

        # 轮询等待照片上传
        poll_start = time.time()
        last_status = "submitted"
        while (time.time() - poll_start) < PHOTO_POLL_TIMEOUT_S:
            if cancel_event is not None:
                if cancel_event.wait(PHOTO_POLL_INTERVAL_S):
                    mark_device_task_cancelled(main, request_id)
                    return cancelled_result(agent_request_id)
            else:
                time.sleep(PHOTO_POLL_INTERVAL_S)
            if cancellation_requested(params):
                mark_device_task_cancelled(main, request_id)
                return cancelled_result(agent_request_id)
            conn = main._connect()
            try:
                main._expire_stale_tasks(conn)
                conn.commit()
                row = conn.execute(
                    "SELECT * FROM tasks WHERE request_id=?",
                    (request_id,)).fetchone()
                if not row:
                    continue
                task = main._task_view(row)
                last_status = task.get("status", last_status)

                if last_status == "completed":
                    ph = conn.execute(
                        "SELECT id, ts_ms, received_at, bytes, width,"
                        " height, note FROM photos WHERE request_id=?"
                        " ORDER BY id DESC LIMIT 1",
                        (request_id,)).fetchone()
                    photo = main._photo_view(ph) if ph else None
                    conn.close()
                    elapsed = round(time.time() - poll_start, 1)
                    return ToolResult(
                        status=ToolResultStatus.SUCCESS,
                        data={"task": task, "photo": photo, "wait_s": elapsed},
                        evidence=make_evidence(
                            device_id=did, status="completed",
                            photo_id=photo.get("id") if photo else None),
                        message=(f"拍照完成！设备: {did} · "
                                 f"{photo.get('size_kb','?')}KB · {elapsed}s"))
                elif last_status in ("failed", "timeout"):
                    conn.close()
                    return ToolResult(
                        status=ToolResultStatus.FAILURE,
                        error=last_status,
                        message=f"拍照{last_status}")
            except Exception:
                try: conn.close()
                except Exception: pass

        # 超时：同 capture.py —— 只在 data 里说明「任务已被接受」，evidence 保持为空，
        # 因为此刻设备还没有回传任何照片。
        return ToolResult(
            status=ToolResultStatus.NO_EVIDENCE,
            error="timeout",
            data={"task_request_id": request_id, "task_accepted": True,
                  "last_status": last_status,
                  "poll_timeout_s": PHOTO_POLL_TIMEOUT_S},
            message=(f"拍照任务已提交，但设备 {did} 在 "
                     f"{PHOTO_POLL_TIMEOUT_S}s 内未返回照片"
                     f"（最后状态: {last_status}）。"))
