# -*- coding: utf-8 -*-
"""按需拍照的权限与采集审计（第 7 周缺口补齐）。

设计要点见 docs/capture_permission_design.md。本模块只依赖 sqlite3 / 标准库，
不 import main，避免循环依赖；main 负责把 Request 解析出的 Principal 传进来。

两张表：
  capture_sessions  一次采集一行，当前状态/权限/时间/照片/视觉质量
  capture_audit     只追加的事件流水，拒绝也会留痕
"""

import hmac
import os
import time
import uuid
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional

CAPTURE_PERMISSION = "capture.request"

STATE_REQUESTED = "requested"
STATE_AUTHORIZED = "authorized"
STATE_DISPATCHED = "dispatched"
STATE_ACKED = "acked"
STATE_COMPLETED = "completed"
STATE_FAILED = "failed"
STATE_TIMEOUT = "timeout"
STATE_DENIED = "denied"
ACTIVE_STATES = (STATE_REQUESTED, STATE_AUTHORIZED, STATE_DISPATCHED, STATE_ACKED)
TERMINAL_STATES = (STATE_COMPLETED, STATE_FAILED, STATE_TIMEOUT, STATE_DENIED)

STATE_CN = {
    STATE_REQUESTED: "已请求",
    STATE_AUTHORIZED: "已授权",
    STATE_DISPATCHED: "已下发",
    STATE_ACKED: "设备接收",
    STATE_COMPLETED: "完成",
    STATE_FAILED: "失败",
    STATE_TIMEOUT: "超时",
    STATE_DENIED: "已拒绝",
}

QUALITY_CN = {
    "ok": "画面可用",
    "blocked": "镜头被遮挡",
    "degraded": "画面不可用",
    "unknown": "未知",
}

AUTH_MODE_CN = {
    "open": "开放模式",
    "token": "Token",
    "agent-whitelist": "Agent 白名单",
    "device-token": "设备 Token",
    "legacy": "历史记录",
    "system": "系统",
}

DDL = """
CREATE TABLE IF NOT EXISTS capture_sessions (
    request_id      TEXT PRIMARY KEY,
    device_id       TEXT NOT NULL,
    actor           TEXT NOT NULL,
    actor_type      TEXT NOT NULL,
    auth_mode       TEXT NOT NULL,
    permission      TEXT NOT NULL,
    allowed         INTEGER NOT NULL,
    deny_reason     TEXT,
    state           TEXT NOT NULL,
    quality         TEXT,
    requested_at    REAL NOT NULL,
    authorized_at   REAL,
    dispatched_at   REAL,
    acked_at        REAL,
    finished_at     REAL,
    capture_ts_ms   INTEGER,
    clock_synced    INTEGER,
    photo_id        INTEGER,
    vision_label    TEXT,
    vision_decision TEXT,
    error           TEXT,
    ip              TEXT,
    user_agent      TEXT
);
CREATE INDEX IF NOT EXISTS idx_capture_sessions_device_time
    ON capture_sessions (device_id, requested_at);
CREATE INDEX IF NOT EXISTS idx_capture_sessions_state
    ON capture_sessions (state, requested_at);
CREATE INDEX IF NOT EXISTS idx_capture_sessions_photo
    ON capture_sessions (photo_id);

CREATE TABLE IF NOT EXISTS capture_audit (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id  TEXT NOT NULL,
    at          REAL NOT NULL,
    event       TEXT NOT NULL,
    actor       TEXT,
    auth_mode   TEXT,
    allowed     INTEGER,
    state       TEXT,
    reason      TEXT,
    ip          TEXT
);
CREATE INDEX IF NOT EXISTS idx_capture_audit_request
    ON capture_audit (request_id, at);
"""


@dataclass(frozen=True)
class Principal:
    actor: str
    actor_type: str
    auth_mode: str
    role: str
    authenticated: bool = True
    allowed_devices: Optional[frozenset] = None


