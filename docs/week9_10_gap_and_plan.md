# 第 9 / 10 周实现核查与补齐方案

> 核查时间：2026-11-30。核查方式：读代码 + 跑自测 + 对课表逐条比对，不以文档自述为准。
>
> 结论先行：**两周都有实现，且自测是绿的**；但各自差一块关键能力，而且全部改动
> 都不在 `main` 上。本文只回答三件事：已经有什么、还缺什么、怎么补。

---

## 一、核查结论

| 周 | 实现状态 | 代码位置 | 实测证据 | 主要缺口 |
|---|---|---|---|---|
| 第 9 周 | **已实现（约 85%）** | `feature/vision-inquiry-week9`（`33df494` + `2b1b511`） | `test_vision_inquiry.py` 15 项全绿（本次实跑）；`e2e_full_task.py` 35 项 / 53 次 HTTP（真模型） | 语音不能回答询问；板端对询问无感；「语音+视觉+实体」没有端到端脚本 |
| 第 10 周 | **已实现（约 70%）** | `feature/multi-source-state-week10`（`d651c04` / `853f3c6` / `5a2e12c` / `99e8761`） | `test_sources.py` 18 项全绿（本次实跑） | 没有「定位」源；四态表达不了 `no_fix`；固件未上板 |

两周的**自测都是当场跑通的**，不是纸面声明：

```
[PASS] ... 全部通过：15 项断言（test_vision_inquiry.py）
[PASS] ... 全部通过：18 项断言（test_sources.py）
```

---

## 二、第 9 周：已经做到了什么

链路是完整的，而且**复用了既有的 events 状态机**，没有另造一套询问系统：

```
照片入库 → analyze_photo 推理 → 判出 blocked / degraded / 拒识 / 低分
        → _ask_vision_inquiry（两道闸门：同类型未终态去重 + 冷却 120 s）
        → INSERT events(kind=vision_*, photo_id=…, status=pending)
        → GET /api/v1/vision/inquiries（页面询问队列）
        → confirm / cancel / accept（复用 POST /api/v1/events/respond）
        → confirm 同事务建 kind=camera 重拍任务
        → TTL 到点惰性 expired
```

覆盖到的能力（都有断言）：

- 正常照片不打扰（`clear + ok` 不登记）；
- 推理失败不询问（`error` 非空跳过，避免「缺模型」被当成「画面问题」）；
- 类型独立冷却（`blocked` 未收口时 `degraded` 照样登记）；
- 确认真的建任务、忽略真的不建、终态不可回退且幂等；
- 照片被保留策略清掉后，询问记录仍保留（只丢视觉上下文）。

## 三、第 9 周：还缺什么

### G9-1 语音回答不了询问（最关键）

`server/agent/tools/` 里现有 11 个工具，**没有任何一个能回应事件/询问**：

```
start_capture / take_photo / query_* / pause_periodic / resume_periodic
query_events   ← 只能「查」，不能「答」
```

`nlu.py` 的意图表也没有 confirm / ignore / later。所以现在的协同是三条互不相交的线：

```
视觉 → 询问 → 人只能在网页上点
语音 → Agent → 查数据 / 建采集任务
实体按键 → 闭环事件（alert），与视觉询问无关
```

课表要求的「语音、视觉、实体操作的综合协同」**差最后一公里**：说一句「确认重拍」
应该等价于在网页上点那个按钮。

### G9-2 询问只到 Web，板端无感

`docs/vision_week9.md` §八.4 明确写了「询问不推送到板端」。后果是：人不在网页前
就永远不知道系统问过。板端屏幕第 188 行（`s_stand_label_ui`）现在只显示闭环状态，
没有视觉询问的位置。

### G9-3 「综合协同」没有端到端脚本

`e2e_full_task.py` 的 J 阶段叫「AI Agent 自然语言采集」，实际走的是**文字**；
文档 §八.2 自己承认「真实麦克风录音、Vosk 识别、板端 WAV 上传不在本链路里」。
实体按键那一段（I 阶段）也是 HTTP 模拟，不是真按键。

