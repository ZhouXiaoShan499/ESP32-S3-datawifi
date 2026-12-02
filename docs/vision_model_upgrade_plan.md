# 第 8 周视觉模型现状与升级方案

> 状态（2026-11-29）：**真实模型已接入**，反馈闭环已实现；本轮补了反馈语义的
> `action_code` 与 blocked/degraded 高分仍建议重拍的修复。**真正的缺口不是「有没有
> 模型」，而是「模型在真实板端画面上的数据与指标」**。本文件给出下一步升级方案。

## 1. 结论先行

| 问题 | 回答 |
|---|---|
| 有没有接入真实的视觉 AI 模型？ | **有**。`vision-mnv3-v1.2.0.ts.pt`（3.56 MB）是真实 TorchScript 模型，`/api/v1/vision/status` 回报 `ready=true, backend=torchscript`，线上结果带真实 `latency_ms/score/probabilities`。 |
| 它识别什么？ | **画面可用性三分类**（`clear / blocked / degraded`）+ **室内/室外二分类**（辅助头）。不是通用场景/物体识别模型。 |
| 合成测试 100% 能当真实准确率吗？ | **不能**。`train_report.json` 的 `availability_acc=1.0` 是合成退化测试集；真机只有 10 张，且全是废片，其中 1 张 0.977 判 clear 是「自信地漏检」。 |
| Week 8 闭环有没有？ | **有**：分数三档（ok/low/rejected）、拒识不给标签、人话 `describe()`、人工纠正 UPSERT、重拍任务、高分误判率、主动询问、UI 第 8 个 tab。 |
| 当前最大缺口？ | ①反馈动作语义（本轮已修）；②真实场景训练/测试数据；③人工纠正尚未回流到训练；④场景头只是附带能力；⑤阈值未做真实校准。 |

## 2. 证据

### 2.1 真实模型产物

```text
server/models/vision/
├── vision-mnv3-v1.2.0.pt       3.68 MB   训练检查点
├── vision-mnv3-v1.2.0.ts.pt    3.56 MB   运行时 TorchScript
├── labels.json                 标签/阈值/版本
└── train_report.json           指标 + 真机抽样
```

线上 `/api/v1/vision/status`（旧进程，模型代码未变）：

```json
{
  "enabled": true,
  "loaded": true,
  "backend": "torchscript",
  "model_name": "vision-mnv3",
  "model_version": "vision-mnv3-v1.2.0",
  "labels": ["clear", "blocked", "degraded"],
  "scene_labels": ["indoor", "outdoor"],
  "thresholds": {"ok": 0.75, "low": 0.55},
  "ready": true
}
```

线上真实结果（节选）：

| 照片 | 模型 | 分数 | decision | scene | latency |
|---|---|---|---|---|---|
| 43 | clear | 0.9553 | ok | indoor 0.7248 | 28 ms |
| 42 | blocked | 0.9457 | ok | outdoor 0.6069 | 47 ms |
| 41 | blocked | 0.9507 | ok | indoor 0.7028 | 124 ms |
| 40 | clear | 0.7043 | low | indoor 0.6887 | 427 ms |
| 38 | degraded | 0.9138 | ok | indoor 0.7186 | 343 ms |

### 2.2 模型与训练

- 网络：MobileNetV3-Small（ImageNet 预训练）+ 两个头；
- 输入：224×224，训练/推理同一预处理；
- 数据：8297 张室内/室外老照片，按底图分 split，800/200/200 底图 × 6 条合成样本；
- 合成：`clear` 亮度/轻失焦/暗角/噪声/JPEG；`blocked` 纯色遮挡/压暗/暗角/半遮挡/平场；`degraded` 重度模糊/过曝/欠曝/噪声/雾化；
- 指标：合成 `availability_acc=1.0`、三类召回 1.0；`scene_acc=0.8113`；
- 真机 10 张：9/10 没有说「可用」，唯一漏检是 #29（0.977 判 clear）；这 10 张没有一张是「正常可用的 clear」，所以无法验证误报。

### 2.3 Week 8 闭环

