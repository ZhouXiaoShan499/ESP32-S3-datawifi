#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""无板演示：断网 → 板端持 outbox → 恢复 → 补传（第 14/15 周）。

为什么需要它
------------
现场没有板子、或者不想拆网线时，怎么给验收者看「断网不丢、恢复补传、
补传不伪装成刚刚发生」？这个脚本完全用服务端已有的接口驱动：

    1) GET  /api/v1/versions                 确认服务可达、记录版本
    2) POST /api/v1/sync/inject offline      注入断网（真闸门：后续请求被拒）
    3) POST /api/v1/upload /photos /observations（带 msg_id，原观测时间 = now-30s）
       → 全部被闸门拒绝；脚本把这 3 条留在内存里，扮演「板端 outbox」
    4) DELETE /api/v1/sync/inject/{device}   清除注入 = 链路恢复
    5) 用同一 msg_id 重发 outbox 3 条 → 201 入库，回执带 backfilled / time_basis
    6) 再重发 1 条 → 200 idempotent（板端不知道上次是否成功，重发即可）
    7) GET /api/v1/sync/status + /api/v1/uploads 校验服务端看到的结果

**这不是真机实测**：所有数据由本脚本以 `source=injected` 口径生成，页面/日志
里会明确写「演示脚本模拟板端 outbox」。真机验收步骤见
`docs/offline_sync_week14.md`；外部故障无法现场复现时按 `reference_env.md`
的同版本参考环境补验并登记。

纯标准库实现（urllib），不依赖 httpx / requests。

用法
----
    python server/demo_sync.py
    python server/demo_sync.py --base http://127.0.0.1:8000 --token <SENSOR_TOKEN>
    python server/demo_sync.py --device esp32s3-eye-0001 --age 40
    python server/demo_sync.py --json          # 机器可读

