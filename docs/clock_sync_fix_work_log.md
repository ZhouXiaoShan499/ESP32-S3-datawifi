# 固件时钟与样本时间戳修复工作记录（2027-01-01）

> 范围：`main/main.c`（SNTP 任务、`refresh_time_str()`、采样循环时间戳）。
> 不改服务端、不改版本号（仍 `week18-rc1`，以 `fw_build=Jan  1 2027 22:19:07` 区分构建）。
> 目的：让第 14 周要求的「原观测时间 / 补传延迟」在真机上可信，物理断网验收才有意义。

## 1. 现象（2027-01-01 17:40–22:00 现场）

1. 首次重烧并联网后（SNTP 约 25 s 才同步，auto-start 在开机约 9 s 已锚定会话时间）：
   该会话所有批次 `ts_ms` 只有几百万（1970-01-01 起算），服务端判 `time_basis=server`，
   积压 55 条补传虽然成功（`pending 55→0`、`flushed 129→184`），但**没有原观测时间、没有 `backfill_s`**。
2. 之后采集持续运行，VPS `/api/v1/uploads` 上 `received_at − ts_ms` 从 23.5 s 缓慢增长；
   `backfilled=true / backfill_s≈23.5 s` 出现在**每一条实时上传**上（服务端阈值 `BACKFILL_FLAG_S=15 s`）。
3. 抓串口（pyserial 打开 COM3 时 DTR/RTS 触发一次复位）后，偏移变成 **96 s**：
   设备 `gettimeofday()` 与 `[sync] report` 的 `ts_ms` 同步落后真实时间 96 s，
   断言「SNTP 已同步」的 `[obs] clock ok=1` 仍是 true；outbox 无积压（`pending=0 flushed=184`）。

## 2. 根因（三条叠加，读代码 + 实测）

| # | 位置 | 问题 |
|---|---|---|
| A | `sntp_sync_task`（旧） | 用 `time(NULL) >= SNTP_MIN_VALID_EPOCH_S` 判「已同步」。软件复位后 RTC 域保留时间，带回一个**有效但偏慢**的纪元 → 任务直接走「已同步」分支，本次开机**永远不会再向 SNTP 对时**。 |
| B | 同上 | 已同步后依赖 lwIP 默认 `SNTP_UPDATE_DELAY = 1 h` 自动重对；RC/RTC 慢钟实测漂移 ~0.16%/h（1 h 约 6 s），离线稍久就超过 15 s 补传判定线；且 `esp_netif_sntp_init(start=false)` 后首次先 `sync_wait` 才 `start`，白等 10 s 才发第一个请求。 |
| C | 采样循环（旧） | 时间戳按 `ts_ms = s_base_timestamp_ms + s_sample_count * 10 ms` 合成（会话首样本锚一次）。采样循环实际节奏略慢于 100 Hz 并受 SD/相机抖动影响 → 合成时间持续落后真实时钟（4 h 累计 23.5 s）；会话开始时钟不对（1970 / 复位后 RTC 偏慢）则整段会话都错，SNTP 之后再同步也不重锚。 |

后果：实时上传被误标「补传」、原观测时间偏移数十秒——**第 14 周「原观测时间 / 补传延迟」失真**，
此时做物理断网测试分不清真假补传。

## 3. 修复（`main/main.c`）

1. **「已同步」收紧为「本次开机真的收到过 SNTP 回调」**
   - 新增 `s_sntp_sync_count`（`time_sync_notification_cb` 里自增）与 `s_sntp_last_sync_up_s`（最近对时成功的开机秒数）。
   - `refresh_time_str()`：`synced = time() ≥ 2020 && s_sntp_sync_count > 0`；时钟观测 `[obs] clock` 随之如实报 `ok=0`（未对时）/`ok=1`（已对时）。
2. **周期重对 + 失联兜底 + 首请求不白等**
   - 任务启动时 `sntp_set_sync_interval(SNTP_RESYNC_INTERVAL_MS = 10 min)`（lwIP 收到响应后按它排下一次请求）。
   - 已同步分支保留 30 s 复查；连续 `SNTP_STALE_MULT=3` 个周期没有新回调（≈30 min）判失联，强制 `esp_netif_sntp_start()` 重新发起。
   - 同步分支：`init（start=false）` 之后**立刻** `esp_netif_sntp_start()`，首次请求不再空等 10 s；成功判据 `err==ESP_OK || s_sntp_sync_count != before`（不再用 `time() ≥ 2020` 冒充成功）。
   - 回调（tcpip 线程）只做轻活：自增计数、记 `last_sync_up_s`、置 `s_clock_rebase_pending`、打日志 `SNTP time synchronized: … sync#=n`；**不取锁**。
