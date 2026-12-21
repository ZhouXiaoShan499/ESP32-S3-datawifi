# 第 15 周：重复、迟到、过期任务联调与故障归属

> 对象：`data_capture_sim`（ESP32-S3-EYE 固件 + FastAPI 服务端 + 原生 Web）
> 分支：`feature/offline-sync-week14`　代码提交：`3933c89311c0509757955d95b7f8dc5e2ab0b395`
> 基线提交：`19de670a69aa655057c1bb5e6fe47ee72d1e46e6`
> 联调方式：**确定性故障自测** `server/test_faults.py`（固定时钟 `T0=1766300000.0`、固定 id、无随机值）

---

## 一、范围与口径

| 主题 | 口径 |
|---|---|
| 任务终态 | `completed / failed / timeout / cancelled`（`TASK_TERMINAL_STATES`，`server/main.py:168`） |
| 重复上传 | `msg_id` 幂等：`uploads / photos / observations / voice_notes / sync_reports` 按 `(device_id, msg_id)` 唯一；`msg_id` 规则 `^[A-Za-z0-9_-]{6,64}$`（`REQUEST_ID_RE`，`:285`） |
| 重复事件 | `request_id` 主键 + 同动作重放 `200 idempotent`；终态不可变（409） |
| 迟到数据 | 任务已是终态（`timeout/cancelled/failed`）时仍接收上传/照片作历史：`late_for_task=1`、回执 `late:true`，**不回改任务状态** |
| 迟到回执 | `applied` 仅在可信板端 `applied_at_ms ≤ expires_at` 时接受并记 `late_receipt=true`；否则 `410 TASK_EXPIRED / TASK_CANCELLED`，**只写审计**（`task_receipts`），不动 `device_control` |
| 过期任务 | 板端领取时校验 `expires_at`（仅时钟已同步）：已过期不执行，回 `fail(error=expired_locally)`；控制任务**永不入 outbox** |
| 乱序 | 旧回执不覆盖新状态：`ack/fail` 遇终态不改状态并审计；`applied` 有 `newer` 检查（`stale=true` 不写 `device_control`）；观测按原观测时间口径 `_obs_time_sql` 比较 |
| 取消 | 新增 `POST /api/v1/tasks/{request_id}/cancel`：非终态 → `cancelled` 终态，重复取消 200 幂等，`/tasks/next` 不再下发 |
| 提醒重放 | 同一 `photo_id` 同类型重放不再提醒（第 12 周 #5b 断言加固） |
| 版本冻结 | `GET /api/v1/versions` + 固件同步报告携带 `fw_version / fw_build / spool_available` |

---

## 二、版本冻结表（第 15 周联调快照）

| 项 | 冻结值 |
|---|---|
| 代码提交 | `3933c89311c0509757955d95b7f8dc5e2ab0b395`（分支 `feature/offline-sync-week14`） |
| 服务端版本 | `SERVER_VERSION = "v1.0.0-rc1"`（`server/main.py:110`） |
| 固件期望版本 | `FW_EXPECTED_VERSION = "week18-rc1"`（`:111`）；固件 `main/main.c:114` `FW_VERSION "week18-rc1"`、`:115` `FW_BUILD __DATE__ " " __TIME__` |
| 固件 bin | `build/data_capture_sim.bin`　1,607,552 B　SHA-256 `f2c27d3c38ef49dafffa6cd967294f140b324b7d8d74941a60ddbe710c508439`（`BUILD_EXIT=0`；2026-12-21 增量重编并烧录 COM5 后为 `5eec8660…`，仅内嵌构建时间不同，见 `release_candidate.md`） |
| 视觉模型（TorchScript） | `server/models/vision/vision-mnv3-v1.2.0.ts.pt`　3,731,843 B　SHA-256 `6f82b92b824afac7614aa7fddc6ed84702b8e2158116b5bedd4fe3fcb022c705` |
| 视觉模型（源权重） | `server/models/vision/vision-mnv3-v1.2.0.pt`　3,856,725 B　SHA-256 `d087bf6106afbe0fd5c628eb4963a4247ee96e48ec4c79e34241d15925a09320` |
| 标签表 | `server/models/vision/labels.json`　498 B　SHA-256 `f7126f6062521e58cd55cdb7f1dc39bbe975d0e151b3fbd6e538899d2b11a3eb` |
| 规则版本 | 上下文 `ctx-3`（R1–R10，`CONTEXT_RULE_VERSION`，`server/main.py:730`）；同步策略 `sync-v1`（`SYNC_POLICY_VERSION`，`:359`） |
| 页面资源 | `server/static/index.html`　91,839 B　SHA-256 `b0608e349ea6bdcd595bbbcfcdbccd1aa1e637b36f194dd3dd14ad67d5e141ba`；`server/static/app.js`　279,795 B　SHA-256 `9cfd392ff0d4a3477164bc938e6748203a49c73dc036d1b9644a58cc1d56b337`（2026-12-21 照片画廊分页「加载更多」更新后的值，以 `GET /api/v1/versions` 为准） |
| 时间/补传阈值 | `EPOCH_SANE_MS=1_600_000_000_000`；`SENSOR_CLOCK_SKEW_TOL_S` 默认 5 s；`SENSOR_BACKFILL_FLAG_S` 默认 15 s；`SENSOR_EVENT_TTL_S` 默认 300 s；`TASK_DEFAULT_TIMEOUT_S=60` |
| 固件编译环境 | ESP-IDF v5.4.4（`build_idf.bat`，日志末行 `BUILD_EXIT=0`） |