退出码：0 全流程符合预期；1 失败（服务没起 / 闸门没拦住 / 补传元数据不对）。
"""

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_BASE = "http://127.0.0.1:8000"
DEFAULT_DEVICE = "esp32s3-eye-demo-sync"
SOURCE_NOTE = "source=injected：本脚本模拟板端 outbox（非真机实测）"
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def log(msg=""):
    print(msg, flush=True)


def request(url, method="GET", body=None, headers=None, timeout=10):
    """返回 (status, 响应头 dict, body bytes)。HTTP 错误不抛，交给调用方判。"""
    req = urllib.request.Request(url, data=body, method=method,
                                 headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers.items()), e.read()


def json_req(url, method="GET", payload=None, token=None, timeout=10):
    headers = {}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    status, hdrs, raw = request(url, method, data, headers, timeout)
    try:
        parsed = json.loads(raw.decode("utf-8") or "{}")
    except Exception:                                   # noqa: BLE001
        parsed = {"raw": raw[:200].decode("utf-8", "replace")}
    return status, parsed, hdrs


def header_ci(headers, name):
    for k, v in headers.items():
        if k.lower() == name.lower():
            return v
    return None


def run(base, device, token, age_s):
    base = base.rstrip("/")
    report = {
        "source": "injected",
        "source_note": SOURCE_NOTE,
        "device_id": device,
        "base": base,
        "steps": [],
        "ok": False,
    }

    def step(name, ok, detail):
        report["steps"].append({"step": name, "ok": bool(ok), "detail": detail})
        log("[%s] %-26s %s" % ("OK " if ok else "ERR", name, detail))
        return ok

    # 1) 版本 / 可达性
    st, ver, _ = json_req(base + "/api/v1/versions", token=token)
    if not step("versions", st == 200, "HTTP %s server=%s fw_expected=%s"
                % (st, ver.get("server_version"), ver.get("firmware_expected_version"))):
        return report

    # 2) 注入断网（真闸门）
    st, inj, _ = json_req(base + "/api/v1/sync/inject", "POST",
                          {"device_id": device, "mode": "offline",
                           "note": "demo_sync.py 无板演示"}, token)
    if not step("inject_offline", st in (200, 201),
                "HTTP %s mode=%s" % (st, (inj.get("injection") or {}).get("mode"))):
        return report

    # 3) 断网期间：板端把 3 条消息放进 outbox（同一 msg_id 稍后重发）
    now_ms = int(time.time() * 1000)
    obs_ts_ms = now_ms - int(age_s * 1000)
    outbox = [
        {
            "kind": "upload",
            "url": base + "/api/v1/upload",
            "json": {
                "device_id": device, "source": "qma6100p", "unit": "m/s^2",
                "ts_ms": obs_ts_ms, "msg_id": "demo-%d-up" % obs_ts_ms,
                "trigger": "periodic",
                "samples": [{"seq": i, "t_ms": i * 10,
                             "ax": 0.1, "ay": 0.2, "az": 9.8} for i in range(4)],
            },
        },
        {
            "kind": "photo",
            "url": base + "/api/v1/photos?" + urllib.parse.urlencode({
                "device_id": device, "ts_ms": str(obs_ts_ms + 1000),
                "msg_id": "demo-%d-ph" % obs_ts_ms}),
            "raw": JPEG, "ctype": "image/jpeg",
        },
        {
            "kind": "observation",
            "url": base + "/api/v1/observations",
            "json": {
                "device_id": device, "source": "network", "ok": True,
                "detail": "demo_sync 断网前采到的网络观测",
                "ts_ms": obs_ts_ms + 2000,
                "msg_id": "demo-%d-obs" % obs_ts_ms,
            },
        },
    ]

    held = 0
    for item in outbox:
        if item["kind"] == "photo":
            status, hdrs, raw = request(item["url"], "POST", item["raw"],
                                        {"Content-Type": item["ctype"]})
        else:
            status, _, hdrs = json_req(item["url"], "POST", item["json"], token)
        fault = header_ci(hdrs, "X-Injected-Fault")
        if status >= 400 and fault:
            held += 1
    if not step("offline_holds_outbox", held == len(outbox),
                "断网期间 %d/%d 条被闸门拒绝（X-Injected-Fault=%s），脚本模拟板端 outbox 暂存"
                % (held, len(outbox), "offline" if held else "缺失")):
        return report

    # 4) 恢复链路
    st, clr, _ = json_req(base + "/api/v1/sync/inject/" + device, "DELETE",
                          token=token)
    if not step("recover", st == 200, "HTTP %s" % st):
        return report

    # 5) 补传 outbox：同一 msg_id、同一原观测时间
    results = {}
    for item in outbox:
        if item["kind"] == "photo":
            status, hdrs, raw = request(item["url"], "POST", item["raw"],
                                        {"Content-Type": item["ctype"]})
            try:
                parsed = json.loads(raw.decode("utf-8") or "{}")
            except Exception:                           # noqa: BLE001
                parsed = {}
        else:
            status, parsed, _ = json_req(item["url"], "POST", item["json"], token)
        results[item["kind"]] = (status, parsed)
    up_status, up = results["upload"]
    ph_status, ph = results["photo"]
    ob_status, ob = results["observation"]
    ok_meta = (
        up_status == 201 and up.get("late") is False
        and ph_status == 201 and ph.get("late") is False
        and ob_status == 201
        and abs((ph.get("photo") or {}).get("backfill_s", 0) - age_s) <= 8
        and (ph.get("photo") or {}).get("backfilled") is True
        and (ph.get("photo") or {}).get("time_basis") == "device"
    )
    step("resend_backfill", ok_meta,
         "upload=%s photo=%s observation=%s；photo.backfill_s=%s backfilled=%s "
         "time_basis=%s（原观测时间 %d 前）"
         % (up_status, ph_status, ob_status,
            (ph.get("photo") or {}).get("backfill_s"),
            (ph.get("photo") or {}).get("backfilled"),
            (ph.get("photo") or {}).get("time_basis"), age_s))
    if not ok_meta:
        return report

    # 6) 重发 1 条：幂等
    st_dup, dup, _ = json_req(outbox[0]["url"], "POST", outbox[0]["json"], token)
    step("resend_idempotent", st_dup == 200 and dup.get("idempotent") is True,
         "同 msg_id 再发 HTTP %s idempotent=%s upload_id=%s"
         % (st_dup, dup.get("idempotent"), dup.get("upload_id")))

    # 7) 服务端视角核对
    st, status, _ = json_req(base + "/api/v1/sync/status?" + urllib.parse.urlencode(
        {"device_id": device, "limit": 20}), token=token)
    msgs = status.get("messages") or []
    by_msg = {m.get("msg_id"): m for m in msgs if m.get("msg_id")}
    up_msg = by_msg.get(outbox[0]["json"]["msg_id"])
    status_ok = (st == 200 and up_msg is not None
                 and up_msg.get("backfilled") is True)
    step("sync_status", status_ok,
         "HTTP %s messages=%d 最新 upload 状态=%s backfilled=%s"
         % (st, len(msgs), (up_msg or {}).get("state"),
            (up_msg or {}).get("backfilled")))

    st, uploads, _ = json_req(base + "/api/v1/uploads?" + urllib.parse.urlencode(
        {"device_id": device, "limit": 5}), token=token)
    hit = [u for u in uploads.get("uploads", [])
           if u.get("msg_id") == outbox[0]["json"]["msg_id"]]
    step("uploads_history", st == 200 and len(hit) == 1,
         "HTTP %s 同 msg_id 仅 1 条 upload（id=%s）"
         % (st, hit[0]["id"] if hit else None))

    report["ok"] = all(s["ok"] for s in report["steps"])
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description="无板演示断网→outbox→恢复补传（source=injected）")
    ap.add_argument("--base", default=DEFAULT_BASE)
    ap.add_argument("--device", default=DEFAULT_DEVICE)
    ap.add_argument("--token", default=None, help="SENSOR_TOKEN（服务端开启鉴权时需要）")
    ap.add_argument("--age", type=int, default=30,
                    help="outbox 消息的原观测时间距今秒数（默认 30，>15 会标 backfilled）")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args(argv)

    log("=" * 72)
    log("演示：%s" % SOURCE_NOTE)
    log("参考环境补验路径：见 reference_env.md（外部故障时的同版本复现与登记）")
    log("=" * 72)
    report = run(args.base, args.device, args.token, max(1, args.age))
    if args.json:
        log(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        log("-" * 72)
        log("结果：%s（%d/%d 步通过）；%s"
            % ("通过" if report["ok"] else "失败",
               sum(1 for s in report["steps"] if s["ok"]),
               len(report["steps"]), SOURCE_NOTE))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