@dataclass(frozen=True)
class Decision:
    allowed: bool
    status_code: int
    reason: str
    principal: Principal


def ensure_schema(conn) -> None:
    """建 capture_sessions / capture_audit（幂等）。"""
    conn.executescript(DDL)


def auth_mode() -> str:
    """open=只记录不拦截；token=要求 Bearer。非法值退回 open。"""
    mode = (os.environ.get("SENSOR_AUTH_MODE", "open") or "").strip().lower()
    return mode if mode in ("open", "token") else "open"


def _bearer(request) -> str:
    if request is None:
        return ""
    raw = (request.headers.get("authorization") or "").strip()
    if raw.lower().startswith("bearer "):
        return raw[7:].strip()
    return ""


def _token_match(got: str, want: str) -> bool:
    if not got or not want:
        return False
    return hmac.compare_digest(got.encode("utf-8"), want.encode("utf-8"))


def resolve_principal(request) -> Principal:
    """从请求解析请求主体。

    - open 模式：web:anonymous/operator，审计写 auth_mode=open；
    - token 模式：Bearer 映射 operator/admin/viewer；缺失/错误
      authenticated=False，由接口返回 401/403 并写 denied 审计。
    """
    mode = auth_mode()
    if mode == "open":
        return Principal("web:anonymous", "web", "open", "operator")

    got = _bearer(request)
    candidates = (
        (os.environ.get("SENSOR_OPERATOR_TOKEN", ""), "operator", "web:operator"),
        (os.environ.get("SENSOR_ADMIN_TOKEN", ""), "admin", "web:admin"),
        (os.environ.get("SENSOR_VIEWER_TOKEN", ""), "viewer", "web:viewer"),
    )
    for want, role, actor in candidates:
        if want and _token_match(got, want):
            return Principal(actor, "web", "token", role)
    return Principal("web:anonymous", "web", "token", "anonymous",
                     authenticated=False)


def agent_principal(allowed_devices: Optional[Iterable[str]] = None) -> Principal:
    devices = frozenset(d for d in (allowed_devices or ()) if d)
    return Principal("agent:take_photo", "agent", "agent-whitelist",
                     "operator", True, devices)


def system_principal() -> Principal:
    """系统自动重拍（视觉询问确认/反馈确认）不经过用户请求。"""
    return Principal("system:recapture", "system", "system", "operator")


def timer_principal() -> Principal:
    """定时轮拍的调度者在服务端，不经过任何用户请求。

    actor 与 system:recapture 必须区分开：审计表里要能看出这张照片是
    「人点了一下」还是「定时器按点拍的」，两者事后追责的对象不同。
    """
    return Principal("system:photo-timer", "system", "system", "operator")


def authorize(principal: Principal, action: str = CAPTURE_PERMISSION,
              device_id: Optional[str] = None) -> Decision:
    if not principal.authenticated:
        return Decision(False, 401, "missing or invalid bearer token", principal)
    if principal.role not in ("operator", "admin"):
        return Decision(False, 403,
                        f"role '{principal.role}' cannot perform {action}",
                        principal)
    if (principal.allowed_devices is not None
            and device_id not in principal.allowed_devices):
        return Decision(False, 403,
                        f"device '{device_id}' is not in the allowed list",
                        principal)
    return Decision(True, 200, "", principal)


def new_request_id() -> str:
    return uuid.uuid4().hex


# ---------------------------------------------------------------------------
# 审计写入口
# ---------------------------------------------------------------------------
def _audit(conn, request_id: str, event: str, at: float,
           principal: Optional[Principal] = None,
           allowed: Optional[bool] = None, state: Optional[str] = None,
           reason: Optional[str] = None, ip: Optional[str] = None) -> None:
    conn.execute(
        "INSERT INTO capture_audit"
        " (request_id, at, event, actor, auth_mode, allowed, state, reason, ip)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (request_id, at, event,
         principal.actor if principal else None,
         principal.auth_mode if principal else None,
         None if allowed is None else (1 if allowed else 0),
         state, reason, ip),
    )