页面资源与模型在本次联调期间未改动；如后续提交改动，以 `GET /api/v1/versions` 实时返回的哈希为准。

---

## 三、状态机与判定规则（第 15 周新增/收紧）

### 3.1 任务

```
submitted ──claim──▶ dispatched ──ack──▶ acked ──upload/applied──▶ completed
    │                    │                  │
    ├─────────── fail ───┴──────▶ failed ◀──┘（fail 在终态返回 200 updated=false，仅审计）
    ├── cancel（任何非终态）──▶ cancelled（终态，幂等）
    └── 过期惰性判定（_expire_stale_tasks）──▶ timeout
```

- 取消：`POST /api/v1/tasks/{request_id}/cancel`（`server/main.py:5649`）
  - 非终态 → `cancelled`，`completed_at=now`、`error='cancelled by user'`，`capture_svc.mark_failed`；
  - 已 `cancelled` → `200 {cancelled:true, idempotent:true}`；已 `completed/failed/timeout` → `409`（不可取消终态）。
- 迟到上传/照片（`store_upload` `:2016`、`_store_photo_row` `:2603`）：
  - 入库 `BEGIN IMMEDIATE` 后先 `_expire_stale_tasks(conn, device_id)`，再判定任务是否终态；
  - 终态 → 数据照常落库（按 `request_id` 归属校验），`late_for_task=1`，任务状态**不变**，回执顶层 `late:true`；
  - 迟到照片不写 `capture_sessions`（`mark_photo_uploaded` 传 `None`），避免给已取消/超时任务伪造「已完成」拍照会话。
- `applied`（`applied_task` `:5888`）：

| 场景 | 条件 | 响应 | 任务 | `device_control` | 审计 `task_receipts` |
|---|---|---|---|---|---|
| 正常 | 非终态 | 200 `updated=true` | `completed` | 写（pause/resume，非 stale/replay） | OK |
| 重放 | 已 completed 且控制行就是本任务 | 200 `replay=true` | 不变 | 不重写 | OK detail=replay |
| 旧回执 | 已有更新控制任务（`created_at` 更大） | 200 `stale=true` | 置 completed（若原先未终态） | **不写** | OK detail=stale |
| 已取消 | `status=cancelled` | **410 `TASK_CANCELLED`** | 保持 cancelled | 不写 | 410 `TASK_CANCELLED` |
| 过期且无可信时钟 | `timeout` 或 `now>expires_at`，无 `applied_at_ms` | **410 `TASK_EXPIRED`** | 保持 timeout | 不写 | 410 `TASK_EXPIRED` |
| 过期但可信时钟在有效期内 | `applied_at_ms ≥ EPOCH_SANE_MS` 且 ≤ `now+5s` 且 **≤ `expires_at*1000`** | 200 `late_receipt=true` | timeout → completed | 写（按 kind 且非 stale） | OK detail=late receipt |
| 过期且可信时钟超期 | `applied_at_ms > expires_at*1000` | **410 `TASK_EXPIRED`** | 保持 timeout | 不写 | 410 `TASK_EXPIRED` |
| 已失败 | `status=failed` | 409 `CONFLICT` | 不变 | 不写 | 409 `CONFLICT` |
| 非控制任务 | `kind=capture` | 409 `WRONG_KIND` | 不变 | 不写 | 409 `WRONG_KIND` |

