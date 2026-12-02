#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""造一条真实的「视觉主动询问」—— 演示与自测用，不需要真机遮挡。

为什么需要它
------------
询问只在「照片入库 + 本地推理判出问题」时登记，靠真机去挡镜头要等冷却
（默认 120 s）、还得有人盯着屏幕。这个脚本 10 秒内造一条，走的链路与板端
完全一致，没有任何后门：

    POST /api/v1/photos（一张全黑 JPEG）
      -> 服务端跑本地 TorchScript 推理（判 blocked / 低分）
      -> 登记 kind=vision_blocked 的 events 行（TTL 默认 300 s）
      -> 页面主轮询 3 s 内出现顶部横幅 + 视觉 tab 角标

纯标准库实现（urllib），不依赖 httpx / requests；有 Pillow 时按 --size 生成
真正的全黑图，没有则退回内置的 16x16 黑 JPEG。

用法
----
    python server/demo_inquiry.py
    python server/demo_inquiry.py --device esp32s3-eye-0001 --size 320
    python server/demo_inquiry.py --base http://192.168.1.10:8000 --token <SENSOR_TOKEN>
    python server/demo_inquiry.py --json          # 机器可读，便于接自动化

退出码：0 已存在或新造出一条待处理询问；1 失败（服务没起 / 被闸门抑制 / 超时）。
"""

import argparse
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# 内置兜底：16x16 纯黑 JPEG（631 B）。Pillow 缺失时用它，服务端只校验 SOI 魔数。
FALLBACK_JPEG_B64 = (
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAoHBwgHBgoICAgLCgoLDhgQDg0NDh0VFhEYIx8lJCIf"
    "IiEmKzcvJik0KSEiMEExNDk7Pj4+JS5ESUM8SDc9Pjv/2wBDAQoLCw4NDhwQEBw7KCIoOzs7Ozs7"
    "Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozv/wAARCAAQABADASIA"
    "AhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQA"
    "AAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3"
    "ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWm"
    "p6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEA"
    "AwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSEx"
    "BhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElK"
    "U1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3"
    "uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDxmiii"
    "gD//2Q=="
)


def log(msg=""):
    print(msg, flush=True)


def http_json(url, method="GET", body=None, headers=None, timeout=10):
    """返回 (status, dict)；HTTP 错误也尽量把服务端的 JSON 解析出来。"""
    req = urllib.request.Request(url, data=body, method=method,
                                 headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, _loads(raw)
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, (_loads(raw) or {"error": raw[:200].decode("utf-8", "replace")})


def _loads(raw):
    try:
        return json.loads(raw.decode("utf-8") or "{}")
    except Exception:                                   # noqa: BLE001
        return None


def make_black_jpeg(size):
    """优先 Pillow 生成 size×size 纯黑；没有就退回内置 16×16。"""
    try:
        import io
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (size, size), (0, 0, 0)).save(buf, "JPEG", quality=85)
        return buf.getvalue(), size, size
    except Exception:                                   # noqa: BLE001
        return base64.b64decode(FALLBACK_JPEG_B64), 16, 16


def fetch_active(base, timeout=10):
    status, data = http_json(base + "/api/v1/vision/inquiries?active=1&limit=5",
                             timeout=timeout)
    if status != 200 or not isinstance(data, dict):
        return None, data
    return data, None


def describe(q):
    return {
        "request_id": q.get("request_id"),
        "kind": q.get("kind"),
        "kind_cn": q.get("kind_cn"),
        "label": q.get("label"),
        "label_text": q.get("label_text"),
        "decision": q.get("decision"),
        "score_pct": q.get("score_pct"),
        "photo_id": q.get("photo_id"),
        "status": q.get("status"),
        "ttl_left_s": q.get("ttl_left_s"),
        "note": q.get("note"),
    }


def print_ask(base, q, tag):
    left = max(0, int(round(float(q.get("ttl_left_s") or 0))))
    log("")
    log("[%s] 待处理询问" % tag)
    log("  request_id : %s" % q.get("request_id"))
    log("  类型       : %s（%s）" % (q.get("kind_cn") or q.get("kind"), q.get("kind")))
    log("  判定       : %s / %s / %s%%" % (q.get("label_text") or q.get("label"),
                                           q.get("decision"), q.get("score_pct")))
    log("  照片       : #%s" % q.get("photo_id"))
    log("  剩余有效期 : %d 分 %02d 秒" % (left // 60, left % 60))
    log("  页面       : %s/ui/#tab=vision" % base)
    log("  横幅       : 任何分区都能看到（顶部黄条 + 视觉 tab 角标）")
    log("  作答       : %s/api/v1/events/respond  "
        "{\"request_id\":\"%s\",\"action\":\"confirm\"}" % (base, q.get("request_id")))
    log("")


def main():
    ap = argparse.ArgumentParser(description="造一条视觉主动询问（演示/自测用）")
    ap.add_argument("--base", default=os.environ.get("SENSOR_BASE", "http://127.0.0.1:8000"),
                    help="服务地址，默认 http://127.0.0.1:8000")
    ap.add_argument("--device", default=os.environ.get("SENSOR_DEVICE", "esp32s3-eye-0001"),
                    help="device_id，默认 esp32s3-eye-0001")
    ap.add_argument("--token", default=os.environ.get("SENSOR_TOKEN", ""),
                    help="设备侧 Bearer token；服务端未设 SENSOR_TOKEN 时留空")
    ap.add_argument("--size", type=int, default=240, help="黑图边长，默认 240")
    ap.add_argument("--timeout", type=float, default=15.0, help="等待询问出现的秒数")
    ap.add_argument("--json", action="store_true", help="只输出 JSON（机器可读）")
    args = ap.parse_args()

    base = args.base.rstrip("/")
    quiet = args.json

    def out(*a):
        if not quiet:
            log(*a)

    # 1) 服务在不在
    status, health = http_json(base + "/api/v1/health", timeout=5)
    if status != 200:
        out("[FAIL] 服务不可达：%s/api/v1/health -> %s" % (base, status))
        out("       先启动：cd server && D:/Anaconda3/python.exe main.py")
        return 1

    # 2) 已经有一条在等回答：直接用它，不重复造（闸门本来也会拦同类）
    active, err = fetch_active(base)
    if err is not None or active is None:
        out("[FAIL] 询问接口不可用：%s" % (err or "响应不是 JSON"))
        return 1
    if active.get("enabled") is False:
        out("[FAIL] 服务端关闭了主动询问：SENSOR_VISION_INQUIRY=0")
        return 1
    pending = [q for q in (active.get("inquiries") or []) if q.get("status") == "pending"]
    if pending:
        q = pending[0]
        if quiet:
            print(json.dumps({"ok": True, "created": False, "inquiry": describe(q)},
                             ensure_ascii=False, indent=2))
        else:
            out("[SKIP] 已有一条待处理询问，直接用它（不重复造）")
            print_ask(base, q, "EXISTS")
        return 0

    # 3) 上传一张全黑照片
    jpeg, w, h = make_black_jpeg(args.size)
    query = urllib.parse.urlencode({
        "device_id": args.device,
        "ts_ms": str(int(time.time() * 1000)),
        "w": str(w), "h": str(h),
        "note": "demo_inquiry",
    })
    headers = {"Content-Type": "image/jpeg"}
    if args.token:
        headers["Authorization"] = "Bearer " + args.token
    status, resp = http_json(base + "/api/v1/photos?" + query, method="POST",
                             body=jpeg, headers=headers, timeout=30)
    if status not in (200, 201):
        out("[FAIL] 上传失败：HTTP %s %s" % (status, resp))
        if status == 401:
            out("       服务端设了 SENSOR_TOKEN，请用 --token 或环境变量 SENSOR_TOKEN")
        return 1
    photo_id = (resp or {}).get("photo_id")
    out("[OK]   已上传全黑照片 #%s（%d×%d，%d B）" % (photo_id, w, h, len(jpeg)))

    # 4) 等询问出现
    known = {q.get("request_id") for q in (active.get("inquiries") or [])}
    deadline = time.time() + args.timeout
    found = None
    while time.time() < deadline:
        time.sleep(0.5)
        data, err = fetch_active(base)
        if data is None:
            continue
        for q in (data.get("inquiries") or []):
            if q.get("status") == "pending" and q.get("request_id") not in known:
                found = q
                break
        if found:
            break

    if found:
        if quiet:
            print(json.dumps({"ok": True, "created": True, "inquiry": describe(found)},
                             ensure_ascii=False, indent=2))
        else:
            out("[OK]   询问已登记（链路与板端完全一致）")
            print_ask(base, found, "NEW")
        return 0

    # 5) 没出现：把最可能的原因说清楚，别让人瞎猜
    out("[FAIL] %.0f 秒内没有出现新询问，排查顺序：" % args.timeout)
    status, result = http_json(
        base + "/api/v1/vision/results?limit=1&device_id=" +
        urllib.parse.quote(args.device), timeout=10)
    row = ((result or {}).get("results") or [None])[0]
    if row:
        out("  1) 模型实际判定：%s / %s / %s%%（photo #%s）" % (
            row.get("label"), row.get("decision"), row.get("score_pct"), row.get("photo_id")))
        if row.get("error"):
            out("     推理失败：%s —— 检查 torch 是否装好、模型文件是否存在" % row.get("error"))
        elif row.get("decision") == "ok":
            out("     这张被判为「可用」，按设计不询问（换 --size 或换更黑的图再试）")
    else:
        out("  1) 取不到推理结果（服务端视觉模块可能没加载）")
    out("  2) 是否在冷却期：同设备同类型 %s 秒内只问一次（SENSOR_VISION_INQUIRY_COOLDOWN_S）"
        % int(active.get("cooldown_s") or 0))
    out("  3) 是否有同类型未终态询问 / 被偏好设为「稍后」或「纠正过」："
        "看 %s/ui/#tab=reminders" % base)
    out("  4) 询问总开关：SENSOR_VISION_INQUIRY=%s" % active.get("enabled"))
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
