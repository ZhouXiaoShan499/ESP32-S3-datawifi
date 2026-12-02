# -*- coding: utf-8 -*-
"""把连续的模型分数翻译成三档结论 + 一句人话。

分档是**产品口径**，不是模型的一部分：阈值改了不需要重训模型，但改之前要清楚
它在换什么 ——

  ok        分数 ≥ ok_threshold：模型有把握，标签直接给用户看
  low       low_threshold ≤ 分数 < ok_threshold：'可能不清晰'，建议重拍
  rejected  分数 < low_threshold：拒识。**不给标签**，只报'未知'

为什么宁可拒识：`blocked` 和 `degraded` 在画面上本来就难分（一片黑既可能是手挡住，
也可能是曝光失败），硬答一个标签会让用户按错误原因去处理。拒识 + 建议重拍，
比 51% 的置信度更有用，也正好是「未知样例」这一类的来源。
"""
from typing import Dict

DECISIONS = ("ok", "low", "rejected")

# 面向用户的一句话描述。模板里不放分数，分数由页面/接口单独给，避免两处口径。
_LABEL_TEXT = {
    "clear": "画面可用",
    "blocked": "镜头被遮挡",
    "degraded": "画面不可用（模糊/过曝/欠曝）",
}

# action 是给人看的话；action_code 是给页面/Agent 做分支的稳定枚举。
# 注意：不能只看 decision。blocked/degraded 即使分数很高（decision=ok），
# 也不等于「无需处理」——那正是 Week 8 最容易写错的一格。
_ACTION = {
    ("clear", "ok"): ("无需处理", "accept"),
    ("blocked", "ok"): ("镜头被遮挡，请确认并重拍", "recapture"),
    ("degraded", "ok"): ("画面不可用，请重新采集", "recapture"),
    ("clear", "low"): ("把握不足，建议重新采集一张", "recapture"),
    ("blocked", "low"): ("可能被遮挡，建议重新采集一张", "recapture"),
    ("degraded", "low"): ("可能不可用，建议重新采集一张", "recapture"),
}
_REJECTED_ACTION = ("模型无法判断，请重新采集或人工标注", "human_review")


def decide(score: float, thresholds: Dict[str, float]) -> str:
    """分数 → 档位。阈值从 labels.json 读，缺项时用调用方给的兜底值。"""
    ok = float(thresholds.get("ok", 0.75))
    low = float(thresholds.get("low", 0.55))
    if score >= ok:
        return "ok"
    if score >= low:
        return "low"
    return "rejected"


def describe(decision: str, label, score: float) -> Dict[str, str]:
    """给页面和 AI Agent 共用的一句话结论。

    返回 title/text（人话）+ action（给人看的下一步）+ action_code（稳定枚举，
    页面/Agent 用它分支，不要去正则匹配中文）：
      accept       画面可用，无需处理
      recapture    需要重拍（遮挡/不可用/低分）
      human_review 无法判断，重拍或人工标注
    """
    if decision == "rejected" or not label:
        return {
            "title": "未知",
            "text": f"模型无法判断这张画面（最高置信度 {score:.0%}），"
                    f"既不能确认可用，也不能确认被遮挡",
            "action": _REJECTED_ACTION[0],
            "action_code": _REJECTED_ACTION[1],
        }
    title = _LABEL_TEXT.get(label, label)
    if decision == "low":
        action, action_code = _ACTION.get(
            (label, "low"), _REJECTED_ACTION)
        return {
            "title": title,
            "text": f"模型倾向于「{title}」，但把握只有 {score:.0%}",
            "action": action,
            "action_code": action_code,
        }
    action, action_code = _ACTION.get((label, "ok"), _REJECTED_ACTION)
    return {
        "title": title,
        "text": f"模型判定「{title}」（置信度 {score:.0%}）",
        "action": action,
        "action_code": action_code,
    }
