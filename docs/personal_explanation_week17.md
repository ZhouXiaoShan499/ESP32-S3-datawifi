# 第 17 周：个人项目迁移说明（sensor_evidence 复用模块）

> 目标：把本项目里**与框架无关**的口径抽成一个可单独拷走的模块，换成另一种输入
> 场景（CSV 时间序列回放）也能跑通核心用例；附一处真实的小修改 diff 与前后对照。
> 模块目录：`personal_migration/`　纯标准库（**不依赖 FastAPI / SQLite / torch**）

---

## 一、抽了什么（为什么是这三组）

| 抽取内容 | 原实现（`server/main.py`） | 迁移后（`personal_migration/sensor_evidence.py`） |
|---|---|---|
| 五态判据 | `_source_state`（`:674`） | `source_state(...)` + `SourceHistory` |
| 原观测时间口径 | `_observation_clock`（`:308`） | `observation_clock(ts_ms, received_at, ...)` |
| 补传 / 迟到标记 | `_backfill_meta`（`:426`） | `backfill_meta(...)` |
| `msg_id` 校验与幂等 | `_parse_msg_id`（`:414`）+ `(device_id, msg_id)` 唯一索引 | `parse_msg_id(...)` + `MessageLedger`（内存账本） |

选这三组的原因：它们都是**纯规则**（不碰数据库、不碰 HTTP、不碰模型），却被多数
传感器 / 物联网小项目反复重写；判据的边界（同刻判失败、未对时回退、严格大于阈值、
无解保鲜期）最容易写错，值得独立成模块并钉上测试。

```
personal_migration/
├── sensor_evidence.py     # 可复用模块（纯标准库）
├── replay_csv.py          # 替代输入场景：CSV 时间序列回放 → 模块
├── sample_stream.csv      # 回放样例（12 行，覆盖重复/补传/未对时/旧失败/无解/拒绝）
└── test_module.py         # 独立自测（61 项断言，无 FastAPI/SQLite）
```

---

## 二、输入 → 状态 → 输出

### 2.1 输入

**直接调用**：`MessageLedger.accept(device_id, msg_id, payload, received_at, ts_ms=None, late_for_task=False)`；
`SourceHistory.add(source, outcome, ts_ms, received_at)`，`outcome ∈ {ok, fail, no_fix}`。
时间单位固定：`ts_ms` 为 epoch 毫秒，`received_at / now` 为 epoch 秒。

**回放场景（CSV）**：`sample_stream.csv` 列：

```
seq,device_id,msg_id,source,outcome,ts_ms,received_at,late_for_task,note
```

每行 = 一条按到达顺序记录的消息；`ts_ms` 可缺失/不可信（如未对时的 `12345`），
`msg_id` 可重复或非法，`received_at` 是服务端/回放器收到它的时刻。

### 2.2 状态

| 状态 | 存放位置 | 语义 |
|---|---|---|
| 每设备每源最近证据 | `SourceHistory._last[source] = {ok, fail, no_fix}` | 只保留**观测时刻**更晚的值（乱序旧证据不覆盖新值） |
| 幂等账本 | `MessageLedger._by_key[(device_id, msg_id)]` | 同设备同 `msg_id` 只落首次记录；跨设备隔离；`msg_id` 缺省不去重 |
| 时钟可信判定 | `observation_clock` | `ts_ms ≥ EPOCH_SANE_MS(1_600_000_000_000)` 且 `ts_ms/1000 ≤ received_at + 5s` → 取 `min(ts, recv)`、依据 `device`；否则回退 `received_at`、依据 `server` |
| 五态 | `source_state` 纯函数 | `never / failed / no_fix / ok / stale`，判定顺序写死、互斥 |

五态判定顺序（与 `server/main.py:674` 完全一致）：

```
无任何证据                                      → never
最近一次尝试是失败（fail ≥ ok 且 fail ≥ no_fix）  → failed     （同刻判失败）
no_fix ≥ ok 且 now - no_fix ≤ no_fix_hold_s     → no_fix     （保鲜期缺省 = stale_after_s）
从未成功过（但有尝试）                           → stale
now - last_ok_at > stale_after_s                → stale
其余                                             → ok
```

