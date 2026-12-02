# 按需拍照的权限记录设计（第 7 周缺口补齐方案）

> 状态：**2026-11-29 已实现**（`capture_sessions` + `capture_audit`、open/token 两种模式、
> Web/Agent/设备/超时/视觉全链路、采集审计页面、`server/test_capture_permission.py`）。
> 默认 `SENSOR_AUTH_MODE=open`（只记录不拦截）；要真拦截时设为 `token` 并配置
> `SENSOR_OPERATOR_TOKEN` / `SENSOR_ADMIN_TOKEN` / `SENSOR_VIEWER_TOKEN`。
>
> 目标：让每一次「按需拍照」都能回答四个问题——
> **谁发起的、以什么权限/依据被允许、什么时候拍的、最后是什么结果。**
> 不改固件；只动服务端表结构、接口、Web 页面和 Agent 工具。

## 1. 现状与缺口

已经有的：

- `tasks`：`kind=camera` 的任务状态机（`submitted → dispatched → acked → completed / failed / timeout`），
  以及 `created_at / dispatched_at / acked_at / completed_at`。
- `photos`：`ts_ms`（板端拍摄时刻）、`received_at`（服务端入库）、`ip`、`request_id`。
- `vision_results`：`clear / blocked / degraded`、`decision`、`created_at`。
- 可选的设备接口 Bearer Token（`SENSOR_TOKEN`）与 Agent 设备白名单
  （`AGENT_ALLOWED_DEVICES`）。

缺的：

- **没有逐张/逐次采集的权限记录**：不知道这次拍照是 Web 点的、Agent 发起的、
  还是设备自己补传的；也不知道当时的授权依据是 `open`、Token 还是白名单。
- Agent 的 `TakePhotoTool` 直接 `INSERT INTO tasks`，绕过了 `POST /api/v1/tasks`，
  即使以后在接口层加权限，Agent 这条路径也会漏。
- 被拒绝的拍照尝试没有任何留痕。
- `photos` 只有成功记录，失败/超时/遮挡只在 `tasks` 或 `vision_results` 里，
  没有一张“采集记录”把状态、时间、权限串起来。

## 2. 设计原则

1. **先记录，再拦截。** 默认 `open` 模式保持现有演示可用；所有请求都写权限依据，
   只是 `allowed=1, auth_mode=open`。需要真拦截时切 `token` 模式。
2. **一次采集一行主记录 + 一条只追加的审计流水。**
   - `capture_sessions`：当前状态，页面/接口直接查，一行对应一个 `request_id`。
   - `capture_audit`：不可变事件流水，记录请求、授权、拒绝、下发、完成、失败、超时、质量判定。
3. **权限决策在执行前做，记录决策快照。** 采集完成后不再重新评估权限；
   历史记录永远保留“当时为什么允许/拒绝”。
4. **和现有表解耦。** `tasks` 仍是执行队列，`photos` 仍是图片元数据；
   `capture_sessions` 只做审计视图，用 `request_id` / `photo_id` 关联。
5. **Agent 和 Web 共用同一个创建入口。** 否则 Agent 直插 tasks 的路径永远漏审计。
6. **不改固件。** 设备上传仍走现有 `SENSOR_TOKEN` 可选 Bearer；
   权限记录完全在服务端完成。

## 3. 身份与权限模型

### 3.1 主体（Principal）

| 来源 | `actor` 示例 | `actor_type` | `auth_mode` |
|---|---|---|---|
| Web 开放模式 | `web:anonymous` | `web` | `open` |
| Web Token | `web:operator` / `web:viewer` | `web` | `token` |
| Agent 工具 | `agent:take_photo` | `agent` | `agent-whitelist` |
| 设备补传/执行 | `device:esp32s3-eye-0001` | `device` | `device-token` 或 `open` |
| 超时/系统 | `system:timeout` | `system` | `system` |

### 3.2 角色

| 角色 | 能力 | 说明 |
|---|---|---|
| `viewer` | 只读 | 可看照片/任务/审计，不能发起拍照 |
| `operator` | `capture.request` | 可发起按需拍照 |
| `admin` | `capture.request`（`photo.delete` 预留） | 可拍照、查看全部审计；删除权限尚未强制 |
| `agent` | `capture.request`（受设备白名单限制） | 服务端内部工具，不走 HTTP Token |
| `device` | `photo.upload` | 设备上传照片，不发起拍照 |

