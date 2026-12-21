# -*- coding: utf-8 -*-
"""
AI Agent（自然语言 → 意图 → 受限工具调用）自测。

用独立临时库（server/data/test_agent.db），不污染正式库。
运行：python server/test_agent.py   （需 fastapi / httpx；**不需要 openai**）

测试围绕本模块存在的三条硬约束展开：
  1) 防幻觉：没有设备返回的真实完成证据时，**绝不返回 success**；
  2) 降级可用：LLM 不可达（未装 openai / 无 key / 断网）时必须回退本地关键词
     解析，而不是把 500 抛给调用方；
  3) 权限：工具只能操作 AGENT_ALLOWED_DEVICES 白名单内的设备。

覆盖：路由挂载 / 关键词回退的意图映射 / 空库查询 / 歧义追问与 /clarify 闭环（含
      「所选选项必须真正改变执行的意图」）/ 入参校验 / 设备白名单 / 防幻觉（采集、
      拍照、暂停、恢复四条动作路径）/ 工具层返回值结构 / 会话 TTL / 包导入布局。
"""

import asyncio
import json
import os
import subprocess
import sys
import threading
import time

# 中文输出固定 UTF-8：中文 Windows 下控制台/重定向默认 cp936，日志会变乱码
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
_TEST_DB = os.path.join(_HERE, "data", "test_agent.db")


def _remove_db_files(path):
    """删库时连 WAL 副产品（-wal/-shm/-journal）一起删（理由见 test_receive.py 同名函数）。"""
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            os.remove(path + suffix)
        except OSError:
            pass


_remove_db_files(_TEST_DB)
os.environ["SENSOR_DB"] = _TEST_DB
os.environ["SENSOR_HOST"] = "127.0.0.1"
# 轮询超时压到 3 s：没有真机时这几条路径必须尽快返回 no_evidence，
# 不能让自测干等默认的 60 s（控制类任务默认 30 s）。
os.environ["AGENT_CAPTURE_TIMEOUT_S"] = "3"
os.environ["AGENT_PHOTO_TIMEOUT_S"] = "3"
os.environ["AGENT_CONTROL_TIMEOUT_S"] = "3"

sys.path.insert(0, _HERE)
from fastapi.testclient import TestClient        # noqa: E402
import main                                       # noqa: E402
import agent.api as agent_api                     # noqa: E402
import agent.config as agent_config               # noqa: E402
import agent.nlu as nlu_mod                       # noqa: E402
from agent.router import get_router               # noqa: E402
from agent.tools.base import (                    # noqa: E402
    ToolResult, ToolResultStatus, make_evidence, format_time_ago)

DEV = "esp32s3-eye-0001"
N = 0


def ok(msg):
    global N
    N += 1
    print("[PASS] %s" % msg)


def chat(client, message, device_id="", request_id="", session_id=""):
    """POST /agent/chat，要求 200 并返回 JSON（404/500 都在这里炸出来）。"""
    body = {"message": message}
    if device_id:
        body["device_id"] = device_id
    if request_id:
        body["request_id"] = request_id
    if session_id:
        body["session_id"] = session_id
    r = client.post("/api/v1/agent/chat", json=body)
    assert r.status_code == 200, (r.status_code, r.text)
    return r.json()


