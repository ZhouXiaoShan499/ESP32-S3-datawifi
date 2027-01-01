# 第 18 周发布候选（Release Candidate）冻结说明

> 口径日期：2026-12-30（原冻结 2026-12-21）　分支：`main`（`43fc082`，原 `feature/offline-sync-week14` 及 PR #7/#8/#9/#10 已 squash 合并）
> 代码提交：`3933c89311c0509757955d95b7f8dc5e2ab0b395`
> （`feat(sync): 第15周重复/迟到/过期任务治理 + 确定性故障自测与演示脚本`，含第 14–18 周代码、测试与脚本；
> 第 14 周设计与验收文档、第 15–18 周文档与 `personal_migration/`、`reference_env.md`、本文件在其后的文档提交中，见 `git log`）
> 相关：[`docs/joint_test_week15.md`](joint_test_week15.md)（版本冻结表初版 + F01–F14 故障归属）、
> [`docs/acceptance_week18/README.md`](acceptance_week18/README.md)（第 1–18 周合并证据）、[`reference_env.md`](../reference_env.md)

---

## 1. 冻结清单

| 项 | 冻结值 | 核对方式 |
|---|---|---|
| 服务端版本 | `SERVER_VERSION = "v1.0.0-rc1"` | `GET /api/v1/versions` · `server_version` |
| 固件期望版本 | `FW_EXPECTED_VERSION = "week18-rc1"` | `GET /api/v1/versions` · `firmware_expected_version` |
| 固件版本 / 编译标记 | `main/main.c` `FW_VERSION "week18-rc1"`、`FW_BUILD __DATE__ " " __TIME__`（同步报告携带 `fw_version / fw_build / spool_available`） | 板端 `POST /api/v1/sync/report`；`GET /api/v1/versions` · `firmware` |
| 规则版本 | 上下文 `ctx-3`（R1–R10）；同步策略 `sync-v1`；提醒动作 5 个 | `GET /api/v1/versions` · `rule_versions` |
| 固件 bin | `build/data_capture_sim.bin`　1,601,168 B　SHA-256 `cb16b48bf80d1aa0bc4be7fa04cd0d7d3c1df11eaffe570fe8d65f6095ec07de`（**2027-01-01 22:19 重编并烧录 COM3**：时钟补修——SNTP 必对时 / 10 min 重对 / 单调钟时间戳，见 `docs/clock_sync_fix_work_log.md`；`FLASH_EXIT=0`、`Hash of data verified`；`FW_BUILD` 为 `Jan  1 2027 22:19:07`；串口实测 `SNTP … sync#=1` → `[clock] time base re-anchored shift=+94541 ms` → 上传 `ts ≈ recv − 1.2 s`、`backfilled=false`）<br>前次：2026-12-30 构建 1,600,320 B `fa5512f67104b59c706bfbc14a14199269a85d97ba03f6a52ea9fd2d9cff7891`（`Dec 30 2026 13:47:08`）；再前次 1,607,552 B `5eec8660…`（2026-12-21，COM5，`Dec 21 2026 11:04:10`）；首次冻结 `f2c27d3c…` | `sha256sum`；ESP-IDF v5.4.3 `build_idf.bat` `BUILD_EXIT=0`；`flash_idf.bat COM3` `FLASH_EXIT=0`、`Hash of data verified`。说明：`FW_BUILD`（`__DATE__ __TIME__`）与 ESP-IDF app descriptor 内嵌构建日期/时间，重编后哈希会变；版本号未变仍为 `week18-rc1`，板端/服务端核对以 `fw_version=week18-rc1` + `fw_build` 为准 |
| 视觉模型（TorchScript，推理用） | `server/models/vision/vision-mnv3-v1.2.0.ts.pt`　3,731,843 B　SHA-256 `6f82b92b824afac7614aa7fddc6ed84702b8e2158116b5bedd4fe3fcb022c705` | `GET /api/v1/versions` · `model.files[]`；`e2e_acceptance.py` A4.1 与本地文件比对一致 |
| 视觉模型（源权重） | `server/models/vision/vision-mnv3-v1.2.0.pt`　3,856,725 B　SHA-256 `d087bf6106afbe0fd5c628eb4963a4247ee96e48ec4c79e34241d15925a09320` | `sha256sum` |
| 标签表 | `server/models/vision/labels.json`　498 B　SHA-256 `f7126f6062521e58cd55cdb7f1dc39bbe975d0e151b3fbd6e538899d2b11a3eb` | `GET /api/v1/versions`；`e2e_acceptance.py` A4.2 一致 |
| 页面资源 | `server/static/index.html`　91,896 B　SHA-256 `1faed2bd281ca85a7fdce9ceb4515e046d86c86149f0be485e4f0b6677bf4b3e`；`server/static/app.js`　291,453 B　SHA-256 `bb511ba7d8f974efd11b667ac976860ba02ea8f7ef73375a3ad9bad6cb83ba02`（2026-12-31 E4 任务离线提示修复后的值，以 `GET /api/v1/versions` 为准；VPS 已同步为逐字节一致） | `GET /api/v1/versions`；`e2e_acceptance.py` A4.3/A4.4 一致（VPS 同样逐字节一致） |
| 时间 / 补传阈值 | `EPOCH_SANE_MS=1_600_000_000_000`；`SENSOR_CLOCK_SKEW_TOL_S` 默认 5 s；`SENSOR_BACKFILL_FLAG_S` 默认 15 s；`SENSOR_EVENT_TTL_S` 默认 300 s；`SENSOR_SYNC_ONLINE_WINDOW_S` 默认 180 s；`TASK_DEFAULT_TIMEOUT_S=60` | `GET /api/v1/sync/policy`；`server/main.py` 常量 |
| 固件编译环境 | ESP-IDF **v5.4.3**（2026-12-30 重编；原冻结 v5.4.4 本机已不存在） | 构建日志末行 `BUILD_EXIT=0` |

