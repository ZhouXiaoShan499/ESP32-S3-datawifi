#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 18 周现场验收脚本：一条正常任务 + 一条异常恢复，并核对版本/运行位置/数据来源。

做什么
------
1) 版本核对：GET /api/v1/versions（server_version / 规则版本 / 模型与页面资源 SHA-256
   与本地文件比对 / 板端最近自报固件版本）。
2) 运行位置核对：GET /api/v1/vision/status（近端边缘主机、target_device_inference=false、
   「近端边缘验证，目标设备验收待补」）、GET /api/v1/voice/status、GET /ui/ 可达性。
3) 正常任务：POST /api/v1/tasks → GET /api/v1/tasks/next → ack → POST /api/v1/upload
   → 任务 completed → /api/v1/uploads 与 /api/v1/latest（页面数据源）可见。
4) 异常恢复：POST /api/v1/sync/inject offline（真闸门）→ 带 msg_id 的上传被 503 拒绝
   → 脚本在内存暂存（模拟板端 outbox）→ DELETE 清除注入 → 同一 msg_id、同一原观测时间
   重发 → 201 入库，backfilled=true、time_basis=device、origin_at≈原观测时间、
   received_at≈补传时间、backfill_s≈延迟 → 同 msg_id 再发一次返回 200 idempotent，
   /api/v1/trace 只有一行 → /api/v1/sync/status 流水标「补传」。
5) 把运行记录写到 docs/acceptance_week18/run_<label>_<时间>.md。

口径（如实标注，不冒充）
------------------------
* 本脚本经 HTTP **模拟板端**（source=script_simulated_device_http），不是真机实测；
* 断网是服务端故障注入的真闸门（source=injected），不是物理拔网线；
* 「本地已存」是脚本内存持有的模拟 outbox（source=script_simulated_outbox），
  不是板端 SPIFFS/SD 实测；
* 页面显示只核对 /ui/ 可达 + 页面数据源接口（/api/v1/latest 等），不驱动浏览器；
  DOM 级渲染由 `server/e2e_ui_check.py`（无头浏览器）覆盖；
* 运行位置如实保留「近端边缘验证，目标设备验收待补」。

纯标准库（urllib），不依赖 httpx / requests。

用法
----
    python server/e2e_acceptance.py
    python server/e2e_acceptance.py --base http://127.0.0.1:8000 --label site_run
    python server/e2e_acceptance.py --device esp32s3-eye-accept --age 40 --token <TOKEN>
    python server/e2e_acceptance.py --json

