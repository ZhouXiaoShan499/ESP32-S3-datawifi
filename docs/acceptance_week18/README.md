# 第 18 周验收合并报告（第 1–18 周证据索引）

> 对象：`data_capture_sim`（ESP32-S3-EYE 固件 + FastAPI 服务端 + 原生 Web）
> 口径日期：2026-12-30（原冻结 2026-12-21）　分支：`main`（`43fc082`，原 `feature/offline-sync-week14` 及 PR #7/#8/#9/#10 已 squash 合并）
> 主表：[`docs/delivery_matrix.md`](../delivery_matrix.md)　版本冻结：[`docs/release_candidate.md`](../release_candidate.md)
> 外部条件补验登记：[`reference_env.md`](../../reference_env.md)

---

## 1. 结论摘要（先说清楚做到哪一步）

| 维度 | 状态 | 说明 |
|---|---|---|
| 第 14–18 周代码与服务端 / 页面功能 | ✅ 完成 | 固件 outbox、服务端 `msg_id` 幂等与补传元数据、同步报告 / 状态 / 策略 / 注入 / 追溯 / 版本、第 15 周任务终态治理与 `test_faults.py` 14 例、第 16 周可用性协议与指标脚本、第 17 周个人迁移模块与回放、第 18 周验收脚本 |
| 本机自测 / 无头浏览器 / 离线隔离 | ✅ 通过 | 服务端 14 个测试脚本全绿；`e2e_ui_check.py` 304 项；`e2e_offline_check.py` 5 项；`personal_migration/test_module.py` 61 项；`check_secrets.py` 通过；固件 `build_idf.bat` `BUILD_EXIT=0` |
| 第 18 周验收（参考环境） | ✅ 通过 | `docs/acceptance_week18/run_local_ref_20261221-111357.md`：27 通过 / 0 失败 / 1 说明（板端固件自报 A5 待上板） |
| 第 18 周验收（真机现场） | ✅ VPS 现场已跑（余下物理项待补） | `docs/acceptance_week18/run_site_run_20261230-142832.md`：**28 通过 / 0 失败 / 0 说明**（对学校 VPS 执行 `--label site_run`）；A5 由在线真板 `esp32s3-eye-0001` 自报 `week18-rc1` 转 PASS。**注意**：C/D 段仍是脚本经 HTTP 模拟板端（`script_simulated_device_http` / `server_injected` / `script_simulated_outbox`），物理拔网线、板端 LCD 与 outbox 落盘观测仍待补（见 §2.3） |
| 第 16 周真实用户测试 | ✅ 已测 2 位（P01/P02，n=2；待扩样） | 协议 / CSV 模板 / 指标脚本已就绪；2026-12-30/31 两位自愿成年同伴本人操作 5 场景，`docs/usability/round2/sessions.csv` 10 行 + `obs_P01.md` / `obs_P02.md`，报告重算 n=2（完成率 9/10、状态理解 10/10、误触发 0/10、恢复 2/2）；小样本不外推；E4 已修复并经 P02 复测 |
| 未完成能力 | ⚠ 如实列出 | 端侧推理、真实 GNSS、4G 双链路、物理拔网线现场验证（见 §6）；不宣称通过 |

> 一句话：**服务端、页面、固件代码、参考环境与 VPS 现场验收（`site_run`，真板上线自报固件）已闭环；第 16 周完成 2 位真实同伴测试（P01/P02，n=2，待扩样）；物理拔网线 / 板端 LCD·outbox 观测与未完成能力仍如实标「待补 / 未完成」，不用模拟输出或近端推理充数。**

---

## 2. 第 18 周验收脚本与运行记录

### 2.1 脚本 `server/e2e_acceptance.py`

纯标准库（urllib）CLI，现场与参考环境共用同一脚本：

```bash
# 参考环境（本机临时 uvicorn，无真机）
python server/e2e_acceptance.py --base http://127.0.0.1:8766 \
    --device esp32s3-eye-accept --label local_ref

# 现场真机（服务端已启动、板子在线联网）
python server/e2e_acceptance.py --base http://<服务端IP>:8000 \
    --device <真机 device_id> --label site_run

# VPS 现场（学校平台：nginx Basic 认证 + /groups/<账号> 前缀；--basic 值不写入运行记录）
python server/e2e_acceptance.py --base http://<VPS>/groups/<账号> \
    --device esp32s3-eye-accept --label site_run --basic <user>:<pass>
```

