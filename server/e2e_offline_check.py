# -*- coding: utf-8 -*-
"""
离线 / 本地可用自检（第 13 周）：把外部端点全部指向不可达地址后，
验证「必须本地可用的交互」与本地推理 / 反馈链路仍然工作。

模拟方式（本脚本不依赖真实拔网线）：
  * OPENAI_API_KEY / AGENT_DEV_MODEL 指向一个假模型，AGENT_DEV_BASE_URL 指向
    127.0.0.1:9（无监听），HTTP(S)_PROXY 同样指向 127.0.0.1:9 —— 任何外网调用都必然失败；
  * 页面静态资源直接从服务器本地读取：index.html / app.js 不得含任何 http(s) 外链；
  * Agent 仍须返回 200，且响应如实标注 parser_mode=keyword_fallback + 回退原因；
  * 视觉状态必须如实标注运行位置＝近端边缘主机、目标设备推理＝false、验收说明；
    本机有模型时跑一次真实本地推理，缺依赖时只验降级原因；
  * 本机有 vosk + 中文模型时跑一次真实本地识别（不联网），缺依赖时只验降级提示。

使用独立临时库 / 临时目录，不污染正式库。
运行：python server/e2e_offline_check.py
"""

import array
import io
import json
import math
import os
import re
import shutil
import sys
import time
import uuid
import wave

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

_HERE = os.path.dirname(os.path.abspath(__file__))
_TEST_DB = os.path.join(_HERE, "data", "test_offline.db")
_TEST_PHOTO_DIR = os.path.join(_HERE, "data", "test_offline_photos")
_TEST_VOICE_DIR = os.path.join(_HERE, "data", "test_offline_voice")


def _remove_db_files(path):
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            os.remove(path + suffix)
        except OSError:
            pass


def _cleanup():
    _remove_db_files(_TEST_DB)
    for d in (_TEST_PHOTO_DIR, _TEST_VOICE_DIR):
        if os.path.isdir(d):
            shutil.rmtree(d, ignore_errors=True)


_cleanup()

# 先钉住「外网不可达 + 仅本机回环」环境，再导入 main（它在 import 时读取配置）
os.environ["SENSOR_DB"] = _TEST_DB
os.environ["SENSOR_PHOTO_DIR"] = _TEST_PHOTO_DIR
os.environ["SENSOR_VOICE_DIR"] = _TEST_VOICE_DIR
os.environ["SENSOR_HOST"] = "127.0.0.1"
os.environ.pop("SENSOR_TOKEN", None)
os.environ["AGENT_ENV"] = "dev"
os.environ["AGENT_NLU_MODE"] = "auto"
os.environ["OPENAI_API_KEY"] = "offline-acceptance-key"
os.environ["AGENT_DEV_MODEL"] = "offline-model"
os.environ["AGENT_DEV_BASE_URL"] = "http://127.0.0.1:9/v1"
os.environ["HTTP_PROXY"] = "http://127.0.0.1:9"
os.environ["HTTPS_PROXY"] = "http://127.0.0.1:9"
os.environ["ALL_PROXY"] = "http://127.0.0.1:9"
os.environ["NO_PROXY"] = "127.0.0.1,localhost"
os.environ["AGENT_ALLOWED_DEVICES"] = "esp32s3-eye-0001"

sys.path.insert(0, _HERE)
from fastapi.testclient import TestClient  # noqa: E402
import main  # noqa: E402

DEV = "esp32s3-eye-0001"
N = 0


def ok(msg):
    global N
    N += 1
    print("[PASS] %s" % msg)


def jpeg_bytes(marker=0x5A):
    """生成一张真正可解码的 JPEG（PIL 可用时），否则退回最小 SOI/EOI 兜底。"""
    try:
        from PIL import Image
        img = Image.new("RGB", (160, 120), (90, 140, 200))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=80)
        return buf.getvalue()
    except Exception:
        return b"\xff\xd8\xff\xe0" + bytes([marker]) * 500 + b"\xff\xd9"


def make_wav(seconds=1.2, rate=16000, freq=440.0):
    total = int(rate * seconds)
    samples = array.array("h")
    for i in range(total):
        samples.append(int(12000 * math.sin(2 * math.pi * freq * i / rate)))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(samples.tobytes())
    return buf.getvalue()


