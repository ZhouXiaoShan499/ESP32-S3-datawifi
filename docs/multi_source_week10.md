# 多源状态区分（第 10 周）

> 对应课程第 10 周「区分多个数据源的状态，而不是只看一个聚合数」。
>
> 第 9 周结束时，页面已经能主动问人「镜头是不是被挡住了」。但还有一个更基础的问题
> 没解决：**`uploads=0` 到底是什么意思？** 它可能是「板子还没开始采」，可能是
> 「IMU 探测失败」，也可能是「采过、但已经三小时没上报」。三种情况在页面上长得
> 一模一样，排障只能靠猜。本周期把每个源单独算成一个状态 + 数据年龄 + 归因明细。
>
> 相关代码：`server/main.py`（源注册表 + 四态判据 + `observations` 表 + 3 个新接口）、
> `main/main.c`（`obs_report_task`：每 60 s 上报 network/clock/imu 健康）、
> `server/static/*`（第 9 个分区「多源状态」）、`server/test_sources.py`（18 项自测，
> 不需要 torch）、`server/e2e_ui_check.py`（四态卡片与观测流水的 UI 断言）。

> **更新（P0/P1，2026-12-16）**：本文档描述的「六源四态」已扩展为**七源五态**
> （新增 `position` 源与 `no_fix` 橙态），并落地了 AP BSSID → 区域名的位置派生、
> `ap_locations` 登记表与页面登记卡片、Agent 位置应答。本文保留第 10 周原始设计作为
> 上下文；现行口径（五态判据、无解保鲜期、位置派生与登记、测试计数）以
> [`position_source_design.md`](position_source_design.md) 为准。

> **更新（时间口径，2026-12-16）**：补传 / 延迟到达的数据**按原观测时间解释**——
> `ts_ms` 可信（达到 `EPOCH_SANE_MS`）且不超前服务端接收时刻时，状态与上下文窗口以
> `ts_ms` 为准（`observed_at` / `time_basis=device`）；未对时（1970 基准）或超前时回退
> 服务端接收时刻（`time_basis=received`，容差 `SENSOR_CLOCK_SKEW_TOL_S` 默认 5 s）。
> 实现见 `server/main.py:301`（`CLOCK_SKEW_TOL_S`）、`:304`（`_observation_clock`）、
> `:319`（`_observation_time`）、`:324`（`_obs_time_sql`）；`GET /api/v1/context` 的 L1
> 原始明细带 `observed_at` / `time_basis` / `time_basis_cn`。**旧 network 观测（无
> `bssid`）不派生位置**。测试计数：`test_sources.py` 由 18 → **33 项**（含五态/无解保鲜期/
> 位置派生/时间口径）；`e2e_ui_check.py` 由 144 → **254 项**。

---

## 一、结论先行

| 要回答的问题 | 结论 | 证据 |
|---|---|---|
| 能不能区分「没试过」和「失败了」？ | 能。`never`（无任何证据）与 `failed`（最近一次证据是失败）是两个态 | `test_sources.py` 第 1/5 项 |
| 能不能区分「失败了」和「很久没更新」？ | 能。`failed` 与 `stale` 分开，陈旧用黄色不用红色 | 第 3/5 项 |
| 主动暂停会不会被误报成故障？ | 不会。暂停中的惯性数据仍是 `stale`，文案明确写「不是故障」 | 第 4 项 |
| 失败有没有原因？ | 有。任务 `error` / 语音 `status` / 板端观测 `detail` 三选一，取最近那条 | 第 5/7/10 项 |
| 板端能不能报「为什么没有数据」？ | 能。`POST /api/v1/observations`，固件每 60 s 报 network/clock/imu | 第 10/11 项 + 固件编译 |
| 数据证据和板端观测谁说了算？ | 谁更晚谁说了算，两边都不互相盖掉 | 第 12 项 |
| 会不会把 800 ms 轮询接口拖重？ | 不会。`/api/v1/devices` 字段集合一字未改，明细走独立的 `/sources` | 第 2 项 + UI 断言 |
| 每个源的「多久算陈旧」一样吗？ | 不一样。IMU 90 s、照片/语音 1 天、直播 5 s、网络/时钟 180 s | 第 3/8/11 项 |

**一句话**：没有新造一套监控面板，而是把首页 `/` 早就有的三态判据
（`FRESH`/`STALE`/`NO_DATA`）扩成四态、推广到全部六个源，并补上板端观测这条
「解释为什么」的证据链。

---

## 二、四态判据

### 状态定义（互斥）