```text
POST /photos → store_photo → analyze_photo → vision_results
                                      ├─ GET  /vision/results[/{id}]
                                      ├─ GET  /vision/summary（四类计数/混淆/复核准确率/高分误判率）
                                      ├─ POST /vision/results/{id}/feedback（correct/wrong/unknown）
                                      └─ POST /vision/recapture（kind=camera 重拍）
```

- 三档阈值：`ok ≥ 0.75`、`low ≥ 0.55`、`rejected < 0.55`；拒识 `label=NULL`；
- 人工纠正：`verdict × corrected_label` UPSERT，一张照片只留最新一条；
- 重拍：板端 `kind=camera` 任务领取后拍照上传，自动再推理；
- 主动询问：`blocked/degraded/unknown/low` 登记 `vision_*` 事件，确认后建重拍任务；
- 页面：第 8 个 tab，四类样例、结果表、纠错弹层、汇总条、高分误判率。

## 3. 本轮已修的反馈 bug

线上结果里 `blocked 95%` 的 `feedback.action` 曾是 **「无需处理」**：

```json
"feedback": {
  "title": "镜头被遮挡",
  "text": "模型判定「镜头被遮挡」（置信度 95%）",
  "action": "无需处理"
}
```

这是 `vision/decision.py` 只看 `decision`、不看 `label` 造成的：`decision=ok` 一律给
`accept`。已改为按 `(label, decision)` 查表：

| label + decision | action | action_code |
|---|---|---|
| clear + ok | 无需处理 | `accept` |
| blocked + ok | 镜头被遮挡，请确认并重拍 | `recapture` |
| degraded + ok | 画面不可用，请重新采集 | `recapture` |
| clear/blocked/degraded + low | 把握不足，建议重新采集 | `recapture` |
| rejected / 无标签 | 重拍或人工标注 | `human_review` |

`action_code` 是稳定枚举，供页面/Agent 分支；页面结论列也会显示「建议：…」。
`test_vision.py` 已加断言：`blocked` 高分必须 `recapture`，`clear` 高分必须 `accept`。

> 需要重启 8000 端口服务端才生效；模型/固件都不需要动。

## 4. 真正的缺口

### 4.1 数据域不一致（最根本）

训练底图是「档案馆老照片」，部署域是 ESP32 640×480 JPEG。合成退化能教会
「什么是遮挡」，但教不会「板端正常房间画面长什么样」。现有 10 张真机照片全是
废片，既不能证明 clear 的召回，也不能证明 clear 的误报率。

### 4.2 人工纠正没有回流训练

`vision_feedback` 目前只用于统计「高分误判率」和页面展示；没有导出成训练集，
也没有主动学习队列。**闭环停在产品层，没有回到模型层。**

### 4.3 场景头是附带的

`scene_acc=0.8113` 是合成测试集；`indoor/outdoor` 也不参与 `decision`。如果课程
要求「识别场景/预测标签」是通用场景理解，这部分只是最小示例，不是通用场景分类器。

### 4.4 阈值没有真实校准

0.75/0.55 是产品口径，但没有在真实 val 上做可靠性图/ECE；不同光照、镜头、场景
可能整体偏移。低分/拒识比例会随域变化。

### 4.5 单帧、无时序

连续帧之间的变化（手刚移开、正在对焦）不参与判断；一张恰好糊掉的帧会被判
degraded，下一张可能又 clear。重拍闭环能兜底，但模型本身没有时序。

## 5. 升级方案

### P0（本轮已完成）反馈语义与结构化

- `action_code`：`accept/recapture/human_review`；
- `blocked/degraded` 高分也建议重拍；
- 页面结论列显示建议；
- 测试覆盖决策矩阵。

### P1（1 周）真实数据与真实指标

目标：拿 150–300 张**板端实拍**，形成可复现的真实测试集。

- 采样：不同房间/光照/距离/角度；三类均衡：
  - `clear`：对准场景、能看清内容（正常房间、桌面、走廊）；
  - `blocked`：手掌/衣物/桌面盖镜头、半遮挡、亮/暗平场；
  - `degraded`：严重失焦、过曝、欠曝、脏镜头、逆光；
