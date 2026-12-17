# 多源状态与位置源实施方案（v2 定稿）

> 本版按「只要室内外 + 大概在哪」收敛。v1 曾评估二维码地标、BLE 信标、WiFi 指纹、
> 云端 API、GPS 五条路线，**本版全部排除**，理由集中在第七节，被排除的内容不再实现。
> 旧版本文档里的「位置断言融合」章节作废，以本文档为准。
>
> **更新（2026-12-16，第 13 周收尾）**：补传数据的时间口径已落地 ——
> `server/main.py:301` `CLOCK_SKEW_TOL_S`（`SENSOR_CLOCK_SKEW_TOL_S`，默认 5 s）、
> `:304` `_observation_clock`、`:319` `_observation_time`、`:324` `_obs_time_sql`：
> 传感器时钟可信且不超前时按**原观测时间**解释（`observed_at`、`time_basis=device`），
> 未对时/超前/非法回退到接收时刻（`time_basis=received`），对外证据带
> `observed_at / time_basis / time_basis_cn`；迁移前的老观测时间口径不明确，
> **老 network 观测不参与 `position` 派生**（只认新口径的观测）。
> 计数更新：`test_sources.py` 32 → **33 项**（新增时间口径用例），`test_context.py`
> 18 → **21 项**（ctx-3：R1–R10），`test_agent.py` 25 → **26 项**，`e2e_ui_check.py`
> 240 → **254 项**。运行位置与断网验收见 `docs/runtime_capabilities_week13.md`，
> 13 周交付对照见 `docs/delivery_matrix.md`。

---

## 一、需求其实只有三件事

原文那段话拆开是三件事，不是一件：

1. **统一管理多源数据** —— 定位、惯性、网络事件等，各自有各自的节拍；
2. **区分「传感器观测到的数据」和「系统当前状态」** —— 一条记录不等于一个结论；
3. **处理时间差与有效性，并在界面上说清楚** —— 未尝试 / 失败 / 成功但陈旧 /
   网络在线但还没拿到解（`no_fix`）。

第 2 件和第 3 件是方法论，第 1 件是范围。**范围可以缩，方法论不能缩。**

---

## 二、三层模型：一条记录如何变成一句人话

这是整个方案的骨架，也是「观测 ≠ 状态」的具体落地。

| 层 | 是什么 | 例子 |
|---|---|---|
| **L1 观测** | 数据库里具体某一行，带时刻与结论 | `observations#12`：source=`position`，outcome=`no_fix`，detail=「该 AP 未登记位置」，received_at=17:29:41 |
| **L2 状态** | 由该源全部观测按规则算出的**一个**当前态 | `position = no_fix` |
| **L3 提示** | 把状态翻译成「是什么 / 凭什么 / 怎么办」 | 「位置：无解 · 4 秒前尝试过 · 网络在线、定位能力正常，只是这个热点还没登记 → 去「位置」页登记」 |

三条硬规则：

- **L2 只能由 L1 算，不能跳层**；界面永远不直接读 L1 当结论（单条失败不等于该源坏了）。
- **每条 L2 必须能反查到 L1**：`evidence_refs = ["observations#12"]`。
- **L3 不许只说状态**。只说「失败」是没说完 —— 用户需要知道是谁失败、多久前、能不能自己解决。

---

## 三、源清单（七源）

| 源 | 成功证据来自 | TTL | 说明 |
|---|---|---|---|
| `imu` 惯性 | `uploads` | 90 s | 100 Hz 采样，每秒一批 |
| `camera` 环境照片 | `photos` | 1 天 | 按需，一天没拍是正常 |
| `live` 实时画面 | 内存帧 | 5 s | 停推即失效 |
| `voice` 语音留言 | `voice_notes` | 1 天 | 按需 |
| `network` 网络连接 | `observations` | 180 s | RSSI / IP / 关联状态 |
| `clock` 时钟同步 | `observations` | 180 s | SNTP 是否同步 |
| **`position` 位置** | `observations` | **300 s** | 本版新增，由 network 观测派生 |