---

## 四、第 10 周：已经做到了什么

六源四态，判据唯一实现在 `_source_state()`：

| 源 | 成功证据 | 失败证据 | 陈旧阈值 |
|---|---|---|---|
| `imu` | `uploads.received_at` | `capture` 任务 failed/timeout | 90 s |
| `camera` | `photos.received_at` | `camera` 任务 failed/timeout | 86400 s |
| `live` | 内存最新帧 | — | 5 s |
| `voice` | `voice_notes.status='ok'` | 非 ok（`no_speech` / `asr_unavailable`） | 86400 s |
| `network` | `observations(ok=1)` | `observations(ok=0)` | 180 s |
| `clock` | `observations(ok=1)` | `observations(ok=0)` | 180 s |

两个关键取舍是对的：**失败与成功同刻判失败**（`>=`）；**陈旧不等于失败**
（主动暂停标「不是故障」）。板端 `obs_report_task` 每 60 s 上报 network / clock / imu，
补上了「为什么没有数据」这条证据链。

## 五、第 10 周：还缺什么

### G10-1 没有「定位」源

课表原文是「管理多来源的数据（**定位**、惯性、网络事件等）」。
全仓库检索 `no_fix` / `position` / `location`：**零命中**（除 `window.location` 这类无关代码）。
六源里没有位置，等于课表点名的第一类数据没接。

### G10-2 四态表达不了 `no_fix`

课表要区分四种情况，现有四态的映射是：

| 课表说法 | 现有态 | 是否覆盖 |
|---|---|---|
| 没有尝试获取 | `never` | ✅ |
| 获取失败 | `failed` | ✅ |
| 获取成功但数据已陈旧 | `stale` | ✅ |
| **网络在线但位置未更新（no_fix）** | 无 | ❌ |

`no_fix` 和现有三态都不同：

- 不是 `never`——尝试过了；
- 不是 `failed`——定位能力没坏，网络也通；
- 不是 `stale`——不是「旧数据」，是「这次明确没拿到解」。

硬塞进任何一态都会说谎：塞 `failed` 会把「卫星没锁定」误报成「模块坏了」，
正是第 10 周要避免的那类误判。

### G10-3 固件未上板

`obs_report_task` 只做过 `BUILD_EXIT=0`，60 s 节拍、断网重连补报、RSSI 读数
都没在真板上核过。

---

## 六、交付层面的问题（比功能缺口更急）

```
main                          dc7992d  ← 正式版，两周功能一行都没有
feature/vision-inquiry-week9          33df494
feature/multi-source-state-week10     99e8761  （叠在第 9 周上）
fix/e2e-sources-determinism           3484375  （叠在第 10 周上）
feature/evidence-context-week11       ff56236
feature/user-feedback-week12          c6fd642  ← 当前 HEAD
工作区：17 个文件已改（+1244 / −248），5 个新文件未跟踪
```

三个事实：

1. **五个分支是叠着的**，不是五个独立 PR；从第 12 周开 PR 会带上第 9–11 周全部改动。
2. **`main` 落后 25 个文件、约 9000 行**（`dc7992d..HEAD`：+9017 / −88）；现在 `git clone`
   拿到的版本没有第 9/10 周。
3. **工作区还有 1244 行未提交**（视觉模型接入、拍照权限 `capture_service.py`、
   直播 heap 修复），与第 9/10 周混在同一棵树里。

---

## 七、补齐方案

### P0 先固化（半天，必须先做）

不做这一步，后面所有改动都会和现有 diff 缠在一起。

1. 把工作区 1244 行按主题拆成 2 个提交，落到新分支
   `feature/vision-model-and-capture-auth`（它属于第 7/8 周的补强，不混进 9/10 周）：
   - `feat(server): capture sessions and audit for on-demand photos`
   - `feat(vision): v1.2.0 decision codes and high-score recapture hint`