> `--device` 用独立标识（如 `esp32s3-eye-accept`），避免与在线真板抢 `/tasks/next` 的任务；A5 的固件自报取自全库最新 `sync_reports`，真板在线即 PASS。

核对内容（28 行核对：参考环境 27 PASS + 1 INFO；真板在线自报固件时 28 PASS）：

| 段 | 编号 | 内容 |
|---|---|---|
| 版本 | A1–A5 | `server_version=v1.0.0-rc1`、规则版本 `ctx-3` / `sync-v1`、固件期望 `week18-rc1`、模型与页面资源 SHA-256 与本地文件比对、板端最近自报固件（有真机同步报告才 PASS，否则 INFO） |
| 运行位置 / 页面 | B1–B3 | 视觉 `runtime_location=near_edge_host_pc`、`target_device_inference=false`、`acceptance_note=「近端边缘验证，目标设备验收待补」`；语音状态；`/ui/` 可达性（DOM 渲染由 `e2e_ui_check.py` 覆盖） |
| 正常任务 | C1–C7 | `POST /tasks`（capture）→ `GET /tasks/next` → `ack` → `POST /upload`（带 `request_id`）→ 任务 `completed` 且关联 `upload_id` → `/uploads` 可见（实时、非补传）→ 页面数据源 `/api/v1/latest` 返回本次上传 |
| 异常恢复 | D1–D10 | `POST /sync/inject offline`（真闸门）→ 同步状态 `source=injected` → 带 `msg_id` 的上传被 503 + `X-Injected-Fault: offline` 拒绝 → `trace` 命中 0 行（脚本内存暂存，模拟 outbox）→ `DELETE` 清除注入 → 同一 `msg_id`、同一原观测时间重发 201 → `origin_at≈原观测时间`、`received_at≈补传时刻`、`backfill_s≈延迟`、`backfilled=true`、`time_basis=device` → 同 `msg_id` 再发 200 `idempotent=true` 且 `trace` 仅 1 行 → 消息流水标「补传」→ 恢复后不再显示注入离线 |

### 2.2 运行记录

| 运行记录 | 标签 | 环境 | 结果 | 数据来源口径 |
|---|---|---|---|---|
| [`run_local_ref_20261221-111357.md`](run_local_ref_20261221-111357.md) | `local_ref` | 本机临时 uvicorn（`127.0.0.1:8766`，独立临时库） | **PASS**：27 通过 / 0 失败 / 1 说明（A5 板端固件自报待上板） | 正常任务 `script_simulated_device_http`；断网 `server_injected`；本地已存/补传 `script_simulated_outbox`；页面 `api_verified_not_browser`；运行位置 `near_edge_host_pc` |
| [`run_site_run_20261230-142832.md`](run_site_run_20261230-142832.md) | `site_run` | 学校 VPS（`http://123.58.43.162/groups/zhouxiaoshan`）+ 在线真板 `esp32s3-eye-0001`（`week18-rc1`） | **PASS**：28 通过 / 0 失败 / 0 说明（A5 真板自报 `fw_build=Dec 30 2026 13:47:08`） | 正常任务 `script_simulated_device_http`；断网 `server_injected`；本地已存/补传 `script_simulated_outbox`；页面 `api_verified_not_browser`；运行位置 `near_edge_host_pc`。A4 四项资源 SHA-256 与本地一致（VPS 磁盘文件与仓库逐字节一致） |

运行记录里的关键产物（参考环境）：

- 正常任务：`request_id=2c2a6a2ee2e440e7af1715058b9c470c` → `upload_id=1`（20 点，`backfilled=false`）
- 异常恢复：`msg_id=acc-1797822837638-bk`，原观测 `2026-12-21 11:13:17` → 收到 `11:13:57`，`backfill_s=40.1`，`time_basis=device`，`upload_id=2`；重发 `200 idempotent=true`；`trace` 1 行

### 2.3 现场真机验收步骤（2026-12-30 已对 VPS 执行 `--label site_run`；余下物理项待补）