| 态 | 中文 | 判据 | 配色 |
|---|---|---|---|
| `never` | 未尝试 | 没有任何成功或失败证据 | 灰 |
| `failed` | 失败 | 最近一次证据是失败 | 红 |
| `ok` | 成功 | 最近一次证据是成功，且年龄 ≤ 该源阈值 | 绿 |
| `stale` | 陈旧 | 最近一次证据是成功，但年龄 > 阈值 | 黄 |

唯一实现在 `_source_state(last_ok_at, last_fail_at, stale_after_s, now)`：

```python
if last_ok_at is None and last_fail_at is None:
    return SOURCE_STATE_NEVER
if last_fail_at is not None and (last_ok_at is None or last_fail_at >= last_ok_at):
    return SOURCE_STATE_FAILED
if (now - last_ok_at) > stale_after_s:
    return SOURCE_STATE_STALE
return SOURCE_STATE_OK
```

两个刻意的选择：

* **失败与成功同一时刻时判失败**（`>=`）。宁可多报一次故障，也不要让一条同秒的
  成功证据把刚发生的失败盖掉。
* **陈旧不是失败**。主动暂停周期上报、板子断电、WiFi 掉线都会让数据变陈旧，但
  最后一次采集本身是成功的。混成一个红灯，就会把「用户自己点了暂停」误报成故障 ——
  这正是第 6 周做 `device_control` 真相源时要避免的那类反推。

### 六个源与各自的证据

| 源 | 中文 | 成功证据 | 失败证据 | 陈旧阈值 |
|---|---|---|---|---|
| `imu` | 惯性数据 | `uploads.received_at` | `kind=capture` 任务 failed/timeout | 90 s |
| `camera` | 环境照片 | `photos.received_at` | `kind=camera` 任务 failed/timeout | 86400 s |
| `live` | 实时画面 | 内存最新帧 `received_at` | —（直播无失败记录） | `LIVE_TIMEOUT_S`=5 s |
| `voice` | 语音留言 | `voice_notes.status='ok'` | `status<>'ok'`（no_speech / asr_unavailable…） | 86400 s |
| `network` | 网络连接 | `observations(ok=1)` | `observations(ok=0)` | 180 s |
| `clock` | 时钟同步 | `observations(ok=1)` | `observations(ok=0)` | 180 s |

阈值按源的**天然节拍**定：IMU 每秒一批，90 s 没动静就不正常；照片和语音是按需的，
一天没拍很正常，不该报陈旧；直播 5 s 无帧即停；网络/时钟每 60 s 观测一次，180 s
（三个周期）没报才算陈旧。可用 `SENSOR_SOURCE_STALE_S="imu=30,clock=600"` 覆盖。

**数据源也接受观测**：`network`/`clock` 是「观测-only」源（本身不产数据批次），
但 `imu`/`camera`/`live`/`voice` 同样可以被板端报健康。两类证据取**较晚**的那条定状态：

* 照片刚入库、板端紧接着报「摄像头初始化失败 SCCB 无应答」→ 判 `failed`（数据盖不掉故障）；
* 板端报「IMU 自检失败」、随后真的上传了数据 → 判 `ok`（观测盖不掉事实）。

---

## 三、板端观测：补上「为什么」这条证据链

第 10 周之前，板端只报**数据**（upload / photos / live / voice）与**回执**
（tasks ack/fail/applied、events trigger）。服务端因此只能看到「有没有数据」，
看不到「为什么没有」。

### 新表 `observations`

```sql
CREATE TABLE IF NOT EXISTS observations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id   TEXT NOT NULL,
    source      TEXT NOT NULL,      -- imu/camera/live/voice/network/clock
    ok          INTEGER NOT NULL,   -- 1=成功 0=失败
    detail      TEXT,               -- 一句话原因或度量
    metrics     TEXT,               -- JSON：rssi_dbm/ip/epoch_s/read_errors…
    ts_ms       INTEGER,            -- 板端观测时刻（未对时时不可信）
    received_at REAL NOT NULL,      -- 服务端入库时刻（新鲜度只认这个）
    ip          TEXT
);
CREATE INDEX IF NOT EXISTS idx_obs_device_source
    ON observations (device_id, source, received_at);
```

三个设计取舍：

* **不做 `request_id` 幂等**。观测是周期日志，重试多一行不影响判据（状态只看最近
  一条）；加唯一键反而要板端维护序号。这与 `events`（板端按键，必须幂等）不同。
* **新鲜度只认 `received_at`**。板端未对时时 `ts_ms` 是 1970 起的开机秒数，
  与 `photos`/`live` 同口径：照收，但按 `EPOCH_SANE_MS` 标 `clock_synced=false`，
  绝不拿它参与新鲜度比较。
