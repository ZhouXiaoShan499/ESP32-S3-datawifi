# 长按 Button A「没反应」：8 KB 推流线程创建失败（内部 RAM 耗尽）

> 现场时间：2026-11-29 20:43–20:50
> 现象：Web「摄像头」页一直显示「未推流」，板端长按 Button A 2 s 没有任何变化。
> 结论：**按键没坏，是推流线程 `xTaskCreate(..., 8192)` 分配不到 8 KB 连续内部 RAM。**

## 1. 证据链

### 1.1 串口里其实已经报了错

```
E (53921) imu_logger: [live] task create failed (heap?)
```

这行只可能由 `live_streaming_toggle()` 打印——也就是说：

1. 长按被 `iot_button` 识别了；
2. `button_a_long_press_cb()` → `camera_mode_toggle()` → `live_streaming_toggle()` 全跑到了；
3. 卡在最后一步 `xTaskCreate(live_stream_task, "live_task", 8192, ...)`。

失败后代码只清 `s_live_streaming` 并 `return`，没碰 LCD/LED，也没告诉服务端，
所以从用户视角就是「按了没反应」。

### 1.2 当时的内部堆：只剩 5.5 KB，最大连续块 1.5 KB

同一段日志里的堆遥测（`[HEAP]` 的格式见 `docs/psram_upload_fix.md`）：

```
[HEAP] sampler(idle) free=8142836 min=8129196 int_largest=1536 | dma_free=5699 ...
                    psram=8137288
```

- 总空闲 `free` 8,142,836 B，其中 PSRAM 8,137,288 B
- 内部 RAM 空闲 ≈ **5,548 B**
- 内部最大连续块 `int_largest` 只有 **1,536 B**，碎片最差时 **128 B**

`xTaskCreate` 要的是**一整块 8,192 B 的连续内部 RAM**，不是「总空闲够」就行。
1,536 B 的最大块意味着这次分配必然失败。

### 1.3 服务端确实一帧都没收到

`GET /api/v1/live?device_id=esp32s3-eye-0001` 返回 `active=false`、`seq` 不变；
页面因此一直停在「未推流」。这排除了「板端推了、服务端没显示」。
（`POST /api/v1/live` 本身用同一份 11 KB JPEG 手工 POST 返回 201，服务端路由正常。）

## 2. 为什么以前能成功

对照 2026-10-05 的 known-good 日志：

```
server/data/_serial_knowngood_1633build.log
[HEAP] system ready  free=8363292 min=8363292 int_largest=10240 ...
                     psram=8344884
```

- 内部空闲 ≈ **18,408 B**
- `int_largest` = **10,240 B**

8,192 B 的栈能塞进 10,240 B 的连续块，所以当时 `xTaskCreate` 成功。
现在的内部空闲只剩 5,548 B，最大块 1,536 B，同一份代码就失败了。

### 内部 RAM 被谁吃掉了

known-good 之后新增了这些**常驻**任务（每个任务的栈都从内部 RAM 分配）：

| 任务 | 栈 | 说明 |
|------|----|------|
| `housekeeping` | 5,120 B | 从 sampler 拆出来的 UI/堆遥测/WiFi 自愈 |
| `obs_report` | 5,120 B | 第 10 周的多源观测上报 |
| `voice_task` | 8,192 B | 板端语音（麦克风初始化成功时创建） |

再加上 TCB、HTTP 客户端、WiFi/LWIP 的零碎分配，18.4 KB 的内部空闲被压到 5.5 KB，
`int_largest` 从 10,240 掉到 1,536。**这就是「以前行、现在不行」的分界线。**

> 注：`CONFIG_SPIRAM_ALLOW_STACK_EXTERNAL_MEMORY=y` 只影响 `xTaskCreateStatic`
> 这类显式静态创建；`xTaskCreate` 的栈走 `pvPortMalloc`，而 ESP-IDF 的
> `components/freertos/heap_idf.c` 把它固定成
> `MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT`，**不会自动落到 PSRAM**。

## 3. 修复（已改代码）

### 3.1 直播/预览线程改为启动时创建、栈放 PSRAM、常驻

- `main/main.c` 新增 `camera_workers_init()`：
  - `xTaskCreateWithCaps(..., MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT)` 各建一次
    `live_task` / `preview_task`；
  - 两个线程建好后阻塞在 `ulTaskNotifyTake()`，不占 CPU；
  - 按键只 `xTaskNotifyGive()`，不再 `xTaskCreate()`。
- 任务不再 `vTaskDelete(NULL)`：常驻复用。
  - 不用 `vTaskDeleteWithCaps(NULL)` 的原因：它自删时会临时建一个
    `configMINIMAL_STACK_SIZE` 的清理任务，仍要内部栈；在 128 B 最大块时同样会失败。
- `s_live_gen` / `s_preview_gen`：停止后立刻再按「开」时，旧任务收尾不会把新状态清掉。