3. **样本时间戳改为「单调钟 → 墙钟」映射**（新增 `clock_map_rebase_locked()` / `clock_map_now_ms_locked()`，`s_clock_offset_ms` 由 `s_state_mutex` 保护）
   - `ts_ms = s_clock_offset_ms + esp_timer_get_time()/1000`，`offset = gettimeofday(ms) − 单调钟(ms)`。
   - 重算时机：① 每次 SNTP 对时成功（pending）；② 每次新采样会话首样本（`s_sample_count == 0`，等同旧「会话锚定」）。
   - pending 重锚**等到周期批次边界**（`s_upload_count == 0`）再切，避免同一批样本 `t_ms` 里冒出一次时间跳变；单调钟不回跳 → 两次重锚之间 `ts` 严格递增，diff 随真实采样节奏（约 10 ms）。
   - 串口打 `[clock] time base anchored: epoch=… ms` / `[clock] time base re-anchored: epoch=… ms shift=±N ms (SNTP syncs=n)`；对时步进可直接在串口看到。
   - 删除 `s_base_timestamp_ms`；闸门注释、SNTP 节注释同步更新。

## 4. 验证（2027-01-01 22:19–22:22 北京，真板 COM3 + 学校 VPS）

构建烧录：
- `IDF_PATH=…esp-idf-v5.4.3`、`IDF_TOOLS_PATH=D:\Espressif`、`IDF_PYTHON_ENV_PATH=…idf5.4_py3.11_env` → `build_idf.bat` `BUILD_EXIT=0`，`main.c` 无新增告警；
  bin **1,601,168 B**，SHA-256 `cb16b48bf80d1aa0bc4be7fa04cd0d7d3c1df11eaffe570fe8d65f6095ec07de`，`FW_BUILD = Jan  1 2027 22:19:07`；
  `flash_idf.bat COM3` → `FLASH_EXIT=0`、`Hash of data verified`。

串口（`serial_clockfix.bin` 抓取 40 s，经 pyserial 打开触发一次复位，正好覆盖未对时→对时→重锚全程）：

```
I (5125)  [cfg] auto-start collection: ESP_OK
I (5125)  [clock] time base anchored: epoch=1798813141901 ms (synced=0)     ← 复位后 RTC 偏慢 94.5 s
I (7194)  [obs] clock ok=0 -> OK                                            ← 未对时如实报 ok=0
I (7207)  [upload] OK ts=1798813141903 n=100 http=201 attempt=1 …           ← 此时 ts 仍偏慢
W (14559) SNTP no sync yet (ESP_ERR_TIMEOUT) - next try in 5000 ms (link_up=1 ip=1)
I (21920) SNTP time synchronized: 2027-01-01 22:20:53 (UTC+8) sync#=1
I (22121) [clock] time base re-anchored: epoch=1798813253438 ms shift=+94541 ms (SNTP syncs=1)
I (23386) [upload] OK ts=1798813253442 n=100 http=201 attempt=1 …           ← ts 已是真实纪元
I (24988) SNTP time synchronized: 2027-01-01 22:20:56 (UTC+8) sync#=2
I (25121) [clock] time base re-anchored: epoch=1798813256447 ms shift=+9 ms (SNTP syncs=2)
```

VPS 侧（`/api/v1/uploads`、`/api/v1/sync/status`、`/api/v1/observations?source=clock`）：

| 检查项 | 修复前（22:0x） | 修复后（22:21 UTC） |
|---|---|---|
| 最新批次 `ts_ms` vs `received_at` | 13:49:21 vs 13:50:57（**−96 s**） | 14:21:23 vs 14:21:24（**−1.2 s**） |
| `time_basis` / `backfilled` | `device` / **true**（每条都标补传） | `device` / **false**（实时） |
| 时钟观测 `ok` | 复位后仍 true（假「已同步」） | 对时前 `ok=False SNTP 未同步`；对时后 `ok=True` |
| outbox | `pending=0 flushed=184 dropped=5768` | 同左（本次修复不涉及 outbox，未产生新的丢弃） |
| 同步报告 | `fw_build=Jan  1 2027 17:39:45`（旧构建） | `fw_build=Jan  1 2027 22:19:07`，`report ts ≈ recv`（bf 0.9 s） |

## 5. 边界与后续

- 复位后到首次 SNTP 对时之间（本次约 17 s）的批次仍带着 RTC 偏慢的 `ts`，会被服务端如实标「补传·偏移秒数」；对时后下一批自动校准——不需要再停采集重开会话，也不再污染后续数据。
- SNTP 把时钟向后步进时（本机部署未见），`ts` 会跟随后退同一幅度，串口 `[clock] … shift=-N ms` 可见；不伪造单调性。
- 10 min 周期重对已复核（2027-01-01 22:41 串口常驻抓取，`dtr/rts=False` 未触发复位）：`sync#=1`（22:20:53，`shift=+94541 ms`）→ `sync#=2`（22:20:56，`shift=+9 ms`）→ 22:40:56 `sync#=4`，`[clock] time base re-anchored: epoch=1798814457188 ms shift=+8 ms (SNTP syncs=4)`；10 min 漂移仅 8 ms，重锚只在批次边界生效，前后实时上传保持 `backfilled=false`（22:42 最新批次 `received_at − ts_ms ≈ 1.19 s`）。
- 物断网（关 WiFi）现场验收仍未做：本修复只为它提供可信的时间口径；步骤见 `docs/offline_sync_week14.md` §5。
