# 闭环事件页面显示准确性整改方案

> 背景：在核对「第 9 周视觉主动询问在哪个界面」时，发现「闭环事件」tab 有两类问题：
> 一是**数字语义错位**（徽章恒为「最近 8 条」），二是**说明与固件不一致**（B4 按键行为）。
> 本文把这些问题逐条落到代码位置，给出整改方案、验收标准与风险处置。
> 日期：2026-12-02　适用分支：`main`（当前 `038e9a0`）

---

## 一、问题清单

### Q1　徽章数字恒为「最近 8 条」（P0）

**现象**：绿色胶囊一直显示「最近 8 条」，事件增减都不变。

**根因**：`server/static/app.js:1561-1568`

```js
const pending = (data && data.pending) || 0;
const txt = pending > 0 ? pending + ' 条待处理'
                        : (list.length ? '最近 ' + list.length + ' 条' : '无事件');
```

`list` 来自 `GET /api/v1/events?limit=8`（`EVENT_LIMIT = 8`，`app.js:63`）。
该设备历史事件已有 15 条，每次都拉满 8 条 ⇒ `list.length` 恒为 8。

**问题不是"不动"，是"含义不对"**：这个数字表达的是「本次拉到了几条」，
但位置、颜色、措辞都像一个**待办计数**。绿色的「最近 8 条」很容易被读成
「有 8 条新事件」。

**实测证据**：`esp32s3-eye-0001` 共 15 条事件（取 2026-12-02 20:07 只读查询）：

| kind | 状态 | 条数 |
|---|---|---|
| alert | completed | 7 |
| alert | cancelled | 1 |
| alert | expired | 1 |
| vision_blocked | expired | 2 |
| vision_degraded | completed / expired | 1 / 1 |
| vision_low | expired | 1 |
| vision_unknown | completed | 1 |

---

### Q2　caption 与常量两处硬编码（P0）

`server/static/index.html:668` 手写：

```html
<caption>最近 8 条事件流水（<code>/api/v1/events?limit=8</code>，按触发时间倒序）</caption>
```

同一个 `8` 在 `app.js:63` 又定义一次。改任一处，另一处就与事实不符；且
caption 与徽章重复表达同一件事，进一步放大 Q1 的误解。

---

### Q3　`pending` 在截断窗口内统计，会漏报（P0）

`server/main.py:5588`：

```python
"pending": sum(1 for e in events if e["status"] == EVENT_STATUS_PENDING),
```

`events` 已经被 `LIMIT ?` 截断。若一条 `pending` 事件被 8 条更新的已终态事件
挤出窗口，徽章会显示**绿色「最近 8 条」**，而实际还有一条在等人处理。

正常不会触发（`pending` 有 TTL，新事件也不密集），但逻辑上不成立，
且这正是「数字不可信」的第二个来源。

---

### Q4　视觉询问卡有同一套问题（P0）

| 位置 | 问题 |
|---|---|
| `server/main.py:4237` | `/vision/inquiries` 的 `pending` 同样是窗口内统计 |
| `server/static/app.js:2443` | 徽章同样用 `visionState.asks.length` |
| `server/static/index.html:955` | caption 写死「最近 8 条询问流水」 |

两处必须一起改，否则同一个页面里两套口径，更容易混淆。

---

### Q5　事件表没有「类型」列，两类事件难辨（P1）

`index.html:669-671` 的 7 列是：触发时间 / request_id / 设备 / 状态 / 响应 / 响应方 / 收口时间。

`alert` 与 `vision_*` 混在同一张表，只能靠「响应」列的文案反推：

- `alert` → 确认完成 / 取消
- `vision_*` → 确认并重拍 / 忽略

后端 `_event_view()`（`main.py:2425-2426`）**已经返回** `kind_cn` 和 `is_vision`，
加列是零后端成本。

---

### Q6　hint 里的 B4 行为已过时（P1）

`index.html:656` 写：

> 板端按 `BSP_BUTTON_4` 单击回应（闪 1 下）/ 长按 2 s 取消（闪 4 下）

这是第 3 周的行为。第 9 周已给同一颗键加了分流（`main/main.c:5472-5504`）：

| 屏幕状态 | 单击 B4 | 长按 B4 |
|---|---|---|
| 显示 `ASK:…` | 确认重拍**视觉询问** | 忽略**视觉询问** |
| 不显示 ASK | 回应**按键闭环** | 取消**按键闭环** |

判据是 `s_inquiry_active`，与屏幕同源，不会串台。但界面说明没跟上，
读起来与固件不一致。

---

### Q7　tab 标题容易让人以为「整页都是视觉」（P2，可选）