2. 按周顺序合并，保持历史线性：
   `week9 → week10 → fix → week11 → week12 → vision-model-and-capture-auth`
   每合一个跑一次对应自测，`main` 不允许红。
3. 推 `origin`，删已合并分支。

> 不变约束：`/api/v1/devices` 字段集逐字节不变（每轮都要钉子）。

### P1 第 9 周补齐「语音 + 视觉 + 实体」协同

> **状态：已完成（2026-12-02）**。落地说明与验收对照见
> `docs/voice_vision_device_synergy.md`；`test_synergy.py` 42 项全绿。

#### P1-a 新工具 `respond_inquiry`

`server/agent/tools/events.py` 增加：

| 项 | 设计 |
|---|---|
| `name` | `respond_inquiry` |
| `params` | `action ∈ confirm / ignore / later`，`request_id` 可选（缺省取最新未终态） |
| 实现 | 进程内直接调 `_vision_inquiries_query()` + 既有 respond 逻辑，**不走 HTTP 自调用** |
| 副作用 | `confirm` 复用 `_create_recapture_task()`；`ignore` → `cancelled`；`later` → `ack`（不终态） |
| 幂等 | 终态再答返回「已经处理过」，不报错、不重复建任务 |
| 权限 | 复用 `AGENT_ALLOWED_DEVICES` 白名单 |

#### P1-b NLU 意图 + 防误触（关键）

`server/agent/nlu.py` 加意图 `respond_inquiry`，但**必须先查有没有未终态询问**：

```
有待回应询问：
  「确认 / 重拍 / 再拍一张 / 好 / 可以」 → confirm
  「忽略 / 不用 / 算了 / 别拍」         → ignore
  「稍后 / 等会」                       → later
没有待回应询问：
  这些词一律不当 confirm → 回退澄清或原意图
```

不这么做，「好，查一下昨天的数据」会被当成「确认重拍」——这是自由文本意图最典型的误触。

#### P1-c 语音自动执行

前端已有 `GET /api/v1/voice/latest` → 填输入框（可选自动发送）。改为：

- **存在未终态视觉询问时**：语音识别结果自动送 Agent（这句大概率是在回答提问）；
- **不存在时**：仍只填框，等人确认（避免误执行）。

#### P1-d 板端有感知、能按键回应

- `task_poll_task` 每 3 s 已轮询任务；加一个 15 s 节流，顺带
  `GET /api/v1/events?device_id=…&active=1&kind=vision_*&limit=1`。
- 屏幕第 188 行（`s_stand_label_ui`）优先级改为：
  **视觉询问 > 闭环状态 > 普通状态**，显示 `ASK:遮挡 #12`。
- `BSP_BUTTON_4` 单击按上下文分流：**有视觉询问 → confirm 询问；无 → 闭环 accept**。
  回调仍只置标志 + 闪灯，HTTP 交给任务（栈约束不能破）。
- 绿灯反馈区分：闭环快闪，视觉询问慢闪（`loop_led` 队列加一种节拍）。

#### P1-e `e2e_synergy.py`（三合一脚本）

一条链路把三种输入串起来，≥20 项断言：

```
1) 建 camera 任务 → 模拟回传纯黑帧 → 真模型判 blocked → 询问登记
2) 板端轮询事件 → 读到未终态询问 → 模拟按键 confirm
3) 上传合成 WAV（"确认重拍"）→ Vosk 可用则真识别，否则 mock ASR → Agent → 建 camera 任务
4) 板端领任务 → 回传黑帧 → 问题仍在 → 再问一次
5) 语音"忽略" → 任务数不变
6) 无询问时说"好，查数据" → 不被误判为 confirm（防误触）
```

### P2 第 10 周补齐「定位 + no_fix」

#### P2-a 五态模型

`server/main.py`：

```python
SOURCE_STATE_NO_FIX = "no_fix"          # 中文「无解」
SOURCE_STATES = (never, failed, no_fix, ok, stale)
```

判据（互斥，单维对外契约不变）：