本阶段只强制 `capture.request`；`photo.delete` / `live` 等留作同一套
`authorize(action, principal, device_id)` 的扩展点。

### 3.3 两种运行模式

- `SENSOR_AUTH_MODE=open`（默认，兼容现有演示）
  - 拍照请求一律允许；
  - 审计写 `auth_mode=open`、`actor=web:anonymous`；
  - 页面上明确显示“开放模式：只记录、不拦截”，避免误以为有安全边界。
- `SENSOR_AUTH_MODE=token`（需要真权限时）
  - `POST /api/v1/tasks`（`kind=camera`）要求 `Authorization: Bearer <token>`；
  - `SENSOR_OPERATOR_TOKEN` → `web:operator`（可拍照）；
  - `SENSOR_ADMIN_TOKEN` → `web:admin`（可拍照；删除权限预留）；
  - `SENSOR_VIEWER_TOKEN` → `web:viewer`（只读；拍照 403）；
  - 缺失/错误 → 401；角色不足 → 403；两种情况都写 `denied` 审计。
  - 读接口暂保持开放（与现有 `GET /photos`、`/tasks` 一致）；`viewer` 只约束写操作。
- Agent 不看 `SENSOR_AUTH_MODE`：它走进程内调用，权限依据是
  `AGENT_ALLOWED_DEVICES`，审计写 `auth_mode=agent-whitelist`。
- 设备上传继续用 `SENSOR_TOKEN`（与用户 Token 分离），审计写
  `device-token`；未配置时写 `open`。

## 4. 表结构

### 4.1 `capture_sessions`（当前状态，一行一次采集）

```sql
CREATE TABLE IF NOT EXISTS capture_sessions (
    request_id      TEXT PRIMARY KEY,
    device_id       TEXT NOT NULL,
    actor           TEXT NOT NULL,       -- web:anonymous / web:operator / agent:take_photo / device:...
    actor_type      TEXT NOT NULL,       -- web / agent / device / system
    auth_mode       TEXT NOT NULL,       -- open / token / agent-whitelist / device-token / legacy
    permission      TEXT NOT NULL,       -- capture.request
    allowed         INTEGER NOT NULL,    -- 1=允许，0=拒绝
    deny_reason     TEXT,
    state           TEXT NOT NULL,       -- requested/authorized/dispatched/acked/completed/failed/timeout/denied
    quality         TEXT,                -- ok / blocked / degraded / unknown（视觉判定，可与 state 并存）
    requested_at    REAL NOT NULL,       -- 服务端收到请求的时间
    authorized_at   REAL,                -- 权限决策时间
    dispatched_at   REAL,
    acked_at        REAL,
    finished_at     REAL,                -- completed/failed/timeout/denied 的终态时间
    capture_ts_ms   INTEGER,             -- 板端拍摄时刻（epoch ms）
    clock_synced    INTEGER,             -- 板端时间是否可信（来自 /photos 的 clock_synced）
    photo_id        INTEGER,
    vision_label    TEXT,                -- clear/blocked/degraded
    vision_decision TEXT,                -- ok/low/rejected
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
```

### 4.2 `capture_audit`（只追加，不修改）

```sql
CREATE TABLE IF NOT EXISTS capture_audit (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id  TEXT NOT NULL,
    at          REAL NOT NULL,
    event       TEXT NOT NULL,   -- requested/authorized/denied/dispatched/acked/completed/failed/timeout/quality/backfilled
    actor       TEXT,
    auth_mode   TEXT,
    allowed     INTEGER,
    state       TEXT,
    reason      TEXT,
    ip          TEXT
);
CREATE INDEX IF NOT EXISTS idx_capture_audit_request
    ON capture_audit (request_id, at);
```

为什么两张表：

- `capture_sessions` 给页面/接口直接查，一行就是一次采集；
- `capture_audit` 是不可变流水，拒绝尝试也留痕，后续对账/追责不用改主表；
- 与项目里 `photo_deletions` 的“只增不改”审计思路一致。

### 4.3 为什么 `quality` 不并进 `state`

`state` 描述采集链路（请求/下发/完成/失败/超时/拒绝），`quality` 描述视觉结论
（可用/遮挡/不可用/未知）。两者正交：

- 采集成功 + 画面遮挡：`state=completed, quality=blocked`；
- 采集失败：`state=failed, quality=NULL`；
- 视觉推理失败：`state=completed, quality=unknown`。