* **保留策略惰性生效**。`_prune_observations` 在每次写入时顺手删掉本源超龄行
  （`SENSOR_OBS_RETENTION_S`，默认 86400 s），不引入后台线程 —— 与
  `_expire_stale_tasks` / `_expire_stale_events` 同一套路。按 `(device_id, source)`
  删，不会误删别的设备或别的源。

### 固件 `obs_report_task`（`main/main.c`）

```c
#define OBS_API_PATH            "/api/v1/observations"
#define OBS_REPORT_PERIOD_MS    60000
#define OBS_TICK_MS             1000      /* 心跳：及时发现 WiFi 重连 */
#define OBS_TASK_STACK          5120      /* cJSON + 1 次 HTTP（同 loop_task） */
```

每 60 s（以及 WiFi 重连后立刻）上报三条：

| 源 | ok 判据 | detail / metrics |
|---|---|---|
| `network` | `s_wifi_connected`（拿到 L3 IP） | RSSI（`esp_wifi_sta_get_ap_info`）、IP、`link_up` |
| `clock` | `s_time_synced`（本次开机 SNTP 真的同步过：`time()` 过 `SNTP_MIN_VALID_EPOCH_S` 且 `s_sntp_sync_count > 0`；复位后 RTC 残留的有效纪元不算，2027-01-01 收紧） | `epoch_s`、`synced` |
| `imu` | `s_accel != NULL`（I2C 探测 + WHO_AM_I + 唤醒 + 量程都过了） | `initialized`、`read_errors` 累计 |

四个实现要点：

1. **独立任务，优先级 2（最低）**。每条观测是一次阻塞 HTTP（最长
   `TASK_HTTP_TIMEOUT_MS`=5 s），三条最坏 15 s。塞进 `housekeeping` 会连累
   每 100 ms 的 UI 刷新与每 5 s 的 WiFi 自愈 —— 与 `loop_task` 独立于
   `task_poll_task` 的理由完全一致（见 `main.c` 里那段注释）。
2. **掉线本身报不出去**（没网），所以刻意不在断网时重试。服务端会看到 network
   观测停止更新 → 判「陈旧」，这正是想要的语义。
3. **RSSI 以前只在开机扫描诊断里打印过**（`wifi_scan_probe_dump`），运行期从不上报。
   这里第一次把它变成可观测事实：「有 IP 但 RSSI=-88」和「有 IP 且 RSSI=-45」
   是两种完全不同的现场。
4. **新增 `s_imu_read_errors` 计数**，在 sampler 的 `app_accel_read` 失败分支 +1。
   板端原本没有专门的 IMU 健康标志（健康隐含在 `s_accel` 非空里），这个计数用来
   区分「初始化好了但总线偶发出错」和「根本没探测到」。

> **固件只做了编译验证，没有上板实测。** 本机用 ESP-IDF v5.4.3
> （`build_idf.bat` 自动对账 `build/config.env` 记录的版本）编译通过，
> `BUILD_EXIT=0`，ELF 里能查到 `obs_report_task` 与 `/api/v1/observations`。
> 真板上的 60 s 节拍、RSSI 读数、重连补报需要烧录后核对串口 `[obs]` 日志。

---

## 四、服务端接口

| 接口 | 方向 | 说明 |
|---|---|---|
| `POST /api/v1/observations` | 板端 → 服务端 | 上报一条观测。`SENSOR_TOKEN` 非空时要 Bearer（与 upload/tasks 同口径）。回执带该源**当前算出来的四态**，板端串口因此能直接看到「上报 network ok → 服务端判为成功」 |
| `GET /api/v1/sources?device_id=…` | Web | 六源四态明细 + 四态计数。`device_id` **必填** |
| `GET /api/v1/observations?device_id=&source=&limit=` | Web | 观测历史（下钻排障），`limit` 1-200，默认 20 |

`/sources` 每源返回：

```json
{
  "source": "clock", "name_cn": "时钟同步", "evidence": "observations",
  "state": "failed", "state_cn": "失败",
  "age_s": 12.3, "age_text": "12 秒", "stale_after_s": 180.0,
  "last_ok_at": 1795935515.0, "last_ok_at_str": "2026-11-29 14:58:35",
  "last_fail_at": 1795935520.0, "last_fail_at_str": "2026-11-29 14:58:40",
  "fail_reason": "SNTP 未同步（epoch 不可信）",
  "ok_count": 1, "fail_count": 1,
  "note": "最近一次证据是失败：SNTP 未同步（epoch 不可信）。",
  "observation": { "detail": "…", "metrics": {"epoch_s": 12345678},
                   "clock_synced": false, "received_at_str": "…" },
  "extra": {}
}
```

