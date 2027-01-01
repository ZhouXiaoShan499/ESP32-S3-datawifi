# 第 14 周：断网时明确告知，恢复后正确补传

## 1. 目标与范围

- 断网/服务端故障期间：**明确告知**（页面显示注入/离线依据、板端 LCD 显示 `NET:--` 与 `OUT:N` 待发条数、闭环事件显示 `LOOP:QUEUED`）。
- 恢复后：**正确补传**——同一消息用同一 `msg_id` 重发，服务端不重复入库（幂等），并按原观测时间标注补传延迟（`origin_at / received_at / backfill_s / backfilled`）。
- 服务端提供可控的**故障注入**（真闸门 offline/reject503/rate429 与仅展示 queue_full_hint/switching_notice），联调不依赖真拔网线；**不宣称实现 4G 切换**，仅展示类注入不拦请求、不冒充 4G。
- 链路判断遵循「没有消息不能当作在线」：注入（injected）→ 窗口内板端自述（device_reported）→ 窗口内服务端观测（server_observed）→ `unknown/none`。

## 2. 服务端（server/main.py）

| 能力 | 说明 |
| --- | --- |
| `msg_id` 幂等 | `uploads / photos / observations` 增加 `msg_id` 列与 `(device_id, msg_id)` 部分唯一索引；同 `msg_id` 重发返回 `200 + idempotent:true + 原 id`，不重复写样本/任务。`msg_id` 规则 `^[A-Za-z0-9_-]{6,64}$`，跨设备隔离。 |
| 补传元数据 | 五类消息流水（`uploads / photos / observations / events / voice_notes`）合并展示：`origin_at / received_at / backfill_s / time_basis(device|server) / backfilled`。延迟 > `SENSOR_BACKFILL_FLAG_S`（默认 15 s）才标「补传」；未对时（`time_basis=server`）不计延迟。 |
| 同步报告 | `POST /api/v1/sync/report`（设备鉴权）：板端上报 `event / link_state / pending / flushed / dropped / rejected / queue_limit / bytes_used / oldest_ts_ms / newest_ts_ms / detail / ts_ms / msg_id`；带 `msg_id` 幂等；有保留天数与每设备行数上限。 |
| 状态聚合 | `GET /api/v1/sync/status?device_id=`：`link{state,state_cn,source,source_cn,basis,injected,…}`、`injection`、`injections[]`、`notices[]`、`outbox{reported,…,note}`、`messages[]`、`policy`。outbox 未上报时字段为 `null` 并提示「未知不等于 0」。 |
| 故障注入 | `POST /api/v1/sync/inject`（运维鉴权）`{device_id, mode, duration_s, reason?}`；`DELETE /api/v1/sync/inject/{device_id}` 手动清除。真闸门：`offline`→503、`reject503`→503、`rate429`→429+`Retry-After: 5`，均带 `X-Injected-Fault` 响应头与 `source:"injected"`、`code: INJECTED_*`。仅展示：`queue_full_hint`、`switching_notice`（只在 status 的 `notices[]` 里展示，不拦请求）。新注入顶替旧注入（旧行 `clear_reason=superseded`）。 |
| 追溯 | `GET /api/v1/trace?q=` 按 `msg_id / request_id / 行号` 跨表查；`GET /api/v1/sync/policy` 返回原始数据保留口径与控制指令有效期；`GET /api/v1/versions` 列各周口径。 |

自测：`python server/test_sync.py`（12 组断言，独立临时库）。

## 3. 固件（main/main.c + main/outbox.c/.h）

### 3.1 存储

- 新分区 `spool`（`partitions.csv`：`spool, data, spiffs, 0x610000, 0x100000`），`main/CMakeLists.txt` 增加 `spiffs` 依赖。
- 优先 SD：`/sdcard/outbox`；SD 未挂载时回退 SPIFFS：`/spool/outbox`。
- 每条消息一个文件：先写 `b%08u.part` 再 `rename` 为 `b%08u.msg`（断电不留半条）；文件头为文本行（`OBX1 / kind / ts_ms / ctype / url` + 空行），其后是原始 body 字节。
- 上限：`OUTBOX_MAX_MSGS = 64` 条、`OUTBOX_MAX_BYTES = 512 KB`、单条 ≤ 256 KB；满时淘汰最旧并 `dropped++`（跳过正在发送的那条）。
- 计数持久化：`meta.txt`（`flushed / dropped / rejected`），重启后从目录与 meta 恢复。

### 3.2 入队时机（均带幂等键）

| 消息 | 入队条件 | 幂等键 |
| --- | --- | --- |
| upload（周期/按需 IMU 批次） | 离线、429、5xx 或重试耗尽；断网期间采样窗口照常累计（有 outbox 存储时） | body 中 `msg_id`（`up-…`） |
| photo（camera 任务 JPEG） | 离线、429、5xx/网络错；入队后不再发 `/fail`，补传成功由服务端同事务关闭任务 | URL 查询参数 `msg_id`（`ph-…`） |
| observation（network/clock/imu） | 服务端 5xx、429 或网络错（断网时 obs_report_task 本就跳过） | body 中 `msg_id`（`ob-…`） |
| event（闭环触发） | 离线或触发上报失败；LCD 显示 `LOOP:QUEUED` | `request_id`（服务端对重复 trigger 返回 200 idempotent） |