- `ack` / `fail`（`:5771` / `:5821`）：终态后重放旧 `ack` → 409 `CONFLICT`；旧 `fail` → 200 `updated=false`，不改任务；均写审计。

### 3.2 事件（`events`）

- 状态：`pending / ack / cancelled / completed / expired`；终态 `cancelled/completed/expired` 不可回退（任何动作 409）。
- 同 `request_id` 重复 trigger：`200 idempotent=true`，不新增行。
- 同动作重放：`200 idempotent=true`；`ack` 非终态，允许随后 `cancel` 或 `confirm→completed`。
- 迟到触发：`_event_late_flag(device_ts_ms, created_at)`（`:2906`）——可信原触发时刻 + TTL < 接收时刻 → `late_for_task=1`（历史提醒）。

### 3.3 语音 / 观测 / 乱序

- 语音 `POST /api/v1/voice`（`:10358`）：支持 `msg_id / ts_ms / received_at`，按 `(device_id,msg_id)` 或 `request_id` 幂等（重复返回同 `note_id` + `idempotent=true`），补传元数据按原观测时间（`_voice_note_view` `:10314`）。
- 观测乱序：`_obs_time_sql`（`:328`）按 `_observation_clock` 等价 SQL 取 `min(ts, recv)`（可信且不超前）否则 `recv`；旧观测后到不会翻掉较新状态，仍按补传元数据标记。
- 提醒重放：`_ask_vision_inquiry`（`:4287`）对同 `photo_id` 同类型未终态/已终态均去重；`test_reminders.py` #5b 断言重放后事件数、最大 rowid、反馈数均不变。

### 3.4 固件（`main/main.c`）

| 项 | 实现 |
|---|---|
| 领取校验 `expires_at` | `task_handle_next_response`（`main/main.c:5354` 起）：`s_time_synced` 且 `manual_now_epoch_ms() > claim_expires_ms` → 记日志 `[task] … expired before claim - not executing`，直接 `task_post_fail(request_id, "expired_locally")` 并返回 |
| 执行中过期 | `task_handle_camera` 过期 fail 原因 `expired_locally`；手动采集 pending 过期 `manual_fail_locked("expired_locally")`（`:4554`） |
| 控制任务不入 outbox | pause/resume/preview 的 ack/applied/fail 走直连 HTTP（`task_post_*`），不经过 outbox |
| 版本上报 | `sync_report_send`（`:6339`）带 `fw_version / fw_build / spool_available` |

---

## 四、联调用例（`server/test_faults.py`，14/14 通过）

