# 2026-12-30 小瑕疵修复与测试验证记录

> 分支：`chore/week16-report-and-doc-sync`（基于 `main` @ `43fc082`）
> 日期：2026-12-30
> 说明：仅修复模板格式化 bug、同步 4 份验收/冻结文档中的过时分支与 VPS 描述，并完成全套服务端与离线测试回归；**未改动任何固件代码、接口契约、模型或凭据配置**。

---

## 一、修改文件清单与原因

| 文件 | 改动内容 | 原因 |
|---|---|---|
| `server/usability_metrics.py` | 第 347 行 `> 生成时间：%s...` 补上 `% now` | 原代码漏传格式化参数，导致生成报告里出现字面量 `%s` |
| `docs/usability_week16_report.md` | 用修复后的 `usability_metrics.py --allow-empty --report` 重新生成 | 第 3 行更新为真实生成时间 `2026-12-30 13:16`，保持 0 样本诚实待测口径不变 |
| `docs/delivery_matrix.md` | 口径日期更新为 `2026-12-30（原冻结 2026-12-21）`；分支改为 `main`（`43fc082`）；第 1 周部署口径更新为“局域网与远程 VPS 均已部署可复现（`vps_upload/` 不入库，凭据隔离）”，并注明推理经本机 `remote_worker.py` 代跑 | 与 2026-12-30 仓库合并及实际部署状态对齐 |
| `docs/release_candidate.md` | 同步分支已合并至 `main`（`43fc082`）；更新“未实现能力”说明（移除 VPS 未部署表述，补充 VPS 依赖 `run_worker.bat`）；更新第 5 节发布流程 | 原文档仍停留在合入前 `feature/offline-sync-week14` 口径 |
| `docs/acceptance_week18/README.md` | 同步分支/提交 `main` @ `43fc082`；更新第 1 周与第 6 节 VPS 公网部署状态（已部署在仓库外、`vps_upload/` 已忽略、视觉/语音依赖本机 `run_worker.bat`） | 保持合并验收报告与仓库现状一致 |
| `reference_env.md` | 更新第 1 节与第 4 节中“VPS 公网部署”两行状态（`✅ 可用` / `已部署（仓库外）`） | 区分“已部署 VPS”与“仍需本机 worker / 局域网亦可复现” |

> 安全核对：本次改动与本文档均**不含**任何真实 VPS 主机名、IP、账号或密码。

---

## 二、核心代码 Diff 摘要

```diff
--- a/server/usability_metrics.py
+++ b/server/usability_metrics.py
@@ -344,7 +344,7 @@ def render_report(result, csv_path, zero_sample):
     lines.append("# 第 16 周：任务与运行数据检验体验报告")
     lines.append("")
-    lines.append("> 生成时间：%s　生成脚本：`server/usability_metrics.py`")
+    lines.append("> 生成时间：%s　生成脚本：`server/usability_metrics.py`" % now)
```

```diff
--- a/docs/usability_week16_report.md
+++ b/docs/usability_week16_report.md
@@ -1,6 +1,6 @@
 # 第 16 周：任务与运行数据检验体验报告
 
-> 生成时间：%s　生成脚本：`server/usability_metrics.py`
+> 生成时间：2026-12-30 13:16　生成脚本：`server/usability_metrics.py`
```

---

## 三、本轮测试验证结果（实跑）

| 类别 | 命令 | 退出码 / 结果 |
|---|---|---|
| 凭据回归检查 | `python check_secrets.py` | `RC=0`（扫描 134 个已跟踪文本文件，无内网地址/默认凭据） |
| 第 16 周报告生成 | `python server/usability_metrics.py --csv docs/usability/round2/sessions.csv --allow-empty --report docs/usability_week16_report.md` | `RC=0`（0 样本待测报告） |
| 第 16 周 0 样本拦截 | `python server/usability_metrics.py --csv docs/usability/round2/sessions.csv --json` | `RC=3`（按契约拒绝计算假比率） |
| 第 17 周独立迁移模块 | `python personal_migration/test_module.py` | `RC=0`（61 项断言全通过，纯标准库无 FastAPI/SQLite 依赖） |
| 第 13 周离线隔离自检 | `python server/e2e_offline_check.py` | `RC=0`（5 项全通过：无外链、Agent 离线回退、运行位置标注、TorchScript 视觉推理、Vosk 离线语音识别） |
| 14 个服务端自测脚本 | `test_receive.py`、`test_agent.py`（26）、`test_voice.py`（10）、`test_events.py`（33）、`test_photos.py`、`test_capture_permission.py`、`test_vision.py`、`test_vision_inquiry.py`、`test_synergy.py`、`test_sources.py`、`test_context.py`、`test_reminders.py`、`test_sync.py`、`test_faults.py` | **14/14 全部 `RC=0`** |

---

## 四、剩余待办（本次未触碰）

### 真正未实现能力（缺硬件 / 未部署端侧运行时）
- 目标端（ESP32）端侧推理：`target_device_inference=false`，当前推理在近端边缘主机（PC）运行。
- 真实 GNSS 定位：设备未配 GNSS 模块，目前使用已登记 AP 派生位置源。
- 4G 双链路切换：`switching_notice` 仅作页面展示提示。

### 现场真机与真实用户待补
- 第 16 周真实同伴测试（`n=0`，不补造）：按 `docs/usability_week16_protocol.md` 执行并填入 `docs/usability/round2/sessions.csv`。
- 第 18 周真机现场验收（`--label site_run`）：让 A5（板端固件版本自报）从 `INFO` 转 `PASS`。
- 第 14–15 周物理断网与 outbox 真机记录：LCD `NET:-- / OUT:N / LOOP:QUEUED`、`[outbox] enqueue/flush`、`expired_locally`、控制任务不入 outbox、真实 `applied_at_ms`。
- 第 8 / 9 / 10 周真机样本与互动记录：重拍正常清晰样本（第 8 周）、真语音协同与真机 `ASK` 显示（第 9 周）、`bssid` 上板实测 RSSI 与 AP 登记/注销（第 10 周）。
- 第 3 / 6 / 12 周补证：双人走查时间线（第 3 周）、实测首反馈耗时表（第 6 周）、长窗口提醒前后对照（第 12 周）。

---

## 五、真机现场验收命令（PowerShell）

> 前置：确认板子已烧录 `week18-rc1`；如走 VPS，先运行 `run_worker.bat` 保证本机 Vosk/视觉 worker 在线。

```powershell
# 1) 查看版本与能力清单
curl.exe -s "http://<服务端IP>:8000/api/v1/versions"

# 2) （可选）板端在线周期上报时，先跑通用真机检查（固定连 http://127.0.0.1:8000）
python server/e2e_device_check.py

# 3) 第 18 周现场真机验收（写入 docs/acceptance_week18/run_site_run_*.md）
python server/e2e_acceptance.py --base "http://<服务端IP>:8000" --device "<真机device_id>" --label site_run
# 开启 SENSOR_TOKEN 时追加： --token "<SENSOR_TOKEN>"

# 4) 物理断网恢复后按 msg_id 查追溯记录（确认仅 1 行且带补传元数据）
curl.exe -s "http://<服务端IP>:8000/api/v1/trace?q=<msg_id>"

# 5) 固件编译 / 烧录（按实际 COM 口）
.\build_idf.bat
.\flash_idf.bat COM5

# 6) 第 16 周同伴测试填入 sessions.csv 后重新生成报告
python server/usability_metrics.py --csv docs/usability/round2/sessions.csv --report docs/usability_week16_report.md
```
