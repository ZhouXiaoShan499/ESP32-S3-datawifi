# 根据多源证据组织交互上下文（第 11 周）

> 对应课程第 11 周「根据多源证据组织交互上下文」。
>
> 第 10 周把六个源各自算成一个状态，解决了「`uploads=0` 到底是什么意思」。但状态
> 本身只是一个结论，人接着会问两件事：**你凭什么这么说？** 以及 **还有什么没确认？**
> 本周期把结论拆回三层可追溯的数据，并让系统明确区分「我已经知道的」和「我要问你的」，
> 遇到互相矛盾的证据时摆出来而不是静默取一条。
>
> 相关代码：`server/main.py`（三层组装 + 六条规则 + 四条冲突检测 + `context_conflicts`
> 表 + 2 个新接口）、`server/agent/tools/context.py`（`query_context` 工具）、
> `server/static/*`（第 10 个分区「交互上下文」）、`server/test_context.py`
> （18 项自测，不需要 torch）、`server/e2e_ui_check.py`（第 21 组，28 条 UI 断言）。

> **更新（2026-12-16，ctx-3 / 第 13 周）**：规则集已由 R1–R6（ctx-1）/ R1–R7（ctx-2）
> 扩为 **R1–R10（`CONTEXT_RULE_VERSION="ctx-3"`，`server/main.py:610`/`:635`）**：
>
> - **R3 时间口径**：板端 `ts_ms` 可信（达到 `EPOCH_SANE_MS`）且不超前时按**原观测时间**解释
>   （`observed_at` / `time_basis=device`；补传回看当时），未对时或超前时回退服务端接收时刻
>   （`time_basis=received`，容差 `SENSOR_CLOCK_SKEW_TOL_S` 默认 5 s）；L1 原始明细新增
>   `observed_at` / `time_basis` / `time_basis_cn` / `evidence_type`（观测 / 模型推断）。
> - **R9 模型推断不是观测**：`vision_results` 以 `origin=model_inference`、
>   `is_model_inference=true`、`evidence_type=model_inference` 单列（文本写明「模型推断，
>   不是观测事实，不解释为危险」）；已知事实里以 `inference#vision_results#…` 单独列出。
> - **R10 待确认回答短期有效**：`context_answers` 表 + TTL `SENSOR_CONTEXT_ANSWER_TTL_S`
>   （默认 600 s）+ `POST /api/v1/context/pending/answer`（未知 404、不可回答 409
>   `NOT_ANSWERABLE`）+ `clarified` 段 + reply「已澄清（用户回答，短期有效）：」；
>   回答只作短期澄清事实，不改底层源状态，过 TTL 后该项重新回到待确认。
> - 测试计数：`test_context.py` 18 → **21 项**；`e2e_ui_check.py` 172 → **254 项**
>   （含规则条 R1–R10、模型推断徽标、原始明细类型/时间口径列、待确认回答 → 已澄清闭环）。
> - 第 13 周补充：视觉推理运行在近端边缘主机，`/api/v1/vision/status` 固定标
>   `runtime_location=near_edge_host_pc`、`target_device_inference=false`、
>   `acceptance_note=近端边缘验证，目标设备验收待补`；Agent `query_context` 的
>   `_position_answer` 按 position 五态如实作答、绝不生成坐标。详见
>   [`runtime_capabilities_week13.md`](runtime_capabilities_week13.md)。
>
> 下文保留第 11 周原始记录（六条规则 / ctx-1 口径为历史原文）；现行口径以本更新块与
> `server/main.py:610`/`:635` 为准。

---

## 一、结论先行