需求里说的「网络事件」，由 `network` 源的观测序列 + `observations` 历史承载（断连、
重连、IP 变化都在 detail/metrics 里），不单独建第八个源 —— 它和 network 是同一类事实。

「室内还是室外」**不进源表**：它不是设备状态，是画面语义，由视觉双头已有的
`scene_label`（indoor/outdoor）提供，随照片入库，作为位置的补充标签展示。

---

## 四、五态判据

### 4.1 观测必须先能表达「没拿到」

现有 `observations.ok` 是 0/1，装不下 `no_fix`。新增一列，保留 `ok` 兼容旧接口：

```sql
ALTER TABLE observations ADD COLUMN outcome TEXT;  -- ok | fail | no_fix
-- 回填：ok=1 → ok，ok=0 → fail
```

### 4.2 判据（互斥，顺序写死）

```
无任何成功/失败/尝试证据                        → never
最近一次尝试 outcome=fail                       → failed
最近尝试 outcome=no_fix 且晚于最近成功
    且 now - 尝试 <= no_fix_hold_s              → no_fix
从未成功过（有尝试）                              → stale
now - 最近成功 > stale_after_s                  → stale
其余                                            → ok
```

三条不变量：

1. **互斥**：任何时刻只有一个态，五态计数之和 = 源数。
2. **同刻判失败**：失败与成功同一秒时算失败 —— 宁可多报一次故障，也不让刚发生的失败被同秒的成功盖掉。
3. **`no_fix` 有保鲜期**：`no_fix_hold_s` 默认等于该源 TTL（position 即 300 s）。超时后
   降级为 `stale`，note 写「最后一次尝试无解（X 前），此后无新尝试」—— 不让一次 5 分钟前
   的无解永远挂在界面上冒充「现在也没解」。

### 4.3 为什么 `no_fix` 不能塞进别的态

| 硬塞进 | 会造成什么谎 |
|---|---|
| `failed` | 「热点没登记」被报成「定位模块坏了」，用户会去修一个没坏的东西 |
| `stale` | 明明刚从网络拿到最新观测，却显示「数据旧了」 |
| `never` | 明明试过了，却说「没试过」，掩盖了「试了但没解」这个事实 |

`no_fix` 的准确定义：**能力在线、链路正常、本次明确没有结果**。它不是故障，
所以界面上**不许用红色**。

---

## 五、定位源怎么实现（不含任何扫码）

> **精度升级路径**：本节是「房间级」实现（BSSID 查表，5–10 m）。
> 若需要「工位级」（2–3 m），见 `docs/ftm_precise_positioning_plan.md`（Wi-Fi FTM + 3 个 ESP32 锚点 + 服务端三边测量）。
> 两者共用同一套五态与 `position` 源，FTM 只是往这个源里写更精确的证据，**不改变本文档的状态模型**。

### 5.1 板端：只加一个字段

`obs_report_network()` 里已有 `esp_wifi_sta_get_ap_info(&ap)`（`main.c:715`），加一行：

```c
cJSON_AddStringToObject(m, "bssid", bssid_str);   /* 小写、冒号分隔 */
```

不新增任务、不新增扫描、不动采样与上传节拍。未连接时不写该字段。

> **落地（P1，2026-12-16）**：已加在 `main/main.c:6501` 的 `obs_report_network()` 内
> （仅 `esp_wifi_sta_get_ap_info()` 成功分支写 `bssid`）。本机只做编译验证，RSSI 抖动
> 与真实 AP 登记需上板后再写结论（见第十节）。

### 5.2 服务端：查表得区域