标题是「闭环事件（板端按键 / 视觉主动询问）」，括号是准确的，但卡片内没有
来源分布。用户第一反应是「这页不是视觉的吗，为什么显示按键」。
可在标题旁显示 `按键 9 · 视觉 6`，或用 `?kind=` 做筛选（接口已支持）。

---

## 二、整改方案

### P0-1　`/api/v1/events` 补 `total`，`pending` 改全量

**改动**：`server/main.py` `list_events()`（5545-5591）

把 WHERE 子句独立构造，复用同一套条件做两次 COUNT：

```python
where = " WHERE 1=1"
args_where = []
if device_id:
    where += " AND device_id = ?"
    args_where.append(device_id)
if kind:
    where += " AND kind = ?"
    args_where.append(kind)
if only_active:
    where += " AND status IN ('pending','ack')"

sql = "SELECT * FROM events" + where + " ORDER BY created_at DESC LIMIT ?"

conn = _connect()
try:
    _expire_stale_events(conn, device_id or None)
    conn.commit()                       # 过期必须先落库，否则计数偏大
    total = conn.execute(
        "SELECT COUNT(*) FROM events" + where, args_where).fetchone()[0]
    pending_total = conn.execute(
        "SELECT COUNT(*) FROM events" + where + " AND status = 'pending'",
        args_where).fetchone()[0]
    rows = conn.execute(sql, args_where + [limit]).fetchall()
finally:
    conn.close()
```

返回体新增 `"total": total`，`"pending": pending_total`。

**关键约定**：`total` 的语义沿用 `photos` 已确立的口径 ——
*不受 limit 影响的设备内总数*（见 `test_photos.py:164`）。
`count` 仍表示「本次返回条数」，保持不变，避免破坏既有调用方。

**兼容性核查**（已查完，共 4 处消费 `pending`）：

| 位置 | 用法 | 是否受影响 |
|---|---|---|
| `app.js:1561` | 事件徽章 | 本就要改 |
| `app.js:2302` | 视觉询问策略行 | 计数变大更准确，无副作用 |
| `app.js:2443` | 视觉询问徽章 | 本就要改 |
| `app.js:3632` | 提醒队列，用 `.count` / `queue.length` | 不受影响 |
| `test_events.py:204` | 断言 `pending == 1`（active=1） | 仍成立：测试库中 r3 是唯一 pending |

`boardVoiceHasPendingInquiry()`（`app.js:5505`）用的是 `data.count`，不受影响。

---

### P0-2　事件徽章改成「共 N 条」

**改动**：`server/static/app.js:1561-1568`

```js
const pending = (data && data.pending) || 0;
const total = (data && data.total) || 0;
const cls = pending > 0 ? 'err' : (total ? 'ok' : 'off');
const txt = pending > 0 ? pending + ' 条待处理'
                        : (total ? '共 ' + total + ' 条' : '无事件');
```

去掉「最近 N 条」这个说法。改完：

- 有待处理 → 红色「1 条待处理」（含义：全量未终态数）
- 无待处理 → 绿色「共 15 条」（含义：该设备事件总数）

两个数字都稳定、可解释，不再依赖「本次拉了几条」。

---

### P0-3　caption 改动态

**改动**：`server/static/index.html:668`

```html
<caption id="eventHistoryCap">最近 — 条事件流水（按触发时间倒序）</caption>
```

`renderEventHistory()` 末尾（`app.js:1543` 之后）补：

```js
const cap = el('eventHistoryCap');
if (cap) {
  cap.textContent = '最近 ' + list.length + ' 条事件流水' +
    (typeof total === 'number' ? '（共 ' + total + ' 条）' : '') +
    '，按触发时间倒序';
}
```

需要把 `total` 传进 `renderEventHistory`（改签名为 `renderEventHistory(list, total)`），
调用点在 `app.js:1558`。

这样 `8` 只在 `EVENT_LIMIT` 一处出现，caption 与实际行数永远一致。

---

### P0-4　视觉询问卡同步

| 文件 | 改动 |
|---|---|
| `main.py:4234-4243` | `/vision/inquiries` 加 `total`，`pending` 改全量 COUNT（与 P0-1 同法） |
| `app.js:2443` | 徽章改 `pending > 0 ? pending + ' 条待询问' : (total ? '共 ' + total + ' 条' : '无询问')` |
| `index.html:955` | caption 改 `<caption id="visionAskCap">` + 动态更新 |
| `app.js:2416-2448` | `refreshVisionInquiries()` 里同步写 caption（该函数持有响应体） |

注意：`/vision/summary` 的 `by_status` 本来就是全量 GROUP BY（`main.py:4358`），
不需要改；改完两处口径一致。

---

### P1-1　事件表加「类型」列

**改动**：