| 要回答的问题 | 结论 | 证据 |
|---|---|---|
| 结论能不能追回到具体某条记录？ | 能。每条原始观测带 `表名#主键`，派生状态带 `evidence_refs` 指回去 | `test_context.py` 第 2 项 |
| 要不要求设备端同时采样？ | **不要求**。每个源各有自己的有效时间窗，只判「这条证据还在不在自己窗口内」 | 第 3 项 |
| 板子没对时怎么办？ | `ts_ms` 达不到 `EPOCH_SANE_MS` 就不当时刻用，新鲜度一律只认服务端接收时刻 | 第 4 项 |
| 缺失算不算故障？ | 不算。`never` 只进「待确认」，回复里明确写「未尝试不等于失败」 | 第 1/10 项 |
| 两条证据互相矛盾怎么办？ | 列进 `conflicts`，给出「哪条更晚」和处置建议，两条原文都保留 | 第 5/6/7/8 项 |
| 主动暂停导致的陈旧会被当成矛盾吗？ | 不会。进 `explained`（豁免），文案写「陈旧是预期行为，不是故障」 | 第 9 项 |
| 规则口径改了，旧样例还解释得通吗？ | 解释得通。每条记录和每条留档都存 `rule_version` | 第 11/13 项 |
| 冲突样例留得下来吗？ | 留得下来。读上下文时命中规则就落库，同规则同类型 300 s 内只留一条 | 第 12/18 项 |
| 会不会把 800 ms 轮询接口拖重？ | 不会。`/api/v1/devices` 字段集合一字未改，明细走独立的 `/context` | 第 16 项 + UI 断言 |
| 页面和 AI 助手会不会各说一套？ | 不会。两边读的是同一份 `reply` 字符串 | 第 17 项 + `test_agent.py` |

**一句话**：没有新造一套推理引擎，而是把第 10 周的四态判据**摊开成三层可追溯的证据**，
再用六条写死的规则把「已知 / 待确认 / 矛盾 / 豁免」分开说清楚。

---

## 二、三层关系

| 层 | 常量 | 中文 | 是什么 | 主键形式 |
|---|---|---|---|---|
| L1 | `CONTEXT_LAYER_RAW` | 原始观测 | 数据库里具体某一行（或内存里某一帧） | `uploads#3`、`photos#2`、`observations#7`、`tasks#req-…`、`voice_notes#4`、`memory#12` |
| L2 | `CONTEXT_LAYER_DERIVED` | 派生状态 | 六个源各自的四态 + 数据年龄 + 归因 | `imu` / `camera` / `live` / `voice` / `network` / `clock` |
| L3 | `CONTEXT_LAYER_DECISION` | 交互决策 | 还没收口的询问、还没执行完的任务 | `events#req-…`、`tasks#req-…` |

三层是**引用关系，不是复制关系**：

```
L3  events#req-abc  「镜头是不是被挡住了？」
      └─ evidence_refs: photos#2, derived#camera
L2  camera → failed（最近一次证据是失败）
      └─ evidence_refs: photos#2, observations#7, tasks#req-xyz
L1  photos#2        成功  640×480   服务端 16:02:45 接收  窗口 86400 s 内
    observations#7  失败  「摄像头初始化失败（OV2640 未响应）」  窗口 86400 s 内
    tasks#req-xyz   失败  camera 任务 timeout
```

页面上「三层数据对照」表就是横着看这条链：**一行一个源**，列出它的 L1 证据 ID、
L2 态 chip、L3 待办、有效时间窗、规则号。任何一句结论都能顺着 ID 查到原始行。

### 为什么 L1 每源最多 3 条

`_ctx_raw_evidence` 每源只取：最近一条成功 + 最近一条失败 + 最近一条板端观测
（全设备 ≤13 条）。因此这个接口的代价
**与历史总量无关，只与源数有关** —— 十万批数据也不会让它变慢。要看全量流水仍用
`/api/v1/history`、`/api/v1/observations`、`/api/v1/tasks`。

### L3 为什么要先跑惰性过期

`_device_context` 进门先跑 `_expire_stale_tasks` + `_expire_stale_events`。否则一个
早已超过 `TASK_DEFAULT_TIMEOUT_S`（60 s）的任务会被算成「正在等板子」，与
`/tasks`、`/sources` 的口径互相矛盾 —— 同一个系统里两个接口对同一件事给出两种说法，
比给出错的说法更糟。`test_context.py` 第 14 项专门钉了这一点。

---

## 三、六条规则（写死，可解释）

规则表 `CONTEXT_RULES` 随接口一起返回，页面顶部逐条列出，规则版本 `CONTEXT_RULE_VERSION = "ctx-1"`。

> 本节记录的是第 11 周交付时的 `ctx-1` 口径。第 12 周加入 `R7`（用户纠错优先）后
> 版本递增为 `ctx-2` —— 这正是 `rule_version` 逐行留档要解决的场景：
> `ctx-1` 时期检出的冲突样例，仍按 `ctx-1` 的规则解释得通。