```
POST /observations (source=network, metrics.bssid)
   ├─ 命中 ap_locations       → 派生 position 观测 outcome=ok,  detail=区域名
   ├─ 未命中（AP 没登记）       → 派生 position 观测 outcome=no_fix, detail="该 AP 未登记位置"
   └─ 没有 bssid（未连接）      → 不派生（network 自己会 failed/stale）
```

派生观测必须标来源，不能冒充板端证据：

```sql
ALTER TABLE observations ADD COLUMN origin TEXT DEFAULT 'device';  -- device | server_derived
```

`/context` 的 raw 层据此区分 `observations#12(derived)` 与 `observations#9(device)` ——
否则「凭什么说它在这」无法追溯。

### 5.3 区域登记表

```sql
CREATE TABLE IF NOT EXISTS ap_locations (
    bssid      TEXT PRIMARY KEY,     -- 小写冒号分隔，入库前归一化
    label      TEXT NOT NULL,        -- 「3F-A 区」「会议室」
    note       TEXT,
    updated_at REAL NOT NULL,
    updated_by TEXT
);
```

登记方式：页面「位置」分区列出当前扫到的 AP（BSSID + RSSI + 已登记/未登记），
管理员点「把当前 AP 登记为…」并填区域名。**没有外部数据库可导入，人工登记是唯一
可行的建库方式**；不登记就一直是 `no_fix`，这是正确行为。

### 5.4 精度预期（必须先对齐）

| 现场条件 | 能得到的结论 |
|---|---|
| 整层楼一个 AP | 只能说「在这一层」，**分不出房间** |
| 一个房间一个 AP | 房间级，本方案的目标 |
| 同层多个 AP 且登记了位置 | 可后续升级为质心估算（本版不做） |

**局域网内不做经纬度**：没有 GNSS，不给坐标。界面只显示区域名，不画地图、不画针尖点。

---

## 六、界面提示规范

### 6.1 每张源卡片必须回答三个问题

| 段 | 内容 | 数据来源 |
|---|---|---|
| ① 现在什么态 | 徽标 + 中文名 + 颜色 | `state` / `state_cn` |
| ② 凭什么 | 数据年龄、最近一次证据、失败原因 | `age_s` / `age_text` / `reason` |
| ③ 该怎么办 | 可操作的一句话 | `note`（服务端生成） |

第 ③ 段是现在最缺的：`_source_note()` 已经把「为什么」写清楚了，但没告诉用户
「所以你该做什么」。

### 6.2 文案对照表（这是需求最后一句的落点）

| 态 | 颜色 | note 必须写成 |
|---|---|---|
| `never` | 灰 | 「板端还没上报过该源的观测，无法判断好坏（未尝试不等于失败）」 |
| `failed` | 红 | 「最近一次失败：<原因>。检查设备或重试」 |
| `no_fix` | **橙** | 「网络在线、定位能力正常，本次没拿到解：<原因>。不是设备故障」 |
| `stale` | 黄 | 「上次成功在 X 前，超过 Y 秒阈值。可能是暂停/断电/掉线；最后一次采集本身是成功的」 |
| `ok` | 绿 | 「X 前刚更新」 |

暂停导致 `imu` 陈旧时，`note` 必须额外写「周期上报正被主动暂停，陈旧是预期行为，
不是故障」—— 已有的豁免逻辑保持不变。

### 6.3 界面改动

- 源卡片从 6 张变 7 张（`renderSources` 是数据驱动的，加源自动出现）；
- 计数条从四态变五态，橙色专给 `no_fix`；
- 卡片 class 直接复用 `state` 值，只需补 `.src-card.no_fix` / `.src-chip.no_fix` 两条 CSS；
- `app.js` 计数映射表补一项 `no_fix: '无解'`；
- 「视觉」分区已有的「室内/室外 + 置信度」保留，作为位置卡片的补充标签。
- 观测流水（`renderObsHistory`）按 `outcome` 区分 成功 / 失败 / 无解（无解行 `ok` 也是 0，
  只看 `ok` 会误显示成「失败」）；派生行在说明后标「（服务端派生）」。
