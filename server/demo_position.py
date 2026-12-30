#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""造「网络在线但位置未更新」这类观测 —— 演示五态，不需要真机。

为什么需要它
------------
`position` 源的第五态 no_fix 只在「设备漫游到一个没登记过的 AP」时出现。
现场只有一台 AP、或者还没开始登记的时候，页面上根本看不到橙色「无解」，
验收和答辩时就没法证明这个态真的存在。这个脚本 3 秒内造出来，走的链路与
将来板端上报完全一致，没有任何后门：

    POST /api/v1/observations  {source:"position", outcome:"no_fix", detail:…}
      -> 服务端按 outcome='no_fix' 入库（ok=0 但不算失败）
      -> /sources 判为 no_fix，note 写「不是设备故障」
      -> 页面「多源状态」3 秒内出现橙色「无解」卡片

纯标准库实现（urllib），不依赖 httpx / requests。

用法
----
    python server/demo_position.py                  # 造一条 no_fix（核心场景）
    python server/demo_position.py --state fail     # 造一条失败（红）
    python server/demo_position.py --state ok       # 造一条成功（绿）
    python server/demo_position.py --state all      # 依次 no_fix -> fail -> ok
    python server/demo_position.py --base http://192.168.1.10:8000 --token <SENSOR_TOKEN>

「陈旧」（黄）需要把时间往回拨，HTTP 做不到，只能改库：
    python server/demo_position.py --state stale --db server/data/upload.db

退出码：0 成功；1 失败（服务没起 / 被拒 / 状态与预期不一致）。
"""

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request

SRC = "position"
DEFAULT_DEVICE = "esp32s3-eye-demo-position"

# 三种可造的观测。detail 写的是**界面上会直接看到的那句话**，不是日志。
CASES = {
    "no_fix": {
        "outcome": "no_fix",
        "ok": False,
        "detail": "该 AP（bssid=a4:cf:12:xx）未登记位置",
    },
    "fail": {
        "outcome": "fail",
        "ok": False,
        "detail": "定位服务不可用：查表失败",
    },
    "ok": {
        "outcome": "ok",
        "ok": True,
        "detail": "3F-A 区（工位区，置信 L0）",
    },
}


# 上报意图 → /sources 里对外暴露的状态名（API 用 failed，不是 fail）
EXPECT_STATE = {"no_fix": "no_fix", "fail": "failed", "ok": "ok"}


def log(msg=""):
    print(msg, flush=True)


def http_json(url, method="GET", body=None, headers=None, timeout=10):
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json; charset=utf-8")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"raw": raw}
    except urllib.error.URLError as e:
        return 0, {"error": str(e.reason)}


def read_source(base, device, headers):
    """读 /sources，取 position 那一张卡。"""
    q = urllib.parse.urlencode({"device_id": device})
    st, body = http_json(f"{base}/api/v1/sources?{q}", headers=headers)
    if st != 200 or not body:
        return st, None
    return st, next((s for s in body.get("sources", [])
                     if s.get("source") == SRC), None)


def post_obs(base, device, case, headers):
    payload = {"device_id": device, "source": SRC,
               "outcome": case["outcome"], "ok": case["ok"],
               "detail": case["detail"]}
    return http_json(f"{base}/api/v1/observations", method="POST",
                     body=payload, headers=headers)


def show(card, expect=None):
    if card is None:
        log("  [ERR] /sources 里没有 position 源")
        return False
    ok = True
    line = (f"  状态 {card['state_cn']}（{card['state']}）"
            f" · 数据年龄 {card['age_text']}"
            f" · 无解 {card['no_fix_count']} 次 / 失败 {card['fail_count']} 次")
    log(line)
    log(f"  归因 {card['note']}")
    if expect is not None and card["state"] != expect:
        log(f"  [ERR] 期望状态 {expect}，实际 {card['state']}")
        ok = False
    return ok


def backdate_stale(db, device):
    """把该设备 position 源最近一条成功观测回拨到 400 秒前，触发「陈旧」。"""
    import sqlite3
    import time
    now = time.time()
    conn = sqlite3.connect(db)
    try:
        cur = conn.execute(
            "UPDATE observations SET received_at=?"
            " WHERE device_id=? AND source=? AND ok=1",
            (now - 400, device, SRC))
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="造 position 源观测，演示五态（不需要真机）")
    ap.add_argument("--base", default="http://127.0.0.1:8000", help="服务端地址")
    ap.add_argument("--device", default=DEFAULT_DEVICE, help="设备号")
    ap.add_argument("--token", default=None, help="SENSOR_TOKEN（服务端开启时才需要）")
    ap.add_argument("--state", default="no_fix",
                    choices=["no_fix", "fail", "ok", "all", "stale"],
                    help="要演示的状态；all = 依次 no_fix -> fail -> ok")
    ap.add_argument("--db", default=None,
                    help="--state stale 时必填：服务端库文件路径")
    ap.add_argument("--json", action="store_true", help="机器可读输出")
    args = ap.parse_args(argv)

    base = args.base.rstrip("/")
    headers = {"Authorization": f"Bearer {args.token}"} if args.token else {}

    st, _ = http_json(f"{base}/api/v1/sources?"
                      + urllib.parse.urlencode({"device_id": args.device}),
                      headers=headers)
    if st == 0:
        log(f"[ERR] 连不上服务端 {base}：先起 python server/main.py")
        return 1

    plan = ["no_fix", "fail", "ok"] if args.state == "all" else [args.state]
    if args.state == "stale":
        if not args.db:
            log("[ERR] --state stale 需要 --db 指定服务端库文件（HTTP 改不了时间）")
            return 1
        log("[1/2] 先造一条成功观测")
        code, body = post_obs(base, args.device, CASES["ok"], headers)
        if code != 201:
            log(f"[ERR] 上报失败 HTTP {code}：{body}")
            return 1
        n = backdate_stale(args.db, args.device)
        if n < 1:
            log(f"[ERR] 库里没有该设备的 position 成功行（device={args.device}）")
            return 1
        log(f"[2/2] 已把 {n} 行成功观测回拨 400 秒（阈值 300 秒）")
        st, card = read_source(base, args.device, headers)
        return 0 if show(card, expect="stale") else 1

    results = []
    for i, key in enumerate(plan, 1):
        case = CASES[key]
        log(f"[{i}/{len(plan)}] 造 {key}：{case['detail']}")
        code, body = post_obs(base, args.device, case, headers)
        if code != 201:
            log(f"  [ERR] HTTP {code}：{body}")
            return 1
        st, card = read_source(base, args.device, headers)
        results.append({"posted": key, "card": card})
        if not show(card, expect=EXPECT_STATE[key]):
            return 1
        log()

    if args.json:
        log(json.dumps({"device_id": args.device, "results": results},
                       ensure_ascii=False, indent=2))

    log("页面查看：#tab=sources 的「位置」卡；橙色「无解」应写明「不是设备故障」。")
    log("注意：no_fix 的保鲜期是 300 秒，超过后会降级成「陈旧」（黄），这是预期行为。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