def _insert_session(conn, request_id: str, device_id: str,
                    principal: Principal, decision: Decision, now: float,
                    state: str, ip: Optional[str],
                    user_agent: Optional[str]) -> bool:
    cur = conn.execute(
        "INSERT OR IGNORE INTO capture_sessions"
        " (request_id, device_id, actor, actor_type, auth_mode, permission,"
        "  allowed, deny_reason, state, requested_at, authorized_at, finished_at,"
        "  ip, user_agent)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (request_id, device_id, principal.actor, principal.actor_type,
         principal.auth_mode, CAPTURE_PERMISSION,
         1 if decision.allowed else 0,
         None if decision.allowed else decision.reason,
         state, now, now,
         now if state in TERMINAL_STATES else None,
         ip, user_agent),
    )
    if cur.rowcount != 1:
        return False
    _audit(conn, request_id, "requested", now, principal, decision.allowed,
           state, decision.reason, ip)
    _audit(conn, request_id, "authorized" if decision.allowed else "denied",
           now, principal, decision.allowed, state, decision.reason, ip)
    return True


def create_session(conn, request_id: str, device_id: str, principal: Principal,
                   decision: Decision, now: Optional[float] = None,
                   ip: Optional[str] = None,
                   user_agent: Optional[str] = None) -> bool:
    """允许的采集：建 requested 会话；拒绝：建 denied 会话（无 task）。"""
    now = time.time() if now is None else now
    state = STATE_REQUESTED if decision.allowed else STATE_DENIED
    return _insert_session(conn, request_id, device_id, principal, decision,
                           now, state, ip, user_agent)


def _transition(conn, request_id: str, event: str, new_state: Optional[str],
                at: float, allow_from: Iterable[str],
                principal: Optional[Principal] = None,
                reason: Optional[str] = None,
                fields: Optional[Dict[str, Any]] = None) -> bool:
    row = conn.execute(
        "SELECT * FROM capture_sessions WHERE request_id=?", (request_id,)
    ).fetchone()
    if row is None:
        return False
    current = row["state"]
    if current not in tuple(allow_from):
        return False
    if new_state is not None and new_state == current:
        return False
    fields = dict(fields or {})
    if new_state is not None and (new_state in TERMINAL_STATES
                                  or new_state == STATE_DENIED):
        fields.setdefault("finished_at", at)
    sets, args = [], []
    if new_state is not None:
        sets.append("state=?")
        args.append(new_state)
    for key, value in fields.items():
        sets.append(key + "=?")
        args.append(value)
    if sets:
        args.append(request_id)
        conn.execute(
            "UPDATE capture_sessions SET " + ", ".join(sets) + " WHERE request_id=?",
            args,
        )
    _audit(conn, request_id, event, at,
           principal if principal is not None else None,
           None if new_state is None else (new_state != STATE_DENIED),
           new_state, reason, row["ip"])
    return True


def mark_dispatched(conn, request_id: str, now: Optional[float] = None) -> bool:
    now = time.time() if now is None else now
    return _transition(conn, request_id, "dispatched", STATE_DISPATCHED, now,
                       ACTIVE_STATES, fields={"dispatched_at": now})


def mark_acked(conn, request_id: str, now: Optional[float] = None) -> bool:
    now = time.time() if now is None else now
    return _transition(conn, request_id, "acked", STATE_ACKED, now,
                       (STATE_REQUESTED, STATE_AUTHORIZED, STATE_DISPATCHED),
                       fields={"acked_at": now})