1. `index.html:669-672`
   - thead 在「触发时间」后插入 `<th>类型</th>`（7 → 8 列）
   - 空态 `colspan="7"` → `"8"`

2. `app.js:1527-1536`
   - `cells` 数组第 2 项插入 `ev.kind_cn || ev.kind`
   - 空态 `colspan` 7 → 8（`app.js:1521`）

3. 可选：给视觉类型的单元格加 `.badge` 样式（`is_vision` 已有），
   让「镜头被遮挡」这类蓝底、`按键呼叫` 灰底，扫一眼就能分开。

---

### P1-2　更新 hint

**改动**：`index.html:653-666`，把 B4 那段改成表格式说明：

```html
板端 <code>BSP_BUTTON_4</code> 是<b>上下文相关</b>的：
屏幕第 188 行正显示 <code>ASK:…</code> 时，单击=确认重拍视觉询问、长按 2 s=忽略；
不显示 ASK 时，单击=回应这条闭环、长按=取消。<br>
本表<b>同时装两类事件</b>：<code>kind=alert</code>（板端按键呼叫）与
<code>kind=vision_*</code>（服务端视觉询问），看「类型」列区分；
询问队列与照片上下文在「视觉」tab 的<b>主动询问</b>卡片里。
```

并删掉过时的「闪 1 下 / 闪 4 下」对应关系的歧义表述
（实际灯语仍是 1 下=回应、4 下=取消，但要说明这是闭环场景）。

---

### P2　来源分布（可选，先不做）

标题旁加 `<span class="poll-hint">按键 9 · 视觉 6</span>`，
数据来自一次 `/events?limit=200` 的聚合，或后端在列表响应里补
`by_kind`。**建议等 P0/P1 稳定后再评估**，避免又增一个会「不动」的数字。

---

## 三、明确不改的部分

划清边界，避免顺手扩大范围：

| 项 | 理由 |
|---|---|
| `events` 表结构 | `kind` 字段本来就有，不需要迁移 |
| 状态机 / TTL / 冷却 / 去重 | 与显示问题无关，动了会牵连 `test_events.py` 27 项与 `test_synergy.py` 42 项 |
| 板端固件 | 本轮纯服务端 + 前端，不烧录 |
| `/api/v1/health` 的 pending 口径 | 那是另一处汇总（且已单独修过漏调 `_expire_stale_events`），不在本次范围 |
| `/events` 的 `count` 字段 | 保持「本次返回条数」，避免破坏 4 处调用方 |

---

## 四、验收标准

在 `esp32s3-eye-0001`（15 条事件）上手工核对：

| # | 操作 | 期望 |
|---|---|---|
| A1 | 打开「闭环事件」tab | 徽章为绿色**「共 15 条」**，不是「最近 8 条」 |
| A2 | 触发一条新 alert（板端按 B3 或 `POST /events/trigger`） | 徽章变红**「1 条待处理」** |
| A3 | 看表格 caption | 「最近 8 条事件流水（共 16 条），按触发时间倒序」 |
| A4 | 造 1 条 pending，再用 9 条已终态事件把它挤出窗口 | 徽章**仍显示「1 条待处理」**（旧代码会显示绿色「最近 8 条」） |
| A5 | 打开「视觉」tab | 询问徽章同样是「共 N 条 / N 条待询问」，caption 带总数 |
| A6 | 看事件表 | 有「类型」列：`按键呼叫` / `镜头被遮挡` / `画面不可用` / `画面未知` / `把握不足` |
| A7 | 看 hint | B4 行为与固件一致（ASK 分流） |

自动化：

```bash
D:/Anaconda3/python.exe server/test_events.py        # 27 项
D:/Anaconda3/python.exe server/test_vision_inquiry.py # 15 项
D:/Anaconda3/python.exe server/test_synergy.py        # 42 项
D:/Anaconda3/python.exe server/e2e_ui_check.py        # 222 项
```

`e2e_ui_check.py:791` 断言 `"待处理" in eventBadge`、`:793` 断言 `request_id[:12]`
在表格里 —— 两处都不依赖具体数字或列数，改完应仍通过。

---

## 五、风险与处置

| 风险 | 概率 | 处置 |
|---|---|---|
| `pending` 语义变更影响别的卡片 | 低 | 已核查 4 处消费点，见 P0-1 表格；`test_events.py` 覆盖 active 场景 |
| `total` 与 `count` 被前端混用 | 中 | 命名沿用 photos 口径；前端只在徽章用 `total`，表格行数用 `list.length` |
| 加列导致 UI 断言失效 | 低 | `e2e_ui_check` 用 `in` 子串断言，不校验列数 |
| 视觉询问 caption 与 summary 对不上 | 低 | 两边都改成「全量 pending + total」，`test_vision_inquiry.py:286` 有 total 一致性断言可兜底 |
| 深链首轮 TDZ | 中 | 新增顶层常量必须放 `app.js` 顶部（`poll()` 在约 570 行立即执行一次） |