> **已执行**：真板 `esp32s3-eye-0001` 编译并烧录 `week18-rc1`（COM3，`FLASH_EXIT=0`）后在线连接 VPS；`python server/e2e_acceptance.py --base http://<VPS>/groups/<账号> --device esp32s3-eye-accept --label site_run --basic …` → [`run_site_run_20261230-142832.md`](run_site_run_20261230-142832.md)（28 PASS / 0 FAIL / 0 INFO，A5 真板自报 PASS）。
> **尚未做**：下面第 2 步的**物理拔网线**、板端 LCD `NET:-- / OUT:N / LOOP:QUEUED`、串口 `[outbox] enqueue/flush` 逐条留档、第 15 周 `expired_locally` / 真实 `applied_at_ms` 上板核对——已列入 `reference_env.md` §3 与 `docs/delivery_matrix.md` §三。

准备：`python server/main.py`（或 `start_server.bat`）启动服务端；板子烧录 `week18-rc1` 固件（`flash_idf.bat`，COM 口按实际）；页面打开 `/ui/`。

1. **正常任务**：页面下发按需采集（或板端按键触发）→ 板端上传 → 页面「数据采集 / 最新」看到本次数据；`GET /api/v1/versions` 的 `firmware` 显示真机自报 `fw_version=week18-rc1` 与 `fw_build`。
2. **异常恢复**：
   - 注入 `offline`（页面「离线与补传」→ 故障注入 → 模拟断网 → 下发；或 `POST /api/v1/sync/inject`），或现场**物理拔网线**；
   - 期望：板端 LCD `NET:--`、有离线待发时 `OUT:N`；周期批次 / 闭环事件入 outbox（串口 `[outbox] enqueue kind=…`，闭环 `LOOP:QUEUED`）；
   - 恢复：`DELETE /api/v1/sync/inject/<device_id>`（或自然到期 / 插回网线）；
   - 期望：串口 `[outbox] flush b…msg … -> OK`、`[sync] report event=flush … http=201`；页面消息流水标「补传」，`origin_at`（原观测时间）与 `received_at`（补传时间）正确、`backfill_s` 为两者之差；`/api/v1/trace?q=<msg_id>` 只有一行；待发回到 0、`flushed` 增长；
   - 重复上传同一 `msg_id` 返回 `200 idempotent:true`（幂等）。
3. **脚本留档**：`python server/e2e_acceptance.py --base http://<服务端IP>:8000 --device <真机 device_id> --label site_run` → 生成 `docs/acceptance_week18/run_site_run_*.md`；A5 应为 PASS。现场发现的新问题记入 §7 真实问题清单并在 `reference_env.md` §3 更新对应待补行。
4. 详细真机步骤与期望见 [`docs/offline_sync_week14.md`](../offline_sync_week14.md) 第 5 节与 [`docs/joint_test_week15.md`](../joint_test_week15.md) 第六节。

> 标记说明：`docs/acceptance_week18/` 现有 `local_ref`（参考环境）与 `site_run`（VPS 现场，真板在线）两份运行记录；两者的 C/D 段都由脚本经 HTTP 模拟板端、断网为服务端注入，**不等于**物理拔网线或板端 outbox 实测。

---

## 3. 第 1–17 周证据索引（合并）

总表（课表要求 / 实现位置 / 证据 / 状态）见 [`docs/delivery_matrix.md`](../delivery_matrix.md)；下表给出每周主证据入口。

