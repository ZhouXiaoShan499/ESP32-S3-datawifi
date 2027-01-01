# 参考环境与补验登记（reference_env）

> 用途：当**外部条件**不具备（现场没有开发板、不能物理拔网线、没有租用 VPS、没有 4G
> 模组、现场没有可登记的 AP、找不到真实同伴测试者）时，用**同版本、同口径**的参考
> 环境复现服务端 / 页面 / HTTP 接口行为并登记补验，同时明确区分：
> **个人能力（代码 / 自测 / 编译）已在本地做过的** 与 **受外部条件限制仍待现场补的**。
> 本文档不把参考环境记录改称真机实测；所有参考环境产物都带 `source=` 口径标注。

---

## 1. 什么能由参考环境替代、什么不能

| 待验项 | 外部条件 | 参考环境可否替代 | 说明 |
|---|---|---|---|
| 服务端接口 / 补传元数据 / 幂等 / 故障注入 / 任务治理 | 无 | ✅ 可 | 本机 `python server/main.py` + 临时库 + `server/e2e_acceptance.py` / `server/demo_sync.py` 经 HTTP 模拟板端 |
| 无头浏览器页面渲染与交互 | 无 | ✅ 可 | `python server/e2e_ui_check.py`（304 项，无头浏览器） |
| 外网不可达时本地推理 / 离线语音 / Agent 回退 | 无 | ✅ 可 | `python server/e2e_offline_check.py`（5 项，代理与端点指向不可达端口） |
| 固件编译（不改 sdkconfig） | 无 | ✅ 可 | `build_idf.bat`（ESP-IDF v5.4.4），产出 `build/data_capture_sim.bin`；**不需要板子** |
| 物理拔网线 | 现场网线 / 路由器 | ❌ 不可替代 | `offline` 注入是真闸门（服务端真实拒绝请求 + `X-Injected-Fault: offline`），但**不等同拔网线**：板端 WiFi 重连、重连后首轮补传时序仍属现场项 |
| 真机按键 / LCD / 板端 outbox（SPIFFS / SD / 断电恢复） | ESP32-S3-EYE 开发板 | ❌ 不可替代 | 脚本内存 outbox 只是 `script_simulated_outbox`；板端 `NET:-- / OUT:N / LOOP:QUEUED`、`[outbox]` 串口日志需真机 |
| 真实 GNSS 定位 | GNSS 模块（本设备未配） | ❌ 不可替代 | 位置源目前是 AP 登记派生（`position` 五态）；真实 GNSS 属未完成能力 |
| 4G 双链路切换 | 4G 模组（未配） | ❌ 未实现，不可由任何环境替代 | `switching_notice` 仅展示提示，不拦请求、不冒充切换 |
| 目标端（端侧）推理 | 端侧推理运行时 / 模型部署 | ❌ 不可替代 | 本机推理如实标「近端边缘验证，目标设备验收待补」，`target_device_inference=false` |
| 真实用户可用性测试 | ≥18 岁自愿成年同伴 | ❌ 不可替代 | 不可补造参与者/数据；第 16 周已由 2 位自愿成年同伴完成 5 场景（**n=2**，P01/P02，2026-12-30/31），小样本不外推，见 `docs/usability_week16_report.md` |
| VPS 公网部署 | 远程 VPS（已部署） | ✅ 可用 | 本机 `vps_upload/` 已忽略不入库；VPS 侧视觉/语音推理靠本机 `run_worker.bat` 代跑，局域网口径仍可独立复现 |

---

## 2. 同版本参考环境

版本冻结快照见 `docs/release_candidate.md` 与 `docs/joint_test_week15.md` §2：

- 服务端 `SERVER_VERSION=v1.0.0-rc1`、固件期望 `FW_EXPECTED_VERSION=week18-rc1`
- 规则版本：上下文 `ctx-3`、同步策略 `sync-v1`
- 模型 / 页面资源 SHA-256 以 `GET /api/v1/versions` 实时返回值为准（冻结值见 release_candidate）
- 补传阈值：`SENSOR_BACKFILL_FLAG_S` 默认 15 s；`SENSOR_CLOCK_SKEW_TOL_S` 默认 5 s；
  `SENSOR_EVENT_TTL_S` 默认 300 s；`SENSOR_SYNC_ONLINE_WINDOW_S` 默认 180 s

依赖：

```bash
pip install -r server/requirements.txt
# 可选（视觉推理 / 离线语音 / 真实 LLM，参考环境做离线自检时需要）：
pip install -r server/requirements-vision.txt
pip install -r server/requirements-voice.txt
```

常用环境变量（`server/main.py` 读取）：