| case_id | 注入 | 期望 | 实际 | 故障环节 | 负责方 |
|---|---|---|---|---|---|
| `F01_duplicate_upload` | 同一 `msg_id=fault-up-msg-0001` 连续上传两次 | 201→200 idempotent；只落 1 条 upload / 2 条 sample | 首次 201 `idempotent=False`；重放 200 `idempotent=True`；uploads=1 samples=2 | server | 服务端（msg_id 幂等） |
| `F02_duplicate_event` | 同一 `request_id` 触发事件两次 | 201→200 idempotent；events=1 | 首次 201；重放 200 `idempotent=True`；events=1 | server | 服务端（request_id 主键） |
| `F03_out_of_order_ack_fail` | 任务已 completed 后重放旧 ack 与旧 fail | ack→409；fail 200 不改状态；审计记 CONFLICT | `late_ack=409 CONFLICT`；`late_fail=200 updated=False`；task=completed error=None；ack_audit=[(1,'OK'),(0,'CONFLICT')] fail_audit=[(0,'CONFLICT')] | server | 服务端（终态保护 + 审计） |
| `F04_applied_after_cancel` | pause 任务取消后，板端迟到 applied | cancel 201→200 幂等；`/tasks/next` 不下发；applied→410 `TASK_CANCELLED`；任务仍 cancelled；不写 `device_control` | cancel=200/200；next found=False；applied=410 `TASK_CANCELLED` `late_receipt=False`；task=cancelled；control=None；audit=[(0,410,'TASK_CANCELLED')] | server | 服务端（取消终态 + applied 审计） |
| `F05_applied_after_expiry_no_clock` | pause 过期 10 s 后收到 applied，无可信 `applied_at_ms` | 410 `TASK_EXPIRED`；保持 timeout；不写 control；仅审计 | applied=410 `TASK_EXPIRED` audit=True；task=timeout；control=None | server | 服务端（过期回执拒收 + 审计） |
| `F06_applied_after_expiry_late_receipt` | 过期后收到 applied，带可信 `applied_at_ms=1766300028000 ≤ expires_at` | 200 `late_receipt=True`；timeout→completed；control 记暂停 | applied=200 `late_receipt=True`；task=completed；`control.paused=1`；audit=[(1,200,'OK')] | server | 服务端（可信时钟迟到回执） |
| `F07_applied_after_expiry_clock_beyond` | applied 带 `applied_at_ms=1766300053000 > expires_at` | 410 `TASK_EXPIRED`；保持 timeout；不写 control | applied=410 `TASK_EXPIRED` `late_receipt=False`；task=timeout；control=None | server | 服务端（可信时钟仍超期 → 拒收） |
| `F08_late_upload_after_timeout_cancel` | 采集任务超时 10 s 后补传 2 点；camera 任务取消后补传照片 | upload 201 `late=True`；照片 201 `late=True`；任务保持 timeout/cancelled；`late_for_task=1` | upload=201 late=True；task=timeout；late_for_task=[1]；photo=201 late=True；camera_task=cancelled；photo.late_for_task=[1] | server | 服务端（迟到数据历史留档，不回改任务） |
| `F09_recovery_after_503` | 注入 `reject503` 后上传 `fault-503-up-0001` → 清除注入 → 同 msg_id 重发 | 注入时 503 + `X-Injected-Fault` 且不落库；恢复后 201 `idempotent=False`；只落 1 条 | inject=201；blocked=503 header=reject503；库内=0；clear=200；resend=201 idempotent=False；库内=1 | server | 服务端注入闸门 + 固件 outbox 重发（本轮由脚本模拟） |
| `F10_reminder_replay_same_photo` | 同一 `photo_id=2` 首次 blocked 提醒已 confirm 且回拨 500 s，重放同一推理结论 | 第二次被抑制（None）；events 仍 1 条 | 首次 `b22cfbb8…`；confirm=200；重放=None；events=1 | server | 服务端（同照片同类型只询问一次） |
| `F11_voice_msg_id_idempotent` | 语音带 msg_id + ts_ms（40 s 前）上传，再重放两次（一次换 request_id） | 首次 200 落 1 行 `backfilled=True` `backfill_s≈40`；重放 200 `idempotent=True` 同 note_id；rows=1 | 首次=200 idempotent=False backfilled=True backfill_s=40.0；重放=200/True；换 rid=200 True；rows=1 | server | 服务端（voice_notes msg_id 幂等 + 原观测时间） |
| `F12_observation_out_of_order` | 先到较新观测（T-10 ok），后到较旧失败观测（T-30） | 源状态仍 ok（ok_at=T-10 > fail_at=T-30）；最新观测仍是较新那条；旧观测 `backfilled=True` | state=ok last_ok_at=1766300070.0 last_fail_at=1766300050.0 latest=fault-obs-new-01 old.backfilled=True backfill_s=40.0 | server | 服务端（`_obs_time_sql` 观察时钟口径） |
| `F13_event_repeat_and_terminal_immutable` | accept 重放 → confirm 后再 cancel；另一条事件过 TTL 后 accept/cancel | 重复 accept 200 幂等；confirm→completed；completed 后 cancel 409；过期后任何动作 409 | accept1=200 accept2=200 idem=True；confirm=200；cancel_after_completed=409；status=completed；expired：accept=409 cancel=409 status=expired | server | 服务端（事件幂等 + 终态不可变） |
| `F14_applied_old_receipt_not_override_newer` | 已有更新 pause 任务时，旧任务 applied 才到 | 旧任务 applied 200 `stale=True`；`device_control` 不被旧回执改写 | applied=200 stale=True updated=True；old_task=completed；control=None | server | 服务端（newer 检查：旧回执不翻掉新决定） |