`note` 是**一句话归因**，四态本身只是标签：

* `never` → 「还没有任何成功或失败证据」；观测-only 源额外说明「未尝试不等于失败」；
  直播额外说明「证据只在内存保留最新一帧」。
* `failed` → 「最近一次证据是失败：<原因>」。
* `stale` → 「上次成功在 X 前，超过 Ns 阈值」；**若 `imu` 且正在暂停**，追加
  「周期上报正被主动暂停，陈旧是预期行为，不是故障」。
* `ok` → 「X 前刚更新」。

### 为什么不动 `/api/v1/devices`

那个接口被页面**每 800 ms** 轮询一次，必须保持轻量。四态明细每源要查最近成功/失败
证据与观测明细，是「点开才看」的下钻接口。所以：

* `/devices` 的 SQL、字段集合、返回结构**一字未改**（`test_sources.py` 第 2 项与
  UI 断言各钉了一次字段集合）；
* 明细走独立的 `/sources` + 独立的页签，只在该页签可见时按节流跟刷。

### 校验口径

`validate_observation` 与既有板端接口同风格，其中一条特别重要：

> **`ok` 只接受布尔或 0/1，`"false"` 这种字符串必须拒掉。**
> 它在 Python 里是真值，会把一次失败观测静默记成成功 —— 正好是四态模型最怕的
> 假阳性。板端 cJSON 写 `true/false`、脚本写 `1/0`，两种都收。

其余：`source` 必须在注册表里（未知源 400）、`detail` 截断到 200 字、
`metrics` 必须是 JSON 对象且重新序列化后 ≤1024 字、`ts_ms` 必须是整数、
`device_id` 走同一套字符白名单（防存储型 XSS 与目录穿越）。

---

## 五、前端（第 9 个分区「多源状态」）

* 顶栏设备选择复用，不新造一套。
* 四态计数条：`N 个成功 / N 个陈旧 / N 个失败 / N 个未尝试`。
* 六张卡片，左边框按态着色（绿/黄/红/灰），每卡带 `data-source` 与 `data-state`
  两个属性（便于自动化断言按源定位）。卡内：源名 + 态 chip + 数据年龄 +
  一句话归因 + 证据类型/成功失败次数/阈值/最近成功失败时刻/板端最近观测。
* 徽标优先级：有失败 → 红「N 个源失败」；否则有陈旧 → 黄；否则有成功 → 绿；
  全未尝试 → 灰。
* 观测流水表（最近 12 条）：上报时间 / 源 / 结果 chip / 说明 / 板端时刻 / 对时可信与否。
* 渲染一律 `createElement` + `textContent`：`detail`/`note` 是板端上报的自由文本，
  拼 `innerHTML` 等于把存储型 XSS 的入口开给任何能 POST 观测的客户端。
* 常量 `OBS_HISTORY_LIMIT` / `SOURCE_STATE_ORDER` 放在文件靠上处 —— 深链直达
  `#tab=sources` 时首轮 `poll()` 就会调 `refreshSources()`，留在后面会命中 TDZ
  （与第 9 周 `VISION_ASK_LIMIT` 同一个坑）。

---

## 六、复跑

```bash
# 1) 四态判据自测（18 项断言，独立临时库，**不需要 torch**）
python server/test_sources.py
#   照片用最小 JPEG（入库只校验魔数），语音行直接写库（语音管线由 test_voice.py 覆盖），
#   因此本脚本只钉状态判据：四态互斥 / 数据年龄 / 暂停≠故障 / 归因不被盖掉 /
#   观测校验 / 保留策略 / 设备隔离 / 鉴权 / 阈值可配置 / devices 不变重。

# 2) UI 端到端（需要本机 Edge/Chrome 无头模式，144 项）
python server/e2e_ui_check.py
#   最后一组断言：HTTP 模拟固件上报 network(ok)/clock(失败) → #tab=sources 渲染
#   六源卡片、四态计数、失败归因、观测流水；同时断言 /devices 字段集合没变。
#   这组开头先读一次 /sources 触发惰性超时、再补一批周期上报：第 12 节故意留了
#   「领取却不回执」的任务，它 60 s 后判 timeout 且 completed_at 记的是判定那一刻，
#   会成为 imu 的失败证据。整轮耗时不定，不按这个顺序钉住证据，imu 断言会时红时绿。

# 3) 板端固件编译（需要 ESP-IDF；本机 v5.4.3）
build_idf.bat          # 结果写进 build_log.txt，看 BUILD_EXIT=0

# 4) 起服务看页面
python server/main.py
#   http://127.0.0.1:8000/ui/ → 「多源状态」tab
```