| 周 | 主题 | 主证据文档 | 命令 / 运行证据 | 状态（如实） |
|---|---|---|---|---|
| 1 | 采集—存储—Web；远程部署 | [`vps_full_service_deploy.md`](../vps_full_service_deploy.md)、`README.md` 快速开始 | `python server/test_receive.py`；`python server/e2e_server_check.py` | ✅ 局域网与远程 VPS 均已部署可复现（`vps_upload/` 不入库） |
| 2 | Web 远程采集；请求—回执—完成/失败/超时 | [`manual_capture_task.md`](../manual_capture_task.md)、[`manual_capture_task_acceptance.md`](../manual_capture_task_acceptance.md) | `python server/test_receive.py` | ✅ |
| 3 | 按键触发—本地反馈—远端显示—回应/取消 | [`loop_trigger_callback.md`](../loop_trigger_callback.md) | `python server/test_events.py`（33 项）；`e2e_ui_check.py`（事件闭环段） | ✅ 代码与自测；双人走查时间线待补 |
| 4 | 自然语言映射「查记录」与「请求采集」 | [`ai_agent_work_log.md`](../ai_agent_work_log.md)、[`ai_agent_event_loop_fix_work_log.md`](../ai_agent_event_loop_fix_work_log.md) | `python server/test_agent.py`（26 项，含 `parser_mode` / `fallback_reason`） | ✅ |
| 5 | 按键说话—文本任务—语音输出 | [`local_no_key_voice.md`](../local_no_key_voice.md)、[`voice_assistant_ui.md`](../voice_assistant_ui.md) | `python server/test_voice.py`（10 项）；`e2e_offline_check.py`（Vosk 离线） | ✅ |
| 6 | 澄清、停止、迟到结果隔离；首次反馈耗时 | [`voice_assistant_ui.md`](../voice_assistant_ui.md) | `python server/test_agent.py`；`e2e_ui_check.py`（本地反馈 / Agent 完成分列） | ✅ 机制完成；实测耗时表待补 |
| 7 | 按需取图；采集中/成功/遮挡/失败；最少保留 | [`capture_permission_design.md`](../capture_permission_design.md)、[`realtime_photo_capture.md`](../realtime_photo_capture.md) | `python server/test_photos.py`；`test_capture_permission.py`；`e2e_live_check.py` | ✅ |
| 8 | 视觉推理 → 可理解反馈；高分误判与正常样例对比 | [`vision_week8.md`](../vision_week8.md)、[`vision_model_upgrade_plan.md`](../vision_model_upgrade_plan.md) | `python server/test_vision.py`；`e2e_offline_check.py`（近端推理与运行位置） | ⚠ 代码与离线模型验证完成；**真机正常样本对照待补**；推理在近端边缘主机 |
| 9 | 视觉事件主动询问；语音/视觉/实体协同；完整任务测试 | [`vision_week9.md`](../vision_week9.md)、[`voice_vision_device_synergy.md`](../voice_vision_device_synergy.md)、[`midterm_full_task_test.md`](../midterm_full_task_test.md)、[`week9_synergy_delivery_summary.md`](../week9_synergy_delivery_summary.md) | `python server/test_vision_inquiry.py`；`test_synergy.py`（44 项）；`e2e_full_task.py`（35 项） | ⚠ 文字链路 + 真 WAV 打桩；**真语音一轮与真机 ASK 记录待补** |
| 10 | 五态区分；定位/惯性/网络事件；`no_fix`；补传按原观测时间解释 | [`position_source_design.md`](../position_source_design.md)、[`multi_source_week10.md`](../multi_source_week10.md) | `python server/test_sources.py`（33 项）；`demo_position.py`；`e2e_ui_check.py` | ✅ 服务端/页面；⚠ 固件 `bssid` 仅编译验证，需上板 |
| 11 | 三层上下文：原始观测 / 派生状态 / 交互决策 | [`evidence_context_week11.md`](../evidence_context_week11.md) | `python server/test_context.py`（21 项，规则 `ctx-3`） | ✅ |
| 12 | 反馈影响提醒；重放不重复提醒；配置版本回退 | [`user_feedback_week12.md`](../user_feedback_week12.md)、[`weeks9_to_12_work_log.md`](../weeks9_to_12_work_log.md) | `python server/test_reminders.py`（19 项，含 #5b 同照片重放不重复提醒）；`demo_inquiry.py` | ✅ 接口与页面；真实长窗口前后对照待补一组 |
| 13 | 运行位置与能力清单；外网不可达本地可用；端侧推理接入 | [`runtime_capabilities_week13.md`](../runtime_capabilities_week13.md) | `python server/e2e_offline_check.py`（5 项）；`test_agent.py`（解析模式）；`e2e_ui_check.py` | ⚠ 本地可用性 / 降级标注 / 能力表完成；**目标端真实推理接入记录待补**（如实保留「近端边缘验证，目标设备验收待补」） |
| 14 | 断网明确告知；恢复后正确补传 | [`offline_sync_week14.md`](../offline_sync_week14.md) | `python server/test_sync.py`（11 组）；`python server/demo_sync.py`（无板演示，`source=injected`）；`e2e_ui_check.py`（第 12 分区）；本目录 `run_local_ref_*` D1–D10 | ✅ 服务端 / 页面 / 模拟板端 HTTP；⚠ 板端 LCD 与 SPIFFS/SD outbox 真机待补 |
| 15 | 重复、迟到、过期任务治理；确定性故障自测；版本冻结 | [`joint_test_week15.md`](../joint_test_week15.md) | `python server/test_faults.py`（F01–F14 全通过）；`test_reminders.py`（19 项）；`test_faults.py` 真实暴露并修复 2 个服务端缺陷 + 3 处测试期望修正 | ✅ 服务端代码 / 确定性自测；⚠ 固件 `expired_locally`、控制任务不入 outbox、真实 `applied_at_ms` 上板待补 |
| 16 | 可用性协议、观察模板与指标统计 | [`usability_week16_protocol.md`](../usability_week16_protocol.md)、[`usability/round2/`](../usability/round2/)（[`sessions.csv`](../usability/round2/sessions.csv)、[`obs_P01.md`](../usability/round2/obs_P01.md)、[`obs_P02.md`](../usability/round2/obs_P02.md)）、[`usability_week16_report.md`](../usability_week16_report.md) | `python server/usability_metrics.py --report docs/usability_week16_report.md`（P01/P02 共 10 行 / 2 人，n=2）；`python server/test_sync.py`；`python server/e2e_ui_check.py` | ✅ 真实同伴 P01/P02 各完成 5 场景（真板 + VPS）；⚠ 样本小（n=2）待扩样；E4 已修复并经 P02 复测；E5 / E6 待评估 |
| 17 | 个人项目迁移（五态 + 原观测时间 + `msg_id` 幂等/补传） | [`personal_explanation_week17.md`](../personal_explanation_week17.md)、`personal_migration/` | `python personal_migration/test_module.py`（61 项，纯标准库，不依赖 FastAPI / SQLite）；`replay_csv.py --csv sample_stream.csv` | ✅ 可独立拷走运行；含 F08 真实小修改 diff 与前后对照 |
| 18 | 现场验收：一条正常任务 + 一条异常恢复；版本 / 运行位置 / 数据来源；合并报告与参考环境 | 本文件；[`release_candidate.md`](../release_candidate.md)；[`reference_env.md`](../../reference_env.md) | `python server/e2e_acceptance.py`；[`run_local_ref_20261221-111357.md`](run_local_ref_20261221-111357.md)（27 PASS / 0 FAIL / 1 INFO）；[`run_site_run_20261230-142832.md`](run_site_run_20261230-142832.md)（28 PASS / 0 FAIL / 0 INFO，VPS 现场 + 真板自报固件） | ✅ 参考环境 + VPS 现场验收；⚠ 物理拔网线 / 板端 LCD·outbox 观测待补 |