4xx（400/404/409/413/422…，429 除外）视为服务端已拒绝，不重试、不入队。

### 3.3 补传与同步报告（uploader_task）

- 每 `OUTBOX_FLUSH_IDLE_MS = 1000 ms` 唤醒一次；连上 WiFi 后先按序号 FIFO 补传（每次最多 `OUTBOX_FLUSH_BURST = 8` 条），2xx 删除并 `flushed++`，不可重试 4xx 删除并 `rejected++`，429/5xx/401/403/408/网络错保留并停止本轮。
- 同步报告 `POST /api/v1/sync/report`：重连立即报 `reconnect`，有补传报 `flush`，有实时上传报 `upload`，否则每 60 s 报 `periodic`；内容为 outbox 水位与 `link_state: "online"`。
- 串口日志统一前缀 `[outbox]`（`enqueue / flush … -> OK|REJECTED|KEEP / dropped oldest / ready`）与 `[sync] report …`。

### 3.4 板端可见提示（LCD）

- 状态行：`Idle/Collecting  NET:--|assoc|<ip>`（断网时 `NET:--`）。
- 状态栏：`SD:OK 100Hz:OK Live:OFF`；有离线待发时末位变为 `OUT:N`（待发条数）；直播中优先 `Live:ON`。
- 闭环：离线触发不再 `LOOP:NO NET`，而是入队并显示 `LOOP:QUEUED`（outbox 不可用才回退 `LOOP:NO NET`）。

### 3.5 时钟与样本时间戳（2027-01-01 补修）

现场暴露两处会把「原观测时间 / 补传延迟」带偏的问题，已修（详见 [`docs/clock_sync_fix_work_log.md`](clock_sync_fix_work_log.md)）：

- **时间戳不再按样本序号合成**：旧实现 `ts_ms = 会话锚点 + 样本序号 × 10 ms`。采样循环实际节奏略慢于 100 Hz（实测 4 h 落后 23.5 s），超过 `BACKFILL_FLAG_S`(15 s) 后**每条实时上传都被标「补传」**；开机 SNTP 未同步时锚到 1970、软件复位后 RTC 带回偏慢纪元（96 s）也会整段会话都错。现在 `ts_ms = s_clock_offset_ms + esp_timer_get_time()/1000`，偏移在 SNTP 对时成功与新会话首样本处重算（SNTP 重锚等到周期批次边界再生效，避免同一批 `t_ms` 里跳变）。
- **必须「本次开机真的对过时」才算已同步**：`refresh_time_str()` / 时钟观测 `synced` 改为 `time() ≥ 2020 且 s_sntp_sync_count > 0`——复位后 RTC 带回的有效纪元不再被当成已同步；此时 `sntp_sync_task` 会重新对时，首次请求不再白等 10 s（`esp_netif_sntp_init(start=false)` 后立刻 `esp_netif_sntp_start()`）。
- **周期重对**：`sntp_set_sync_interval(SNTP_RESYNC_INTERVAL_MS = 10 min)`（lwIP 默认 1 h，慢钟 1 h 能漂 ~6 s）；任务侧连续 3 个周期没对上判失联并强制重新发起。
- **串口可观测**：`SNTP time synchronized: … sync#=n`、`[clock] time base anchored/re-anchored ... shift=±N ms`；`[obs] clock ok=0/1` 与 `epoch` 如实反映是否已对时。正常实时上传应为 `time_basis=device`、`backfilled=false`（补传延迟 ≈ 1 s）。

## 4. Web 前端（server/static/*）

新增第 12 个分区「离线与补传」（`#tab=sync`）：

- 链路卡：判断、依据来源、凭什么、最近证据、判断窗口；离线/注入时 badge 变色。
- 板端待发（outbox）：`pending / queue_limit / flushed / dropped / rejected / bytes_used / oldest / newest`，未上报时显示「未上报（字段为 null，不显示为 0）」。
- 消息流水：接收时间 / 类型 / 标识（`msg_id` 或 `rid`）/ 原观测时间 / 补传延迟（超阈值标「超阈值」，未对时显示「—（未对时，不计）」）/ 状态（补传/实时）/ 说明。
- 故障注入：模式下拉（标注 `[真闸门]`/`[仅展示]`）、时长、原因、下发/清除、生效中说明、注入历史（生效中/已结束（被新注入顶替|手动清除）/已到期）。
- 追溯：按 `msg_id / request_id / 行号` 查询并表格展示跨表命中。
- 策略表：原始数据保留口径 + 控制指令有效期。

## 5. 真机验收步骤（第 14 周）

准备：`python server/main.py`（或 VPS 部署），页面打开「离线与补传」分区，板子上电联网后确认出现板端同步报告（`reconnect/periodic`）。**先确认时钟口径**：串口有 `SNTP time synchronized … sync#=1` 与 `[clock] time base re-anchored … shift=…`，页面/`/api/v1/uploads` 上实时批次 `time_basis=device`、`backfilled=false`（`received_at − ts_ms` ≈ 1 s）。若实时上传已标「补传」，先查时钟（见 §3.5），否则断网后的补传延迟分不清真假。