| 规则 | 内容 | 落在哪 |
|---|---|---|
| `R1` | 源新鲜度：距最近一次成功证据超过该源 `stale_after_s` 即判陈旧 | L2 的 `ok`/`stale` |
| `R2` | 证据先后：成功与失败取较晚者定状态，同一时刻判失败 | L2 的 `failed`、C1/C4 的处置建议 |
| `R3` | 时钟可信：`ts_ms` 达到 `EPOCH_SANE_MS` 才当 epoch 用，否则只用服务端接收时刻 | L1 的 `device_ts_usable`、`clock#trust` 事实、C3 |
| `R4` | 缺失不等于失败：没有任何证据判未尝试，只进待确认，不算故障 | L2 的 `never`、`src#*` 追问 |
| `R5` | 冲突显式化：两条证据互相矛盾时列进 `conflicts`，不静默取一条 | C1–C4、L3 的 `rule_id` |
| `R6` | 可解释优先：主动暂停导致的陈旧进 `explained`，不算冲突 | 豁免块 |

**规则是有限的、写死的**，不是学出来的，也不是让模型现场发挥的。这样每一句解释都能
指到一个规则号，改了口径就递增 `rule_version`，旧留档仍然按当年的规则解释得通。

### 有效时间窗：为什么不做时间戳对齐

课程明确写了「不要求设备端同时采样」。六个源的节拍本来就差几个数量级：

| 源 | 窗口 | 为什么 |
|---|---|---|
| `imu` | 90 s | 每秒一批，90 s 没来就是真没在采 |
| `camera` | 86400 s（1 天） | 照片是按需拍的，不是周期流 |
| `voice` | 86400 s（1 天） | 留言同上 |
| `live` | 5 s（`LIVE_TIMEOUT_S`） | 直播是连续流，5 s 没帧就是停了 |
| `network` / `clock` | 180 s | 固件每 60 s 报一次观测，留 3 个周期的余量 |

所以判据是「**这条证据还在不在自己的窗口内**」（`within_window`），而不是「六个源的
时间戳对不对齐」。后者在这块板子上根本做不到：没对时时 `ts_ms` 是 1970 起的开机秒数，
拿它去对齐只会算出假结论 —— 这正是 `R3` 存在的原因。

`test_context.py` 第 3 项用「照片刚入库（窗口内）+ 400 s 前的上传（窗口外）」钉住了
这一点：同一时刻两条证据，一条算数一条不算，各自按自己的窗口判。

---

## 四、四条冲突检测

`_ctx_conflicts` 只查这四种，命中就摆出来：

| 编号 | 矛盾 | 触发条件 | 处置建议 |
|---|---|---|---|
| `C1` | 板端报摄像头失败，但窗口内有新照片 | `observations(camera, ok=False)` + `photos` 成功且窗口内 | 按 R2 取较晚者，明说「照片更晚」还是「观测更晚」 |
| `C2` | 网络观测正常，但惯性数据没有更新 | `observations(network, ok=True)` 窗口内 + `imu` 是 `stale`/`never` | 链路通不等于在采；先确认是否主动暂停，不要据此判网络故障 |
| `C3` | 板端报未对时，但上传带着可信 epoch | `observations(clock, ok=False)` 窗口内 + 任一证据 `device_ts_usable` | 按 R3 两条都留：新鲜度只用服务端时刻，对时状态以较晚观测为准 |
| `C4` | 视觉询问还没收口，但该源已经恢复正常 | 有 `pending`/`ack` 的 `vision_*` 事件 + `camera` 判 `ok` | 询问可能已过时，人可以直接忽略，不必再重拍 |

两个刻意的选择：

1. **不静默取一条**。C1 的 `resolution` 会明写「观测更晚，以它为准；另一条只作历史
   参考」，两条证据的原文和 ID 都在 `evidence_refs` 里。`test_context.py` 第 5 项验
   「观测更晚」，第 8 项补拍一张照片后验「照片更晚」—— R2 两个方向都钉住了。
2. **豁免与冲突分开**。主动暂停周期上报导致的 `imu` 陈旧是**预期行为**，进
   `explained` 而不是 `conflicts`（R6）。把它算成矛盾会让「冲突」这个信号贬值：
   一个天天报矛盾的页面等于没有矛盾提示。

### 冲突留档（`context_conflicts` 表）