> 说明：F01–F14 为**服务端**确定性用例；固件链路（`expired_locally`、控制任务不入 outbox）本轮仅编译验证，真机补验见第六节。`demo_sync.py` 无板演示脚本在近端临时 uvicorn 上 8/8 步通过（`source=injected`，非真机）。

---

## 五、故障原因与归属

### 5.1 用例归属汇总

| 故障环节 | 用例 | 归属 |
|---|---|---|
| server（幂等） | F01、F02、F10、F11、F13 | 服务端：`msg_id` / `request_id` / `photo_id` 去重 |
| server（终态/乱序保护） | F03、F14 | 服务端：终态保护 + `newer` 检查 + 审计 |
| server（取消/过期回执） | F04、F05、F06、F07 | 服务端：`applied` 有效期口径（`late_receipt` vs 410 审计） |
| server（迟到数据留档） | F08 | 服务端：`store_upload` / `_store_photo_row` 先惰性过期再判终态 |
| server（故障注入恢复） | F09 | 服务端注入闸门；重发由脚本模拟固件 outbox（固件真机待验） |
| server（观测时钟） | F12 | 服务端：`_obs_time_sql` 按原观测时间比较 |
| firmware | 无独立自动化用例 | 固件：领取过期校验 `expired_locally`、控制任务不 spool（编译通过，真机待验） |
| web | 无独立自动化用例 | 页面：离线与补传分区、迟到/补传标签（`e2e_ui_check.py` 覆盖 UI 渲染，`test_faults` 不测 UI） |

### 5.2 本轮真实暴露并修复的问题

| # | 现象 | 根因（归属） | 证据 | 修复 | 修复后 |
|---|---|---|---|---|---|
| 1 | 采集任务超时 10 s 后的补传被当成「实时完成」，任务从 `submitted` 被改成 `completed` | **server**：`store_upload` / `_store_photo_row` 入库前没有先跑惰性过期，任务仍是 `submitted`，迟到判定落空 | `test_faults.py` F08 首跑失败 | 两处 `BEGIN IMMEDIATE` 后调用 `_expire_stale_tasks(conn, device_id)` 再判终态 | F08 通过：`late=True`、任务保持 `timeout`、`late_for_task=1` |
| 2 | 已取消 camera 任务的迟到照片会写入一条「已完成」的拍照会话 | **server**：`upload_photo` 无条件调用 `capture_svc.mark_photo_uploaded(conn, request_id, …)`，与「迟到照片只归档」矛盾 | 代码走查；F08 照片分支 | 改为 `None if late else request_id` | F08 通过；`capture_sessions` 不再被迟到照片收尾 |
| 3 | `test_reminders.py` #5b 新增断言报 `no such column: id` / `no such column: device_id` | **测试脚本**：`events` 主键为 `request_id`（无 `id` 列）、`vision_feedback` 无 `device_id` 列 | 批量回归日志 | 改用 `rowid`；反馈计数 JOIN `photos` 按 `device_id` 过滤 | `test_reminders.py` 19 项通过 |
| 4 | F12 首版断言期望 `last_fail_at is None` 失败 | **测试脚本**：把「当前状态 ok」误当成「旧失败不被记录」 | 首跑失败 | 期望改为 `state=ok` 且 `last_ok_at=T-10 > last_fail_at=T-30`（旧失败保留但较旧） | F12 通过 |
| 5 | F13 首版期望 `ack` 后 `cancel` → 409 失败 | **测试脚本**：`ack` 按状态机是非终态，允许随后 `cancel` | 首跑失败 | 用例改为 accept 重放 → confirm→completed → cancel 409；过期事件任何动作 409 | F13 通过 |

### 5.3 口径变更（旧文档决策更新）

