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
| 固件 bin | `build/data_capture_sim.bin`　1,607,552 B　SHA-256 `5eec8660f57617d8487dec6e4e6a28382e1c5dbe3ba3e131e7c4f1c22a3f2ab8`（2026-12-21 12:57 增量重编并烧录 COM5；`FW_BUILD` 为 `Dec 21 2026 11:04:10`）<br>首次冻结哈希：`f2c27d3c38ef49dafffa6cd967294f140b324b7d8d74941a60ddbe710c508439` | `sha256sum`；ESP-IDF v5.4.4 `build_idf.bat` `BUILD_EXIT=0`；`flash_idf.bat COM5` `FLASH_EXIT=0`、`Hash of data verified`。说明：`FW_BUILD`（`__DATE__ __TIME__`）与 ESP-IDF app descriptor 内嵌构建日期/时间，重编后哈希会变而字节数不变；板端/服务端核对以 `fw_version=week18-rc1` + `fw_build` 为准 |
| 视觉模型（TorchScript，推理用） | `server/models/vision/vision-mnv3-v1.2.0.ts.pt`　3,731,843 B　SHA-256 `6f82b92b824afac7614aa7fddc6ed84702b8e2158116b5bedd4fe3fcb022c705` | `GET /api/v1/versions` · `model.files[]`；`e2e_acceptance.py` A4.1 与本地文件比对一致 |
| 视觉模型（源权重） | `server/models/vision/vision-mnv3-v1.2.0.pt`　3,856,725 B　SHA-256 `d087bf6106afbe0fd5c628eb4963a4247ee96e48ec4c79e34241d15925a09320` | `sha256sum` |
| 标签表 | `server/models/vision/labels.json`　498 B　SHA-256 `f7126f6062521e58cd55cdb7f1dc39bbe975d0e151b3fbd6e538899d2b11a3eb` | `GET /api/v1/versions`；`e2e_acceptance.py` A4.2 一致 |
| 页面资源 | `server/static/index.html`　91,839 B　SHA-256 `b0608e349ea6bdcd595bbbcfcdbccd1aa1e637b36f194dd3dd14ad67d5e141ba`；`server/static/app.js`　279,795 B　SHA-256 `9cfd392ff0d4a3477164bc938e6748203a49c73dc036d1b9644a58cc1d56b337`（2026-12-21 更新：照片画廊分页「加载更多」+ 接口 `offset`/`has_more`；旧冻结值 `index.html` 91,348 B `e690c3c6…`、`app.js` 278,063 B `0982a43f…`） | `GET /api/v1/versions`；`e2e_acceptance.py` A4.3/A4.4 一致 |
| 时间 / 补传阈值 | `EPOCH_SANE_MS=1_600_000_000_000`；`SENSOR_CLOCK_SKEW_TOL_S` 默认 5 s；`SENSOR_BACKFILL_FLAG_S` 默认 15 s；`SENSOR_EVENT_TTL_S` 默认 300 s；`SENSOR_SYNC_ONLINE_WINDOW_S` 默认 180 s；`TASK_DEFAULT_TIMEOUT_S=60` | `GET /api/v1/sync/policy`；`server/main.py` 常量 |
| 固件编译环境 | ESP-IDF v5.4.4（`build_idf.bat`） | 构建日志末行 `BUILD_EXIT=0` |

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
| `python server/test_sync.py` | RC=0 · 全部通过 11 项断言（离线补传 / 幂等 / 注入 / 追溯 / 策略） |
| `python server/test_faults.py` | RC=0 · 故障用例 14/14 通过（F01–F14，固定时钟 `T0=1766300000`，无随机值） |
| `python server/e2e_ui_check.py` | 无头浏览器 `ALL 293 UI E2E CHECKS PASSED`（含第 12 分区「离线与补传」：故障注入 / 链路卡 / 消息流水 / 追溯 / 策略表；照片画廊分页：首屏 12 张 + 「加载更多」按钮与总数） |
| `python server/e2e_offline_check.py` | 5 项通过（外网不可达时本地视觉推理 / Vosk 离线 / Agent 回退 / 运行位置标注 / 静态页无外链） |
| `python server/e2e_acceptance.py --base http://127.0.0.1:8766 --label local_ref` | **PASS**：27 通过 / 0 失败 / 1 说明（A5 板端固件自报待上板）；记录 [`docs/acceptance_week18/run_local_ref_20261221-111357.md`](acceptance_week18/run_local_ref_20261221-111357.md)（本机临时 uvicorn + 临时库；口径 `script_simulated_device_http` / `server_injected` / `script_simulated_outbox`，**非真机**） |
| `python server/demo_sync.py` | 8/8 步通过（近端临时 uvicorn；`source=injected`，无板演示；见 `docs/joint_test_week15.md` 第四节说明） |
| `python personal_migration/test_module.py` | 全部通过 61 项断言（纯标准库；不依赖 FastAPI / SQLite） |
| `python server/usability_metrics.py --csv docs/usability/round2/sessions.csv --json` | 0 样本按契约拒绝计算（退出码 3；`--allow-empty` 可生成诚实的 n=0 报告 `docs/usability_week16_report.md`） |
| `python check_secrets.py` | 干净（源码默认值仍是占位符，未发现内网地址） |
| `build_idf.bat`（ESP-IDF v5.4.4） | 2026-12-21 12:57 增量重编 `BUILD_EXIT=0`（0x188780 B，74% free）；随后 `flash_idf.bat COM5` 烧录 `FLASH_EXIT=0`、`Hash of data verified`；bin SHA-256 `5eec8660…`（与首次冻结 `f2c27d3c…` 仅差内嵌构建时间） |