退出码：0 全部通过；1 有失败项（运行记录仍会写出，除非 --no-write）。
"""

import argparse
import base64
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

DEFAULT_BASE = "http://127.0.0.1:8000"
# HTTP Basic 认证（学校 VPS 的 nginx 挂在全部路径上，含 /api/ 与页面）。
# 由 --basic user:pass 设置；仅在未带 Bearer token 时加入 Authorization 头。
_BASIC_AUTH = None
DEFAULT_DEVICE = "esp32s3-eye-accept"
DEFAULT_LABEL = "local_ref"
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER_DIR = os.path.join(REPO_ROOT, "server")
DEFAULT_OUT_DIR = os.path.join(REPO_ROOT, "docs", "acceptance_week18")

EXPECTED = {
    "server_version": "v1.0.0-rc1",
    "firmware_expected_version": "week18-rc1",
    "rule_context": "ctx-3",
    "rule_sync_policy": "sync-v1",
}
ACCEPTANCE_NOTE = "近端边缘验证，目标设备验收待补"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
DATA_SOURCES = [
    ("正常任务（任务→领取→回执→上传→完成）",
     "script_simulated_device_http",
     "脚本通过 HTTP 扮演板端调用服务端接口，**不是真机实测**"),
    ("异常恢复：断网",
     "server_injected",
     "服务端故障注入 offline 真闸门（source=injected），**不是物理拔网线**"),
    ("异常恢复：本地已存 / 补传",
     "script_simulated_outbox",
     "被闸门拒绝的消息由脚本内存暂存并原样重发，模拟板端 outbox，**不是板端存储实测**"),
    ("页面显示",
     "api_verified_not_browser",
     "仅核对 /ui/ 可达性与页面数据源接口（/api/v1/latest 等）；不驱动浏览器，"
     "DOM 渲染由 server/e2e_ui_check.py 覆盖"),
    ("运行位置",
     "near_edge_host_pc",
     "推理运行在近端边缘主机（电脑），target_device_inference=false；"
     "近端边缘验证，目标设备验收待补"),
]
JPEG = (b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        b"\xff\xd9")

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                      # noqa: BLE001
        pass


def log(msg=""):
    print(msg, flush=True)


def fmt_time(epoch_s):
    if epoch_s is None:
        return "—"
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(epoch_s)))


def fmt_ms(ts_ms):
    if ts_ms is None:
        return "—"
    return fmt_time(float(ts_ms) / 1000.0)


def sha256_file(path):
    try:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def request(url, method="GET", body=None, headers=None, timeout=15):
    """返回 (status, 响应头 dict, body bytes)。HTTP 错误不抛，交给调用方判。"""
    hdrs = dict(headers or {})
    if _BASIC_AUTH and "Authorization" not in hdrs:
        hdrs["Authorization"] = "Basic " + base64.b64encode(
            _BASIC_AUTH.encode("utf-8")).decode("ascii")
    req = urllib.request.Request(url, data=body, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers.items()), e.read()


def json_req(url, method="GET", payload=None, token=None, timeout=15):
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
    except Exception:                                      # noqa: BLE001
        parsed = {"raw": raw[:200].decode("utf-8", "replace")}
    return status, parsed, hdrs, raw


def header_ci(headers, name):
    for k, v in headers.items():
        if k.lower() == name.lower():
            return v
    return None


def _samples(n, rate_hz=50):
    step_ms = int(round(1000.0 / rate_hz))
    return [{"i": i, "t_ms": i * step_ms,
             "ax": 0.05 * ((i % 5) - 2), "ay": 0.02, "az": 9.8} for i in range(n)]


def run(base, device, token, age_s, label, command):
    base = base.rstrip("/")
    report = {
        "label": label,
        "started_at": time.time(),
        "finished_at": None,
        "base": base,
        "device_id": device,
        "command": command,
        "data_sources": [
            {"part": p, "source": s, "note": n} for p, s, n in DATA_SOURCES
        ],
        "checks": [],
        "artifacts": {},
        "run_file": None,
        "ok": False,
    }

    def add(cid, section, name, ok, expected, actual, source, info=False):
        result = "INFO" if info else ("PASS" if ok else "FAIL")
        report["checks"].append({
            "id": cid, "section": section, "name": name,
            "expected": expected, "actual": actual,
            "source": source, "result": result,
        })
        log("[%s] %-5s %-30s %s" % (result, cid, name, actual))
        return ok

    # ------------------------------------------------------------------
    # A. 版本核对
    # ------------------------------------------------------------------
    st, ver, _, _ = json_req(base + "/api/v1/versions", token=None)
    if not add("A1", "版本", "服务可达 / 版本接口",
               st == 200 and ver.get("server_version") == EXPECTED["server_version"],
               "HTTP 200 且 server_version=%s" % EXPECTED["server_version"],
               "HTTP %s server_version=%s" % (st, ver.get("server_version")),
               "GET /api/v1/versions"):
        report["finished_at"] = time.time()
        return report

    rules = ver.get("rule_versions") or {}
    add("A2", "版本", "规则版本",
        rules.get("context") == EXPECTED["rule_context"]
        and rules.get("sync_policy") == EXPECTED["rule_sync_policy"],
        "context=%s sync_policy=%s" % (EXPECTED["rule_context"],
                                      EXPECTED["rule_sync_policy"]),
        "context=%s sync_policy=%s reminders_actions=%s"
        % (rules.get("context"), rules.get("sync_policy"),
           len(rules.get("reminders_actions") or [])),
        "GET /api/v1/versions · rule_versions")

    add("A3", "版本", "固件期望版本",
        ver.get("firmware_expected_version") == EXPECTED["firmware_expected_version"],
        EXPECTED["firmware_expected_version"],
        str(ver.get("firmware_expected_version")),
        "GET /api/v1/versions · firmware_expected_version")

    assets = []
    assets.extend((ver.get("model") or {}).get("files") or [])
    assets.extend(ver.get("page_assets") or [])
    for idx, a in enumerate(assets, 1):
        rel = a.get("path") or ""
        api_hash = a.get("sha256")
        local_path = os.path.join(SERVER_DIR, rel.replace("/", os.sep))
        local_hash = sha256_file(local_path)
        if local_hash is not None:
            ok = (api_hash == local_hash and bool(SHA256_RE.match(api_hash or "")))
            actual = ("sha256=%s 与本地文件一致（%s，%s B）"
                      % ((api_hash or "")[:16] + "…", rel, a.get("bytes"))
                      if ok else
                      "API sha256=%s ≠ 本地 %s（%s）"
                      % (api_hash, local_hash, rel))
            expected = "API 返回的 sha256 与本地 %s 一致" % rel
        else:
            ok = bool(SHA256_RE.match(api_hash or ""))
            actual = ("API sha256=%s（本地文件不可用，仅核对格式）"
                      % (api_hash or "缺失"))
            expected = "API 返回 64 位十六进制 sha256（本地 %s 不可用）" % rel
        add("A4.%d" % idx, "版本", "资源校验和 %s" % rel, ok,
            expected, actual, "GET /api/v1/versions · %s" % rel)

    fw = ver.get("firmware")
    if fw:
        add("A5", "版本", "板端自报固件版本",
            fw.get("fw_version") == EXPECTED["firmware_expected_version"],
            EXPECTED["firmware_expected_version"],
            "device=%s fw_version=%s fw_build=%s reported_at=%s"
            % (fw.get("device_id"), fw.get("fw_version"), fw.get("fw_build"),
               fw.get("reported_at_str")),
            "GET /api/v1/versions · firmware（sync_reports 最近自报）")
    else:
        add("A5", "版本", "板端自报固件版本", True,
            "有板端同步报告时核对 fw_version=%s"
            % EXPECTED["firmware_expected_version"],
            "尚无板端同步报告（本次为脚本模拟板端 HTTP，非真机上线）；真机固件版本待上板核对",
            "GET /api/v1/versions · firmware", info=True)

    report["artifacts"]["versions"] = {
        "server_version": ver.get("server_version"),
        "firmware_expected_version": ver.get("firmware_expected_version"),
        "rule_versions": {
            "context": rules.get("context"),
            "sync_policy": rules.get("sync_policy"),
        },
        "model": (ver.get("model") or {}).get("name"),
        "model_files": [
            {"path": a.get("path"), "bytes": a.get("bytes"),
             "sha256": a.get("sha256")}
            for a in ((ver.get("model") or {}).get("files") or [])
        ],
        "page_assets": [
            {"path": a.get("path"), "bytes": a.get("bytes"),
             "sha256": a.get("sha256")}
            for a in (ver.get("page_assets") or [])
        ],
        "firmware_reported": fw,
    }

    # ------------------------------------------------------------------
    # B. 运行位置 / 页面可达性
    # ------------------------------------------------------------------
    st, vst, _, _ = json_req(base + "/api/v1/vision/status")
    loc_ok = (st == 200
              and vst.get("runtime_location") == "near_edge_host_pc"
              and vst.get("target_device_inference") is False
              and vst.get("acceptance_note") == ACCEPTANCE_NOTE)
    add("B1", "运行位置", "视觉运行位置标注", loc_ok,
        "runtime_location=near_edge_host_pc / target_device_inference=false / "
        "acceptance_note=「%s」" % ACCEPTANCE_NOTE,
        "HTTP %s runtime_location=%s target_device_inference=%s note=%s"
        % (st, vst.get("runtime_location"), vst.get("target_device_inference"),
           vst.get("acceptance_note")),
        "GET /api/v1/vision/status")

    st, ast, _, _ = json_req(base + "/api/v1/voice/status")
    add("B2", "运行位置", "语音识别状态",
        st == 200 and ast.get("ok") is True,
        "HTTP 200 且 ok=true（本机离线引擎状态）",
        "HTTP %s ok=%s engine=%s ready=%s"
        % (st, ast.get("ok"), ast.get("engine"),
           ast.get("ready", ast.get("available"))),
        "GET /api/v1/voice/status")

    st_b, _, _, html_raw = json_req(base + "/ui/")
    html = html_raw.decode("utf-8", "replace") if isinstance(html_raw, bytes) else ""
    add("B3", "页面", "/ui/ 可达且含离线补传分区",
        st_b == 200 and ("离线与补传" in html) and ("app.js" in html),
        "HTTP 200，HTML 含「离线与补传」与 app.js 引用",
        "HTTP %s bytes=%d 含离线与补传=%s 含app.js=%s"
        % (st_b, len(html_raw or b""), "离线与补传" in html, "app.js" in html),
        "GET /ui/（仅可达性；DOM 渲染由 e2e_ui_check.py 覆盖）")

    report["artifacts"]["runtime"] = {
        "vision_status_http": st,
        "runtime_location": vst.get("runtime_location"),
        "runtime_location_cn": vst.get("runtime_location_cn"),
        "target_device_inference": vst.get("target_device_inference"),
        "acceptance_note": vst.get("acceptance_note"),
        "vision_backend": vst.get("backend"),
        "vision_model_version": vst.get("model_version"),
        "voice_status_http": st,
        "voice_ok": ast.get("ok"),
        "voice_engine": ast.get("engine"),
        "ui_http": st_b,
        "ui_bytes": len(html_raw or b""),
    }

    # ------------------------------------------------------------------
    # C. 正常任务：任务 → 领取 → 回执 → 上传 → 页面显示
    # ------------------------------------------------------------------
    normal = {}
    report["artifacts"]["normal_task"] = normal

    st, tlist, _, _ = json_req(
        base + "/api/v1/tasks?" + urllib.parse.urlencode(
            {"device_id": device, "limit": 50}), token=token)
    cleaned = []
    if st == 200:
        for t in (tlist.get("tasks") or []):
            if t.get("terminal"):
                continue
            rid_old = t.get("request_id")
            cst, _, _, _ = json_req(
                base + "/api/v1/tasks/" + urllib.parse.quote(rid_old) + "/cancel",
                "POST", {}, token)
            cleaned.append({"request_id": rid_old, "status": t.get("status"),
                            "cancel_http": cst})
    normal["preexisting_tasks_cleaned"] = cleaned

    now_ms = int(time.time() * 1000)
    st, created, _, _ = json_req(
        base + "/api/v1/tasks", "POST",
        {"device_id": device, "kind": "capture", "source": "qma6100p",
         "unit": "m/s^2", "sample_rate_hz": 50, "sample_count": 20,
         "timeout_s": 60}, token)
    task = (created.get("task") or {}) if isinstance(created, dict) else {}
    rid = task.get("request_id")
    ok_c1 = (st == 201 and bool(rid) and task.get("status") == "submitted")
    normal.update({"request_id": rid, "create_http": st,
                   "create_status": task.get("status"),
                   "create_duplicate": created.get("duplicate")})
    add("C1", "正常任务", "下发按需采集任务", ok_c1,
        "HTTP 201, status=submitted",
        "HTTP %s request_id=%s status=%s duplicate=%s"
        % (st, rid, task.get("status"), created.get("duplicate")),
        "POST /api/v1/tasks（script_simulated_device_http）")

    if ok_c1:
        st, nxt, _, _ = json_req(
            base + "/api/v1/tasks/next?" + urllib.parse.urlencode(
                {"device_id": device}), token=token)
        ntask = (nxt.get("task") or {}) if isinstance(nxt, dict) else {}
        ok_c2 = (st == 200 and nxt.get("found") is True
                 and ntask.get("request_id") == rid
                 and ntask.get("status") == "dispatched")
        normal["next_http"] = st
        normal["next_found"] = nxt.get("found")
        add("C2", "正常任务", "板端领取任务", ok_c2,
            "found=true, request_id=%s, status=dispatched" % rid,
            "HTTP %s found=%s request_id=%s status=%s"
            % (st, nxt.get("found"), ntask.get("request_id"),
               ntask.get("status")),
            "GET /api/v1/tasks/next")

        st, ack, _, _ = json_req(
            base + "/api/v1/tasks/" + urllib.parse.quote(rid) + "/ack",
            "POST", {}, token)
        atask = (ack.get("task") or {}) if isinstance(ack, dict) else {}
        ok_c3 = st == 200 and atask.get("status") == "acked"
        normal["ack_http"] = st
        normal["ack_status"] = atask.get("status")
        add("C3", "正常任务", "板端回执 ack", ok_c3,
            "HTTP 200, status=acked",
            "HTTP %s status=%s" % (st, atask.get("status")),
            "POST /api/v1/tasks/{request_id}/ack")

    up_id = None
    up_msg = "acc-%d-up" % now_ms
    if ok_c1:
        up_payload = {
            "device_id": device, "source": "qma6100p", "unit": "m/s^2",
            "ts_ms": int(time.time() * 1000), "request_id": rid,
            "msg_id": up_msg, "trigger": "manual",
            "samples": _samples(20, 50),
        }
        st, up, _, _ = json_req(base + "/api/v1/upload", "POST", up_payload,
                                token)
        up_id = up.get("upload_id")
        ok_c4 = (st == 201 and bool(up_id) and up.get("idempotent") is False
                 and up.get("late") is False and up.get("request_id") == rid)
        normal.update({"upload_http": st, "upload_id": up_id,
                       "upload_msg_id": up_msg,
                       "upload_idempotent": up.get("idempotent"),
                       "upload_late": up.get("late"),
                       "upload_sample_count": up.get("sample_count"),
                       "upload_ts_ms": up_payload["ts_ms"]})
        add("C4", "正常任务", "上传采集批次（带任务号）", ok_c4,
            "HTTP 201, idempotent=false, late=false, request_id=%s" % rid,
            "HTTP %s upload_id=%s sample_count=%s request_id=%s idempotent=%s late=%s"
            % (st, up_id, up.get("sample_count"), up.get("request_id"),
               up.get("idempotent"), up.get("late")),
            "POST /api/v1/upload（script_simulated_device_http）")

    if ok_c1 and up_id is not None:
        st, tget, _, _ = json_req(
            base + "/api/v1/tasks/" + urllib.parse.quote(rid), token=token)
        gt = (tget.get("task") or {}) if isinstance(tget, dict) else {}
        gu = tget.get("upload") or {}
        ok_c5 = (st == 200 and gt.get("status") == "completed"
                 and gt.get("upload_id") == up_id and gu.get("id") == up_id)
        normal["task_get_http"] = st
        normal["task_final_status"] = gt.get("status")
        add("C5", "正常任务", "任务完成并关联上传", ok_c5,
            "status=completed, upload_id=%s" % up_id,
            "HTTP %s status=%s upload_id=%s upload.id=%s"
            % (st, gt.get("status"), gt.get("upload_id"), gu.get("id")),
            "GET /api/v1/tasks/{request_id}")

        st, ups, _, _ = json_req(
            base + "/api/v1/uploads?" + urllib.parse.urlencode(
                {"device_id": device, "limit": 5}), token=token)
        hit = [u for u in (ups.get("uploads") or []) if u.get("id") == up_id]
        hu = hit[0] if hit else {}
        ok_c6 = (st == 200 and len(hit) == 1
                 and hu.get("sample_count") == 20
                 and hu.get("backfilled") is False
                 and hu.get("time_basis") == "device")
        normal["uploads_list_http"] = st
        add("C6", "正常任务", "上传历史可见（实时非补传）", ok_c6,
            "列表含 upload_id=%s, sample_count=20, backfilled=false, time_basis=device"
            % up_id,
            "HTTP %s 命中=%d backfilled=%s time_basis=%s backfill_s=%s"
            % (st, len(hit), hu.get("backfilled"), hu.get("time_basis"),
               hu.get("backfill_s")),
            "GET /api/v1/uploads?device_id=…")

        st, lat, _, _ = json_req(
            base + "/api/v1/latest?" + urllib.parse.urlencode(
                {"device_id": device}), token=token)
        lu = lat.get("upload") or {}
        ok_c7 = (st == 200 and lat.get("found") is True
                 and lu.get("id") == up_id)
        normal["latest_http"] = st
        normal["latest_upload_id"] = lu.get("id")
        add("C7", "正常任务", "页面数据源（/api/v1/latest）显示本次上传", ok_c7,
            "found=true 且 upload.id=%s（页面顶栏/波形读取的同一接口）" % up_id,
            "HTTP %s found=%s upload.id=%s；/ui/ HTTP %s（页面可达性见 B3；"
            "未驱动浏览器）" % (st, lat.get("found"), lu.get("id"), st_b),
            "GET /api/v1/latest?device_id=…（页面数据源）")
    else:
        add("C5", "正常任务", "任务完成并关联上传", False,
            "status=completed", "前置步骤失败，未执行", "—")
        add("C6", "正常任务", "上传历史可见（实时非补传）", False,
            "列表含本次上传", "前置步骤失败，未执行", "—")
        add("C7", "正常任务", "页面数据源（/api/v1/latest）显示本次上传", False,
            "upload.id=本次上传", "前置步骤失败，未执行", "—")

    # ------------------------------------------------------------------
    # D. 异常恢复：注入断网 → 本地已存（脚本 outbox）→ 恢复 → 补传
    # ------------------------------------------------------------------
    recovery = {}
    report["artifacts"]["recovery"] = recovery
    ts_orig_ms = int((time.time() - age_s) * 1000)
    bk_msg = "acc-%d-bk" % now_ms
    bk_payload = {
        "device_id": device, "source": "qma6100p", "unit": "m/s^2",
        "ts_ms": ts_orig_ms, "msg_id": bk_msg, "trigger": "manual",
        "samples": _samples(6, 50),
    }
    recovery.update({"msg_id": bk_msg, "orig_ts_ms": ts_orig_ms,
                     "orig_time_str": fmt_ms(ts_orig_ms), "age_s": age_s,
                     "source": "script_simulated_outbox"})

    st, inj, hdrs, _ = json_req(
        base + "/api/v1/sync/inject", "POST",
        {"device_id": device, "mode": "offline", "duration_s": 90,
         "reason": "e2e_acceptance 第18周异常恢复"}, token)
    inj_obj = (inj.get("injection") or {}) if isinstance(inj, dict) else {}
    ok_d1 = (st in (200, 201) and inj.get("affects_gate") is True
             and inj_obj.get("mode") == "offline")
    recovery.update({"inject_http": st, "inject_id": inj_obj.get("id"),
                     "inject_mode": inj_obj.get("mode"),
                     "inject_affects_gate": inj.get("affects_gate")})
    add("D1", "异常恢复", "注入断网（真闸门 offline）", ok_d1,
        "HTTP 201, mode=offline, affects_gate=true",
        "HTTP %s id=%s mode=%s affects_gate=%s%s"
        % (st, inj_obj.get("id"), inj_obj.get("mode"),
           inj.get("affects_gate"),
           "" if st in (200, 201) else " error=%s" % (inj.get("error"))),
        "POST /api/v1/sync/inject（服务端故障注入，source=injected）")

    if ok_d1:
        st, sst, _, _ = json_req(
            base + "/api/v1/sync/status?" + urllib.parse.urlencode(
                {"device_id": device, "limit": 20}), token=token)
        link = sst.get("link") or {}
        ok_d2 = (st == 200 and link.get("source") == "injected"
                 and link.get("state") == "offline")
        recovery["sync_status_injected"] = {
            "http": st, "state": link.get("state"), "source": link.get("source")}
        add("D2", "异常恢复", "同步状态标明「注入离线」", ok_d2,
            "link.state=offline, link.source=injected（据此判断，不冒充现场观测）",
            "HTTP %s state=%s source=%s state_cn=%s"
            % (st, link.get("state"), link.get("source"), link.get("state_cn")),
            "GET /api/v1/sync/status?device_id=…")

        st, blocked, hdrs, raw = json_req(
            base + "/api/v1/upload", "POST", bk_payload, token)
        fault = header_ci(hdrs, "X-Injected-Fault")
        ok_d3 = (st == 503 and fault == "offline"
                 and blocked.get("code") == "INJECTED_OFFLINE")
        recovery["blocked"] = {
            "http": st, "x_injected_fault": fault,
            "code": blocked.get("code"), "source": blocked.get("source")}
        add("D3", "异常恢复", "断网期间上传被闸门拒绝", ok_d3,
            "HTTP 503, X-Injected-Fault=offline, code=INJECTED_OFFLINE",
            "HTTP %s X-Injected-Fault=%s code=%s source=%s"
            % (st, fault, blocked.get("code"), blocked.get("source")),
            "POST /api/v1/upload（真闸门拒绝）")

        st, tr0, _, _ = json_req(
            base + "/api/v1/trace?" + urllib.parse.urlencode({"q": bk_msg}),
            token=token)
        not_stored = st == 200 and tr0.get("count") == 0
        recovery["trace_while_offline"] = {
            "http": st, "count": tr0.get("count")}
        add("D4", "异常恢复", "断网期间未入库；脚本暂存模拟 outbox（本地已存）",
            not_stored and ok_d3,
            "trace 按 msg_id 命中 0 行（数据只在脚本内存暂存）",
            "trace HTTP %s count=%s；暂存于脚本内存 msg_id=%s ts_ms=%s"
            "（source=script_simulated_outbox，非板端 SPIFFS/SD 实测）"
            % (st, tr0.get("count"), bk_msg, ts_orig_ms),
            "GET /api/v1/trace?q=… + 脚本内存 outbox（模拟）")

        st, clr, _, _ = json_req(
            base + "/api/v1/sync/inject/" + urllib.parse.quote(device),
            "DELETE", token=token)
        ok_d5 = st == 200 and int(clr.get("cleared") or 0) >= 1
        recovery["cleared"] = {"http": st, "cleared": clr.get("cleared"),
                               "cleared_at_str": clr.get("cleared_at_str")}
        add("D5", "异常恢复", "清除注入（链路恢复）", ok_d5,
            "HTTP 200, cleared>=1",
            "HTTP %s cleared=%s at=%s"
            % (st, clr.get("cleared"), clr.get("cleared_at_str")),
            "DELETE /api/v1/sync/inject/{device_id}")

        if ok_d5:
            st, bk, _, _ = json_req(base + "/api/v1/upload", "POST", bk_payload,
                                    token)
            bk_id = bk.get("upload_id")
            ok_d6 = (st == 201 and bool(bk_id) and bk.get("idempotent") is False
                     and bk.get("msg_id") == bk_msg
                     and bk.get("late") is False)
            recovery.update({"backfill_http": st, "upload_id": bk_id,
                             "backfill_msg_id": bk.get("msg_id"),
                             "backfill_idempotent": bk.get("idempotent"),
                             "backfill_late": bk.get("late")})
            add("D6", "异常恢复", "恢复后同一 msg_id 原观测时间补传", ok_d6,
                "HTTP 201, idempotent=false, late=false, msg_id=%s" % bk_msg,
                "HTTP %s upload_id=%s msg_id=%s idempotent=%s late=%s"
                % (st, bk_id, bk.get("msg_id"), bk.get("idempotent"),
                   bk.get("late")),
                "POST /api/v1/upload（script_simulated_outbox 重发）")

            if bk_id is not None:
                st, det, _, _ = json_req(
                    base + "/api/v1/uploads/%s" % bk_id, token=token)
                du = det.get("upload") or {}
                origin_at = du.get("origin_at")
                received_at = du.get("received_at")
                backfill_s = du.get("backfill_s")
                d_orig = (abs(float(origin_at) - ts_orig_ms / 1000.0)
                          if origin_at is not None else None)
                d_wait = (abs(float(backfill_s) - age_s)
                          if backfill_s is not None else None)
                now_after = time.time()
                d_recv = (abs(float(received_at) - now_after)
                          if received_at is not None else None)
                ok_d7 = (
                    st == 200
                    and du.get("time_basis") == "device"
                    and du.get("backfilled") is True
                    and d_orig is not None and d_orig <= 1.5
                    and d_wait is not None and d_wait <= 4.0
                    and d_recv is not None and d_recv <= 10.0
                )
                recovery["backfill_meta"] = {
                    "http": st,
                    "origin_at": origin_at,
                    "origin_at_str": du.get("origin_at_str") or fmt_time(origin_at),
                    "received_at": received_at,
                    "received_at_str": (du.get("received_at_str")
                                        or fmt_time(received_at)),
                    "backfill_s": backfill_s,
                    "backfilled": du.get("backfilled"),
                    "time_basis": du.get("time_basis"),
                    "orig_ts_ms": ts_orig_ms,
                    "orig_time_str": fmt_ms(ts_orig_ms),
                }
                add("D7", "异常恢复", "原观测时间 / 补传时间 / 延迟正确", ok_d7,
                    "time_basis=device, backfilled=true, origin_at≈%s（%.0f s 前）, "
                    "received_at≈补传时刻, backfill_s≈%d s"
                    % (fmt_ms(ts_orig_ms), age_s, age_s),
                    "HTTP %s origin_at=%s(%s) received_at=%s(%s) "
                    "backfill_s=%s backfilled=%s time_basis=%s"
                    % (st, origin_at, fmt_ms(ts_orig_ms), received_at,
                       fmt_time(received_at), backfill_s,
                       du.get("backfilled"), du.get("time_basis")),
                    "GET /api/v1/uploads/{id} · 补传元数据")

                st, dup, _, _ = json_req(
                    base + "/api/v1/upload", "POST", bk_payload, token)
                ok_d8a = (st == 200 and dup.get("idempotent") is True
                          and dup.get("upload_id") == bk_id)
                st_t, tr, _, _ = json_req(
                    base + "/api/v1/trace?" + urllib.parse.urlencode(
                        {"q": bk_msg}), token=token)
                tables = sorted({m.get("_table") for m in
                                 (tr.get("matches") or [])})
                ok_d8b = (st_t == 200 and tr.get("count") == 1
                          and tables == ["uploads"])
                recovery["replay"] = {
                    "http": st, "idempotent": dup.get("idempotent"),
                    "upload_id": dup.get("upload_id"),
                    "trace_http": st_t, "trace_count": tr.get("count"),
                    "trace_tables": tables}
                add("D8", "异常恢复", "同 msg_id 重发幂等且只存一行",
                    ok_d8a and ok_d8b,
                    "重发 HTTP 200 idempotent=true 同 upload_id；"
                    "trace 按 msg_id 恰好 1 行（uploads）",
                    "重发 HTTP %s idempotent=%s upload_id=%s；"
                    "trace HTTP %s count=%s tables=%s"
                    % (st, dup.get("idempotent"), dup.get("upload_id"),
                       st_t, tr.get("count"), tables),
                    "POST /api/v1/upload + GET /api/v1/trace?q=…")

                st, sst2, _, _ = json_req(
                    base + "/api/v1/sync/status?" + urllib.parse.urlencode(
                        {"device_id": device, "limit": 30}), token=token)
                msgs = sst2.get("messages") or []
                mhit = [m for m in msgs if m.get("msg_id") == bk_msg]
                mm = mhit[0] if mhit else {}
                link2 = sst2.get("link") or {}
                ok_d9 = (st == 200 and len(mhit) == 1
                         and mm.get("state") == "backfilled"
                         and mm.get("backfilled") is True
                         and mm.get("time_basis") == "device"
                         and mm.get("id") == bk_id)
                ok_d10 = (st == 200 and sst2.get("injection") is None
                          and link2.get("source") != "injected")
                recovery["sync_status_after"] = {
                    "http": st,
                    "message_found": len(mhit),
                    "message_state": mm.get("state"),
                    "message_state_cn": mm.get("state_cn"),
                    "message_backfilled": mm.get("backfilled"),
                    "message_time_basis": mm.get("time_basis"),
                    "link_state": link2.get("state"),
                    "link_source": link2.get("source"),
                    "injection_cleared": sst2.get("injection") is None,
                }
                add("D9", "异常恢复", "消息流水标记「补传」", ok_d9,
                    "流水含 msg_id=%s 恰好 1 条，state=backfilled(补传)，"
                    "time_basis=device，id=%s" % (bk_msg, bk_id),
                    "HTTP %s 命中=%d state=%s(%s) backfilled=%s time_basis=%s id=%s"
                    % (st, len(mhit), mm.get("state"), mm.get("state_cn"),
                       mm.get("backfilled"), mm.get("time_basis"), mm.get("id")),
                    "GET /api/v1/sync/status?device_id=… · messages")
                add("D10", "异常恢复", "恢复后不再显示注入离线（无报告不伪称在线）",
                    ok_d10,
                    "injection=null 且 link.source≠injected（本脚本未发同步报告，"
                    "link.state 保持 unknown/none 也符合「没有消息不当作在线」）",
                    "HTTP %s injection=%s link.state=%s link.source=%s"
                    % (st,
                       "null" if sst2.get("injection") is None else "存在",
                       link2.get("state"), link2.get("source")),
                    "GET /api/v1/sync/status?device_id=… · injection/link")
            else:
                for cid, nm in (("D7", "原观测时间 / 补传时间 / 延迟正确"),
                                ("D8", "同 msg_id 重发幂等且只存一行"),
                                ("D9", "消息流水标记「补传」"),
                                ("D10", "恢复后不再显示注入离线（无报告不伪称在线）")):
                    add(cid, "异常恢复", nm, False, "—",
                        "补传未入库，未执行", "—")
        else:
            for cid, nm in (("D6", "恢复后同一 msg_id 原观测时间补传"),
                            ("D7", "原观测时间 / 补传时间 / 延迟正确"),
                            ("D8", "同 msg_id 重发幂等且只存一行"),
                            ("D9", "消息流水标记「补传」"),
                            ("D10", "恢复后不再显示注入离线（无报告不伪称在线）")):
                add(cid, "异常恢复", nm, False, "—",
                    "清除注入失败，未执行", "—")
    else:
        for cid, nm in (("D2", "同步状态标明「注入离线」"),
                        ("D3", "断网期间上传被闸门拒绝"),
                        ("D4", "断网期间未入库；脚本暂存模拟 outbox（本地已存）"),
                        ("D5", "清除注入（链路恢复）"),
                        ("D6", "恢复后同一 msg_id 原观测时间补传"),
                        ("D7", "原观测时间 / 补传时间 / 延迟正确"),
                        ("D8", "同 msg_id 重发幂等且只存一行"),
                        ("D9", "消息流水标记「补传」"),
                        ("D10", "恢复后不再显示注入离线（无报告不伪称在线）")):
            add(cid, "异常恢复", nm, False, "—",
                "注入失败（HTTP %s %s），未执行；开启鉴权时需提供具备操作权限的 token"
                % (st, inj.get("error")), "—")

    report["finished_at"] = time.time()
    report["ok"] = all(c["result"] != "FAIL" for c in report["checks"])
    return report


def _md_cell(value, limit=220):
    s = "" if value is None else str(value)
    s = s.replace("\r", " ").replace("\n", " ").replace("|", "\\|")
    if len(s) > limit:
        s = s[:limit - 1] + "…"
    return s


def render_markdown(report):
    checks = report["checks"]
    n_pass = sum(1 for c in checks if c["result"] == "PASS")
    n_fail = sum(1 for c in checks if c["result"] == "FAIL")
    n_info = sum(1 for c in checks if c["result"] == "INFO")
    lines = []
    lines.append("# 第 18 周验收运行记录（%s）" % report["label"])
    lines.append("")
    lines.append("> 由 `server/e2e_acceptance.py` 自动生成；数据来源如实标注，"
                 "**本记录不冒充真机实测**（见第 1 节）。")
    lines.append("")
    lines.append("| 项 | 值 |")
    lines.append("|---|---|")
    lines.append("| 运行时间 | %s ～ %s |"
                 % (fmt_time(report["started_at"]),
                    fmt_time(report["finished_at"])))
    lines.append("| 服务端 | `%s` |" % report["base"])
    lines.append("| 设备 ID | `%s` |" % report["device_id"])
    lines.append("| 验收标签 | `%s` |" % report["label"])
    lines.append("| 结果 | **%s**（%d 通过 / %d 失败 / %d 说明） |"
                 % ("PASS" if report["ok"] else "FAIL", n_pass, n_fail, n_info))
    lines.append("| 复现命令 | `%s` |" % _md_cell(report.get("command"), 400))
    lines.append("")
    lines.append("## 1. 数据来源声明")
    lines.append("")
    lines.append("| 环节 | 口径（source） | 说明 |")
    lines.append("|---|---|---|")
    for ds in report["data_sources"]:
        lines.append("| %s | `%s` | %s |"
                     % (ds["part"], ds["source"], ds["note"]))
    lines.append("")
    lines.append("## 2. 版本、运行位置与页面")
    lines.append("")
    lines.append("| 编号 | 核对项 | 期望 | 实际 | 来源 | 结果 |")
    lines.append("|---|---|---|---|---|---|")
    for c in checks:
        if c["section"] in ("版本", "运行位置", "页面"):
            lines.append("| %s | %s | %s | %s | %s | %s |"
                         % (c["id"], _md_cell(c["name"]), _md_cell(c["expected"]),
                            _md_cell(c["actual"], 300), _md_cell(c["source"]),
                            c["result"]))
    lines.append("")
    art = report.get("artifacts") or {}
    v = art.get("versions") or {}
    rt = art.get("runtime") or {}
    if v:
        lines.append("**版本快照**：server_version=`%s` · firmware_expected=`%s` · "
                     "rule_context=`%s` · rule_sync_policy=`%s` · model=`%s`"
                     % (v.get("server_version"), v.get("firmware_expected_version"),
                        (v.get("rule_versions") or {}).get("context"),
                        (v.get("rule_versions") or {}).get("sync_policy"),
                        v.get("model")))
        lines.append("")
        lines.append("| 资源 | 字节 | SHA-256 |")
        lines.append("|---|---|---|")
        for a in (v.get("model_files") or []) + (v.get("page_assets") or []):
            lines.append("| `%s` | %s | `%s` |"
                         % (a.get("path"), a.get("bytes"), a.get("sha256")))
        lines.append("")
    if rt:
        lines.append("**运行位置快照**：`runtime_location=%s`（%s） · "
                     "`target_device_inference=%s` · `acceptance_note=「%s」` · "
                     "vision backend=%s model=%s · voice ok=%s engine=%s · /ui/ HTTP %s（%s B）"
                     % (rt.get("runtime_location"), rt.get("runtime_location_cn"),
                        rt.get("target_device_inference"), rt.get("acceptance_note"),
                        rt.get("vision_backend"), rt.get("vision_model_version"),
                        rt.get("voice_ok"), rt.get("voice_engine"),
                        rt.get("ui_http"), rt.get("ui_bytes")))
        lines.append("")

    nt = art.get("normal_task") or {}
    lines.append("## 3. 正常任务（任务→上传→页面显示）")
    lines.append("")
    if nt:
        lines.append("| 项 | 值 |")
        lines.append("|---|---|")
        lines.append("| request_id | `%s` |" % nt.get("request_id"))
        lines.append("| 任务流水 | POST /tasks HTTP %s（%s，duplicate=%s） → "
                     "next HTTP %s found=%s → ack HTTP %s → 终态 `%s` |"
                     % (nt.get("create_http"), nt.get("create_status"),
                        nt.get("create_duplicate"), nt.get("next_http"),
                        nt.get("next_found"), nt.get("ack_http"),
                        nt.get("task_final_status")))
        lines.append("| upload_id / msg_id | `%s` / `%s` |"
                     % (nt.get("upload_id"), nt.get("upload_msg_id")))
        lines.append("| 上传回执 | HTTP %s sample_count=%s idempotent=%s late=%s |"
                     % (nt.get("upload_http"), nt.get("upload_sample_count"),
                        nt.get("upload_idempotent"), nt.get("upload_late")))
        lines.append("| 页面数据源 | /api/v1/latest HTTP %s upload.id=`%s`；"
                     "/ui/ 可达（B3）；未驱动浏览器 |"
                     % (nt.get("latest_http"), nt.get("latest_upload_id")))
        lines.append("| 运行前清理的未终态残留任务 | %s |"
                     % (json.dumps(nt.get("preexisting_tasks_cleaned") or [],
                                   ensure_ascii=False)))
        lines.append("")
    lines.append("| 编号 | 核对项 | 期望 | 实际 | 来源 | 结果 |")
    lines.append("|---|---|---|---|---|---|")
    for c in checks:
        if c["section"] == "正常任务":
            lines.append("| %s | %s | %s | %s | %s | %s |"
                         % (c["id"], _md_cell(c["name"]), _md_cell(c["expected"]),
                            _md_cell(c["actual"], 300), _md_cell(c["source"]),
                            c["result"]))
    lines.append("")

    rc = art.get("recovery") or {}
    lines.append("## 4. 异常恢复（注入断网→本地已存→恢复→补传→原观测/补传时间）")
    lines.append("")
    if rc:
        bm = rc.get("backfill_meta") or {}
        bl = rc.get("blocked") or {}
        rp = rc.get("replay") or {}
        lines.append("| 项 | 值 |")
        lines.append("|---|---|")
        lines.append("| msg_id（重发不变） | `%s` |" % rc.get("msg_id"))
        lines.append("| 原观测时间 | `ts_ms=%s`（%s，%s s 前） |"
                     % (rc.get("orig_ts_ms"), rc.get("orig_time_str"),
                        rc.get("age_s")))
        lines.append("| 注入断网 | HTTP %s · injection#%s mode=%s affects_gate=%s"
                     "（source=injected，服务端故障注入） |"
                     % (rc.get("inject_http"), rc.get("inject_id"),
                        rc.get("inject_mode"), rc.get("inject_affects_gate")))
        lines.append("| 断网期间被拒 | HTTP %s · X-Injected-Fault=%s · code=%s · "
                     "service source=%s；trace 命中 %s 行（未入库） |"
                     % (bl.get("http"), bl.get("x_injected_fault"),
                        bl.get("code"), bl.get("source"),
                        (rc.get("trace_while_offline") or {}).get("count")))
        lines.append("| 本地已存（模拟） | 脚本内存持有 msg_id/ts_ms（`script_simulated_outbox`，"
                     "非板端 SPIFFS/SD 实测） |")
        lines.append("| 清除注入 | %s |"
                     % json.dumps(rc.get("cleared"), ensure_ascii=False))
        lines.append("| 补传回执 | HTTP %s upload_id=`%s` idempotent=%s late=%s |"
                     % (rc.get("backfill_http"), rc.get("upload_id"),
                        rc.get("backfill_idempotent"), rc.get("backfill_late")))
        lines.append("| 补传元数据 | origin_at=`%s`（%s） · received_at=`%s`（%s） · "
                     "backfill_s=`%s` · backfilled=`%s` · time_basis=`%s` |"
                     % (bm.get("origin_at"), bm.get("origin_at_str"),
                        bm.get("received_at"), bm.get("received_at_str"),
                        bm.get("backfill_s"), bm.get("backfilled"),
                        bm.get("time_basis")))
        lines.append("| 同 msg_id 重发 | HTTP %s idempotent=%s 同 upload_id=%s；"
                     "trace HTTP %s count=%s tables=%s |"
                     % (rp.get("http"), rp.get("idempotent"),
                        rp.get("upload_id"), rp.get("trace_http"),
                        rp.get("trace_count"), rp.get("trace_tables")))
        lines.append("| 恢复后同步状态 | %s |"
                     % json.dumps(rc.get("sync_status_after"),
                                  ensure_ascii=False))
        lines.append("")
    lines.append("| 编号 | 核对项 | 期望 | 实际 | 来源 | 结果 |")
    lines.append("|---|---|---|---|---|---|")
    for c in checks:
        if c["section"] == "异常恢复":
            lines.append("| %s | %s | %s | %s | %s | %s |"
                         % (c["id"], _md_cell(c["name"]), _md_cell(c["expected"]),
                            _md_cell(c["actual"], 300), _md_cell(c["source"]),
                            c["result"]))
    lines.append("")
    lines.append("## 5. 未完成 / 真机待补（如实声明）")
    lines.append("")
    lines.append("- **非真机实测**：本记录由脚本经 HTTP 模拟板端（`script_simulated_device_http`）"
                 "生成，未操作 ESP32-S3-EYE 的实体按键、LCD、板端 outbox（SPIFFS/SD）与物理网线。")
    lines.append("- **真机现场验收步骤**：烧录 `week18-rc1` 固件 → 板子上电联网 → 按键/"
                 "页面下发采集任务 → 上传并在 `/ui/` 页面看到本次数据；"
                 "注入 `offline`（或拔网线）→ 板端 LCD 显示 `NET:--`/`OUT:N` 且日志入队 → "
                 "清除注入/恢复网络 → 日志 `[outbox] flush … -> OK` 与 `[sync] report event=flush` → "
                 "页面消息流水标「补传」且原观测时间/补传时间正确。详见 `docs/acceptance_week18/README.md`。")
    lines.append("- **运行位置**：推理运行在近端边缘主机（电脑），如实保留"
                 "「近端边缘验证，目标设备验收待补」，不以近端推理冒充端侧推理验收。")
    lines.append("- **4G 双链路**：未实现，不宣称通过（`switching_notice` 仅为展示提示）。")
    lines.append("- **页面渲染**：本脚本只核对 `/ui/` 可达与页面数据源接口；"
                 "DOM 级渲染见 `python server/e2e_ui_check.py`（无头浏览器 293 项）。")
    lines.append("")
    lines.append("## 6. 复现命令")
    lines.append("")
    lines.append("```bash")
    lines.append("# 服务端已启动（python server/main.py 或本机参考环境）")
    lines.append(report.get("command") or "python server/e2e_acceptance.py")
    lines.append("```")
    lines.append("")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="第 18 周验收：正常任务 + 异常恢复 + 版本/运行位置/数据来源核对")
    ap.add_argument("--base", default=DEFAULT_BASE)
    ap.add_argument("--device", default=DEFAULT_DEVICE)
    ap.add_argument("--token", default=None,
                    help="SENSOR_TOKEN（服务端开启鉴权时用于板端接口；注入需操作权限）")
    ap.add_argument("--basic", default=None, metavar="USER:PASS",
                    help="HTTP Basic 认证（学校 VPS 的 nginx 挂在全部路径上，"
                         "base 形如 https://host/groups/<账号>）")
    ap.add_argument("--label", default=DEFAULT_LABEL,
                    help="验收标签，用于运行记录文件名（如 site_run）")
    ap.add_argument("--age", type=int, default=40,
                    help="恢复时消息的原观测时间距今秒数（默认 40，>15 会标 backfilled）")
    ap.add_argument("--out-dir", default=DEFAULT_OUT_DIR,
                    help="运行记录输出目录（默认 docs/acceptance_week18）")
    ap.add_argument("--no-write", action="store_true", help="不写运行记录文件")
    ap.add_argument("--json", action="store_true", help="向 stdout 输出 JSON 报告")
    args = ap.parse_args(argv)

    label = re.sub(r"[^A-Za-z0-9_-]", "_", args.label or DEFAULT_LABEL)
    age_s = max(20, int(args.age))   # <15 不会标补传；<20 时间抖动可能跨阈值
    global _BASIC_AUTH
    _BASIC_AUTH = (args.basic or "").strip() or None
    command = "python server/e2e_acceptance.py " + " ".join(
        a for a in (argv if argv is not None else sys.argv[1:])
        if a not in (args.token or "", args.basic or ""))

    log("=" * 72)
    log("第 18 周验收：正常任务 + 异常恢复（脚本模拟板端 HTTP，非真机实测）")
    log("服务端：%s  设备：%s  标签：%s" % (args.base, args.device, label))
    log("=" * 72)
    report = run(args.base, args.device, args.token, age_s, label, command)

    run_file = None
    if not args.no_write:
        out_dir = args.out_dir
        try:
            os.makedirs(out_dir, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            run_file = os.path.join(out_dir, "run_%s_%s.md" % (label, stamp))
            with open(run_file, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(render_markdown(report))
        except OSError as e:
            log("[WARN] 运行记录写入失败：%s" % e)
            run_file = None
    report["run_file"] = run_file

    checks = report["checks"]
    n_pass = sum(1 for c in checks if c["result"] == "PASS")
    n_fail = sum(1 for c in checks if c["result"] == "FAIL")
    n_info = sum(1 for c in checks if c["result"] == "INFO")
    if args.json:
        log(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        log("-" * 72)
        log("结果：%s（%d 通过 / %d 失败 / %d 说明）"
            % ("PASS" if report["ok"] else "FAIL", n_pass, n_fail, n_info))
        if run_file:
            log("运行记录：%s" % run_file)
        log("数据来源：正常任务=script_simulated_device_http；断网=server_injected；"
            "本地已存/补传=script_simulated_outbox；非真机实测")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