```sql
CREATE TABLE IF NOT EXISTS context_conflicts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id TEXT NOT NULL, rule_id TEXT NOT NULL, rule_version TEXT NOT NULL,
    kind TEXT NOT NULL, sources TEXT NOT NULL, detail TEXT NOT NULL,
    resolution TEXT, evidence TEXT, detected_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_ctx_conflict_device
    ON context_conflicts (device_id, rule_id, kind, detected_at);
```

写在**读路径**上（`_record_context_conflicts`），与 `_expire_stale_tasks`、
`_prune_observations` 同一哲学：惰性、无后台线程。理由是冲突是偶发的，
**只有人来看的那一刻才知道它发生过** —— 不落库就永远留不下样例，交付物里的
「冲突样例记录」也就无从谈起。

* 去重：同 `device_id + rule_id + kind` 在 `CONTEXT_CONFLICT_DEDUP_S`（300 s）内只留
  一条。页面每几秒跟刷一次，不去重会把同一个矛盾刷成几百条。
* 保留：超过 `CONTEXT_CONFLICT_RETENTION_S`（7 天）的顺手删掉。
* 两个值都能用环境变量调（`SENSOR_CONTEXT_CONFLICT_DEDUP_S` /
  `SENSOR_CONTEXT_CONFLICT_RETENTION_S`），设 0 关掉对应行为。
* `rule_version` **逐行存**，不是只存当前值。口径改成 `ctx-2` 之后，`ctx-1` 时期的
  样例仍然按 `ctx-1` 的规则解释得通。

---

## 五、已知事实 + 待确认信息

回复由 `_ctx_reply` 拼成一段人话，四段固定顺序：

```
已知事实：
· 惯性数据：成功。2 秒前刚更新。
· 环境照片：失败。最近一次证据是失败：摄像头初始化失败（OV2640 未响应）。
…
· 板端时刻可信（3/4 条证据带合理 epoch），新鲜度仍以服务端接收时刻为准。
看着像问题但有正当理由：
· 惯性数据陈旧（3 分钟），但周期上报正被主动暂停。陈旧是预期行为，不是故障；…
证据互相矛盾（需要判断）：
· 板端观测说摄像头失败（…），但 2 秒前刚入库照片 #2。 按 R2 取较晚的证据：…
待确认：
· 环境照片最近一次是失败，原因是否已经排除？
· 板端报摄像头失败，但窗口内有新照片 —— 以哪条证据为准？
```

* **已知事实**（`known_facts`）：六条 `state#<源>` + 一条 `clock#trust`。每条带
  `evidence_refs`、`updated_at`、`age_s`、`window_s`、`within_window`、`rule_id`、
  `rule_version` —— 课程要求的「保留证据来源、更新时间及规则版本」逐字落在字段上。
* **待确认**（`pending`）：三类来源各一句可以直接问人的话，并带 `options` 候选回答：
  - `never` → 「…还没有任何证据，是没启用还是没成功过？」（R4）
  - `failed` → 「…最近一次是失败，原因是否已经排除？」（R2）
  - 冲突 → 「…—— 以哪条证据为准？」（R5）
  - 未收口询问 → 询问原文 + 「确认并重拍 / 忽略 / 先受理，稍后决定」
  上限 `CONTEXT_MAX_PENDING = 10`：一次问二十个问题等于没问。
* 一条都没有时明确写「待确认：暂无，所有源都有窗口内的证据」，而不是留空白 ——
  空白让人分不清「没问题」和「没查」。

### AI 助手共用同一份解释

`server/agent/tools/context.py` 的 `QueryContextTool`（意图 `query_context`）**进程内
import** `main._device_context`，不走 HTTP —— 与既有工具一致。它返回的 `message`
就是 `ctx["reply"]` 加一行统计，所以页面和助手不可能各说一套。

NLU 触发词刻意避开「设备状态」（那是 `query_devices`）：
`为什么没有数据 / 没数据 / 上下文 / 证据 / 凭什么 / 解释一下 / 冲突 / 矛盾 /
什么情况 / 怎么回事`。这条分支放在「历史」分支**之前**，否则「为什么没有数据」
会被通用的「数据/最新」兜底抢走。`test_agent.py` 用「为什么没有数据」钉住了映射。

---

## 六、接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/context?device_id=…` | 三层 + 已知事实 + 待确认 + 冲突 + 豁免 + `reply`。`device_id` 必填 |
| GET | `/api/v1/context/conflicts?device_id=…&rule_id=C1&limit=20` | 冲突样例留档。`limit` 1–200，默认 20；未知 `rule_id` 400 |