- 源卡片最近一条观测按 `origin` 标「板端观测」或「服务端派生」，不把服务端结论冒充板端证据。
- 「多源状态」页新增「位置源 AP 登记」卡片（`#positionCard`）：当前 AP（BSSID / RSSI /
  是否已登记 / 提示）、登记/更新表单（BSSID、区域名、备注）、已登记表（可注销）。

---

## 七、已排除的路线与理由

| 路线 | 结论 | 理由 |
|---|---|---|
| 二维码 / 条码地标 | **不做** | 需求已明确不要扫码；且必须拍照才生效，做不到持续定位 |
| BLE 信标 | **不做** | 需先部署硬件；开 BT 与 WiFi 共存争射频，伤 1 Hz 上传 |
| WiFi 指纹 KNN | **不做** | 需现场采集标注，收益（2–3 m）相对房间级需求过剩 |
| 云端 API（高德/Google） | **不做** | 需外网 + Key + 上传 BSSID；室内 20–50 m 反而不如本地登记；破坏断网可用 |
| GPS 模块 | **不买** | 室内物理上收不到信号，解决不了「在哪个房间」；见 7.1 |
| IMU 航位推算 | **不做** | 无陀螺无磁力计，航向不可观测 |
| 场景细分（厨房/会议室） | **不做** | 类别 ≠ 实例，同类型房间不唯一；现有 indoor/outdoor 已够 |

### 7.1 为什么不买 GPS

- 室内混凝土顶棚衰减 20–30 dB，基本永远 `no_fix`，**它答不了「在哪个房间」**；
- 室外 2.5–5 m 很好用，但本项目是室内采集；
- ESP32-S3-EYE 的 GPIO 已很挤（DVP 数据线 + I2C 4/5 + 按键 ADC 阶梯 + SD + LED3），
  接 UART 要先按 BSP pin map 核空闲脚；
- 唯一值得买的情形：设备会被带到室外、需要真实经纬度。那时选 `ATGM336H-5N`
  （30–50 元，NMEA，UART 9600）即可，并把 `fix_quality=0` 映射为 `no_fix`
  —— 它恰好是本项目 `no_fix` 概念最典型的来源。

---

## 八、数据模型变更汇总

| 表 | 变更 | 状态 |
|---|---|---|
| `observations` | `+ outcome TEXT`（ok/fail/no_fix） | ✅ P0 已落地 |
| `observations` | `+ origin TEXT DEFAULT 'device'`（device / server_derived） | ✅ P0 已落地 |
| `ap_locations` | **新建**，BSSID → 区域名 | ✅ P1 已落地 |

只加两列、一张表。**不引入断言表**，是因为它解决的是「多源冲突」问题，而本版位置
只有一个来源 —— 为了架构好看而预留一张空表，是负债不是资产。

### 8.1 P0 落地记录（2026-12-05）

| 位置 | 改了什么 |
|---|---|
| `main.py` 源注册表 | `SOURCE_STATE_NO_FIX`；`position` 源（阈值 300 s、保鲜期 300 s）；`SOURCE_ORDER` 扩到 7 |
| `main.py` `_source_state()` | 五态互斥判据，新增 `last_no_fix_at` / `no_fix_hold_s` 两个参数 |
| `main.py` `_migrate_observations_columns()` | 老库 `ALTER` 补 `outcome` / `origin`，回填 `ok=1→ok`、`ok=0→fail` |
| `main.py` `_device_sources()` | `no_fix` 单独聚合；**失败口径显式排除 no_fix**（否则橙色会跳成红色） |
| `main.py` `_source_note()` | 三段式无解文案（含「不是设备故障」）+ 超期降级的专用说明 |
| `main.py` `validate_observation()` | 收 `outcome`；缺省由 `ok` 推导；`ok` 与 `outcome` 矛盾一律 400 |
| `main.py` `/context` | L1 原始证据带 `outcome` / `origin`；派生规则新增 **R8**；no_fix 进待确认 |
| `static/` | `.no_fix` 橙色样式、计数条五态、卡片 meta 区分失败与无解 |
| `test_sources.py` | 18 项 → **25 项**，含五态边界纯函数断言 |
| `e2e_ui_check.py` | 228 → **231 项**，含第七张卡、橙色「无解」、「不是设备故障」文案 |
| `demo_position.py` | **新增**，无板演示 no_fix / fail / ok 三态切换 |