> 以上任一代码/模型/页面资源改动后，必须同步更新 `SERVER_VERSION` / `FW_EXPECTED_VERSION` / 规则版本
> 或重新生成本表哈希；验收以 `GET /api/v1/versions` 实时返回值为准。

---

## 2. 测试命令与结果（2026-12-21 本轮执行）

| 命令 | 结果 |
|---|---|
| `python server/test_receive.py` | RC=0 · ALL CHECKS PASSED |
| `python server/test_agent.py` | RC=0 · 全部通过 26 项断言 |
| `python server/test_voice.py` | RC=0 · 全部通过 10 项断言 |
| `python server/test_events.py` | RC=0 · 全部通过 33 项断言 |
| `python server/test_photos.py` | RC=0 · ALL CHECKS PASSED |
| `python server/test_capture_permission.py` | RC=0 · RESULT: OK |
| `python server/test_vision.py` | RC=0 · 全部通过 15 项断言 |
| `python server/test_vision_inquiry.py` | RC=0 · 全部通过 16 项断言 |
| `python server/test_synergy.py` | RC=0 · 全部通过 44 项断言 |
| `python server/test_sources.py` | RC=0 · 全部通过 33 项断言 |
| `python server/test_context.py` | RC=0 · 全部通过 21 项断言 |
| `python server/test_reminders.py` | RC=0 · 全部通过 19 项断言（含 #5b 同照片同类型重放不重复提醒） |
| `python server/test_sync.py` | RC=0 · 全部通过 12 项断言（离线补传 / 幂等 / 注入 / 追溯 / 策略 / E4 任务下发证据） |
| `python server/test_faults.py` | RC=0 · 故障用例 14/14 通过（F01–F14，固定时钟 `T0=1766300000`，无随机值） |
| `python server/e2e_ui_check.py` | 无头浏览器 `ALL 304 UI E2E CHECKS PASSED`（含第 12 分区「离线与补传」；E4 离线下发提示 / 未下发即超时 / 恢复后证据保留；照片画廊分页） |
| `python server/e2e_offline_check.py` | 5 项通过（外网不可达时本地视觉推理 / Vosk 离线 / Agent 回退 / 运行位置标注 / 静态页无外链） |
| `python server/e2e_acceptance.py --base http://127.0.0.1:8766 --label local_ref` | **PASS**：27 通过 / 0 失败 / 1 说明（A5 板端固件自报待上板）；记录 [`docs/acceptance_week18/run_local_ref_20261221-111357.md`](acceptance_week18/run_local_ref_20261221-111357.md)（本机临时 uvicorn + 临时库；口径 `script_simulated_device_http` / `server_injected` / `script_simulated_outbox`，**非真机**） |
| `python server/demo_sync.py` | 8/8 步通过（近端临时 uvicorn；`source=injected`，无板演示；见 `docs/joint_test_week15.md` 第四节说明） |
| `python personal_migration/test_module.py` | 全部通过 61 项断言（纯标准库；不依赖 FastAPI / SQLite） |
| `python server/usability_metrics.py --csv docs/usability/round2/sessions.csv --report docs/usability_week16_report.md` | 真实同伴 P01/P02 10 行 / 2 人：完成率 9/10、首次 9/10、状态理解 10/10、误触发 0/10、恢复 2/2、等待中位数 121 s（含 Wilson 区间）；0 样本仍按契约拒绝（退出码 3；`--allow-empty` 只写 n=0 待测报告） |
| `python check_secrets.py` | 干净（源码默认值仍是占位符，未发现内网地址） |
| `build_idf.bat`（ESP-IDF v5.4.3） | 2026-12-30 13:47 全量重编 `BUILD_EXIT=0`（0x186b40 B，75% free，含 `week18-rc1` 串）；随后 `flash_idf.bat COM3` 烧录 `FLASH_EXIT=0`、`Hash of data verified`；bin SHA-256 `fa5512f6…` |
| `build_idf.bat` + `flash_idf.bat COM3`（2027-01-01 时钟补修） | 增量重编 `BUILD_EXIT=0`（1,601,168 B，SHA-256 `cb16b48b…`，`FW_BUILD=Jan  1 2027 22:19:07`）；烧录 `FLASH_EXIT=0`、`Hash of data verified`；串口：`[obs] clock ok=0` → `SNTP time synchronized … sync#=1` → `[clock] time base re-anchored … shift=+94541 ms` → 上传 `ts` 立刻对齐真实时间；VPS 实测 `time_basis=device / backfilled=false`、`received_at − ts ≈ 1.2 s`（详见 `docs/clock_sync_fix_work_log.md`） |
| `python server/e2e_acceptance.py --base http://123.58.43.162/groups/zhouxiaoshan --device esp32s3-eye-accept --label site_run --basic …` | **PASS**：28 通过 / 0 失败 / 0 说明（VPS 现场，A5 真板自报 `week18-rc1` / `Dec 30 2026 13:47:08`；记录 [`docs/acceptance_week18/run_site_run_20261230-142832.md`](acceptance_week18/run_site_run_20261230-142832.md)；C/D 仍为脚本模拟板端 HTTP + 服务端注入） |