### 为什么不动 `/api/v1/devices`

同第 10 周的理由：那个接口被页面**每 800 ms** 轮询一次。`/context` 要跑惰性过期 +
六源证据查询 + 四条冲突检测，还会往 `context_conflicts` 写留档，绝不能进主轮询。
`test_context.py` 第 16 项与 UI 断言各钉了一次 `/devices` 的字段集合：
`{device_id, uploads, photos, last_seen, pending_tasks, periodic_paused}`。

页面侧同样只在「交互上下文」分区可见时按 `SIDE_REFRESH_EVERY` 节流跟刷。

---

## 七、前端（第 10 个分区「交互上下文」）

* 规则条：`R1`–`R6` 逐条列出 + 标题里的 `rule_version`。
* `reply` 原文放在一个可滚动的 `<pre>`（`white-space: pre-wrap`，最高 340 px）。
* **三层数据对照表**：一行一个源，六列 = 源 / L1 证据 ID / L2 态 chip + 年龄 /
  L3 待办 / 时间窗 + 窗口内外 / 规则号。每行带 `data-source` 与 `data-state`。
* 四块列表：已知事实（绿/黄 chip 按窗口内外）、待确认（蓝左边框，带「为什么问」与
  「可选回答」）、冲突（红左边框 + 「需判断」chip）、豁免（黄左边框 + 「不是故障」chip）。
  每块带条数，空态各写一句为什么空。
* 原始观测明细表：证据 ID / 源 / 结果 chip / 说明 / 服务端接收 / 年龄与窗口 /
  板端时刻（可信才显示时刻，否则明写「未对时，不可用」）。
* 冲突样例记录表（最近 10 条）：发现时间 / 规则 / **规则版本** / 类型 / 说明 /
  当前判据 / 证据 ID。
* 徽标优先级：有冲突 → 红「N 条证据冲突」；否则有待确认 → 黄；否则绿「无需追问」。
* 渲染一律 `createElement` + `textContent`：`detail` / `note` / `question` 里混着板端
  上报的自由文本，拼 `innerHTML` 等于开一个存储型 XSS 入口。
* 常量 `CTX_CONFLICT_LIMIT` 放在文件靠上处 —— 深链直达
  `#tab=context` 时首轮 `poll()` 就会调 `refreshContext()`，留在后面会命中 TDZ
  （第 9、10 周同一个坑，第三次踩就长记性了）。

---

## 八、复跑

```bash
# 1) 上下文口径自测（18 项断言，独立临时库，**不需要 torch**）
python server/test_context.py
#   照片用最小 JPEG，语音行与询问事件直接写库，因此只钉解释口径：
#   三层引用 / 各源独立时间窗 / 时钟可信 / 四条冲突 / 豁免 / 缺失输入 /
#   规则版本 / 去重 / 留档过滤 / 惰性过期一致 / 设备隔离 / devices 不变重 / 保留期。

# 2) AI 助手意图映射（24 项，含 query_context）
python server/test_agent.py

# 3) UI 端到端（需要本机 Edge/Chrome 无头模式，172 项）
python server/e2e_ui_check.py
#   第 21 组：造「刚入库照片 vs 板端报摄像头失败」（C1）与「板端报未对时 vs
#   上传带可信 epoch」（C3）两条真冲突 → #tab=context 渲染三层对照表、四块列表、
#   原始明细与留档表；顺带断言重复读取不重复留档、/devices 字段集合没变。

# 4) 起服务看页面
python server/main.py
#   http://127.0.0.1:8000/ui/#tab=context
```

---

## 九、已知限制（别当成 bug）

1. **规则是写死的四条冲突 + 六条判据**，不是通用推理机。新矛盾要加代码（并递增
   `rule_version`）。这是刻意的：可解释优先于覆盖面。
2. **冲突留档依赖有人读**。没人打开过这个页签、也没问过助手，那段时间的矛盾就不会
   落库。要做「无人值守也留档」得在写路径上检测，代价是每次上传都跑一遍六源查询 ——
   本周不做。
3. **`live` 证据只在内存**（沿用第 10 周的限制）。淘汰点到了该源回到 `never`，
   于是它的「缺失」会进待确认，而不是被当成故障。