| 变量 | 默认 | 用途 |
|---|---|---|
| `SENSOR_HOST` / `SENSOR_PORT` | `0.0.0.0` / `8000` | 监听地址与端口 |
| `SENSOR_DB` | `server/data/upload.db` | SQLite 路径（参考环境务必指向临时库，避免污染开发库） |
| `SENSOR_PHOTO_DIR` / `SENSOR_VOICE_DIR` | `server/photos` / `server/data/voice` | 照片与语音落盘目录 |
| `SENSOR_TOKEN` | 空（不鉴权） | 设备鉴权 Bearer；参考环境可留空，或设置后给脚本 `--token`（注入需操作权限） |
| `SENSOR_BACKFILL_FLAG_S` | `15` | 补传标记阈值（延迟 > 阈值才标 `backfilled=true`） |
| `SENSOR_CLOCK_SKEW_TOL_S` | `5` | 板端时钟超前容忍 |
| `SENSOR_EVENT_TTL_S` | `300` | 闭环事件 / 询问有效期 |
| `SENSOR_SYNC_ONLINE_WINDOW_S` | `180` | 链路证据判断窗口 |
| `SENSOR_VISION_INQUIRY` | `1` | 视觉主动询问开关（离线自检保持默认） |
| `SENSOR_OBS_RETENTION_S` | `86400` | 板端观测保留时长 |

### 2.1 启动隔离的参考环境（示例）

```bash
# 1) 准备临时目录（Git Bash 路径）
TMPD=server/data/_ref_env && rm -rf "$TMPD" && mkdir -p "$TMPD/photos" "$TMPD/voice"

# 2) 用独立库/目录启动，不碰开发库
cd server
SENSOR_HOST=127.0.0.1 SENSOR_PORT=8766 \
SENSOR_DB="$(pwd)/data/_ref_env/ref.db" \
SENSOR_PHOTO_DIR="$(pwd)/data/_ref_env/photos" \
SENSOR_VOICE_DIR="$(pwd)/data/_ref_env/voice" \
SENSOR_TOKEN= python main.py
```

### 2.2 校验同版本 + 补验命令

```bash
# 版本一致性：server_version / 规则版本 / 模型与页面 SHA-256（与本地文件比对）
curl -s http://127.0.0.1:8766/api/v1/versions

# 第 18 周验收（正常任务 + 异常恢复 + 版本/运行位置/数据来源），自动写运行记录
python server/e2e_acceptance.py --base http://127.0.0.1:8766 \
    --device esp32s3-eye-accept --label local_ref

# 无板演示：断网 → 模拟 outbox → 恢复 → 补传（source=injected）
python server/demo_sync.py --base http://127.0.0.1:8766

# 确定性故障矩阵（固定时钟，不依赖真机；14 例）
python server/test_faults.py
```

> 参考环境产出必须保留 `source=script_simulated_device_http`（脚本模拟板端 HTTP）、
> `source=server_injected`（服务端故障注入）、`source=script_simulated_outbox`
> （脚本内存模拟 outbox）等口径标注；**禁止**把参考环境运行记录写成真机实测。

---

## 3. 补验登记表