def mark_completed(conn, request_id: str, photo_id: int,
                   capture_ts_ms: Optional[int], clock_synced: Optional[bool],
                   now: Optional[float] = None) -> bool:
    now = time.time() if now is None else now
    return _transition(
        conn, request_id, "completed", STATE_COMPLETED, now, ACTIVE_STATES,
        fields={
            "photo_id": photo_id,
            "capture_ts_ms": capture_ts_ms,
            "clock_synced": None if clock_synced is None else (1 if clock_synced else 0),
            "finished_at": now,
            "error": None,
        },
    )


def mark_failed(conn, request_id: str, reason: str,
                now: Optional[float] = None) -> bool:
    now = time.time() if now is None else now
    return _transition(conn, request_id, "failed", STATE_FAILED, now,
                       ACTIVE_STATES, reason=reason,
                       fields={"error": reason, "finished_at": now})


def mark_timeout(conn, request_id: str, reason: str = "expired before device upload",
                 now: Optional[float] = None) -> bool:
    now = time.time() if now is None else now
    return _transition(conn, request_id, "timeout", STATE_TIMEOUT, now,
                       ACTIVE_STATES, reason=reason,
                       fields={"error": reason, "finished_at": now})


def mark_denied(conn, request_id: str, device_id: str, principal: Principal,
                decision: Decision, now: Optional[float] = None,
                ip: Optional[str] = None,
                user_agent: Optional[str] = None) -> bool:
    now = time.time() if now is None else now
    return _insert_session(conn, request_id, device_id, principal, decision,
                           now, STATE_DENIED, ip, user_agent)


def record_duplicate(conn, request_id: str, principal: Principal,
                     now: Optional[float] = None,
                     ip: Optional[str] = None) -> None:
    """同设备已有未终态任务：不新建，但把「谁在什么时候又请求了一次」记下来。"""
    now = time.time() if now is None else now
    row = conn.execute(
        "SELECT state FROM capture_sessions WHERE request_id=?", (request_id,)
    ).fetchone()
    _audit(conn, request_id, "duplicate_request", now, principal, True,
           row["state"] if row is not None else None,
           "existing active capture reused", ip)


def mark_quality(conn, photo_id: int, label: Optional[str],
                 decision: Optional[str], now: Optional[float] = None) -> bool:
    """视觉结论回填：state 不变，只更新 quality/label/decision。"""
    now = time.time() if now is None else now
    row = conn.execute(
        "SELECT * FROM capture_sessions WHERE photo_id=?", (photo_id,)
    ).fetchone()
    if row is None:
        return False
    quality = label if label in ("blocked", "degraded") else (
        "ok" if label == "clear" else "unknown")
    if row["quality"] == quality and row["vision_label"] == label \
            and row["vision_decision"] == decision:
        return False
    conn.execute(
        "UPDATE capture_sessions SET quality=?, vision_label=?,"
        " vision_decision=? WHERE photo_id=?",
        (quality, label, decision, photo_id),
    )
    _audit(conn, row["request_id"], "quality", now, allowed=True,
           state=row["state"], reason=quality, ip=row["ip"])
    return True


def mark_photo_uploaded(conn, request_id: Optional[str], device_id: str,
                        photo_id: int, capture_ts_ms: Optional[int],
                        clock_synced: Optional[bool],
                        now: Optional[float] = None,
                        ip: Optional[str] = None) -> bool:
    """照片入库后收口。

    - 有 request_id 且已有 session：completed；
    - 有 request_id 但没有 session（旧固件/旧数据）：补一条 device 的 completed；
    - 没有 request_id（直接上传的历史/调试路径）：用 photo-<id> 补一条，
      保证每张照片都能回答「谁、什么时候、以什么权限」。
    """
    now = time.time() if now is None else now
    if request_id:
        if mark_completed(conn, request_id, photo_id, capture_ts_ms,
                          clock_synced, now):
            return True
        if conn.execute("SELECT 1 FROM capture_sessions WHERE request_id=?",
                        (request_id,)).fetchone() is not None:
            return False       # 已终态（幂等重放），不再重复写
        rid = request_id
    else:
        rid = "photo-%s" % photo_id

    device_mode = "device-token" if os.environ.get("SENSOR_TOKEN") else "open"
    principal = Principal("device:%s" % device_id, "device", device_mode, "device")
    now = time.time() if now is None else now
    cur = conn.execute(
        "INSERT OR IGNORE INTO capture_sessions"
        " (request_id, device_id, actor, actor_type, auth_mode, permission,"
        "  allowed, state, quality, requested_at, authorized_at, finished_at,"
        "  capture_ts_ms, clock_synced, photo_id, ip)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (rid, device_id, principal.actor, principal.actor_type,
         principal.auth_mode, CAPTURE_PERMISSION, 1, STATE_COMPLETED,
         "unknown", now, now, now, capture_ts_ms,
         None if clock_synced is None else (1 if clock_synced else 0),
         photo_id, ip),
    )
    if cur.rowcount == 1:
        _audit(conn, rid, "backfilled", now, principal, True, STATE_COMPLETED,
               "photo uploaded without capture session", ip)
    return True