说明：`server/e2e_server_check.py`、`server/e2e_live_check.py`、`server/e2e_full_task.py`、`server/e2e_device_check.py`
属于第 1–9 周证据，本轮 RC 回归未重跑；真机相关脚本需要开发板，结果见 `docs/delivery_matrix.md`。
所有测试脚本使用独立临时库/目录并在结束时清理；本轮测试产生的临时数据已清理，`vps_upload/` 未提交。

---

## 3. 发布边界与已知限制（如实）

- **参考环境 / 现场验收口径**：第 18 周已有两份记录——参考环境 `local_ref`（27 PASS / 1 INFO）与 **VPS 现场 `site_run`**（28 PASS / 0 FAIL，A5 由在线真板 `esp32s3-eye-0001` 自报 `week18-rc1` 转 PASS）。两份记录的 C/D 段都由脚本经 HTTP 模拟板端、断网为服务端 `offline` 注入，**不等于物理拔网线**，也不等于板端 outbox 落盘实测。
- **固件时钟与时间戳（2027-01-01 修复）**：现场发现软件复位后 RTC 带回偏慢纪元（落后 96 s）且采样时间戳按序号合成会累积漂移（4 h 慢 23.5 s），导致服务端把**每条实时上传**标成「补传」（`backfill_s≈23.5/96 s`），第 14 周的「原观测时间 / 补传延迟」因此不可信。已修 SNTP（本次开机必须真的对过时、10 min 周期重对、首请求不再白等 10 s）与时间戳（单调钟→墙钟映射，对时后自动重锚、不重开会话），重编烧录 COM3 并实测恢复 `time_basis=device / backfilled=false`；详见 `docs/clock_sync_fix_work_log.md` 与 `docs/offline_sync_week14.md` §3.5。**物理断网验收仍待做**。
- **固件已烧录，上板现场观测仍有余项**：2026-12-30 `flash_idf.bat COM3` 烧录 `week18-rc1` 成功（`FLASH_EXIT=0`、`Hash of data verified`，bin SHA-256 `fa5512f6…`；2027-01-01 因时钟补修重烧 `cb16b48b…` / `fw_build=Jan  1 2027 22:19:07`）；上电后已见周期上传 201、`[sync] report` 201、`[outbox]` 补传 `flushed=2`，`site_run` A5 已 PASS。仍待现场留档：LCD `NET:-- / OUT:N / LOOP:QUEUED`、板端 outbox 落盘与断电恢复、`expired_locally`、真实 `applied_at_ms` 回执、物理拔网线补验，见 `docs/joint_test_week15.md` §6 与 `reference_env.md` §3。
- **端侧推理未接入**：视觉 / 语音推理运行在近端边缘主机（电脑），`target_device_inference=false`，保留「近端边缘验证，目标设备验收待补」。
- **未实现能力**：真实 GNSS、4G 双链路切换（`switching_notice` 仅展示提示）。远程 VPS 已在仓库外按 `docs/vps_full_service_deploy.md` 部署，VPS 侧无 `vosk`/`torch`，视觉与语音推理需保持本机运行 `run_worker.bat`（`remote_worker.py`）。
- **第 16 周用户测试 n=2（P01/P02）**：2026-12-30/31 两位自愿成年同伴本人各操作 5 场景（真板 `esp32s3-eye-0001` + 学校 VPS，`obs_P01.md` / `obs_P02.md`）；完成率 9/10、状态理解 10/10、误触发 0/10、恢复 2/2、等待中位数 121 s；样本小、不外推，建议继续扩样；E4（断网任务提示）已修复并经 P02 复测通过；E5（outbox 丢弃 109）页面容量说明、E6（首屏旧任务告警残留）待评估；P02 场景 3 因本机推理 worker 未运行无视觉询问（回应的是上下文澄清）。
- **旧周待补真机证据**：第 8 周真机正常样本对照、第 9 周真语音协同与板端 ASK、第 10 周 `bssid` 上板、第 6 周实测首反馈耗时、第 12 周长窗口对照、第 3 周双人走查时间线（见 `docs/delivery_matrix.md` 第三节）。