def main_run():
    main.init_db()
    client = TestClient(main.app)

    # 0) 强制「LLM 不可达」：自测不联网，也不依赖本机是否装了 openai。
    #    _HAS_OPENAI=False 时 _ensure_client() 抛错，parse() 必须吞掉并回退。
    nlu_mod._nlu_parser = None
    nlu_mod._HAS_OPENAI = False

    # 1) 路由确实挂在 app 上（没挂上时下面的请求会是 404，而不是 200）
    assert "/api/v1/agent/chat" in getattr(main, "_AGENT_PATHS", []), \
        getattr(main, "_AGENT_PATHS", None)
    st = client.get("/api/v1/agent/status")
    agent_status = st.json()
    assert st.status_code == 200, st.text
    assert agent_status["mode"] == "keyword_fallback", agent_status
    assert agent_status["openai_installed"] is False, agent_status
    assert "api_key" not in agent_status, agent_status
    assert chat(client, "查看系统状态")["status"] == "success"
    ok("main.app 已挂载 AI Agent；status 如实报告关键词回退且不泄露密钥")

    original_mode = agent_config.AGENT_NLU_MODE
    agent_config.AGENT_NLU_MODE = "keyword"
    keyword_parser = nlu_mod.NLUParser()
    keyword_parser._ensure_client = lambda: (_ for _ in ()).throw(
        AssertionError("keyword 模式不应尝试创建模型客户端"))
    parsed_keyword = keyword_parser.parse("查看系统状态")
    keyword_status = client.get("/api/v1/agent/status").json()
    assert parsed_keyword["intent"] == "query_health", parsed_keyword
    assert keyword_status["requested_mode"] == "keyword", keyword_status
    agent_config.AGENT_NLU_MODE = original_mode
    ok("AGENT_NLU_MODE=keyword：强制本地解析，不创建模型 API 客户端")

    # 2) LLM 不可达 → 关键词回退；逐条核对意图映射
    parser = nlu_mod.get_nlu_parser()
    expect = {
        "看看最新的数据": "query_latest",
        "查看设备列表": "query_devices",
        "有哪些任务": "query_tasks",
        "有事件吗": "query_events",
        "查看系统状态": "query_health",
        "帮我采集一次数据": "start_capture",
        "拍一张照片": "take_photo",
        "暂停周期上报": "pause_periodic",
        "恢复周期上报": "resume_periodic",
        "为什么没有数据": "query_context",
        "设备在哪里": "query_context",
        "查一下位置": "query_context",
        "给我坐标": "query_context",
    }
    for text, intent in expect.items():
        got = parser.parse(text)
        assert got["intent"] == intent, (text, got)
        assert got["confidence"] > 0, (text, got)
    ok("LLM 不可达时回退关键词解析：%d 句话映射到正确意图" % len(expect))

    safe_cases = {
        "查看采集任务": "query_tasks",
        "采集完成了吗": "query_tasks",
        "暂停了吗": "query_tasks",
        "查看采集数据": "query_latest",
        "获取数据": "query_latest",
        "今天采集了多少": "query_history",
    }
    for text, intent in safe_cases.items():
        got = parser.parse(text)
        assert got["intent"] == intent, (text, got)
        assert got["intent"] not in (
            "start_capture", "take_photo", "pause_periodic", "resume_periodic"), got
    for text in ("不要采集", "别拍照", "取消暂停"):
        got = parser.parse(text)
        assert got["ambiguous"] is True and not got["intent"], (text, got)
    weak_action = get_router().route({
        "intent": "start_capture", "parameters": {},
        "confidence": 0.4, "clarification_message": "",
        "clarification_options": []})
    assert weak_action.status is ToolResultStatus.AMBIGUOUS, weak_action
    ok("关键词回退安全：查询不误采集、否定句不执行、低置信度动作强制追问")

    # 3) 正面用例：成功结果必须带 evidence
    body = chat(client, "查看系统状态", request_id="test-health-0001")
    assert body["status"] == "success" and body["evidence"], body
    assert body["data"]["total_uploads"] == 0, body["data"]
    assert body["request_id"] == "test-health-0001", body
    ok("成功返回必带 evidence，且回显客户端 request_id")

    # 3b) 最小多轮上下文：记录上一次意图，并支持安全的“再查一次”。
    ctx_sid = "test-context-session"
    body = chat(client, "查看系统状态", session_id=ctx_sid,
                request_id="test-context-0001")
    assert body["status"] == "success", body
    ctx = agent_api._sessions[ctx_sid]
    assert ctx["last_intent"] == "query_health", ctx
    assert ctx["last_message"] == "查看系统状态", ctx
    body = chat(client, "再查一次", session_id=ctx_sid,
                request_id="test-context-0002")
    assert body["status"] == "success", body
    ok("有限多轮上下文：保存 last_intent/last_message，支持重复只读查询")

    # 4) 空库下的查询类意图：不 500，如实说“没数据”
    for text in ("看看最新的数据", "查看设备列表", "有事件吗"):
        body = chat(client, text)
        assert body["status"] in ("not_found", "success"), body
    ok("空库查询：不 500，如实返回 not_found/success")

    # 4b) 位置 / 坐标（第 4 周当堂验证）：无位置或过期位置必须说明不足，
    #     有位置只报区域名，任何情况下都不能生成坐标。
    import re as _re
    coord_re = _re.compile(r"-?\d{1,3}\.\d+\s*[,，]\s*-?\d{1,3}\.\d+")
    body = chat(client, "设备在哪里", device_id=DEV, request_id="test-pos-0001")
    assert body["status"] in ("not_found", "success"), body
    assert "位置" in body["message"] and "不能给出" in body["message"], body["message"]
    assert not coord_re.search(body["message"]), body["message"]
    r = client.post("/api/v1/observations", json={
        "device_id": DEV, "source": "position", "ok": True, "detail": "3F-A 区"})
    assert r.status_code == 201, r.text
    body = chat(client, "设备在哪个房间", device_id=DEV, request_id="test-pos-0002")
    assert body["status"] == "success", body
    assert "3F-A 区" in body["message"], body["message"]
    assert "经纬度" in body["message"] and "不含" in body["message"], body["message"]
    assert not coord_re.search(body["message"]), body["message"]
    r = client.post("/api/v1/observations", json={
        "device_id": DEV, "source": "position", "ok": False,
        "outcome": "no_fix", "detail": "该 AP 未登记位置"})
    assert r.status_code == 201, r.text
    body = chat(client, "查一下位置", device_id=DEV, request_id="test-pos-0003")
    assert body["status"] == "success", body
    assert "无解" in body["message"] and "不能给出" in body["message"], body["message"]
    assert "不是设备故障" in body["message"], body["message"]
    assert not coord_re.search(body["message"]), body["message"]
    # 过期位置（成功行回拨 400s > 300s 阈值）同样必须说明不足，不给坐标
    conn = main._connect()
    try:
        conn.execute(
            "UPDATE observations SET received_at=? WHERE device_id=? AND source='position'",
            (time.time() - 400, DEV))
        conn.commit()
    finally:
        conn.close()
    body = chat(client, "给我坐标", device_id=DEV, request_id="test-pos-0004")
    assert body["status"] == "success", body
    assert "位置" in body["message"] and "不能给出" in body["message"], body["message"]
    assert not coord_re.search(body["message"]), body["message"]
    ok("位置/坐标：未尝试/无解/过期必须说明不足，有解只报区域名，全程不生成坐标")

    # 5) 歧义 → 追问 → /clarify 闭环
    body = chat(client, "嗯……那个")
    assert body["type"] == "clarification", body
    assert body["status"] == "ambiguous", body
    opts = body["options"]
    assert opts and "查看系统状态" in opts, opts
    r = client.post("/api/v1/agent/clarify",
                    json={"session_id": body["session_id"],
                          "choice": "查看系统状态"})
    assert r.status_code == 200, r.text
    done = r.json()
    assert done["type"] == "result" and done["status"] == "success", done
    ok("歧义 → clarification（带 options）→ /clarify 继续执行成功")

    # 5b) 追问的**选择必须真正改变执行的意图**。历史 bug：/clarify 直接把
    #     pending["intent"] 原样复用，于是不管在追问里选哪一项，跑的都是第一句
    #     「听不懂」的兜底意图（恰好是 query_health，所以旧用例看不出问题）。
    #     选「查看设备列表」→ 应执行 query_devices：空库返回 not_found；
    #     若仍是旧行为会跑 query_health（空库也 success），断言即可区分。
    body = chat(client, "嗯……那个")
    assert body["type"] == "clarification", body
    r = client.post("/api/v1/agent/clarify",
                    json={"session_id": body["session_id"],
                          "choice": "查看设备列表"})
    assert r.status_code == 200, r.text
    picked = r.json()
    assert picked["status"] == "not_found", picked
    ok("追问选项被真正执行：选「查看设备列表」跑的是 query_devices（not_found）")

    # 6) 没有 pending 上下文的 /clarify：友好提示，不是 500
    r = client.post("/api/v1/agent/clarify",
                    json={"session_id": "no-such-session", "choice": "x"})
    assert r.status_code == 200 and r.json()["status"] == "failure", r.text
    ok("无待澄清上下文的 /clarify 返回 failure 而非 500")

    # 7) 入参校验：缺 / 空白 message、缺 session_id/choice、非法 JSON 都 → 400
    assert client.post("/api/v1/agent/chat", json={}).status_code == 400
    assert client.post("/api/v1/agent/chat",
                       json={"message": "   "}).status_code == 400
    assert client.post("/api/v1/agent/chat",
                       json={"message": 123}).status_code == 400
    assert client.post("/api/v1/agent/chat",
                       json={"message": "状态", "request_id": "x"}).status_code == 400
    assert client.post("/api/v1/agent/chat", json=[]).status_code == 400
    assert client.post("/api/v1/agent/chat", json="状态").status_code == 400
    assert client.post("/api/v1/agent/chat",
                       json={"message": "状态", "session_id": 123}).status_code == 400
    assert client.post("/api/v1/agent/chat",
                       json={"message": "状态", "device_id": 123}).status_code == 400
    assert client.post("/api/v1/agent/clarify",
                       json={"choice": "x"}).status_code == 400
    assert client.post("/api/v1/agent/clarify",
                       json={"session_id": "s"}).status_code == 400
    r = client.post("/api/v1/agent/chat", content=b"{not json",
                    headers={"Content-Type": "application/json"})
    assert r.status_code == 400, r.text
    ok("入参校验：缺/空白/错误类型字段、非对象 JSON、非法 JSON → 400")

    # 7b) request_id 取消链：Event、取消接口和路由入口状态一致；
    #     已取消的请求不会继续执行工具，也不会产生 evidence。
    cancel_rid = "test-cancel-0001"
    cancel_event = agent_api._register_request(cancel_rid)
    assert cancel_event is not None
    r = client.post("/api/v1/agent/cancel", json={"request_id": cancel_rid})
    assert r.status_code == 200 and r.json()["cancelled"] is True, r.text
    assert cancel_event.is_set()
    cancelled = get_router().route(
        {"intent": "query_health", "parameters": {}},
        cancel_event=cancel_event, agent_request_id=cancel_rid)
    assert cancelled.status is ToolResultStatus.CANCELLED, cancelled
    assert cancelled.error == "cancelled" and cancelled.evidence is None, cancelled
    agent_api._finish_request(cancel_rid)
    r = client.post("/api/v1/agent/cancel", json={"request_id": cancel_rid})
    assert r.status_code == 200 and r.json()["cancelled"] is False, r.text
    assert client.post("/api/v1/agent/cancel",
                       json={"request_id": "x"}).status_code == 400
    agent_api._requests.pop(cancel_rid, None)

    # 7c) 慢 NLU 也必须能及时结束等待：同步模型客户端不能被强杀，但 HTTP
    # 请求应在 Event 置位后返回；后台线程完成后只清理登记，不再进入工具路由。
    slow_rid = "test-slow-nlu-0001"
    slow_event = agent_api._register_request(slow_rid)
    assert slow_event is not None

    class SlowParser:
        def parse(self, message, context=None):
            time.sleep(0.5)
            return parser._fallback(message, context)

    timer = threading.Timer(0.1, slow_event.set)
    timer.start()
    loop = asyncio.new_event_loop()
    try:
        t0 = time.monotonic()
        early = loop.run_until_complete(agent_api._run_nlu_cancellable(
            SlowParser(), "查看系统状态", {}, slow_event, slow_rid))
        elapsed = time.monotonic() - t0
        assert early is None and elapsed < 0.35, (early, elapsed)
        deadline = time.time() + 2
        while not agent_api._requests[slow_rid]["done"] and time.time() < deadline:
            loop.run_until_complete(asyncio.sleep(0.05))
        assert agent_api._requests[slow_rid]["done"], agent_api._requests[slow_rid]
    finally:
        loop.close()
        agent_api._requests.pop(slow_rid, None)
    ok("慢 NLU 取消：HTTP 等待及时退出，后台完成后不再执行工具")

    # 真实在飞请求：工具创建 task 后阻塞在 Event.wait；/cancel 应立即唤醒并
    # 把尚未领取的设备任务标成 failed，HTTP 最终返回 cancelled 而不是等 3 s 超时。
    inflight_rid = "test-inflight-0001"
    conn = main._connect()
    before_tasks = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
    conn.close()
    inflight = {}

    def _run_inflight():
        threaded_client = TestClient(main.app)
        try:
            inflight["body"] = chat(
                threaded_client, "帮我采集一次数据", device_id=DEV,
                request_id=inflight_rid)
        except Exception as exc:                         # noqa: BLE001
            inflight["error"] = repr(exc)
        finally:
            threaded_client.close()

    worker = threading.Thread(target=_run_inflight, daemon=True)
    worker.start()
    deadline = time.time() + 3
    while time.time() < deadline:
        conn = main._connect()
        now_tasks = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        conn.close()
        if now_tasks > before_tasks:
            break
        time.sleep(0.04)
    assert now_tasks > before_tasks, "在飞采集任务没有及时创建"
    r = client.post("/api/v1/agent/cancel", json={"request_id": inflight_rid})
    assert r.status_code == 200 and r.json()["cancelled"] is True, r.text
    worker.join(timeout=2)
    assert not worker.is_alive(), "取消没有唤醒正在等待设备的 Agent 请求"
    assert "error" not in inflight, inflight["error"]
    assert inflight["body"]["status"] == "cancelled", inflight["body"]
    conn = main._connect()
    cancelled_task = conn.execute(
        "SELECT request_id, status, error FROM tasks"
        " ORDER BY created_at DESC LIMIT 1"
    ).fetchone()
    conn.close()
    assert cancelled_task["status"] == "failed", dict(cancelled_task)
    assert cancelled_task["error"] == "cancelled by user", dict(cancelled_task)
    late_upload = client.post("/api/v1/upload", json={
        "device_id": DEV, "source": "qma6100p", "unit": "m/s^2",
        "ts_ms": int(time.time() * 1000),
        "request_id": cancelled_task["request_id"],
        "samples": [
            {"i": i, "t_ms": i * 10, "ax": 0, "ay": 0, "az": 9.81}
            for i in range(100)],
    })
    # 第 15 周口径：终态（已取消/失败/超时）任务的迟到上传仍作历史入库并标
    # late_for_task=1，不再 409 拒绝，也不回改任务状态。
    assert late_upload.status_code in (200, 201), late_upload.text
    assert late_upload.json().get("late") is True, late_upload.text
    conn = main._connect()
    try:
        late_task = conn.execute(
            "SELECT status, error FROM tasks WHERE request_id=?",
            (cancelled_task["request_id"],)).fetchone()
        late_row = conn.execute(
            "SELECT late_for_task FROM uploads WHERE request_id=?",
            (cancelled_task["request_id"],)).fetchone()
    finally:
        conn.close()
    assert late_task["status"] == "failed" and late_task["error"] == "cancelled by user", \
        dict(late_task)
    assert late_row is not None and late_row["late_for_task"] == 1, late_row
    agent_api._requests.pop(inflight_rid, None)
    ok("request_id 取消：Event 唤醒在飞 Agent，任务落库取消，迟到上传作历史入库且标 late_for_task=1")

    # 8) 防幻觉（核心，两条不变量）：
    #    a) 没有真机领任务并回传时，start_capture 只能 no_evidence；
    #    b) evidence 的语义是「设备真实返回的数据」，所以**不成功时它必须是 None**。
    #       历史实现把 {status:'submitted', poll_timeout_s:3} 塞进 evidence，导致
    #       no_evidence 的结果也带着非空 evidence —— 消费方极易读成「有证据」。
    body = chat(client, "帮我采集一次数据", device_id=DEV)
    assert body["status"] in ("no_evidence", "failure"), body
    assert body["status"] != "success", body
    assert body["evidence"] is None, body["evidence"]
    assert body["data"]["task_accepted"] is True, body["data"]
    ok("防幻觉：无真机时 start_capture 返回 %s 且 evidence=None（绝不 success）"
       % body["status"])

    # 8b) 连点第二次：任务已存在（duplicate）同样不算成功 —— 设备仍未回传数据
    body = chat(client, "帮我采集一次数据", device_id=DEV)
    assert body["status"] != "success", body
    assert body["evidence"] is None, body["evidence"]
    assert body["data"]["duplicate"] is True, body["data"]
    ok("防幻觉：重复点击（已有待执行任务）也不返回 success，evidence=None")

    # 8c) 拍照同理
    body = chat(client, "拍一张照片", device_id=DEV)
    assert body["status"] != "success" and body["evidence"] is None, body
    ok("防幻觉：无真机时 take_photo 返回 %s，绝不 success" % body["status"])

    # 8d) 全响应扫一遍不变量：只要不是 success/not_found，evidence 就必须是 None。
    #     四条会真的去动设备的意图（采集 / 拍照 / 暂停 / 恢复）都在扫描范围内 ——
    #     暂停与恢复是最容易漏掉的那一条（历史实现不等板端回执就自造 evidence +
    #     success，且当时没被这条扫描覆盖）。
    for text, dev in (("帮我采集一次数据", DEV), ("拍一张照片", DEV),
                      ("暂停周期上报", DEV), ("恢复周期上报", DEV),
                      ("查看系统状态", ""), ("看看最新的数据", ""),
                      ("帮我采集一次数据", "someone-elses-board"), ("嗯……那个", "")):
        b = chat(client, text, device_id=dev)
        if b["status"] not in ("success", "not_found"):
            assert b["evidence"] is None, (text, b["status"], b["evidence"])
    ok("不变量扫描：非 success/not_found 的响应一律不带 evidence（含暂停/恢复）")

    # 8e) 控制类任务（暂停 / 恢复）单独断言：没有设备 /applied 回执时只能
    #     no_evidence（绝不 success），evidence 必须为 None。此时任务已由 8d 建好，
    #     所以走的是「连点复用」分支 —— duplicate=true 且复用同一条任务。
    for text in ("暂停周期上报", "恢复周期上报"):
        body = chat(client, text, device_id=DEV)
        assert body["status"] == "no_evidence", body
        assert body["evidence"] is None, body["evidence"]
        assert body["data"]["duplicate"] is True, body["data"]
        assert body["data"]["task_accepted"] is True, body["data"]
    ok("防幻觉：暂停/恢复无设备确认 → no_evidence + duplicate + evidence=None")

    # 9) 设备白名单：AI 不能碰未授权设备（工具校验阶段就被拦下，不走到执行）
    body = chat(client, "帮我采集一次数据", device_id="someone-elses-board")
    assert body["status"] == "failure", body
    assert "不在授权范围" in body["message"], body["message"]
    ok("设备白名单：非白名单设备被拒（failure，未进入工具执行）")

    # 10) 路由器：未知意图 → failure，而不是静默当成功
    res = get_router().route({"intent": "delete_everything", "parameters": {}})
    assert isinstance(res, ToolResult), res
    assert res.status is ToolResultStatus.FAILURE, res
    assert "unknown_intent" in (res.error or ""), res.error
    ok("路由器对未知意图返回 failure(unknown_intent)")

    # 11) 工具层返回值结构 & 证据构造约定
    ev = make_evidence(device_id=DEV, source="qma6100p", ts_ms=123,
                       received_at=1.0, record_count=2)
    assert ev["device_id"] == DEV and ev["record_count"] == 2, ev
    assert ev["received_at"] == 1.0, ev           # 显式给的 received_at 不被覆盖
    bare = make_evidence()                        # 只剔除 None 字段，保留默认值
    assert "device_id" not in bare and "collected_at" not in bare, bare
    assert bare["source"] == "qma6100p", bare
    assert isinstance(bare["received_at"], float), bare
    assert format_time_ago(None) == "未知时间"
    assert format_time_ago(time.time() - 5).endswith("秒前")
    assert format_time_ago(time.time() - 3 * 3600).endswith("小时前")
    assert format_time_ago(time.time() - 3 * 86400).endswith("天前")
    d = ToolResult(status=ToolResultStatus.SUCCESS).to_dict()
    assert set(d) == {"status", "data", "error", "evidence", "message",
                      "ambiguous_options"}, d
    assert d["status"] == "success"
    ok("工具层：make_evidence 剔 None / format_time_ago 分级 / to_dict 结构稳定")

    # 12) 会话表惰性清理：超过 TTL 的条目被摘掉，未过期的保留
    now = time.time()
    agent_api._sessions["stale-sess"] = {
        "_ts": now - agent_api.SESSION_TTL_S - 1}
    agent_api._sessions["fresh-sess"] = {"_ts": now}
    agent_api._clean_expired()
    assert "stale-sess" not in agent_api._sessions
    assert "fresh-sess" in agent_api._sessions
    agent_api._sessions.pop("fresh-sess", None)
    ok("会话表惰性清理：超 TTL 的 session 被摘掉，未过期的保留")

    # 13) 包导入布局：agent 有两种落点，api.py 的相对导入必须都成立。
    #     这正是回归点 —— 用 `..agent.nlu` 时顶层 agent 布局会在**请求期**
    #     抛 "attempted relative import beyond top-level package"（= 500）。
    for path_entry, module_name in ((_HERE, "agent.api"),
                                    (_ROOT, "server.agent.api")):
        code = (
            "import sys, importlib;"
            "sys.path.insert(0, %r);"
            "m = importlib.import_module(%r);"
            "exec('from .nlu import get_nlu_parser', m.__dict__);"
            "exec('from .router import get_router', m.__dict__);"
            "print('LAYOUT_OK')" % (path_entry, module_name))
        p = subprocess.run([sys.executable, "-c", code], cwd=_ROOT,
                           capture_output=True, text=True, timeout=60)
        assert "LAYOUT_OK" in (p.stdout or ""), \
            (module_name, p.stdout, p.stderr)
    ok("包导入布局：顶层 agent 与 server.agent 两种落点下相对导入均成立")

    # 13b) 实际解析模式如实透出（第 13 周）：
    #      · 关键词回退 → parser_mode=keyword_fallback 且带 fallback_reason；
    #      · LLM 模拟成功 → parser_mode=llm，fallback_reason 为空；
    #      · 配置了 LLM 但调用失败 → 不 500，回退关键词并标注真实原因；
    #      · /clarify 响应同样带实际 parser_mode/fallback_reason。
    body = chat(client, "查看系统状态")
    assert body["parser_mode"] == "keyword_fallback", body
    assert body["fallback_reason"], body

    def _fake_llm(content=None, exc=None):
        class _Msg:
            def __init__(self, c):
                self.content = c

        class _Choice:
            def __init__(self, c):
                self.message = _Msg(c)

        class _Usage:
            total_tokens = 12

        class _Resp:
            def __init__(self, c):
                self.choices = [_Choice(c)]
                self.usage = _Usage()

        class _Completions:
            def create(self, **kw):
                if exc is not None:
                    raise exc
                return _Resp(content)

        class _Chat:
            completions = _Completions()

        class _Client:
            chat = _Chat()

        return _Client()

    old_mode = agent_config.AGENT_NLU_MODE
    old_parser = nlu_mod._nlu_parser
    try:
        agent_config.AGENT_NLU_MODE = "auto"
        llm_payload = json.dumps({
            "intent": "query_health", "parameters": {}, "confidence": 0.91,
            "ambiguous": False})
        p_ok = nlu_mod.NLUParser()
        p_ok._client = _fake_llm(content=llm_payload)
        nlu_mod._nlu_parser = p_ok
        body = chat(client, "看看现在怎么样")
        assert body["status"] == "success", body
        assert body["parser_mode"] == "llm" and body["fallback_reason"] == "", body
        assert body["parser_model"], body

        p_bad = nlu_mod.NLUParser()
        p_bad._client = _fake_llm(exc=RuntimeError("network unreachable"))
        nlu_mod._nlu_parser = p_bad
        body = chat(client, "查看系统状态")
        assert body["status"] == "success", body
        assert body["parser_mode"] == "keyword_fallback", body
        assert "LLM 调用失败" in body["fallback_reason"], body
        assert "network unreachable" in body["fallback_reason"], body
        # 歧义 → /clarify 的响应也要带实际解析模式
        amb = chat(client, "嗯……那个", session_id="parser-mode-sess")
        assert amb["type"] == "clarification", amb
        assert amb["parser_mode"] == "keyword_fallback" and amb["fallback_reason"], amb
        r_cl = client.post("/api/v1/agent/clarify", json={
            "session_id": "parser-mode-sess", "choice": "查看设备列表"})
        assert r_cl.status_code == 200, r_cl.text
        cl_body = r_cl.json()
        assert cl_body["parser_mode"] == "keyword_fallback", cl_body
        assert "LLM 调用失败" in cl_body["fallback_reason"], cl_body
    finally:
        agent_config.AGENT_NLU_MODE = old_mode
        nlu_mod._nlu_parser = old_parser
    ok("实际解析模式透出：keyword_fallback 带原因、模拟 LLM 成功标 llm、LLM 失败回退不 500（含 /clarify）")

    # 14) 收尾：清理临时库（与 test_photos.py 同一约定 —— Windows 上进程仍持有
    #     连接时删不掉，所以只清理不断言，正式库/正式 photos 目录从未被写入）
    client.close()
    _remove_db_files(_TEST_DB)
    ok("临时库已清理（正式库未被写入）")

    print("\n全部通过：%d 项断言" % N)


if __name__ == "__main__":
    try:
        main_run()
    finally:
        _remove_db_files(_TEST_DB)