| 日期 | 待补项 | 外部条件 | 参考环境复现方式 / 证据 | 结论 | 登记人 |
|---|---|---|---|---|---|
| 2027-01-01 | 第 14 周：真机时钟与时间戳口径（实时上传被误标「补传」） | 现场真板 + 学校 VPS | 修复 `main/main.c`：SNTP 本次开机必须真对过时、10 min 周期重对、首请求不白等；样本 `ts` 改单调钟→墙钟映射（对时后自动重锚，不重开会话）。重编 `BUILD_EXIT=0`（1,601,168 B，SHA-256 `cb16b48b…`，`fw_build=Jan  1 2027 22:19:07`），`flash_idf.bat COM3` `FLASH_EXIT=0`、`Hash of data verified`；串口 `SNTP time synchronized … sync#=1` → `[clock] time base re-anchored shift=+94541 ms`；VPS 实测 `time_basis=device / backfilled=false`、`received_at − ts ≈ 1.2 s`；详见 `docs/clock_sync_fix_work_log.md` | **已修复并上板验证**；10 min 周期重对已复核（22:40:56 `sync#=4`、`shift=+8 ms`）；物理断网（关 WiFi）验收仍待做 | ZhouXiaoShan499 |
| 2026-12-21 | 第 14 周：断网告知 + 恢复补传（服务端 / HTTP 口径） | 现场无真板 | `docs/acceptance_week18/run_local_ref_20261221-111357.md` D1–D10 PASS；`server/demo_sync.py`；`python server/test_sync.py`（11 组）；`python server/e2e_ui_check.py`（293 项 PASS） | 服务端 / 页面 / 模拟板端 HTTP 已复现；板端 LCD、SPIFFS/SD outbox 真机待补 | ZhouXiaoShan499 |
| 2026-12-21 | 第 15 周：重复 / 迟到 / 过期 / 乱序 / 故障归属 | 真板时序难稳定复现 | `python server/test_faults.py`（F01–F14 全通过，确定性固定时钟）；`docs/joint_test_week15.md`；`python server/test_reminders.py`（19 项） | 确定性故障矩阵已复现并修复真实问题（F08 迟到复活任务等）；固件 `expires_at` 上板行为、真实 `applied_at_ms` 回执待补 | ZhouXiaoShan499 |
| 2026-12-21 | 第 13 周：外网不可达时本地推理 / 语音 / Agent 回退 | 外网隔离 | `python server/e2e_offline_check.py`（5 项 PASS）；`docs/runtime_capabilities_week13.md` | 已复现（近端边缘主机，**不是端侧推理**）；目标端推理接入记录仍待补 | ZhouXiaoShan499 |
| 2026-12-30 | 第 18 周：VPS 现场验收（`--label site_run`，真机在线自报固件） | 现场真板 + 学校 VPS | `docs/acceptance_week18/run_site_run_20261230-142832.md`（**28 PASS / 0 FAIL / 0 INFO**）；VPS 部署当前服务端：`static/index.html` 与本地逐字节一致（子路径适配改由启动器响应期注入）、模型 `.ts.pt` 随包部署，A4 四项 SHA-256 与本地一致；`server/e2e_acceptance.py` 新增 `--basic`；A5 真板 `esp32s3-eye-0001` 自报 `fw_version=week18-rc1` / `fw_build=Dec 30 2026 13:47:08` 转 PASS | **VPS 现场验收通过**；任务侧 C/D 仍为脚本模拟板端 HTTP + 服务端注入，物理拔网线/板端 LCD/outbox 观测待补 | ZhouXiaoShan499 |
| 2026-12-31 | 第 16 周：真实同伴测试（P02，5 场景）+ E4 复测 | 自愿成年同伴 1 位（≥18 岁，匿名 P02） | `docs/usability/round2/sessions.csv`（P02 5 行）+ `obs_P02.md`；`python server/usability_metrics.py --report docs/usability_week16_report.md` 重算 n=2：完成率 9/10、首次 9/10、状态理解 10/10、误触发 0/10、恢复 2/2、等待中位数 121 s（wait_s 除 P02 场景1 为估算外均为页面时间戳推算）；证据与 VPS 逐条核对（task 5e9309277d6243f18d / 928e59f4b86748ea8c / 5d313501d8ba41f4a3、photo #32、trace ob-bcee42f618fe990c→#4206、reminders v3/v4）；E4 修复后 P02 场景4 success=true；测试时本机推理 worker 未运行（场景3 回应的是上下文澄清） | **已采集 n=2**（真板 `esp32s3-eye-0001` + 学校 VPS，参与者本人操作）；E4 已修复并经 P02 复测；新观察 E6（首屏旧任务告警残留）；样本小不可外推 | ZhouXiaoShan499 |
| 2026-12-30 | 第 16 周：真实同伴测试（5 场景） | 自愿成年同伴 1 位（≥18 岁，匿名 P01） | `docs/usability/round2/sessions.csv`（P01 5 行）+ `obs_P01.md`；`python server/usability_metrics.py --report docs/usability_week16_report.md`：完成率 4/5、首次 4/5、状态理解 5/5、误触发 0/5、恢复 1/1、等待中位数 189 s（wait_s 由页面时间戳推算，非秒表）；证据与 VPS 记录逐条核对（task c7107342fb82 / db1fb3b8a0d9 / 11a19ba5…c70b、photo #31、inquiry c3f767f2…、trace ob-0be59597…→#3562、reminders v1/v2） | **已采集 n=1**（真板 `esp32s3-eye-0001` + 学校 VPS，参与者本人操作）；暴露 E4（断网时任务卡未提示离线/待补传）、E5（outbox 丢弃 109）；样本小不可外推，建议补第 2 位 | ZhouXiaoShan499 |
| 2026-12-21 | 第 18 周：正常任务 + 异常恢复 + 版本/运行位置/数据来源 | 现场无真板 | `docs/acceptance_week18/run_local_ref_20261221-111357.md`（27 PASS / 0 FAIL / 1 INFO：板端固件自报待上板） | 参考环境验收通过；真机现场验收（`--label site_run`）待补 | ZhouXiaoShan499 |
| 待现场 | 物理拔网线 → 板端重连 → 首轮补传 | 现场网线 / 路由器 | 不可由注入替代（注入只在服务端拒绝请求） | **待补**（现场按 `docs/acceptance_week18/README.md` §2 执行） | — |
| 待现场 | 真机按键 / LCD / 板端 outbox 落盘与断电恢复 | ESP32-S3-EYE 开发板 | 不可替代 | **待补**（`week18-rc1` 已重编并烧录 **COM3** 成功：2026-12-30 `BUILD_EXIT=0` / `FLASH_EXIT=0`、`Hash of data verified`，bin 1,600,320 B SHA-256 `fa5512f6…`；2027-01-01 时钟补修重烧 1,601,168 B SHA-256 `cb16b48b…`（`fw_build=Jan  1 2027 22:19:07`）；上电后上传 201 与 `POST /sync/report` 201 正常，LCD / outbox 落盘 / 断电恢复现场观测未做） | — |
| 待补 | 目标端（端侧）推理接入记录 | 端侧运行时 / 模型部署 | 不可替代，不得以近端推理或模拟输出充数 | **未完成**（如实保留「近端边缘验证，目标设备验收待补」） | — |
| 待补 | 真实 GNSS 定位源 | GNSS 模块（未配） | 不可替代 | **未完成**（现状：AP 登记派生位置源） | — |
| 待补 | 4G 双链路切换 | 4G 模组（未配） | 未实现，不可替代 | **未完成**（仅 `switching_notice` 展示提示，不宣称通过） | — |
| 待补 | 真实用户可用性测试（第 16 周，扩样） | ≥18 岁自愿成年同伴 | 不可替代，不可补造 | **已测 2 位（P01/P02，2026-12-30/31，n=2）**；样本小、不外推，建议继续扩样 | — |