```
无任何成功/失败/尝试证据                    → never
最近失败 >= max(最近成功, 最近尝试)          → failed
最近尝试 outcome=no_fix 且晚于成功
  且 now - 尝试 <= no_fix_hold_s          → no_fix
从未成功过（有尝试）                        → stale
now - 最近成功 > stale_after_s             → stale
其余                                       → ok
```

`no_fix_hold_s` 默认取该源 `stale_after_s`：超时后不再假装「现在没解」，
降级为 `stale` 并在 `note` 写清「最后一次尝试无解（X 前），此后无新尝试」。

#### P2-b `observations` 加 `outcome`

| 列 | 说明 |
|---|---|
| `outcome` | `ok` / `fail` / `no_fix`；老行迁移时按 `ok=1 → ok, ok=0 → fail` 回填 |

`ok` 列保留（兼容既有接口与断言），`outcome` 才是五态判据的依据。
迁移沿用 `_migrate_events_columns()` 的 `PRAGMA table_info` + `ALTER TABLE` 模式。

#### P2-c `position` 源：从 network 观测派生，固件只加一个字段

板端没有 GNSS，不伪造定位。用 **WiFi BSSID 区域定位**：

```
板端：obs_report_network 的 metrics 增加 bssid（已有 esp_wifi_sta_get_ap_info 调用，加字段即可）
服务端：收到 network 观测后派生一条 position 观测
         BSSID 命中 ap_locations  → ok=1, detail="工位 A"
         BSSID 未登记            → ok=0, outcome=no_fix, detail="该 AP 未登记位置"
         无 BSSID（未连接）       → 不派生（network 自己会 failed/stale）
```

新表：

```sql
CREATE TABLE IF NOT EXISTS ap_locations (
    bssid      TEXT PRIMARY KEY,     -- 小写冒号分隔，入库前归一化
    label      TEXT NOT NULL,        -- 「工位 A」「会议室」
    lat REAL, lon REAL, radius_m REAL,
    updated_at REAL NOT NULL,
    updated_by TEXT
);
```

维护接口：`GET/POST/DELETE /api/v1/positions/aps`（Web 侧，改动留痕）。
隐私：BSSID 是固定设施标识，不是用户标识；文档注明用途，接口只对局域网开放。

`SOURCE_SPECS` 加 `position`（`evidence=observations`，`stale_after_s=300`），
`SOURCE_ORDER` 变七源。

#### P2-d `/sources` 每源补尝试明细

```json
{
  "state": "no_fix", "state_cn": "无解",
  "attempts": 12, "last_attempt_at": 1795935520.0,
  "last_outcome": "no_fix",
  "note": "网络在线、定位尝试正常，但该 AP 未登记位置；不是设备故障。"
}
```

#### P2-e UI 与文案

- 四态计数条 → 五态（灰 / 红 / **橙** / 绿 / 黄），橙色专给 `no_fix`；
- 源卡片从 6 张 → 7 张（加「位置」）；
- `no_fix` 的 `note` 必须写明「网络在线、能力正常、本次无解」，不许写成失败；
- 所有渲染继续 `createElement` + `textContent`（`detail` 是自由文本）。

### P3 真机验收（需要板子）

| 项 | 观察点 |
|---|---|
| 观测节拍 | 串口 `[obs]` 每 60 s 三条，重启后不重复初始化 |
| 断网语义 | 拔网 60 s → `network` 转 stale（不是 failed）→ 重连立刻补报一轮 |
| 位置 | 换到未登记 AP → `no_fix`（橙）；回登记 AP → `ok` |
| 语音协同 | 长按 BOOT 说「确认重拍」→ 屏幕出现 ASK → 板端领到 camera 任务 |
| 实体按键 | 有询问时单击 Button D → confirm；无询问时 → 闭环 accept（不串台） |

---

## 八、验收标准