# ---------------------------------------------------------------------------
# 查询
# ---------------------------------------------------------------------------
def list_sessions(conn, device_id: Optional[str] = None,
                  state: Optional[str] = None, limit: int = 50) -> List[Any]:
    sql = "SELECT * FROM capture_sessions"
    where, args = [], []
    if device_id:
        where.append("device_id=?")
        args.append(device_id)
    if state:
        where.append("state=?")
        args.append(state)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY requested_at DESC LIMIT ?"
    args.append(max(1, min(int(limit), 200)))
    return conn.execute(sql, args).fetchall()


def get_session(conn, request_id: str):
    return conn.execute(
        "SELECT * FROM capture_sessions WHERE request_id=?", (request_id,)
    ).fetchone()


def list_audit(conn, request_id: str) -> List[Any]:
    return conn.execute(
        "SELECT * FROM capture_audit WHERE request_id=? ORDER BY at ASC, id ASC",
        (request_id,),
    ).fetchall()


def sessions_by_photo_ids(conn, photo_ids) -> Dict[int, Any]:
    ids = [int(p) for p in (photo_ids or []) if p is not None]
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    rows = conn.execute(
        "SELECT * FROM capture_sessions WHERE photo_id IN (%s)" % marks, ids
    ).fetchall()
    return {int(r["photo_id"]): r for r in rows if r["photo_id"] is not None}


def sessions_by_request_ids(conn, request_ids) -> Dict[str, Any]:
    ids = [r for r in (request_ids or []) if r]
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    rows = conn.execute(
        "SELECT * FROM capture_sessions WHERE request_id IN (%s)" % marks, ids
    ).fetchall()
    return {r["request_id"]: r for r in rows}


def session_view(row) -> Dict[str, Any]:
    data = dict(row)
    data["allowed"] = bool(data.get("allowed"))
    data["state_cn"] = STATE_CN.get(data.get("state"), data.get("state"))
    data["quality_cn"] = QUALITY_CN.get(data.get("quality"), data.get("quality"))
    data["auth_mode_cn"] = AUTH_MODE_CN.get(data.get("auth_mode"),
                                            data.get("auth_mode"))
    if data.get("quality") == "blocked":
        data["display_state"] = "blocked"
    elif data.get("quality") == "degraded":
        data["display_state"] = "degraded"
    else:
        data["display_state"] = data.get("state")
    data["display_state_cn"] = QUALITY_CN.get(
        data["display_state"],
        STATE_CN.get(data["display_state"], data["display_state"]))
    return data


def audit_view(row) -> Dict[str, Any]:
    data = dict(row)
    data["allowed"] = None if data.get("allowed") is None else bool(data["allowed"])
    return data


def auth_status(principal: Principal) -> Dict[str, Any]:
    return {
        "mode": auth_mode(),
        "actor": principal.actor,
        "role": principal.role,
        "authenticated": bool(principal.authenticated),
        "can_capture": bool(principal.authenticated
                            and principal.role in ("operator", "admin")),
    }


