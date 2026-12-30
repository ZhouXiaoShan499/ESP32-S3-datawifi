# -*- coding: utf-8 -*-
"""本机推理 worker：把视觉/语音的推理放在这台电脑上，结果回写 VPS。

为什么不是全部放 VPS：平台每组配额 256 MiB，而视觉运行时（numpy +
onnxruntime）约 100 MiB、语音（vosk + 中文模型）约 76 MiB，再叠加 10 天
历史（约 137 MiB）就超了。VPS 负责存储与聚合，重活留在本机，用的是与本地
服务端完全相同的 vision.engine / voice_asr，结果字段一一对应。

用法：
    python server/remote_worker.py            # 常驻，20 s 一轮
    python server/remote_worker.py --once     # 只跑一轮（排障/演示）
    python server/remote_worker.py --interval 10
    python server/remote_worker.py --status   # 只查 VPS 侧的推理能力状态

凭据优先取环境变量 VPS_USER / VPS_PASS，否则读仓库根目录 sdkconfig 里的
CONFIG_SENSOR_BASIC_USER / _PASS（与板端同一组账号）。
VPS 地址同理不写死在代码里：优先取环境变量 VPS_BASE，否则从 sdkconfig 的
CONFIG_SENSOR_SERVER_URL 去掉 /api/v1/upload 后缀派生（与板端同一地址）。
"""
import argparse
import base64
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

SDKCONFIG = os.path.join(os.path.dirname(HERE), "sdkconfig")
_UPLOAD_SUFFIX = "/api/v1/upload"

# 一张照片/一条录音最多试几次。VPS 侧的待处理条件是「没有结果或有 error」，
# 而回写失败的记录不会被改写 —— 不设上限就会每 20 s 重试同一张，永远不停。
MAX_ATTEMPTS = 3


def _sdkconfig_value(key):
    """读 sdkconfig 里某个字符串配置；文件缺失或没配返回 None。"""
    try:
        txt = open(SDKCONFIG, "r", encoding="utf-8", errors="replace").read()
    except OSError:
        return None
    m = re.search(r'^%s="([^"]*)"' % re.escape(key), txt, re.M)
    return m.group(1) if m else None


def _base():
    """VPS base：VPS_BASE 环境变量优先，否则由 sdkconfig 的上传地址派生。"""
    base = (os.environ.get("VPS_BASE") or "").strip()
    if not base:
        url = (_sdkconfig_value("CONFIG_SENSOR_SERVER_URL") or "").strip()
        if url.endswith(_UPLOAD_SUFFIX):
            base = url[:-len(_UPLOAD_SUFFIX)]
    if not base:
        raise SystemExit(
            "缺少 VPS 地址：设置环境变量 VPS_BASE，或在 sdkconfig 配置 "
            "CONFIG_SENSOR_SERVER_URL（形如 http://<地址>/api/v1/upload）")
    return base.rstrip("/")


def _creds():
    u, p = os.environ.get("VPS_USER"), os.environ.get("VPS_PASS")
    if u and p:
        return u, p
    u = _sdkconfig_value("CONFIG_SENSOR_BASIC_USER")
    p = _sdkconfig_value("CONFIG_SENSOR_BASIC_PASS")
    if u is None or p is None:
        raise SystemExit(
            "缺少凭据：设置 VPS_USER/VPS_PASS，或检查 sdkconfig (%s) 里的 "
            "CONFIG_SENSOR_BASIC_USER / _PASS" % SDKCONFIG)
    return u, p


def _auth():
    u, p = _creds()
    return "Basic " + base64.b64encode(("%s:%s" % (u, p)).encode()).decode()


def api(method, path, body=None, raw=False, timeout=60):
    url = _base() + path
    data = None
    headers = {"Authorization": _auth()}
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        payload = r.read()
        return payload if raw else json.loads(payload or b"{}")


def fetch_pending(limit):
    """一轮只取一次待处理清单（视觉 + 语音共用），顺带当心跳。"""
    host = socket.gethostname()
    return api("GET", "/api/v1/worker/pending?limit=%d&host=%s" % (limit, host))