---

## 4. 个人能力 vs 外部条件

| 项 | 归属 | 现状 | 说明 |
|---|---|---|---|
| 固件 outbox（SPIFFS/SD、入队、FIFO 补传、同步报告、LCD 提示） | 个人能力 | 已实现并编译（`BUILD_EXIT=0`，bin SHA-256 见 release_candidate） | 已烧录 COM3（2026-12-30，`FLASH_EXIT=0`；上电即见 `[outbox]` 补传 `flushed=2` 与 `[sync] report` 201），LCD / 断电恢复等现场观测未做 |
| 固件任务 `expires_at` 本地校验与控制任务不入 outbox | 个人能力 | 已实现并编译 | 已烧录（2026-12-30，COM3），上板行为待现场核对 |
| 服务端 `msg_id` 幂等、补传元数据、同步报告 / 状态 / 策略 / 注入 / 追溯 / 版本接口 | 个人能力 | 已实现并自测 | `test_sync.py`、`demo_sync.py`、`e2e_acceptance.py` |
| 第 15 周任务终态治理（迟到历史留档、cancel、applied 门控、乱序保护、回执审计） | 个人能力 | 已实现并自测 | `test_faults.py` 14 例 |
| Web 第 12 分区「离线与补传」与整体页面 | 个人能力 | 已实现并做无头浏览器自测（304 项） | — |
| 个人迁移模块 `personal_migration/`（五态 + 原观测时间 + msg_id 幂等） | 个人能力 | 已实现，纯标准库，61 项断言 | 不依赖 FastAPI / SQLite |
| 第 16 周可用性协议、CSV 模板、指标脚本 | 个人能力 | 已实现并验证计算口径；2026-12-30/31 两位真实同伴测试（P01/P02，n=2） | 报告 `docs/usability_week16_report.md`；小样本仅作改进线索 |
| 现场真机烧录 / 按键 / LCD / 板端 outbox 观测 | 外部条件 | 待现场 | 能力已在代码与编译层面就绪，缺板子/现场时间 |
| 物理拔网线验证 | 外部条件 | 待现场 | 服务端已用真闸门注入验证同口径拒绝与补传 |
| VPS 公网部署 | 外部条件 | 已部署（仓库外，2026-12-30 同步当前服务端并重启，资源哈希与仓库对齐） | 局域网口径同样可完整验收；VPS 侧视觉/语音需本机 `run_worker.bat` 常驻 |
| 端侧推理 / 真实 GNSS / 4G 双链路 | 未完成能力（缺硬件 / 未实现） | 未完成 | 不靠参考环境补；如实列入未完成清单 |
| 真实同伴测试 | 外部条件（需自愿成年同伴） | 已开展 2 位（P01/P02，n=2，2026-12-30/31） | 不补造；样本小，建议扩样 |

---

## 5. 登记规则

1. 每次参考环境补验在本文件 §3 追加一行，写明日期、待补项、外部条件、命令与证据文件路径、结论、登记人。
2. 参考环境记录的文件名带 `local_ref` 标签（`server/e2e_acceptance.py --label local_ref`），
   真机现场验收用 `--label site_run`，两者不混用。
3. 真机补验通过后，把对应「待补」行更新为「已现场补验」，链接 `docs/acceptance_week18/run_site_run_*.md`
   或真机串口日志，同时同步 `docs/delivery_matrix.md` 与 `docs/acceptance_week18/README.md`。
4. 参考环境不能替代的项（§1 标 ❌ / 未实现），不得用参考环境结果勾选为「已通过」。