---

## 4. 源码与版本说明（第 18 周 RC）

| 项 | 冻结值 |
|---|---|
| 分支 / 代码提交 | `main` @ `43fc082`（由原 `feature/offline-sync-week14` 代码提交 `3933c89311c0509757955d95b7f8dc5e2ab0b395` 及 PR #7/#8/#9/#10 squash 合并而来；见 `git log`） |
| 服务端版本 | `SERVER_VERSION = "v1.0.0-rc1"` |
| 固件期望 / 固件 | `FW_EXPECTED_VERSION = "week18-rc1"`；`main/main.c` `FW_VERSION "week18-rc1"` + `FW_BUILD`（编译时间） |
| 规则版本 | 上下文 `ctx-3`（R1–R10）；同步策略 `sync-v1`；提醒动作 5 个 |
| 阈值 | `SENSOR_BACKFILL_FLAG_S=15 s`；`SENSOR_CLOCK_SKEW_TOL_S=5 s`；`SENSOR_EVENT_TTL_S=300 s`；`SENSOR_SYNC_ONLINE_WINDOW_S=180 s`；`EPOCH_SANE_MS=1_600_000_000_000` |
| 固件 bin | `build/data_capture_sim.bin`　1,600,320 B　SHA-256 `fa5512f67104b59c706bfbc14a14199269a85d97ba03f6a52ea9fd2d9cff7891`（2026-12-30 13:47 重编并烧录 **COM3**，`FLASH_EXIT=0`、`Hash of data verified`，ESP-IDF v5.4.3；`fw_build=Dec 30 2026 13:47:08`）<br>前次冻结：1,607,552 B `5eec8660…`（2026-12-21，COM5，v5.4.4）；首次冻结 `f2c27d3c…`。版本以 `fw_version=week18-rc1` + `fw_build` 为准 |
| 视觉模型 | `vision-mnv3-v1.2.0.ts.pt`　3,731,843 B　SHA-256 `6f82b92b824afac7614aa7fddc6ed84702b8e2158116b5bedd4fe3fcb022c705`；`labels.json` SHA-256 `f7126f6062521e58cd55cdb7f1dc39bbe975d0e151b3fbd6e538899d2b11a3eb` |
| 页面资源 | `static/index.html` 91,839 B SHA-256 `b0608e349ea6bdcd595bbbcfcdbccd1aa1e637b36f194dd3dd14ad67d5e141ba`；`static/app.js` 286,751 B SHA-256 `7e52aad10afa3b68…`（以 `GET /api/v1/versions` 实时值为准，见 `run_site_run_20261230-142832.md` 快照） |