def main_run():
    main.init_db()
    client = TestClient(main.app)

    # 1) 静态页面纯本地：index.html / app.js 不得引用任何外网资源（无 CDN / 外链字体）
    static_dir = os.path.join(_HERE, "static")
    ext = re.compile(r"https?://", re.I)
    for name in ("index.html", "app.js"):
        with open(os.path.join(static_dir, name), "r", encoding="utf-8") as fh:
            text = fh.read()
        assert not ext.search(text), "%s 含外网 URL，断网后页面会坏" % name
    r = client.get("/ui/")
    assert r.status_code == 200 and "voiceInput" in r.text, r.status_code
    ok("静态页与脚本无任何外网 URL（无 CDN），/ui/ 由本机直接提供")

    # 2) Agent：外网模型不可达时仍可用，且响应如实标注实际解析模式与回退原因
    r = client.get("/api/v1/agent/status")
    assert r.status_code == 200, r.text
    status_body = r.json()
    assert status_body.get("mode") in ("keyword", "keyword_fallback", "llm"), \
        status_body

    r = client.post("/api/v1/agent/chat",
                    json={"message": "查看系统状态", "device_id": DEV})
    assert r.status_code == 200, r.text
    chat = r.json()
    assert chat.get("parser_mode") in ("keyword_fallback", "llm"), chat
    assert chat.get("parser_mode") == "keyword_fallback", \
        "外网模型不可达时必须回退本地关键词解析，不能假装是 LLM 解析：%s" % chat
    assert chat.get("fallback_reason"), "回退必须说明原因：%s" % chat
    assert chat.get("message"), "回退后仍须给出本地反馈：%s" % chat
    ok("Agent 离线回退：parser_mode=%s，fallback_reason=%s"
       % (chat["parser_mode"], str(chat["fallback_reason"])[:60]))

    # 3) 视觉：运行位置必须如实标注；模型就绪时跑一次真实本地推理
    r = client.get("/api/v1/vision/status")
    assert r.status_code == 200, r.text
    vst = r.json()
    assert vst.get("runtime_location") == "near_edge_host_pc", vst
    assert vst.get("runtime_location_cn") == "近端边缘主机（电脑）", vst
    assert vst.get("target_device_inference") is False, vst
    assert vst.get("acceptance_note") == "近端边缘验证，目标设备验收待补", vst
    ok("视觉运行位置标注：%s / target_device_inference=%s / %s"
       % (vst.get("runtime_location_cn"), vst.get("target_device_inference"),
          vst.get("acceptance_note")))

    ts_ms = int(time.time() * 1000)
    r = client.post("/api/v1/photos?device_id=%s&ts_ms=%d" % (DEV, ts_ms),
                    content=jpeg_bytes(),
                    headers={"Content-Type": "image/jpeg"})
    assert r.status_code == 201, r.text
    photo_id = r.json()["photo_id"]
    r = client.get("/api/v1/vision/results?device_id=" + DEV)
    assert r.status_code == 200, r.text
    results = r.json().get("results") or []
    row = next((x for x in results if x.get("photo_id") == photo_id), None)
    assert row is not None, "照片入库后应有对应的推理记录：%s" % results
    if vst.get("ready"):
        assert row.get("backend") in ("torchscript", "onnx"), row
        assert row.get("model_version"), row
        assert not row.get("error"), row
        vst_after = client.get("/api/v1/vision/status").json()
        assert vst_after.get("loaded") is True and vst_after.get("error") is None, vst_after
        ok("本地视觉推理（后端=%s，加载后状态 backend=%s）：decision=%s label=%s model_version=%s"
           % (row.get("backend"), vst_after.get("backend"), row.get("decision"),
              row.get("label"), row.get("model_version")))
    else:
        assert vst.get("reason"), "未就绪时必须说明缺什么：%s" % vst
        assert row.get("error"), row
        ok("本地视觉降级：ready=false（%s），照片仍入库且失败原因已记录"
           % str(vst.get("reason"))[:60])

    # 4) 语音：本机 vosk + 模型就绪时跑一次真实离线识别（不联网）
    r = client.get("/api/v1/voice/status")
    assert r.status_code == 200, r.text
    ast_ = r.json()
    assert ast_.get("engine") == "vosk", ast_
    if ast_.get("ready"):
        rid = "voice-" + uuid.uuid4().hex[:16]
        r = client.post("/api/v1/voice",
                        params={"device_id": DEV, "request_id": rid,
                                "source": "upload"},
                        content=make_wav(),
                        headers={"Content-Type": "audio/wav"})
        assert r.status_code == 200, r.text
        vres = r.json()
        assert vres.get("engine") == "vosk", vres
        assert vres.get("status") in ("ok", "no_speech"), vres
        ok("本地语音识别（vosk 离线）：status=%s engine=%s（未联网）"
           % (vres.get("status"), vres.get("engine")))
    else:
        assert ast_.get("detail"), "未就绪时必须给出修复提示：%s" % ast_
        ok("本地语音降级：ready=false（%s）"
           % str(ast_.get("detail"))[:60])

    print("\n全部通过：%d 项离线/本地断言（外网端点与代理均指向不可达端口）" % N)


if __name__ == "__main__":
    try:
        main_run()
    finally:
        _cleanup()