说明：`server/e2e_server_check.py`、`server/e2e_live_check.py`、`server/e2e_full_task.py`、`server/e2e_device_check.py`
属于第 1–9 周证据，本轮 RC 回归未重跑；真机相关脚本需要开发板，结果见 `docs/delivery_matrix.md`。
所有测试脚本使用独立临时库/目录并在结束时清理；本轮测试产生的临时数据已清理，`vps_upload/` 未提交。

---

## 3. 发布边界与已知限制（如实）

- **参考环境 ≠ 真机**：第 18 周验收运行记录由脚本经 HTTP 模拟板端生成；真机现场验收（`--label site_run`）待补，板端固件自报（A5）待上板转 PASS。
- **固件已烧录，上板现场观测待补**：2026-12-21 `flash_idf.bat COM5` 烧录 `week18-rc1` 成功（`FLASH_EXIT=0`、`Hash of data verified`，bin SHA-256 `5eec8660…`）；上电联网后的 LCD（`NET:-- / OUT:N / LOOP:QUEUED`）、板端 outbox（SPIFFS/SD）、`expired_locally`、真实 `applied_at_ms` 回执、物理拔网线补验与 `site_run`（A5 转 PASS）仍待现场记录，见 `docs/joint_test_week15.md` §6 与 `reference_env.md` §3。
- **端侧推理未接入**：视觉 / 语音推理运行在近端边缘主机（电脑），`target_device_inference=false`，保留「近端边缘验证，目标设备验收待补」。
- **未实现能力**：真实 GNSS、4G 双链路切换（`switching_notice` 仅展示提示）。远程 VPS 已在仓库外按 `docs/vps_full_service_deploy.md` 部署，VPS 侧无 `vosk`/`torch`，视觉与语音推理需保持本机运行 `run_worker.bat`（`remote_worker.py`）。
- **第 16 周用户测试 n=0**：协议、CSV 模板与指标脚本就绪；无真实参与者数据，不补造。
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

# 第 16 周指标（0 样本诚实报告）
python server/usability_metrics.py --csv docs/usability/round2/sessions.csv --allow-empty --report docs/usability_week16_report.md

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