- 旧决策（`docs/manual_capture_task.md` §8.2「迟到回执」）：任务已判 `timeout` 时 `applied` **仍然**写 `device_control`。
- 新决策（第 15 周）：`applied` 仅在**可信板端 `applied_at_ms ≤ expires_at`** 时接受（`late_receipt=true`，timeout→completed 并写 `device_control`）；无 `applied_at_ms` 或 `applied_at_ms > expires_at` 一律 `410 TASK_EXPIRED`，已取消一律 `410 TASK_CANCELLED`，**只审计、不动 `device_control`**。理由：没有可信证据证明生效发生在有效期内时，宁可保留「已过期」结论并留审计，也不让迟到回执翻掉状态。
- `docs/offline_sync_week14.md` §6 遗留的「迟到上传可能复活超时任务」已在第 15 周关闭（见 5.2 #1/#2）。

---

## 六、剩余问题与补验安排

| # | 剩余问题 | 现状 | 补验安排 | 负责方 |
|---|---|---|---|---|
| 1 | 固件 `expired_locally` 与「控制任务不入 outbox」未真机验证 | 代码完成、`BUILD_EXIT=0`；bin SHA-256 `5eec8660…`（2026-12-21 重编烧录 COM5，`FLASH_EXIT=0`，版本 `week18-rc1`） | 烧录 COM5 后：下发 pause 且让板端离线超过 `expires_at` → 串口 `[task] … expired before claim - not executing` + 服务端审计 `fail(expired_locally)`；断网时下发 pause → outbox 文件数不增、日志无 `[outbox] enqueue kind=ctrl` | 固件/联合调试 |
| 2 | 真机 outbox 补传全流程（`demo_sync.py` 仅近端模拟） | 近端临时 uvicorn 8/8 步通过（`source=injected`） | 按 `docs/offline_sync_week14.md` 第 5 节真机验收：注入 offline → LCD `OUT:N`/`LOOP:QUEUED` → 清除 → 日志 `[outbox] flush … -> OK`、页面补传延迟正确 | 联合调试 |
| 3 | 板端 `applied` 是否携带可信 `applied_at_ms` | 服务端口径已定；固件本轮未新增该字段（缺省按拒收处理） | 上板确认固件 `task_post_applied` 是否带 `applied_at_ms`；若不带，过期后回执按 410 审计处理并记录现场 | 固件 |
| 4 | 语音上传 `msg_id/ts_ms` 真机携带 | 服务端已支持并测试（F11） | 烧录后断网说一句 → 恢复补传 → `/api/v1/voice/latest` 查 `msg_id` 与补传延迟 | 固件/联合调试 |
| 5 | 物理拔网线 vs 服务端注入 | 全部用服务端注入 `offline/reject503/rate429` 模拟；未物理拔网线 | 现场有板时补一次真拔网线记录（`docs/offline_sync_week14.md` 第 5 节步骤 1/3） | 现场验收 |
| 6 | 4G 双链路切换 | **未实现**；`switching_notice` 仅展示注入，不拦请求、不宣称切换 | 不列入第 15 周结论；保留为未完成能力（见第 18 周清单） | — |
| 7 | 第 16 周同伴测试真实数据 | `sessions.csv` 仅表头（0 样本），指标不补造 | 按 `docs/usability_week16_protocol.md` 测试后填真实行并重跑 `usability_metrics.py --report` | 体验测试 |

---

## 七、复现命令

```bash
python server/test_faults.py                 # 14/14（固定时钟，独立临时库）
python server/test_reminders.py              # 19 项（含 #5b 重放不重复提醒）
python server/test_sync.py                   # 11 项（第 14 周离线同步）
python server/test_receive.py && python server/test_photos.py && python server/test_voice.py
python server/test_sources.py && python server/test_context.py && python server/test_events.py
python server/test_agent.py && python server/test_capture_permission.py && python server/test_synergy.py
python check_secrets.py                      # 仓库根目录，机密检查
# 无板演示（明确 source=injected，不冒充真机）
python server/main.py                        # 另开终端
python server/demo_sync.py --base http://127.0.0.1:8000 --device esp32s3-eye-demo-sync
# 固件（ESP-IDF v5.4.4）
cmd //c build_idf.bat                        # 末行 BUILD_EXIT=0
```