回滚：改动集中在 2 个文件（`server/main.py`、`server/static/{index.html,app.js}`），
`git revert` 单个提交即可；无数据库迁移。

---

## 六、实施顺序与工作量

| 阶段 | 内容 | 预计 | 依赖 |
|---|---|---|---|
| P0 | Q1–Q4：`total` + 全量 `pending` + 徽章 + caption（事件与询问两处） | 1 h | 无 |
| P1 | Q5–Q6：类型列 + hint 更新 | 30 min | P0 之后（同一批文件） |
| P2 | Q7：来源分布/筛选 | 40 min | 建议延后，视 P0/P1 效果再定 |

P0 与 P1 合并为一个提交 `fix(event-ui): 事件徽章改用全量计数，补类型列与按键说明`，
文档单独一个 `docs` 提交。

---

## 七、与既有计划的关系

本文只处理**显示层**的问题，不改变功能边界。
`docs/week9_10_gap_and_plan.md` 里的 P2（第 10 周五态 + `no_fix` + position 源）
仍未开工，与本方案互不阻塞：一个改「已采集数据怎么显示」，一个改「还缺哪些源」。

---

## 八、追加整改（2026-12-02 晚）：事件闭环与视觉询问分栏

现场反馈两件事，都落在同一个 tab 上：

1. **「事件闭环」把板端按键和视觉主动询问混在一条流水里**。标题写着
   「板端按键 / 视觉主动询问」，表里 `alert` 与 `vision_*` 交错排列。两类事件
   共用 `events` 表与状态机是合理的（幂等、TTL、终态保护都只有一套），但
   **列表与计数必须分开**：混排时人只能靠按钮文案反推「这条是不是视觉」，
   两边的徽章数字也互相污染。
2. **按多少次按键，徽章始终是「共 8 条」**。这不是去重、也不是事件没建，
   而是**服务端进程没重启**。

### 8.1 计数卡死的根因（有实证）

`/api/v1/events` 的 `total` 是本次 S4 才加进响应的。本机服务进程
`python main.py`（PID 20204）启动于 **19:44:54**，早于代码更新；因此它返回的
JSON 里根本没有 `total`：

```text
GET /api/v1/events?device_id=esp32s3-eye-0001&limit=2
KEYS = ['code', 'count', 'events', 'ok', 'pending']    ← 没有 total
```

前端当时的兜底是 `total = data.total ?? list.length`。`list` 被 `limit=8` 填满，
于是 `total` 恒等于 8 —— 不管库里已有 17 条还是 100 条，都显示「共 8 条」。
同一时刻直读库：**17 条事件（11 条 alert + 6 条 vision_*）**，说明按键触发
是正常的，只是页面在报假数。

还有一个容易误判的现象：板端 `loop_trigger_button_cb` 在
`LOOP_TRIGGERED / LOOP_WAITING_ACK` 状态下**直接忽略再次按键**（`main.c:5447`），
这是防止同一次事件被重复登记的既有设计，不是丢事件。等这次收口后再按，
才会生成新的一条。

### 8.2 改法

| 层 | 改动 |
|---|---|
| 事件闭环 tab | 请求改为 `GET /api/v1/events?kind=alert`；标题改「闭环事件（板端按键）」；hint 删掉「这张表还装视觉询问」，改为指向视觉结果的主动询问卡 |
| 视觉结果 tab | 主动询问卡标题改「视觉主动询问（独立于按键闭环）」，注明它是视觉询问的唯一入口 |
| 计数兜底 | `total` 缺失时**不再冒充总数**：徽章显示「最近 N 条」，caption 追加「服务端未重启，暂无总数」，并 `console.warn` 一次 |

后端未改：`kind=` 过滤本来就有，`/vision/inquiries` 本来就是 vision-only。
两类事件仍然共表、共用 `/events/respond`，只是入口与计数分开。

### 8.3 验收

| 项 | 结果 |
|---|---|
| `test_events.py` | **33 项**（新增 3 项：`kind=alert` 排除视觉、同设备 events 总数含视觉、`/vision/inquiries` 独立计数） |
| `e2e_ui_check.py` | **224 项**（新增 2 项：事件流水不含视觉类型、caption 带「共 N 条」） |
| `test_vision_inquiry.py` / `test_synergy.py` | 15 / 42 项 |

重启服务后的预期读数（按当前正式库）：事件闭环徽章 **共 11 条**、
视觉询问徽章 **共 6 条**，且互不包含。