def process_vision(photos, vision_engine, attempts):
    done = 0
    for p in photos:
        pid = p["id"]
        if attempts.get(("v", pid), 0) >= MAX_ATTEMPTS:
            continue
        attempts[("v", pid)] = attempts.get(("v", pid), 0) + 1
        try:
            jpeg = api("GET", "/api/v1/photos/%d" % pid, raw=True)
            payload = vision_engine.predict(jpeg)
            api("POST", "/api/v1/worker/vision",
                {"photo_id": pid,
                 "label": payload.get("label"),
                 "score": payload.get("score"),
                 "decision": payload.get("decision"),
                 "scene_label": payload.get("scene_label"),
                 "scene_score": payload.get("scene_score"),
                 "probabilities": payload.get("probabilities"),
                 "model_name": payload.get("model_name"),
                 "model_version": payload.get("model_version"),
                 "backend": payload.get("backend"),
                 "latency_ms": payload.get("latency_ms")})
            done += 1
            attempts.pop(("v", pid), None)
            print("[vision] photo=%s -> %s/%s (%.2f)"
                  % (pid, payload.get("decision"), payload.get("label") or "-",
                     float(payload.get("score") or 0)), flush=True)
        except Exception as e:                       # 单张失败不影响下一张
            print("[vision] photo=%s failed(%d/%d): %s: %s"
                  % (pid, attempts[("v", pid)], MAX_ATTEMPTS,
                     type(e).__name__, e), flush=True)
    return done


def process_voice(notes, voice_asr, attempts):
    done = 0
    for n in notes:
        nid = n["id"]
        if attempts.get(("a", nid), 0) >= MAX_ATTEMPTS:
            continue
        attempts[("a", nid)] = attempts.get(("a", nid), 0) + 1
        try:
            wav = api("GET", "/api/v1/voice/%d/audio" % nid, raw=True)
            result = voice_asr.analyze(wav, n.get("sample_rate") or 16000)
            api("POST", "/api/v1/worker/voice",
                {"note_id": nid,
                 "text": result.get("text") or "",
                 "status": result.get("status") or "ok",
                 "engine": result.get("engine") or "vosk",
                 "error": result.get("error") or ""})
            done += 1
            attempts.pop(("a", nid), None)
            print("[voice] note=%s -> %s '%s'"
                  % (nid, result.get("status"), (result.get("text") or "")[:40]),
                  flush=True)
        except Exception as e:
            print("[voice] note=%s failed(%d/%d): %s: %s"
                  % (nid, attempts[("a", nid)], MAX_ATTEMPTS,
                     type(e).__name__, e), flush=True)
    return done


def print_status():
    """VPS 侧看到的推理能力（不含本机依赖），用来确认状态口径是否一致。"""
    for name, path in (("vision", "/api/v1/vision/status"),
                       ("voice", "/api/v1/voice/status")):
        try:
            st = api("GET", path)
        except Exception as e:
            print("%-6s 查询失败: %s: %s" % (name, type(e).__name__, e))
            continue
        w = st.get("worker") or {}
        print("%-6s ready=%s mode=%s backend=%s engine=%s"
              % (name, st.get("ready"), st.get("mode"), st.get("backend"),
                 st.get("engine")))
        if w:
            print("       worker alive=%s last=%ss host=%s vision=%s voice=%s"
                  % (w.get("alive"), w.get("last_seen_s"), w.get("host"),
                     w.get("vision_done"), w.get("voice_done")))
        if st.get("detail"):
            print("       detail: %s" % st["detail"])
        if st.get("reason"):
            print("       reason: %s" % st["reason"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--interval", type=float, default=20.0)
    ap.add_argument("--limit", type=int, default=5)
    args = ap.parse_args()

    if args.status:
        print_status()
        return

    import vision.engine as vision_engine
    import voice_asr

    vst = vision_engine.status()
    print("[worker] vision ready=%s backend=%s"
          % (vst.get("ready"), vst.get("backend")), flush=True)
    print("[worker] voice  ready=%s" % voice_asr.status().get("ready"), flush=True)
    if not vst.get("ready") and not voice_asr.status().get("ready"):
        print("[worker] 两个引擎都不可用，先按 requirements 装依赖", flush=True)

    attempts = {}
    while True:
        try:
            pending = fetch_pending(args.limit)
            n1 = process_vision(pending.get("photos") or [], vision_engine, attempts)
            n2 = process_voice(pending.get("voice") or [], voice_asr, attempts)
            if n1 or n2:
                print("[worker] 本轮处理 vision=%d voice=%d" % (n1, n2), flush=True)
        except urllib.error.HTTPError as e:
            print("[worker] HTTP %s: %s" % (e.code, e.read()[:120]), flush=True)
        except Exception as e:
            print("[worker] %s: %s" % (type(e).__name__, e), flush=True)
        if args.once:
            break
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