---

## 七、已知限制（别当成 bug）

1. **直播证据只在内存**。`live` 的成功证据是 `_live_frames` 里的最新一帧，
   停推 `LIVE_STALE_EVICT_S`（600 s）后连最后一帧也被释放，该源会回到 `never`。
   读路径刻意不淘汰（与 `GET /api/v1/live` 的「已停止（保留最后一帧）」UX 一致），
   但淘汰点到了就没有证据了。要让它记住「曾经推过流」，得把直播标记落库 ——
   本周刻意不做，因为那会给连续流加上逐帧写库的代价。
2. **`network`/`clock` 的 `never` 不代表坏**。板端固件没烧新版本、或还没到第一个
   60 s 周期时，这两个源就是 `never`。文案里明确写了「未尝试不等于失败」。
3. **观测失败原因取自 `detail`**，板端没给 `detail` 时退回「板端上报失败」。
   服务端不猜原因。
4. **陈旧阈值是拍的，不是测的**。90 s / 180 s 来自「IMU 每秒一批、观测每 60 s 一次」
   的节拍推算，现场若改了上报周期，应同步用 `SENSOR_SOURCE_STALE_S` 调阈值。
5. **固件未上板实测**（见第三节的说明）。编译通过 ≠ 现场跑通。
6. **`/sources` 不做全设备聚合**。`device_id` 必填：全设备 × 六源的下钻查询代价不小，
   而这个接口只服务「当前选中设备」的页签。要看全局概览仍用 `/devices` 与 `/health`。

---

## 八、变更清单

| 文件 | 变更 |
|---|---|
| `server/main.py` | 源注册表 `SOURCE_SPECS`/`SOURCE_ORDER` + 四态常量与中文 + `_source_state`；`observations` 表与索引；`validate_observation`；`_observation_view`/`_obs_latest`/`_prune_observations`/`_task_fail_summary`/`_fmt_age`/`_source_note`/`_device_sources`；3 个新路由 |
| `main/main.c` | 新增「多源观测上报」一节：`OBS_*` 宏、`s_imu_read_errors`、`obs_post`、`obs_report_network/clock/imu`、`obs_report_task`；sampler 读失败分支 +1 计数；app_main 创建任务（优先级 2） |
| `server/static/index.html` | 第 9 个分区按钮 + `panel-sources`（四态计数条 / 六卡网格 / 说明 / 观测流水表）+ `.src-*` CSS |
| `server/static/app.js` | `OBS_HISTORY_LIMIT`/`SOURCE_STATE_ORDER`（TDZ 安全位）、`sourcesState`、`renderSourceCounts`/`renderSources`/`renderObsHistory`/`refreshSources`；`TABS` 与 `refreshTab` 接入；主轮询的设备变化补刷与节流跟刷 |
| `server/test_sources.py` | 新增，18 项断言，不需要 torch |
| `server/e2e_ui_check.py` | 新增第 20 组：观测上报 → 四态卡片 → 观测流水 → `/devices` 不变重（144 项）；开头先触发惰性超时再补一批上报，避免第 12 节遗留任务的 60 s 超时让 imu 断言时红时绿 |
| `.github/workflows/ci.yml` | `server-tests` job 增加 `test_sources.py` 步骤（六个自测脚本 → 七个） |
| `README.md` / `PROJECT_STRUCTURE.md` | 同步目录树、接口表、测试表、库表数（九张 → 十张）、分区数（8 → 9） |

---

## 九、与前几周的对应关系

| 周 | 解决的问题 | 第 10 周怎么用上了它 |
|---|---|---|
| 第 5/6 周 | 接收/存储 + 任务闭环 | `uploads` 是 imu 的成功证据；`tasks` 的 failed/timeout 是失败证据 |
| 第 6 周 | `device_control` 真相源 | 暂停中的陈旧明确标「不是故障」，不靠「批次数为 0」反推 |
| 第 7 周 | 按需照片 + 保留策略 | `photos` 是 camera 的成功证据；`purged_at` 单列计数，失效不等于没拍过 |
| 第 8 周 | 视觉推理 → 可理解反馈 | 「一句话归因」的文案风格沿用第 8 周的 `describe()` 思路 |
| 第 9 周 | 视觉事件 → 主动询问 | 询问解决「判出问题后主动问人」；本周解决「问题本身能不能被区分出来」。两者互补：四态里的 `failed` 是询问的上游事实 |
| 首页 `/` | 三态 `FRESH`/`STALE`/`NO_DATA` | 本周把它扩成四态并推广到六源；老页面判据保持独立，未改动 |