| 编号 | 标准 | 判定 |
|---|---|---|
| A1 | `test_synergy.py` ≥ 20 项全绿 | 脚本尾行 |
| A2 | 语音「确认重拍」→ 恰好 1 个 camera 任务，`request_id` 可追 | 查 `/tasks` |
| A3 | 语音「忽略」→ 任务数不变、询问 `cancelled` | 前后对比 |
| A4 | 无询问时说「好」不触发重拍 | 防误触断言 |
| A5 | 板端第 188 行显示询问，按键可回应 | 串口 + 屏幕 |
| B1 | `test_sources.py` 扩到 ≥ 24 项全绿 | 脚本尾行 |
| B2 | position 五条路径全覆盖：never / ok / no_fix / failed / stale | 逐条断言 |
| B3 | `/sources` 五态计数合计 = 7 | 接口断言 |
| B4 | `/devices` 字段集仍然一字未变 | 老断言继续钉 |
| B5 | `no_fix` 文案不含「失败」「故障」 | 字符串断言 |
| C1 | 真机五项观察点全部通过 | `serial_round.py` 日志 |

---

## 九、风险与取舍

| 风险 | 影响 | 处置 |
|---|---|---|
| 五态推翻现有断言 | `test_sources.py` 第 17 项「无第五种状态」必红，UI 计数断言也要改 | 预期内，同一提交里改断言并说明 |
| `no_fix` 的「有效期」语义 | 过期后显示 stale 可能被误读成「数据旧」 | `note` 显式写「最后一次尝试无解，此后无新尝试」 |
| BSSID 隐私 | MAC 属固定设施标识，仍可能被关联 | 只存 BSSID 不存扫描列表；文档注明；接口限局域网 |
| 语音误触 | 「好」「可以」太宽 | 先查未终态询问，无则不当 confirm |
| 按键 4 复用 | 视觉询问与闭环事件抢同一个键 | 定优先级：有询问先答询问；屏幕同源显示，不出现「按了不知道答了谁」 |
| 板端栈约束 | 按键回调发 HTTP 会崩 | 回调只置标志，HTTP 全部在 `task_poll_task` |
| 工作区未提交 | 与两周功能混在一起，无法单独回滚 | P0 先拆主题提交 |

---

## 十、建议执行顺序

```
P0 固化 + 合并（半天）
  └─ 九个自测全跑 → 推 origin
P1 第 9 周协同（2–3 天）
  ├─ respond_inquiry 工具 + 意图 + 防误触
  ├─ 板端 15 s 询问轮询 + 188 行显示 + Button D 分流
  └─ e2e_synergy.py
P2 第 10 周五态 + 定位（2–3 天）
  ├─ no_fix 五态 + observations.outcome 迁移
  ├─ position 派生 + ap_locations + 维护接口
  └─ UI 七源五态 + 断言扩到 24 项
P3 真机（1 天，需板子）
```

先 P0 的理由：现在所有证据都在未合并分支上，先合并再改，出问题能精确定位到某一周；
反之在 1244 行脏工作区上继续加功能，任何回归都查不清来源。

---

## 十一、与课表的逐条对照

| 课表要求 | 现状 | 补齐动作 |
|---|---|---|
| 视觉检测到事件或不确定时主动询问 | ✅ 已实现 | — |
| 测试语音、视觉、实体操作的综合协同 | ⚠️ 三条线各自可用，未打通 | P1 |
| 交付中期可运行原型 | ✅ `e2e_full_task.py` + 53 条记录 | P0 合并后才算可交付 |
| 完整任务测试、排查修复模型/端侧/交互问题 | ⚠️ 端侧未上板 | P3 |
| 管理多来源数据（定位、惯性、网络事件） | ⚠️ 有惯性/网络，缺定位 | P2-c |
| 区分观测数据与系统当前状态 | ✅ 四态 | — |
| 处理时间差与有效性 | ✅ 各源独立窗口 + `received_at` 唯一判据 | — |
| 区分未尝试 / 失败 / 成功但陈旧 / no_fix | ⚠️ 前三项有，`no_fix` 缺 | P2-a/b |
| 界面准确提示 | ⚠️ 六源四态，无位置 | P2-e |