`GET /api/v1/versions` 实时返回以上版本、规则版本、模型 / 页面 SHA-256 与能力清单；`e2e_acceptance.py` A1–A5 核对过一致（A5 待真机自报）。完整测试命令与结果见 [`docs/release_candidate.md`](../release_candidate.md)。

---

## 5. 个人迁移与贡献索引

| 内容 | 位置 | 验证 |
|---|---|---|
| 与框架无关的复用模块（五态判据 + 原观测时间口径 + `msg_id` 幂等 / 补传 / 迟到标记） | `personal_migration/sensor_evidence.py` | `python personal_migration/test_module.py`（61 项断言；`sqlite3` / `fastapi` 不进 `sys.modules`） |
| 替代输入场景：CSV 时间序列回放 | `personal_migration/replay_csv.py`、`personal_migration/sample_stream.csv`（12 行覆盖重复 / 补传 / 未对时 / 旧失败 / 无解 / 拒绝） | `python personal_migration/replay_csv.py --csv personal_migration/sample_stream.csv` |
| 迁移说明：输入 / 状态 / 输出 / 一个失败处理 / 小修改 diff 与前后对照 | [`docs/personal_explanation_week17.md`](../personal_explanation_week17.md) | F08 真实修复前后对照表 |
| 个人贡献（第 14–18 周） | 固件 outbox（`main/outbox.c/.h` + `main/main.c`）；服务端 `server/main.py`（补传元数据、幂等、同步、任务治理、版本）；页面第 12 分区（`server/static/*`）；测试 `test_sync.py` / `test_faults.py` / `usability_metrics.py` / `e2e_acceptance.py` / `demo_sync.py`；文档 `docs/*_week14–18`、`reference_env.md`、`release_candidate.md` | `docs/release_candidate.md` 测试清单；`docs/delivery_matrix.md` |

---

## 6. 未完成能力清单（如实）

| 能力 | 现状 | 原因 / 边界 | 下一步 |
|---|---|---|---|
| 端侧推理（目标设备推理） | **未完成** | 推理运行在近端边缘主机（电脑），`target_device_inference=false`；验收口径保留「近端边缘验证，目标设备验收待补」；不以模拟输出或近端推理冒充 | 评估 ESP-DL / 量化模型端侧部署，记录真实设备 / 固件 / 模型校验和 / 输入输出 / 耗时后方可改口径 |
| 真实 GNSS 定位 | **未完成** | 设备未配 GNSS 模块；`position` 源目前由已登记 AP 的 `network` 观测派生（`ok/no_fix/failed/stale/never` 五态） | 接入 GNSS 模组后新增真实观测源并登记 AP 派生与 GNSS 优先级 |
| 4G 双链路切换 | **未实现** | `switching_notice` 只是「仅展示」注入，不拦请求、不冒充切换 | 需要 4G 模组与双链路管理；未实现前不宣称通过 |
| 物理拔网线现场验证 | **待现场** | 已用服务端真闸门 `offline` 注入验证同口径（拒绝 + 补传 + 原观测时间）；注入不等同拔网线 | 现场按 §2.3 真机步骤补一次物理拔网线与记录 |
| 真机烧录 / 上板记录 | **已烧录，上板现场验收待补** | 2026-12-21 `flash_idf.bat COM5` 烧录 `week18-rc1` 成功（`FLASH_EXIT=0`、`Hash of data verified`，bin SHA-256 `5eec8660…`）；上电联网后的现场观测未做，`e2e_acceptance.py` A5（板端自报固件版本）当前为 INFO | 板端上电联网后运行 `--label site_run`，A5 转 PASS，更新 `reference_env.md` §3 登记 |
| 第 16 周真实同伴测试 | **已测 2 位（P01/P02，n=2，待扩样）** | 2026-12-30/31 两位参与者本人各操作 5 场景，`sessions.csv` 10 行 + `obs_P01.md` / `obs_P02.md`，已与 VPS 记录逐条核对；不补造 | 可继续补 ≥1 位自愿成年同伴并重跑 `usability_metrics.py --report` |
| 第 8 周真机正常样本 / 第 9 周真语音协同 / 第 6 周实测首反馈耗时 / 第 12 周长窗口对照 / 第 3 周双人走查时间线 | **待补** | 依 [`delivery_matrix.md`](../delivery_matrix.md) 第三节 | 现场有板时逐项补记录并更新矩阵 |
| VPS 公网部署 | **已部署（仓库外）** | 本机 `vps_upload/` 已忽略不入库；VPS 无 `vosk`/`torch`，视觉/语音推理依赖本机常驻 `run_worker.bat`（`remote_worker.py`）；局域网口径同样可独立复现 | 会话外长期运行需保持 `run_worker.bat` 在线 |