- 标注：两人独立标，分歧仲裁；记录 `label`、`scene`、`note`、`device_id`、`capture_ts`；
- 切分：按**拍摄会话/时间**切 train/val/test，禁止同场景跨集；
- 指标：accuracy、per-class precision/recall、confusion、clear 误报率、
  blocked 漏检率、ECE/可靠性图、**高分误判率**、P50/P95 latency；
- 产出：`server/models/vision/train_report_real.json` + 一页图表；
- 验收：真实 test 上 blocked recall ≥ 0.90、clear 误报 ≤ 5%、高分误判率 ≤ 5%
  （目标值可按实际标注质量调整）。

### P2（1 周）微调 v1.3.0

- 从 v1.2.0 初始化，真实数据 + 合成数据混合（如 1:1），blocked/degraded 加权；
- 把 P1 的 hard negatives（人工判错、低分、拒识）重复采样；
- 冻结/解冻策略：先冻结 backbone 训头，再全量小 lr 微调；
- 导出 TorchScript；保留 ONNX 尽力而为；
- 版本 `vision-mnv3-v1.3.0`，模型文件 + labels + report 一起入库；
- 验收：真实 test 不低于 P1 基线；P95 latency ≤ 500 ms（CPU）；
- 上线方式：`VISION_MODEL_DIR` 指向新目录，先 shadow（只记录不展示）一周。

### P3（持续）主动学习闭环

- 新增导出脚本 `server/train/export_feedback.py`：
  - `vision_feedback.verdict=wrong` → 纠正标签样本；
  - `decision in (low, rejected)` → 待人工复核队列；
  - `decision=ok` 且人工判错 → 高价值 hard negative；
- 页面/接口增加「待复核」筛选（复用 `vision_feedback`，不新增表）；
- 每月/每积累 100 条重训一次，模型版本 + report 留档；
- 指标：人工纠正量、纠正后重拍完成率、重拍后判定变化率。

### P4（产品化）结构化反馈统一口径

- `feedback` 固定字段：`title/text/action/action_code/severity/label/decision/score/scene/model_version`；
- 页面/Agent 只用 `action_code` 分支，不解析中文；
- 重拍/询问/纠错都落同一条 `vision_results` + `vision_feedback` 链；
- 监控：低分率、拒识率、blocked 率、高分误判率、重拍后改善率。

### P5（测试/CI）

- 决策矩阵单测（label × decision × action_code）；
- 真实照片回归集（至少 30 张，固定哈希，防模型漂移）；
- 模型缺失/依赖缺失/JPEG 损坏降级；
- 模型版本/文件哈希写进 `/vision/status`；
- latency 预算与 CI 门限。

## 6. 验收标准（建议）

| 项 | 当前 | 目标 |
|---|---|---|
| 真实标注照片 | 10 张（全废片） | 150–300 张，三类均衡 |
| 真实 test accuracy | 未测 | 报告 + 混淆矩阵 |
| blocked recall | 未测 | ≥ 0.90 |
| clear 误报率 | 未测 | ≤ 5% |
| 高分误判率 | 0 条复核 | ≤ 5%（样本足够后） |
| 反馈 action 正确性 | blocked 高分曾给「无需处理」 | 矩阵单测全绿 |
| 纠正回流训练 | 无 | `export_feedback.py` + 版本化重训 |
| P95 latency | 28–427 ms（单张） | ≤ 500 ms |

## 7. 需要确认的选择

1. **课程要求的是「可用性分类 + 场景」还是通用场景/物体识别？**
   前者当前模型够用，补数据即可；后者需要换/加一个预训练场景分类器或 CLIP 类模型。
2. **真实数据从哪来？** 板子实拍 150–300 张是最小可行；没有数据就只能继续合成，
   真实指标无法保证。
3. **是否接受 CPU 上的 MobileNetV3-Small？** 若追求更高精度，可换 MobileNetV3-Large /
   EfficientNet-Lite，但 P95 latency 会上升，需要重新定预算。
4. **人工纠正由谁标？** 至少两人独立标 + 仲裁，否则真实指标不可信。

> 本轮只改了 `server/vision/decision.py`、`server/test_vision.py`、页面结论列和本文档；
> 没有重训模型，也没有改固件。下一步建议先做 P1 的真实数据采集，再决定 P2 的骨干规模。