一处容易写错的细节记在这里：`no_fix` 行的 `ok` 也是 0，所以
`SUM(CASE WHEN ok=0 …)` 这类失败统计必须写成
`ok=0 AND COALESCE(outcome,'')<>'no_fix'` —— 漏了这一步，「一次无解」会同时被算成
一次失败并把 `fail_t` 顶到最新，判据立刻从橙色工况跳成红色故障。

### 8.2 P1 落地记录（2026-12-16）

| 位置 | 改了什么 |
|---|---|
| `main/main.c` | `obs_report_network()`（~6501）在 `esp_wifi_sta_get_ap_info()` 成功分支加 `bssid`（小写冒号分隔）；不新增扫描/任务/节拍。已编译验证（`build_idf.bat` `BUILD_EXIT=0`），待上板 |
| `main.py` `init_db` | 新建 `ap_locations(bssid PK, label, note, updated_at, updated_by)` |
| `main.py` 位置助手 | `_normalize_bssid()`（大写/短横/12 位无分隔归一化；全零与非法返回 None）、`_derive_position_observation()`（命中 → ok/区域名；未命中 → no_fix/「该 AP 未登记位置」；`origin=server_derived`）、`_position_current_ap()`（读最近 network 观测的 bssid/rssi，老固件无 bssid 时如实提示）、`_recompute_position_for_bssid()`（登记/注销后对 180 s 内仍连在该 AP 的设备立刻重算）、`_position_register_auth()`（复用 `capture_service` 的 open/token 与角色判定，action=`position.register`） |
| `main.py` `post_observation` | network 成功且带合法 bssid → 当场派生 position 观测；响应新增 `position_observation` / `position_state`。无 bssid 或 network 失败不派生 |
| `main.py` 登记路由 | `GET /api/v1/position/ap-locations[?device_id=…]`（登记表 + `current`/`current_hint` + `position_state`）、`POST /api/v1/position/ap-locations`（upsert；400 校验：非法/全零 bssid、空 label、超长）、`DELETE /api/v1/position/ap-locations/{bssid}`（不存在 404；注销后在线设备立刻变 no_fix）。读接口不要 token，写接口 token 模式 无 token 401 / viewer 403 / operator 200 |
| `static/` | 「多源状态」页新增 `#positionCard`（当前 AP、登记表单、已登记表 + 注销、「填入当前 AP」）；`renderObsHistory` 按 `outcome` 显示 成功/无解/失败 并标「服务端派生」；`renderSources` 最近观测标「板端观测 / 服务端派生」 |
| `test_sources.py` | 25 项 → **32 项**：登记校验/归一化/upsert、派生 ok/no_fix、无 bssid 与 network 失败不派生、登记/注销立刻重算、`/context` L1 origin + R8、鉴权 401/403/200 |
| `e2e_ui_check.py` | 231 → **240 项**：位置登记卡片空态、老固件 bssid 提示、登记、派生 ok 卡片变绿、当前 AP / 表格行 / 派生流水 / 无解 chip |
| `test_agent.py` | 位置/坐标问法 4 例：未尝试 / ok（区域名 + 无经纬度）/ no_fix（不是故障）/ 过期均不生成坐标（正则断言）；共 25 项 |

---

## 九、阶段与验收