---

## 7. 下学期接口 / 代码 / 真实问题清单

### 7.1 接口（冻结口径，变更须升版本号）

| 接口 / 契约 | 说明 |
|---|---|
| `POST /api/v1/upload`、`POST /api/v1/photos`、`POST /api/v1/observations`、`POST /api/v1/voice`、`POST /api/v1/sync/report` | 携带 `msg_id`（`^[A-Za-z0-9_-]{6,64}$`），按 `(device_id, msg_id)` 幂等；重发 `200 idempotent=true` 同 id |
| 补传元数据（`origin_at / received_at / backfill_s / backfilled / time_basis / late_for_task`） | 写入即按原始观测时间记录；`time_basis=device` 需 `ts_ms` 可信（≥ `EPOCH_SANE_MS` 且不超前 `CLOCK_SKEW_TOL_S`）；延迟 > `BACKFILL_FLAG_S` 才 `backfilled` |
| `POST /api/v1/tasks` → `GET /api/v1/tasks/next` → `ack` / `fail` / `applied` / `cancel` | 终态 `completed/failed/timeout/cancelled` 不可变；迟到上传/照片只作历史（`late_for_task=1`、回执 `late:true`）；`applied` 仅可信 `applied_at_ms ≤ expires_at` 才接受（`late_receipt`），否则 `410 TASK_EXPIRED / TASK_CANCELLED` 仅审计（`task_receipts`） |
| `POST /api/v1/sync/inject`、`DELETE /api/v1/sync/inject/{device_id}` | operator+ 权限；真闸门 `offline / reject503 / rate429`（503/429 + `X-Injected-Fault` + `INJECTED_*`）；仅展示 `queue_full_hint / switching_notice` 不拦请求 |
| `GET /api/v1/sync/status?device_id=`、`GET /api/v1/sync/policy`、`GET /api/v1/trace?q=`、`GET /api/v1/versions` | 状态聚合（`link` 依据绝不混用 injected / device_reported / server_observed / none）、策略、追溯、版本冻结与能力清单 |
| 事件 / 语音 / 观测 | 事件按 `request_id` 幂等、终态不可变；同一照片同类型重放不重复提醒；语音/观测带 `msg_id` 时同口径幂等与补传 |

### 7.2 代码入口