### 3.2 所有非采样任务栈迁移到 PSRAM（P1）

新增 `app_task_create()`（`main/main.c`），统一用
`xTaskCreateWithCaps(..., MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT)` 创建：
`sntp_sync` / `loop_led` / `loop` / `voice` / `housekeeping` / `upload_task` /
`task_poll` / `obs_report`。只有 `sampler_task` 保留内部栈（100 Hz 硬节拍，
避免 PSRAM 访问抖动）。

- 这些任务不调用 `nvs_*` / SPI flash；SD 卡 `fopen` 走 SDMMC，不会关 flash cache。
- `task_poll` / `obs_report` 原来的 `vTaskDelete(NULL)` 早退路径改成
  「原地重试 / 空转」：静态 PSRAM 栈不会被 idle 释放，自删会漏。
- `task_poll` 的 2 KB 响应缓冲也优先放 PSRAM。
- 启动末尾新增预算日志：`int_largest >= 16 KB` 打 INFO，低于 16 KB 打 WARN。

这样做的效果：内部 RAM 只留 sampler 栈 + WiFi/LWIP/DMA/LVGL，预期 `int_largest`
从现场的 1.5 KB 回到 20 KB 左右（具体以启动日志为准）。

### 3.3 验证

构建：`build_idf.bat` → `BUILD_EXIT=0`（`data_capture_sim.bin` 已生成）。

烧录后应看到：

```
I (...) imu_logger: [cam] workers: live=up preview=up | int_free=... int_largest=...
I (...) imu_logger: [HEAP] system ready           free=... int_largest=...
I (...) imu_logger: [HEAP] int_largest=... B >= 16 KB target: internal heap healthy
I (...) imu_logger: [net] rssi=-45 ch=6 ip=192.168.100.xxx
I (...) imu_logger: [live] streaming enabled: long press Button A again to stop
I (...) imu_logger: [live] streaming started (250 ms/frame, POST /api/v1/live)
I (...) imu_logger: [live] frame 1 sent (xxxxx B, http=201)
I (...) imu_logger: [live] frame 2 sent ...
```

Web「摄像头」页应变成「推流中 · 640×480」，`seq` 持续增长；LCD 中间状态行
应出现 `Live: ON`（失败时是 `Live: no mem` / `Live: no WiFi` / `Live: no camera`）。

如果看到：

- `[HEAP] int_largest=... < 16 KB target` → P1 还没达标，把该行和 `[HEAP] system ready`
  发出来，下一步看是哪个库分配把大块切碎了；
- `[live] worker create failed (PSRAM stack)` → PSRAM 分配失败（检查启动日志里
  `Found 8 MB PSRAM device` / `PSRAM initialized`）；
- `[live] upload failed: http=0` 连续 5 次 → 内存问题已解决，剩下的是网络/服务端问题
  （见 P2）。

## 4. P2 / P3 进展

### P2：网络超时（只加观测，不猜）

- 板端 `housekeeping` 每 10 s 打一条
  `[net] rssi=… ch=… ip=…`；HTTP 超时的时候先看这条：
  - RSSI < -80 或 `not associated` → 先修 WiFi（天线/距离/信道/AP）；
  - RSSI 正常但服务端慢 → 看服务端日志。
- 服务端中间件新增慢请求日志（重启后生效）：

  ```
  [sensor-server] SLOW 1234 ms GET /api/v1/window
  ```

  若 `SLOW` 集中在 `/api/v1/window` 或 `/api/v1/sources`，说明是 UI 轮询的大查询
  把线程/DB 拖住了，而不是板端网络。
- 注意：这两项是**观测**，不改变超时行为；直播仍会在连续 5 次失败后自动停。

### P3：失败反馈（已做 LCD 路径）

`live_streaming_toggle()` 失败时通过 `live_set_status()` 写状态文本
（`Live: no mem` / `Live: no WiFi` / `Live: no camera`），housekeeping 每秒刷 LCD；
成功写 `Live: ON`，停止写 `Live: OFF`。按键回调只写文本，不直接碰 LVGL。

Web 的 `live_state` 上报这次没做：它需要新接口 + 板端从非阻塞任务发 POST，
而 LCD 已经能把「为什么没起来」显示出来。需要的话可以在这个基础上再加
`POST /api/v1/live/state` + 页面提示。

## 5. 附：关键日志原文

```text
W (53907) transport_base: Poll timeout or error, errno=Connection already in progress, fd=54, timeout_ms=10000
W (53909) imu_logger: [upload] attempt 2/3 failed ts=1795956299917 n=100 err=ESP_ERR_HTTP_WRITE_DATA http=0
E (53921) imu_logger: [live] task create failed (heap?)
...
I (54255) imu_logger: [HEAP] sampler(idle) free=8142836 min=8129196 int_largest=1536 | dma_free=5699 dma_largest=1536 dma_min=151 | psram=8137288
```