1. **断网明确告知（页面侧注入）**
   - `POST /api/v1/sync/inject {"device_id":"<id>","mode":"offline","duration_s":120,"reason":"验收断网"}`（或页面下拉「模拟断网」点注入）。
   - 期望：上传/任务/观测/事件接口返回 503 + `X-Injected-Fault: offline` + `code=INJECTED_OFFLINE`；页面 badge 显示「离线（注入） · 故障注入模拟」；板端 LCD 出现 `NET:--`/`OUT:N`（周期批次与观测进入 outbox，日志 `[outbox] enqueue kind=upload …`）。
   - 闭环触发（按键）：LCD 显示 `LOOP:QUEUED`，日志 `[loop] trigger QUEUED -> ... (outbox)`。
2. **仅展示不拦请求**
   - 注入 `switching_notice`：页面 notices 显示「仅展示 · 不拦请求」，上传仍 201；不清除或清除注入验证历史行。
3. **恢复后正确补传**
   - `DELETE /api/v1/sync/inject/<device_id>`（或自然到期），板端下一轮补传：日志 `[outbox] flush b00000001.msg … -> OK`、`[sync] report event=flush … http=201`。
   - 页面消息流水：旧 upload/photo/observation 标「补传」，补传延迟为 `received_at - origin_at`；`msg_id` 与注入前入队时一致（可用 `/api/v1/trace?q=<msg_id>` 核对）；`待发` 回到 0，`已补传 flushed` 增长。
   - 若补传的是按需任务（camera/manual）：服务端任务被同一 `request_id` 收尾为 `completed`。
4. **幂等验证**
   - 同一 `msg_id` 再发一次返回 `200 + idempotent:true` 且不新增样本/照片；`/api/v1/trace?q=<msg_id>` 只有一行。
5. **队列上限**
   - 离线持续超过 64 条（约 64 s 周期批次）后：日志 `[outbox] full: dropped oldest …`，同步报告 `dropped` 增长；恢复后最旧的已被淘汰、其余按序补传。

### 5.1 任务级提示与观测级补传（第 16 周 E4）

- **任务创建即留证**：`tasks` 固化 `submit_link_state/source/at`，任务接口返回 `dispatch`（创建快照、当前链路、`never_dispatched`、`expired_without_dispatch`）。任务超时后即使链路恢复，仍能说明创建时是否已离线。
- **任务卡动态文案**：`submitted + offline` 明确「已提交但当前无法下发」；若在有效期内恢复，板端仍可领取；到期前未恢复则超时且不补执行。`unknown` 只写「无法确认可达」，不冒充离线；`timeout` 区分「从未下发」与「已领取未完成」。
- **任务 ≠ 观测**：任务命令不进入 outbox，超时后不补执行；板端离线期间自行产生并写入 outbox 的上传/观测，恢复后按原观测时间补传，这是观测级补传，不会把原任务改成完成。
- **控制任务**：暂停/恢复/预览不走 outbox，过期不补执行，恢复后需重新下发。
- **边界**：`submit_link_*` 是创建时快照，不替代当前链路判断；当前链路仍由 `/api/v1/sync/status` 的 `injected/device_reported/server_observed/none` 依据决定。旧任务没有快照时保持 `null`，不反推历史。
- **回归**：`python server/test_sync.py`（E4 快照/超时/恢复保留）、`python server/e2e_ui_check.py`（离线提示 / 未下发即超时 / 任务与观测口径）。

## 6. 已知边界（不属于第 14 周）

- **不宣称实现 4G 切换**：`switching_notice` 只是展示提示；真实链路由故障注入模拟。
- **迟到上传与超时任务（已在第 15 周关闭）**：第 14 周时 `store_upload / store_photo_row` 可能把已判 `timeout` 的任务「复活」；第 15 周已改为：入库前先惰性过期，任务已终态（`timeout/cancelled/failed`）时数据只作历史留档（`late_for_task=1`、回执 `late:true`）且不回改任务状态，并新增取消接口 `POST /api/v1/tasks/{request_id}/cancel` 与 `applied` 有效期口径。见 `docs/joint_test_week15.md`。
- 断网期间板端无法向服务端报 `offline`；离线状态由服务端「窗口内无证据 → unknown / 注入 → injected」体现，恢复时板端立刻发 `reconnect`。
- outbox 不做 application 层压缩；照片单帧 ≤ 256 KB，超出不入队（日志提示）。

## 7. 自测命令

```bash
python server/test_sync.py          # 服务端离线补传 12 组断言（含 E4 任务下发证据）
python server/e2e_ui_check.py       # 无头浏览器 UI 全量自检（含离线与补传分区）
python server/test_sources.py && python server/test_context.py && python server/test_events.py
python server/check_secrets.py
# 固件（ESP-IDF v5.4.3）
build_idf.bat                       # 增量编译，确认 BUILD_EXIT=0
```