默认源表（与页面七源一致）：`imu 90s / camera 86400s / live 5s / voice 86400s /
network 180s / clock 180s / position 300s（no_fix_hold 300s）`。

### 2.3 输出

**单条消息决定**：`{accepted, duplicate, idempotent, error?, record}`，`record.backfill` 含
`origin_at / time_basis(device|server) / time_basis_cn / received_at / backfill_s /
backfilled / late_for_task`；`backfill_s` 仅 `device` 依据时给出，严格大于
`BACKFILL_FLAG_S(15s)` 才 `backfilled=true`。

**每设备各源状态**：`{source, state, state_cn, last_ok_at, last_fail_at, last_no_fix_at, age_s}`。

**回放样例实际输出**（`python personal_migration/replay_csv.py`，节选）：

```
CSV 回放：sample_stream.csv（12 行）→ 接收 11（新记录 10，重复 1），拒绝 1；补传 1，迟到留档 0；评估时刻 now=1766299999.0
| seq | msg_id      | source/outcome  | 决定                     | time_basis | backfill_s | backfilled |
| 5   | obs-net-0001| network/ok      | 重复（幂等，返回首次记录）| device     | 0.0        | False      |
| 6   | obs-net-0002| network/fail    | 接收                     | device     | 70.0       | True       |
| 9   | obs-voc-0001| voice/ok        | 接收                     | server     | None       | False      |
| 11  | x           | imu/ok          | 拒绝（invalid 'msg_id'…） | —          | —          | —          |
| 12  | obs-net-0001| network/ok      | 接收（另一设备，不重复）  | device     | 0.0        | False      |

设备 demo-dev-01 最终五态：imu=ok、camera=failed、live=never、voice=ok、network=ok（last_ok=T-100 > last_fail=T-130）、clock=stale、position=no_fix
设备 demo-dev-02 最终五态：network=ok，其余 never
```

回放同时钉住的边界：seq6 的旧失败补传 70 s 后到，仍按原观测时间 `T-130` 归档，
`backfill_s=70.0 / backfilled=true`，但没有翻掉 `T-100` 的成功（network 仍 ok）；
seq9 板端未对时（`ts_ms=12345`）回退 `received_at`，`time_basis=server`、`backfill_s=None`。

---

## 三、一个失败处理（重点：板端时钟不可信）

**故障**：板端 SNTP 未同步时 `ts_ms` 是「开机以来的毫秒数」（如 `12345`），不是真实
epoch。若直接拿它和 `received_at` 比大小，会得到荒诞的「几十年前的数据」——要么全判
陈旧，要么补传延迟算成天文数字，或被当成超前时钟。

**处理**（`observation_clock`）：

1. `ts_ms` 为空/不可解析，或 `< EPOCH_SANE_MS`（2020-09-13，未对时）→ 回退
   `received_at`，`time_basis="server"`；
2. `ts_ms/1000 > received_at + 5 s`（板端时钟超前过多）→ 同样回退 `received_at`；
3. 可信范围内但略超前（≤5 s）→ 取 `min(ts, received_at)` 并保留 `device` 依据；
4. 回退后 `backfill_s=None`、`backfilled=false`——**未对时不计补传延迟，也不谎报补传**。

**已钉住的用例**（`test_module.py`）：`clock.unsynced_below_sane_falls_back`、
`clock.future_beyond_tol_falls_back`、`clock.future_within_tol_clamped_to_recv`、
`backfill.unsynced_server_basis`、`replay.seq9_server_basis`。

其它失败路径同样显式返回而不是抛异常吞掉：非法 `msg_id` → `accepted=false, error=…`
（回放 seq11）；重复消息 → `duplicate=true` 返回首次记录（seq5）；未知 `outcome` →
`ValueError`；未知源 → `KeyError`。

---

## 四、一处小修改 diff 与修改前后对照