页面可派生一个展示状态：`quality=blocked` 时显示“完成 · 镜头被遮挡”。
如果课程要求“遮挡”必须是一个 `state`，在 API 层输出 `display_state=blocked` 即可，
不改表。

## 5. 服务层设计

新增 `server/capture_service.py`（纯函数 + 少量 DB 操作）：

```python
@dataclass
class Principal:
    actor: str
    actor_type: str
    auth_mode: str
    role: str
    allowed_devices: set[str] | None = None

def resolve_principal(request) -> Principal: ...
def authorize(principal, action, device_id) -> Decision: ...
def create_capture_task(device_id, principal, timeout_s, source, unit) -> (task, session): ...
def mark_dispatched(request_id, at) -> None: ...
def mark_acked(request_id, at) -> None: ...
def mark_completed(request_id, photo_row, clock_synced) -> None: ...
def mark_failed(request_id, reason) -> None: ...
def mark_timeout(request_id, now) -> None: ...
def mark_quality(request_id, label, decision) -> None: ...
def list_sessions(device_id=None, state=None, limit=50) -> list[dict]: ...
def backfill_legacy() -> int: ...
```

`Decision` 至少包含：`allowed`、`auth_mode`、`actor`、`reason`。
所有 `mark_*` 都做两件事：更新 `capture_sessions` + 追加 `capture_audit`。

## 6. 接入点（必须全部接，否则会漏）

| 位置 | 动作 | 写入 |
|---|---|---|
| `POST /api/v1/tasks`（`kind=camera`） | 解析 Principal → `authorize` → 允许则建 task+session；拒绝则建 denied session/audit 并返回 401/403 | `requested` / `denied` / `authorized` |
| Agent `TakePhotoTool` | **不再直接 INSERT**，改调 `capture_service.create_capture_task(principal=agent)`；仍先查 `AGENT_ALLOWED_DEVICES` | `authorized` / `denied` |
| `GET /api/v1/tasks/next`（设备领取） | 下发 camera 任务时更新 session | `dispatched` |
| `POST /api/v1/tasks/{id}/ack` | 设备回执 | `acked` |
| `POST /api/v1/photos` | `request_id` 命中 session → completed + photo_id + capture_ts_ms + clock_synced；无 `request_id` 的旧照片也要补一条 device session | `completed` / `backfilled` |
| `POST /api/v1/tasks/{id}/fail` | 失败原因 | `failed` |
| `_expire_stale_tasks()` | camera 任务过期 | `timeout` |
| 视觉结果写入 `vision_results` 后 | 更新 quality/label/decision | `quality` |
| `POST /api/v1/vision/recapture`、事件确认重拍 | 用同一个创建入口，`actor=web:*`，`auth_mode` 按当前模式 | `requested` / `authorized` |

> 关键：Agent 直插 `tasks` 是当前最容易漏的一条；不改成共享入口，
> “权限记录”就只覆盖 Web，不覆盖 Agent。

## 7. 接口与页面

### 7.1 新接口

```text
GET /api/v1/captures?device_id=&state=&limit=
    采集审计列表（新的在前）：
    request_id, device_id, actor, auth_mode, permission, allowed,
    state, quality, requested_at_str, capture_ts_str, finished_at_str,
    photo_id, error, deny_reason

GET /api/v1/captures/{request_id}
    单条采集 + audit 事件流水

GET /api/v1/auth/status
    { mode: "open"|"token", actor, role, can_capture }
    不返回任何 Token 值
```

### 7.2 扩展现有响应

- `GET /api/v1/tasks/{request_id}`：带 `capture` 摘要（actor/auth_mode/allowed/state/quality）。
- `GET /api/v1/photos`：每条照片带 `capture` 摘要（actor/auth_mode/capture_ts）。
- 失败/拒绝响应带 `request_id` / `audit_id`，页面能直接跳到审计行。

### 7.3 页面

- 「摄像头」tab 增加「采集审计」表：
  时间 / 设备 / 请求人 / 权限依据 / 状态 / 质量 / 照片 / 原因。
- 照片卡片增加一行：`采集于 … · 权限：operator(token) · 任务 …`。
- 任务详情增加：请求人、权限依据、授权时间、采集时间。
- 顶部/摄像头卡片增加模式提示：
  - `open`：“开放模式：只记录、不拦截”；
  - `token` 且未带 Token：拍照按钮提示输入 `SENSOR_OPERATOR_TOKEN`，存 `sessionStorage`
    （仅本次浏览器会话，关闭标签即失效）。