| 阶段 | 内容 | 依赖 | 用时 | 状态 |
|---|---|---|---|---|
| **P0** | `outcome` 列 + 五态 + `position` 源骨架 + 演示脚本 | 无，纯服务端 | 0.5–1 天 | ✅ **已完成** |
| **P1** | 固件 `bssid` 字段 + `ap_locations` + 登记接口与页面 | 板子（核 RSSI） | 1 天 | ✅ 代码/服务端/页面/测试已落地（2026-12-16）；⏳ 固件待上板核 RSSI |
| **P2** | 第 7 张卡 + 五态计数条 + note 三段式文案 | 无 | 0.5 天 | ✅ **随 P0 一并完成** |
| P3（可选） | 步数 + 位置交叉校验 | 板子（标定 K） | 1 天 | — |

P0 + P2 不需要硬件就能验收；P1 的服务端/页面/测试不依赖硬件，只有固件 `bssid`
字段与 RSSI 抖动幅度需要上板核一次（见第十节第 3 条）。

### 9.1 五态用例（`test_sources.py` 必须逐条断言）

| 构造 | 期望 |
|---|---|
| 该源无任何观测 | `never`，note 含「未尝试不等于失败」 |
| 一条 `outcome=fail` | `failed`，note 含失败原因 |
| `outcome=no_fix`，晚于成功，未超 hold | `no_fix`，note 含「不是设备故障」 |
| 同一 `no_fix` 超过 `no_fix_hold_s` | `stale`，note 含「最后一次尝试无解（X 前）」 |
| `outcome=ok`，1 秒前 | `ok` |
| `outcome=ok`，超过 TTL | `stale` |
| 成功 1 秒前 + 失败 0 秒前 | `failed`（同刻/更晚判失败） |
| 五态计数之和 | = 源数（7） |

### 9.2 验收命令

```bash
python server/test_sources.py       # 33 项：五态互斥 + no_fix 保鲜期 + position 派生 / AP 登记 / 鉴权 + 补传时间口径
python server/test_context.py       # 21 项：派生状态可反查 + R8 规则（ctx-3 含 R9/R10）
python server/test_agent.py         # 26 项：含位置/坐标问法 4 例（五态如实作答、不生成坐标）
python server/e2e_server_check.py   # 真实 HTTP 回归
python server/e2e_ui_check.py       # 254 项：第 7 张卡 + 橙色 + 三段式文案 + 位置登记卡片
python server/e2e_offline_check.py  # 离线 / 本地可用自检（第 13 周）
```

### 9.3 无板演示

`server/demo_position.py` 直接 POST 构造观测，按上表把五态各走一遍，页面即可看到
颜色与文案切换 —— 答辩演示不依赖真机，思路同 `demo_inquiry.py`。

```bash
python server/demo_position.py --state all          # no_fix（橙）→ fail（红）→ ok（绿）
python server/demo_position.py --state stale --db server/data/upload.db   # 陈旧（黄）
```

刚造出来的 `no_fix` 若想复现「超保鲜期降级」，等 300 秒再刷新页面，或直接用
`--state stale` 那条路径（它会把成功行回拨 400 秒）。

---

## 十、已知限制（写在这里，避免以后当成 bug）

1. **单 AP 只能到楼层级**：要房间级，现场必须一房一 AP；落地前先扫一遍现场。
2. **需要人工登记**：没有可导入的 AP 坐标库；未登记即 `no_fix`，属设计而非缺陷。
3. **固件改动仅编译验证**：`main/main.c:6501` 已加 `bssid`，但本机未烧录上板；
   RSSI 抖动幅度与真实 AP 的登记/漫游切换需上板实测后再写结论。
4. **定位不作权限依据**：BSSID 可克隆，位置只作提示，`capture_service` 的权限判定与位置解耦。
5. **室内外来自视觉**：`scene_acc=0.8113`，会被遮挡/弱光影响；它只作标签，不参与判据。