---

## 4. 完整自测命令（复现顺序）

```bash
# 服务端各模块自测（独立临时库）
python server/test_receive.py
python server/test_agent.py
python server/test_voice.py
python server/test_events.py
python server/test_photos.py
python server/test_capture_permission.py
python server/test_vision.py
python server/test_vision_inquiry.py
python server/test_synergy.py
python server/test_sources.py
python server/test_context.py
python server/test_reminders.py
python server/test_sync.py
python server/test_faults.py

# 无头浏览器 UI 全量与离线隔离（自动起停临时服务）
python server/e2e_ui_check.py
python server/e2e_offline_check.py

# 第 17 周独立模块
python personal_migration/test_module.py
python personal_migration/replay_csv.py --csv personal_migration/sample_stream.csv

# 第 16 周指标（真实同伴 P01/P02，n=2）
python server/usability_metrics.py --csv docs/usability/round2/sessions.csv --report docs/usability_week16_report.md

# 第 18 周验收（参考环境或现场真机）
#   reference_env.md §2.1 启动隔离服务端后：
python server/e2e_acceptance.py --base http://127.0.0.1:8766 --device esp32s3-eye-accept --label local_ref
#   现场真机：
python server/e2e_acceptance.py --base http://<服务端IP>:8000 --device <真机 device_id> --label site_run

# 凭据检查
python check_secrets.py
```

---

## 5. 发布流程

1. 本 RC 原在分支 `feature/offline-sync-week14` 冻结，现已连同 PR #7/#8/#9/#10 一并 squash 合并至 `main`（`43fc082`）；后续改动仍按 GitHub Flow 走 PR 到 `main`，不直接向 `main` 提交。
2. 现场真机验收通过后，将 `run_site_run_*.md` 纳入 `docs/acceptance_week18/`，并在 `reference_env.md` §3 与 `docs/delivery_matrix.md` 更新对应行。
3. 任何口径变更（规则版本、补传阈值、接口字段）须同步更新 `ctx-* / sync-*` 版本号、本冻结表与测试断言。