- 固件：`main/outbox.c/.h`（SPIFFS/SD FIFO、`b%08u.part→.msg`、64 条 / 512 KB 上限）、`main/main.c`（入队时机、`uploader_task` 补传与同步报告、LCD `NET:-- / OUT:N / LOOP:QUEUED`、`expires_at` 本地过期 `expired_locally`、控制任务不入 outbox）。
- 服务端：`server/main.py`（时间口径与 `_backfill_meta`、`store_upload`/`_store_photo_row` 迟到留档、任务状态机与回执审计、同步接口族、版本接口）；`server/capture_service.py`（权限与拍照会话）。
- 页面：`server/static/index.html`、`server/static/app.js`（第 12 分区「离线与补传」：链路卡、outbox 水位、消息流水、故障注入、追溯、策略表）。
- 迁移模块：`personal_migration/sensor_evidence.py`、`replay_csv.py`（纯标准库，可直接拷到其他项目）。
- 验收 / 测试脚本：`server/test_sync.py`、`server/test_faults.py`、`server/demo_sync.py`、`server/e2e_acceptance.py`、`server/usability_metrics.py`、`server/e2e_ui_check.py`、`server/e2e_offline_check.py`、`personal_migration/test_module.py`。

### 7.3 真实问题清单（已暴露 / 仍待现场）

| # | 问题 | 状态 | 证据 / 去向 |
|---|---|---|---|
| 1 | 采集任务超时后的迟到上传被当成「实时完成」，任务从 `submitted` 被改成 `completed`（迟到复活） | ✅ 已修复（第 15 周） | `server/test_faults.py` F08；`docs/joint_test_week15.md` §5.2 #1；`docs/personal_explanation_week17.md` |
| 2 | 已取消 camera 任务的迟到照片写入「已完成」拍照会话 | ✅ 已修复（第 15 周） | `docs/joint_test_week15.md` §5.2 #2 |
| 3 | `test_reminders.py` #5b 新增断言列名错误（`events` 无 `id`、`vision_feedback` 无 `device_id`） | ✅ 已修复（第 15 周） | `docs/joint_test_week15.md` §5.2 #3；19 项通过 |
| 4 | F12 / F13 首版测试期望与契约不一致 | ✅ 已修正（第 15 周） | `docs/joint_test_week15.md` §5.2 #4–#5 |
| 5 | 重复提醒：同一照片同类型重放是否会重复询问 | ✅ 已加固并验证（第 12 / 15 周） | `server/test_reminders.py` #5b；`test_faults.py` F10 |
| 6 | 旧决策「过期后 `applied` 仍写 `device_control`」与终态不可变冲突 | ✅ 已更新口径（第 15 周） | `docs/manual_capture_task.md` §8.2；`docs/offline_sync_week14.md` §6 |
| 7 | 真机 outbox 补传全流程（LCD、SPIFFS/SD、断电）、物理拔网线、语音 `msg_id` 真机携带、板端 `applied_at_ms` | ⚠ 待现场 | `docs/joint_test_week15.md` §6 #1–#5；本文件 §2.3 |
| 8 | 端侧推理未接入（当前为近端边缘主机推理） | ⚠ 未完成 | 本文件 §6；`docs/runtime_capabilities_week13.md` |
| 9 | 真实 GNSS / 4G 双链路未实现 | ⚠ 未完成 | 本文件 §6；`docs/offline_sync_week14.md` §6 |
| 10 | 真实用户测试样本 2 位（P01/P02，n=2；不补造） | ⚠ 已测待扩样 | `docs/usability_week16_report.md`；`docs/usability_week16_protocol.md` |

---

## 8. 诚实声明

- 第 16 周报告现有 2 位真实同伴 P01/P02（n=2）：参与者本人操作、证据可核对，未补造任何参与者 / 样本 / 指标；小样本不外推；第 9 周自动化基线已明确标为非用户样本。
- 第 18 周参考环境运行记录（`run_local_ref_*`）由 `e2e_acceptance.py` 经 HTTP 模拟板端生成：正常任务 `script_simulated_device_http`、断网 `server_injected`、本地已存/补传 `script_simulated_outbox`，**不是真机实测**；页面 DOM 渲染由 `e2e_ui_check.py` 覆盖而非本脚本。
- 视觉与语音推理运行在**近端边缘主机（电脑）**，如实保留「近端边缘验证，目标设备验收待补」，不冒充端侧推理验收。
- 未实现 4G 双链路切换；`switching_notice` 仅为展示注入，不拦请求、不宣称通过。
- 参考环境不能替代的项（物理拔网线、真机 LCD/outbox、端侧推理、真实 GNSS、4G、真实用户测试）均列在 [`reference_env.md`](../../reference_env.md) §1 与 §3 待补行，未勾选为「已通过」。
- 源码与文档中无真实凭据；`python check_secrets.py` 通过；`vps_upload/` 未提交。