# ---------------------------------------------------------------------------
# 历史回填
# ---------------------------------------------------------------------------
def backfill(conn) -> int:
    """把已有 camera 任务/照片补成 capture_sessions（幂等）。"""
    inserted = 0
    rows = conn.execute(
        "SELECT t.*, p.id AS photo_id, p.ts_ms AS photo_ts_ms,"
        "       p.received_at AS photo_received_at, p.ip AS photo_ip,"
        "       v.label AS vision_label, v.decision AS vision_decision"
        " FROM tasks t"
        " LEFT JOIN capture_sessions c ON c.request_id = t.request_id"
        " LEFT JOIN photos p ON p.request_id = t.request_id AND p.purged_at IS NULL"
        " LEFT JOIN vision_results v ON v.photo_id = p.id"
        " WHERE t.kind='camera' AND c.request_id IS NULL"
        " ORDER BY t.created_at ASC"
    ).fetchall()
    for row in rows:
        status = row["status"] or "submitted"
        state = {
            "submitted": STATE_REQUESTED,
            "dispatched": STATE_DISPATCHED,
            "acked": STATE_ACKED,
            "completed": STATE_COMPLETED,
            "failed": STATE_FAILED,
            "timeout": STATE_TIMEOUT,
        }.get(status, STATE_REQUESTED)
        finished = row["completed_at"] if state in TERMINAL_STATES else None
        quality = None
        if row["vision_label"] in ("blocked", "degraded"):
            quality = row["vision_label"]
        elif row["vision_label"] == "clear":
            quality = "ok"
        elif row["photo_id"]:
            quality = "unknown"
        cur = conn.execute(
            "INSERT OR IGNORE INTO capture_sessions"
            " (request_id, device_id, actor, actor_type, auth_mode, permission,"
            "  allowed, state, quality, requested_at, authorized_at,"
            "  dispatched_at, acked_at, finished_at, capture_ts_ms, photo_id,"
            "  vision_label, vision_decision, error, ip)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (row["request_id"], row["device_id"], "legacy", "system", "legacy",
             CAPTURE_PERMISSION, 1, state, quality,
             row["created_at"], row["created_at"], row["dispatched_at"],
             row["acked_at"], finished, row["photo_ts_ms"], row["photo_id"],
             row["vision_label"], row["vision_decision"], row["error"],
             row["photo_ip"]),
        )
        if cur.rowcount == 1:
            inserted += 1
            _audit(conn, row["request_id"], "backfilled",
                   time.time(), allowed=True, state=state,
                   reason="legacy camera task")

    # 没有 request_id 的历史照片：补一条 device completed
    rows = conn.execute(
        "SELECT p.* FROM photos p"
        " LEFT JOIN capture_sessions c ON c.photo_id = p.id"
        " WHERE c.photo_id IS NULL"
    ).fetchall()
    for photo in rows:
        rid = "legacy-photo-%s" % photo["id"]
        device_mode = "device-token" if os.environ.get("SENSOR_TOKEN") else "open"
        cur = conn.execute(
            "INSERT OR IGNORE INTO capture_sessions"
            " (request_id, device_id, actor, actor_type, auth_mode, permission,"
            "  allowed, state, quality, requested_at, authorized_at, finished_at,"
            "  capture_ts_ms, photo_id, ip)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rid, photo["device_id"], "device:%s" % photo["device_id"], "device",
             device_mode, CAPTURE_PERMISSION, 1, STATE_COMPLETED, "unknown",
             photo["received_at"], photo["received_at"], photo["received_at"],
             photo["ts_ms"], photo["id"], photo["ip"]),
        )
        if cur.rowcount == 1:
            inserted += 1
            _audit(conn, rid, "backfilled", time.time(), allowed=True,
                   state=STATE_COMPLETED, reason="legacy photo without task")
    return inserted