迁移「迟到/补传标记」口径时，本项目里对应的真实小修改（提交 `3933c89`）：
**迟到上传到达前先做惰性过期**，否则任务其实已过有效期却没被查过时，迟到数据会被
错误地当成「实时完成」。

```diff
--- a/server/main.py
+++ b/server/main.py
@@ def store_upload(data, ip=None):
         conn.execute("BEGIN IMMEDIATE")
+        # 先把过期未终态任务惰性判 timeout：否则「任务其实已过有效期、但还没人
+        # 查过它」时，迟到上传会把它错误地置成 completed（第 15 周）。
+        _expire_stale_tasks(conn, data["device_id"])
         if request_id:
             row = conn.execute(
                 "SELECT id FROM uploads WHERE request_id=?", (request_id,)

@@ def _store_photo_row(data):
         conn.execute("BEGIN IMMEDIATE")
+        # 同 store_upload：迟到照片到达前先把已过期任务判 timeout，再决定 late。
+        _expire_stale_tasks(conn, data["device_id"])
         if request_id:
             row = conn.execute(
                 "SELECT id FROM photos WHERE request_id=? AND purged_at IS NULL"
```

**修改前后对照**（确定性用例 `server/test_faults.py` 的 `F08_late_upload_after_timeout_cancel`，
固定时钟 `T0=1766300000`，采集任务超时 10 s 后补传 2 点）：

| 项 | 修改前（首跑） | 修改后 |
|---|---|---|
| 任务状态 | `submitted → completed`（被迟到上传「复活」） | 保持 `timeout` |
| 上传回执 `late` | `false` | `true` |
| `uploads.late_for_task` | `0` | `1` |
| 数据是否入库 | 入库（但被误归为实时完成） | 入库为历史留档，不改任务结论 |
| 用例结果 | 失败 | `[PASS]`（14/14 通过） |

> 在独立模块里，这一判定被拆成显式输入：由调用方先确定任务是否终态，再把
> `late_for_task=True` 交给 `MessageLedger.accept(...)`；模块只负责把迟到标记与补传
> 元数据如实写进记录（`ledger.late_flag` 断言覆盖），不替调用方猜任务状态。

---

## 五、回归记录

| 检查 | 命令 | 结果 |
|---|---|---|
| 独立模块自测 | `python personal_migration/test_module.py` | **61 项断言全部通过**；断言 `sqlite3`/`fastapi` 未进入 `sys.modules` |
| CSV 回放 | `python personal_migration/replay_csv.py` | 12 行 → 接收 11（新 10 / 重复 1）/ 拒绝 1 / 补传 1；两设备五态符合预期 |
| 确定性故障自测 | `python server/test_faults.py` | 14/14 通过（F01–F14） |
| 同步 / 提醒 | `python server/test_sync.py` / `python server/test_reminders.py` | 11 项 / 19 项通过 |
| 其余接口套件 | `test_receive / test_photos / test_voice / test_sources / test_context / test_events / test_agent / test_capture_permission / test_synergy` | 全部 `RC=0` |
| 机密检查 | `python check_secrets.py`（仓库根） | 干净（116 个跟踪文本文件） |
| 固件编译 | `cmd //c build_idf.bat` | `BUILD_EXIT=0`（bin SHA-256 见 `docs/release_candidate.md`） |

---

## 六、怎么迁到个人项目

1. 只需要拷贝 `personal_migration/sensor_evidence.py` 单文件（纯标准库）；
2. 输入换成你自己的时间序列（CSV / MQTT / 串口日志……），每行准备
   `device_id, msg_id, source, outcome, ts_ms, received_at`；
3. 用一个 `MessageLedger` 去重并计算补传标记（`backfill_meta`），用每设备一个
   `SourceHistory` 累计证据并在查询时 `state(source, now)` 拿五态；
4. 若源名/陈旧阈值不同，传自定义 `specs` 给 `SourceHistory(specs=...)`；
5. 改完先跑 `python personal_migration/test_module.py` 钉住边界。