## 8. 默认值与兼容

| 配置 | 默认 | 说明 |
|---|---|---|
| `SENSOR_AUTH_MODE` | `open` | 保持现有演示行为；审计写 `open` |
| `SENSOR_OPERATOR_TOKEN` | 空 | `token` 模式下可发起拍照 |
| `SENSOR_ADMIN_TOKEN` | 空 | `token` 模式下可发起拍照（删除权限预留） |
| `SENSOR_TOKEN` | 空 | 设备上传鉴权，和用户 Token 分离 |
| `AGENT_ALLOWED_DEVICES` | 现有逻辑 | Agent 权限依据，保持不变 |

迁移：

- `CREATE TABLE IF NOT EXISTS` + 启动时 `backfill_legacy()`；
- 老 camera 任务补 `capture_sessions`：`actor='legacy'`、`auth_mode='legacy'`、
  `allowed=1`、`state` 按 task 状态映射、时间取 task 字段、`photo_id` 按 `request_id` 关联；
- 老照片没有 `request_id` 的，补 `request_id='legacy-photo-<id>'` 的 device session；
- 回填只增不改，重复执行幂等。

## 9. 测试

新增 `server/test_capture_permission.py`：

1. `open` 模式：Web 建 camera task → session `web:anonymous/open/allowed=1`。
2. `token` 模式无 Token → 401 + `denied` 审计；错误 Token 同样。
3. `viewer` Token → 403 + `denied`；`operator` Token → 201 + `web:operator/token`。
4. Agent 白名单内 → `agent:take_photo/agent-whitelist`；白名单外 → `denied`。
5. 照片上传 → session `completed`，`photo_id`、`capture_ts_ms`、`clock_synced` 正确。
6. `/fail` → `failed`；过期 → `timeout`。
7. 视觉 `blocked` → `quality=blocked`，`state` 仍为 `completed`。
8. 旧数据 backfill 幂等，不重复。
9. Web/UI：审计表、照片卡片权限行、无 Token 时的提示。

## 10. 实施结果（2026-11-29）

| 阶段 | 内容 | 状态 |
|---|---|---|
| P1 | `capture_sessions` + `capture_audit` + `capture_service` + Web/Agent 共用创建入口 + 生命周期 `mark_*`；默认 `open` | ✅ |
| P2 | `SENSOR_AUTH_MODE=token` + `SENSOR_OPERATOR_TOKEN` / `SENSOR_ADMIN_TOKEN` / `SENSOR_VIEWER_TOKEN` + Web Token 输入 + 采集审计卡片 | ✅ |
| P3 | 启动时 `backfill()` 历史任务/照片 + `server/test_capture_permission.py` + CI + 本文档 | ✅ |

实际落点：

- 表/服务：`server/capture_service.py`（`ensure_schema` / `backfill` / `Principal` / `authorize` / `mark_*`）
- Web/Agent 共用入口：`main.create_camera_task()` / `main.create_agent_camera_task()`；
  `server/agent/tools/photo.py` 不再直接 `INSERT INTO tasks`
- 生命周期：`next_task`（dispatched）、`ack`、`fail`、`photos`、`_expire_stale_tasks`、
  `_vision_write_result`、Agent 取消、视觉重拍/事件确认/提醒确认
- 新接口：`GET /api/v1/captures`、`GET /api/v1/captures/{request_id}`、
  `GET /api/v1/auth/status`
- 页面：摄像头 tab「采集权限与审计」表 + 照片卡片权限行 + 任务详情权限行
- 自测：`python server/test_capture_permission.py`；CI 已加该步骤

不涉及固件；不需要重新烧录 ESP32。服务端改完后重启 8000 端口生效。

## 11. 已选默认值

1. **默认模式**：`open`（兼容现有演示）；评分/演示权限时设 `SENSOR_AUTH_MODE=token`。
2. **身份粒度**：`viewer/operator/admin` 三个 Token 角色，不做用户表/登录页；
   浏览器 Token 存 `sessionStorage`，只适合 LAN 演示。
3. **“遮挡”语义**：`state=completed` + `quality=blocked`，API 另给
   `display_state=blocked` 供页面显示；视觉结论不混进采集链路状态。