4. **`clock#trust` 是统计口径**，说的是「N/M 条证据带合理 epoch」，不是「板子现在
   对时了」。对时状态本身仍以较晚的 `clock` 观测为准（C3 的处置建议里写了）。
5. **`/context` 不做全设备聚合**，`device_id` 必填，理由同 `/sources`。
6. **待确认的 `options` 是候选话术**；第 11/13 周（R10）已接上「可回答项点选 → 提交短期
   澄清（`POST /api/v1/context/pending/answer`，TTL 默认 600 s）→ 进 `clarified` / `reply`」，
   但回答只作短期澄清、不改底层源状态；「点一下就改后续提醒」的反馈闭环走第 12 周
   `/api/v1/reminders/*`（见 `user_feedback_week12.md`）。

> **更新注记（2026-12-16）**：上文第 1 条「六条判据」现为 R1–R10（ctx-3）；第 2 条「六源查询」
> 现为七源；第 6 条已由 R10 接上短期澄清闭环。测试计数以更新块为准（`test_context.py` 21 项，
> `e2e_ui_check.py` 254 项）。

---

## 十、变更清单

| 文件 | 变更 |
|---|---|
| `server/main.py` | `CONTEXT_*` 常量与六条规则 / 四条冲突中文；`context_conflicts` 表与索引；`_ctx_raw_item`/`_ctx_raw_evidence`/`_ctx_derived`/`_ctx_decisions`/`_ctx_conflict`/`_ctx_conflicts`/`_ctx_explained`/`_ctx_facts`/`_ctx_pending`/`_ctx_reply`/`_record_context_conflicts`/`_device_context`/`_ctx_device_arg`；2 个新路由 |
| `server/agent/tools/context.py` | 新增 `QueryContextTool`（进程内 import，返回同一份 `reply`） |
| `server/agent/tools/__init__.py` / `router.py` / `nlu.py` / `prompt.py` | 导出 + `INTENT_TOOL_MAP` 注册（非 mutating）+ NLU 分支（放在历史分支之前）+ 提示词意图表与参数说明 |
| `server/static/index.html` | 第 10 个分区按钮 + `panel-context`（规则条 / reply / 三层对照表 / 四块列表 / 原始明细表 / 留档表）+ `.ctx-*` CSS |
| `server/static/app.js` | `CTX_CONFLICT_LIMIT`（TDZ 安全位）、`contextState`、`ctxItem`/`fillCtxList` + 8 个 render 函数 + `refreshContext`；`TABS` 与 `refreshTab` 接入；主轮询的设备变化补刷与节流跟刷 |
| `server/test_context.py` | 新增，18 项断言，不需要 torch |
| `server/test_agent.py` | `expect` 增加「为什么没有数据」→ `query_context`（仍 24 项） |
| `server/e2e_ui_check.py` | 新增第 21 组：两条真冲突 → 三层对照 / 四块列表 / 留档表 / 去重 / `/devices` 不变重（144 → 172 项） |
| `.github/workflows/ci.yml` | `server-tests` job 增加 `test_context.py` 步骤（七个自测脚本 → 八个） |
| `README.md` / `PROJECT_STRUCTURE.md` | 同步目录树、接口表、测试表、库表数（十张 → 十一张）、分区数（9 → 10） |

---

## 十一、与前几周的对应关系

| 周 | 解决的问题 | 第 11 周怎么用上了它 |
|---|---|---|
| 第 5/6 周 | 接收/存储 + 任务闭环 + `device_control` 真相源 | L1 的 `uploads#`/`tasks#`；R6 的豁免直接读 `periodic_paused` |
| 第 7 周 | 按需照片 + 保留策略 | L1 的 `photos#` 排除 `purged_at`，失效照片不当证据 |
| 第 8 周 | 视觉推理 → 可理解反馈 | 「一句话解释」的文案风格沿用 `describe()` |
| 第 9 周 | 视觉事件 → 主动询问 | L3 的主体就是这些询问；C4 处理「询问已过时」 |
| 第 10 周 | 六源四态 | L2 直接复用 `_device_sources`，不重写判据；本周只补「凭什么」与「还缺什么」 |
| 第 12 周（下一步） | 让用户纠错影响后续提醒 | 本周的 `pending.options` 是候选话术，第 12 周把它变成真的会改后续行为的反馈 |