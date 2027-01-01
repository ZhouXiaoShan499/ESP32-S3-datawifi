# -*- coding: utf-8 -*-
"""
Web 界面端到端自检（可选，需要本机已安装 Edge 或 Chrome 的无头模式）。

流程：临时库 + 真实 uvicorn 服务 → 通过 HTTP 造出 periodic / manual 两类数据 →
无头浏览器打开 /ui/?autocapture=1&samples=250&rate=50 → dump DOM → 断言页面 JS 真的执行到底：
  * 轮询填好了设备下拉与数据卡片（trigger / request_id / 波形点数）
  * 三维视图完成绘制（#sceneInfo 被 JS 写入了 |a|）
  * 参数表单带板端上限（样本数 ≤600、采样率 ≤100 Hz），且页面建出的任务真的带着表单里的参数
  * 任务卡片渲染了 upload_id 与 dispatched_at/acked_at/completed_at，任务历史表按倒序列出任务
  * 「手动 vs 周期」对照区两个来源各一行（走 /api/v1/latest?trigger=manual|periodic）
  * 任务被下发但迟迟没有 acked_at 时，页面给出「未收到设备回执」提示（第二次 dump）；
    板端回执后提示消失、acked_at 有值、状态文本含 acked（第三次 dump）
  * 周期上报控制：「暂停周期」按钮代码路径（/ui/?autopause=1&pause=90）建出 kind=pause 任务、
    控制卡片/任务卡片/历史表按控制任务渲染；模拟板端领取并 POST /applied 后，
    控制卡片转为「停止中」+ 倒计时 + request_id 可追溯；「恢复周期」（?autoresume=1）
    再把它恢复成「上报中」（第四/五/六次 dump）
  * 实时拍照：「拍一张照片」按钮代码路径（/ui/?autophoto=1）建出 kind=camera 任务 →
    模拟板端领取并 POST /api/v1/photos 上传一帧 JPEG → 任务 completed 且详情带 photo、
    画廊出现缩略图/尺寸/删除按钮、任务卡片显示关联照片；DELETE 后画廊回到空态、计数归零
    （第七/八/九次 dump）
  * 视觉推理：「视觉」tab 深链直达（/ui/#tab=vision）能渲染汇总条、四类样例按钮、
    模型/后端信息行，并把那条照片列进结果表（第十次 dump）
  * 主动询问：同一 tab 里的询问卡片渲染待处理的 vision_blocked 询问（策略行给出冷却/
    有效期、结果表多出「询问」列），Web 确认后服务端下发 camera 重拍任务、卡片转终态
    但保留记录（第十一/十二次 dump）

  * 数据采集历史（第 12/13 次 dump）：#tab=history 列出 uploads 表每一批（批号 / 点数 /
    触发方式 / request_id / 来源），?upload=<批号> 深链展开该批的全部原始样本 + 波形 +
    CSV 导出按钮

  * 语音助手（第 14/15 次 dump）：#tab=voice 可从分区按钮直达，页面同时提供文字输入、
    开始/停止录音、停止任务、停止播报、清空重输与 request_id 时序日志；
    ?autovoice=1 走一次真实文字→Agent→结果气泡/耗时日志链路（不伪造麦克风）。

  * 多源状态（第 10 周，独立一次 dump）：用 HTTP 模拟固件 obs_report_task 上报
    network(ok) / clock(失败) 两条观测 → #tab=sources 渲染六源四态卡片（每卡带
    data-source/data-state）、四态计数、失败归因文案与板端观测流水表；
    同时断言 /api/v1/devices 字段集合没变（800ms 轮询接口不能被拖重）。

  * 交互上下文（第 11 周，第 22 次 dump）：再造「刚入库照片 vs 板端报摄像头失败」
    与「板端报未对时 vs 上传带可信 epoch」两条真冲突 → #tab=context 渲染三层对照表
    （每源一行，带原始证据 ID / 派生四态 / 交互决策 / 时间窗 / 规则号）、已知事实、
    待确认追问、冲突与豁免四块列表，以及冲突样例留档表；顺带断言重复读取不会把
    同一条冲突重复留档，且 /api/v1/devices 字段集合依旧没变。

  * 主动提醒与用户纠错（第 12 周，第 22 次 dump）：显式改偏好写出第 1 版 →
    四条待回应提醒各走一种反馈（纠正 / 稍后 / 忽略 / 确认）→ 断言各自的后续影响
    （类型静默 / 全局稍后且不收口 / 冷却翻倍 / 下发重拍且偏好不变）→ 恢复默认 →
    回退到第 1 版（写新版本、历史一行不删）→ 前后等长窗口对照与多源增量表；
    页面侧断言偏好条、四个动作按钮、版本 diff 表、反馈流水表与两张对照表。

  * 离线与补传（第 14 周，最后四次 dump）：msg_id 幂等重发 → 旧时刻消息标补传 →
    同步报告 → #tab=sync 渲染（链路依据 / 队列水位 / 消息流水 / 策略分开列 /
    注入模式下拉）→ offline 真闸门真拒绝（503 + X-Injected-Fault）→ 清除后同
    msg_id 补传成功 → switching_notice 仅展示注入（不拦请求、不冒充 4G 切换、
    顶掉旧注入）→ 清除；并断言 /api/v1/devices 字段集合不变。

运行：python server/e2e_ui_check.py
  未找到浏览器时打印 [SKIP] 并以 0 退出；可用 EDGE_PATH 指定浏览器可执行文件。
"""

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

# 输出固定 UTF-8：中文 Windows 下控制台/重定向默认 cp936，遇到 m/s² 会编码失败
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

_HERE = os.path.dirname(os.path.abspath(__file__))
_DB = os.path.join(_HERE, "data", "e2e_ui.db")
# 连 WAL 副产品一起删：只删主库会留下上一轮的 -wal/-shm，
# 新库 + 旧 WAL 的组合在 Windows 上会被 SQLite 当成只读视图
# （表现为 GET /events 的惰性过期写入报 "attempt to write a readonly database"）。
for _suffix in ("", "-wal", "-shm", "-journal"):
    try:
        os.remove(_DB + _suffix)
    except OSError:
        pass
# 照片也写到临时目录（默认是 server/photos，正式目录不该被自检脚本写入）
_PHOTOS = os.path.join(_HERE, "data", "e2e_ui_photos")
if os.path.isdir(_PHOTOS):
    shutil.rmtree(_PHOTOS, ignore_errors=True)
os.environ["SENSOR_DB"] = _DB
os.environ["SENSOR_PHOTO_DIR"] = _PHOTOS
os.environ["SENSOR_HOST"] = "127.0.0.1"
os.environ["SENSOR_PORT"] = "8012"

sys.path.insert(0, _HERE)

BASE = "http://127.0.0.1:8012"
DEV = "esp32s3-eye-ui"
PROFILE = os.path.join(os.environ.get("TEMP", "."), "edge-e2e-ui-check")
# profile 里上一轮的 HTTP 启发式缓存会在新鲜度窗口内直接喂旧 app.js（连复验都不发），
# no-store 只约束新响应、管不到已缓存副本。启动时清一次缓存，保证本轮 DOM 出自本轮静态资源。
for _sub in ("Default/Cache", "Default/Code Cache", "Default/GPUCache"):
    shutil.rmtree(os.path.join(PROFILE, *_sub.split("/")), ignore_errors=True)

PASSED = []


def find_browser():
    """返回可用的浏览器可执行文件；找不到返回 None（调用方 SKIP）。"""
    for key in ("EDGE_PATH", "CHROME_PATH"):
        path = os.environ.get(key)
        if path and os.path.exists(path):
            return path
    for path in (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ):
        if os.path.exists(path):
            return path
    return None


def check(name, cond, detail=""):
    if not cond:
        raise AssertionError("[FAIL] %s %s" % (name, detail))
    PASSED.append(name)
    print("[PASS] %s %s" % (name, detail))


def post_json(path, body):
    """POST JSON 并解析响应；4xx/5xx 也解析 body，便于断言错误码（同 delete_json）。"""
    req = urllib.request.Request(
        BASE + path, data=json.dumps(body).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def get_json(path):
    """GET 并解析 JSON；4xx/5xx 也解析 body，便于断言错误码。"""
    try:
        with urllib.request.urlopen(BASE + path, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def post_jpeg(path, data):
    """POST 原始字节：/api/v1/photos 的 body 就是 JPEG 本身（不是 JSON）。"""
    req = urllib.request.Request(BASE + path, data=data, method="POST",
                                 headers={"Content-Type": "image/jpeg"})
    # 与板端 PHOTO_HTTP_TIMEOUT_MS 同档：首张照片含 TorchScript 冷加载（实测 ~4 s，
    # 慢机器/杀毒扫描时更久），5 s 会把冷启动误判成上传失败。
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def delete_json(path):
    """DELETE 并解析 JSON（404 也解析 body，便于断言错误码）。"""
    req = urllib.request.Request(BASE + path, method="DELETE")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def jpeg_bytes(n, marker=0x66):
    """最小合法 JPEG：SOI + APP0 + n 字节负载 + EOI（服务端只校验 SOI）。"""
    return b"\xff\xd8\xff\xe0" + bytes([marker]) * n + b"\xff\xd9"


def make_samples(n):
    return [{"i": i, "t_ms": i * 10, "ax": 0.01 * i,
             "ay": -0.1 * i, "az": 9.8 + 0.05 * i} for i in range(n)]


def seed():
    """用真实 HTTP 造数据：一批周期上报 + 一次完整的按需采集任务。"""
    ts = int(time.time() * 1000)

    st, body = post_json("/api/v1/upload", {
        "device_id": DEV, "source": "qma6100p", "unit": "m/s^2", "ts_ms": ts,
        "samples": make_samples(3)})
    check("seed periodic upload",
          st == 201 and body["trigger"] == "periodic"
          and body["request_id"] is None, str(body)[:120])

    st, body = post_json("/api/v1/tasks", {"device_id": DEV, "sample_count": 5})
    check("seed task create", st == 201 and body["task"]["status"] == "submitted",
          str(body)[:120])
    rid = body["task"]["request_id"]

    st, body = get_json("/api/v1/tasks/next?device_id=" + DEV)
    check("seed task claim",
          body.get("found") is True and body["task"]["request_id"] == rid,
          str(body)[:120])

    st, _ = post_json("/api/v1/tasks/%s/ack" % rid, {})
    check("seed task ack", st == 200)

    st, body = post_json("/api/v1/upload", {
        "device_id": DEV, "source": "qma6100p", "unit": "m/s^2", "ts_ms": ts,
        "request_id": rid, "trigger": "manual", "samples": make_samples(5)})
    check("seed manual upload", st == 201 and body["trigger"] == "manual",
          str(body)[:120])

    st, body = get_json("/api/v1/tasks/%s" % rid)
    check("seed task completed",
          body["task"]["status"] == "completed"
          and body["upload"]["request_id"] == rid, str(body)[:120])
    return rid


def wait_server(deadline_s=20):
    end = time.time() + deadline_s
    while time.time() < end:
        try:
            st, _ = get_json("/api/v1/health")
            if st == 200:
                return True
        except Exception:
            time.sleep(0.3)
    return False


def dump_dom(browser, url):
    cmd = [
        browser, "--headless=new", "--disable-gpu", "--no-first-run",
        "--no-default-browser-check", "--user-data-dir=" + PROFILE,
        "--virtual-time-budget=9000", "--dump-dom", url,
    ]
    # Qoder 桌面会话会给子进程注入 __COMPAT_LAYER=DetectorsAppHealth，
    # Edge 158 headless 在该兼容层下静默退出（dump 0 B）。启动前摘掉。
    env = dict(os.environ)
    env.pop("__COMPAT_LAYER", None)
    out = subprocess.run(cmd, capture_output=True, timeout=180, env=env)
    # --dump-dom 输出是 UTF-8；不能用 text=True（Windows 默认 GBK 会解码失败）
    return (out.stdout or b"").decode("utf-8", "replace")


def field(dom, elem_id):
    """取出 <span id="x" …>text</span> 里的文本。"""
    m = re.search(r'<span[^>]*id="%s"[^>]*>(.*?)</span>' % elem_id, dom, re.S)
    return m.group(1).strip() if m else ""


def inner_html(dom, elem_id):
    """取出带指定 id 的元素的内层 HTML，**按标签嵌套深度配对**。

    不能用 `<tag id=x>(.*?)</tag>` 那种非贪婪写法：一旦元素内部第一个子节点是
    同名标签（照片卡片里第一个子节点从 <img> 变成 <div class="vision-badge">），
    正则就会在子节点闭合处收尾，把后半个卡片切掉 —— 断言于是看到「没有尺寸信息」，
    明明是页面正常、测试自己看漏了。
    """
    m = re.search(r'<(\w+)[^>]*\bid="%s"[^>]*>' % elem_id, dom)
    if not m:
        return ""
    tag = m.group(1)
    start = m.end()          # 内层内容的起点（固定不动）
    scan = start             # 扫描游标（随每次命中前进）
    depth = 1
    pat = re.compile(r'<(/?)%s\b[^>]*>' % tag, re.I)
    while True:
        mm = pat.search(dom, scan)
        if not mm:
            return dom[start:]
        if mm.group(1):                       # 闭合标签
            depth -= 1
            if depth == 0:
                return dom[start:mm.start()]
        else:
            depth += 1
        scan = mm.end()


def any_text(dom, elem_id):
    """取出任意标签（span / p / td …）且带指定 id 的元素文本。"""
    return inner_html(dom, elem_id).strip()


def elem_class(dom, elem_id):
    """取某个元素的 class 属性（用来判断 5 个分区面板里当前显示的是哪一个）。"""
    m = re.search(r'<[a-z]+[^>]*\bid="%s"[^>]*>' % elem_id, dom)
    if not m:
        return ""
    c = re.search(r'\bclass="([^"]*)"', m.group(0))
    return c.group(1) if c else ""


def tbody_rows(dom, elem_id):
    """返回某个 <tbody id="x"> 内 <tr> 的行数（0 表示表体不存在）。"""
    m = re.search(r'<tbody[^>]*id="%s"[^>]*>(.*?)</tbody>' % elem_id, dom, re.S)
    return m.group(1).count("<tr") if m else 0


def tbody_html(dom, elem_id):
    """返回某个 <tbody id="x"> 的原始 HTML（用于检查单元格里是否出现某个 request_id）。"""
    m = re.search(r'<tbody[^>]*id="%s"[^>]*>(.*?)</tbody>' % elem_id, dom, re.S)
    return m.group(1) if m else ""


def main_run():
    import main           # 先导入 main：它在 import 时读取 SENSOR_DB
    import uvicorn

    browser = find_browser()
    if not browser:
        print("[SKIP] 未找到 Edge/Chrome，跳过浏览器端自检"
              "（可用环境变量 EDGE_PATH 指定浏览器路径）")
        return

    main.init_db()
    config = uvicorn.Config(main.app, host="127.0.0.1", port=8012,
                            log_level="warning")
    server = uvicorn.Server(config)
    threading.Thread(target=server.run, daemon=True).start()
    check("server up", wait_server(), BASE)

    rid_seed = seed()
    # URL 里的 samples/rate 会先覆盖参数表单初值，页面随后就用这组参数建任务（D3 验证）
    dom = dump_dom(browser, BASE + "/ui/?autocapture=1&samples=250&rate=50")
    check("browser returned DOM", len(dom) > 2000, "%d B" % len(dom))

    # 1) 轮询主流程跑完（poll() 的 finally 会写 lastPoll）
    check("poll ran", "最近刷新" in dom, field(dom, "lastPoll"))
    # 2) /api/v1/latest 的 trigger / request_id 被回填
    check("trigger rendered", "manual" in field(dom, "vTrigger"),
          field(dom, "vTrigger"))
    check("request_id rendered", rid_seed in field(dom, "vRequestId"),
          field(dom, "vRequestId"))
    # 3) 设备下拉被填充（/devices 轮询成功）
    check("device select filled", DEV in dom)
    # 4) 波形图有点数（drawChart 执行）
    m = re.search(r'id="chartCount"[^>]*>(\d+)\s*点', dom)
    check("chart drawn", bool(m) and int(m.group(1)) > 0,
          m.group(1) if m else "no match")
    # 5) 三维视图：sceneInit 执行（窗口秒数标签由 JS 写成常量）且向量已算出
    check("scene init ran", bool(re.search(r'id="sceneWin"[^>]*>\s*30\s*<', dom)))
    scene_info = field(dom, "sceneInfo")
    check("scene drew vector", "|a| =" in scene_info and "轨迹" in scene_info,
          scene_info)
    # 6) 页面自身通过「采集一次」按钮代码路径建任务并渲染状态
    status = field(dom, "taskStatus")
    rid_page = field(dom, "taskRid")
    check("page created a task", len(rid_page) == 32 and rid_page != rid_seed,
          "rid=%s" % rid_page)
    check("task status rendered", "状态码" in status, status)
    st, body = get_json("/api/v1/tasks?device_id=%s&limit=5" % DEV)
    rids = [t["request_id"] for t in body["tasks"]]
    check("server has the page-created task",
          body["tasks"][0]["request_id"] == rid_page,
          body["tasks"][0]["status"])
    check("both tasks stored", rid_seed in rids and len(rids) >= 2,
          "count=%s" % body["count"])

    # 7) 汇总接口在真实 HTTP 上一致
    st, health = get_json("/api/v1/health")
    check("health counts tasks", health["total_tasks"] >= 2,
          str(health["tasks_by_status"]))
    st, devices = get_json("/api/v1/devices")
    dev = [d for d in devices["devices"] if d["device_id"] == DEV][0]
    check("devices exposes pending_tasks", dev["pending_tasks"] >= 1, str(dev))
    check("device uploads counted", dev["uploads"] >= 2, str(dev["uploads"]))

    # 8) 参数表单：板端上限写进 DOM，且页面建出的任务真的用了表单里的参数
    check("samples input clamped to board limit",
          bool(re.search(r'id="countInput"[^>]*max="600"[^>]*value="250"', dom)),
          "countInput max=600 value=250")
    check("rate input clamped to board limit",
          bool(re.search(r'id="rateInput"[^>]*max="100"[^>]*value="50"', dom)),
          "rateInput max=100 value=50")
    check("source fixed to board value",
          bool(re.search(r'id="sourceSel".*?qma6100p', dom, re.S)))
    st, body = get_json("/api/v1/tasks?device_id=%s&limit=20" % DEV)
    page_task = [t for t in body["tasks"] if t["request_id"] == rid_page][0]
    check("page task uses form params",
          page_task["sample_count"] == 250 and page_task["sample_rate_hz"] == 50
          and page_task["source"] == "qma6100p",
          "count=%s rate=%s source=%s" % (page_task["sample_count"],
                                          page_task["sample_rate_hz"],
                                          page_task["source"]))

    # 9) 任务卡片：三个状态时间戳与 upload_id 都有渲染（此刻任务还没被板端领取）
    check("task timestamp fields rendered",
          field(dom, "taskDispatched") and field(dom, "taskAcked")
          and field(dom, "taskCompleted"),
          field(dom, "taskDispatched"))
    check("task upload_id placeholder when unfinished",
          "任务未完成" in field(dom, "taskUploadId"), field(dom, "taskUploadId"))

    # 10) 对照区：manual / periodic 各一行，manual 行能追到 seed 的 request_id
    cmp_html = tbody_html(dom, "cmpBody")
    check("compare table has one row per trigger",
          tbody_rows(dom, "cmpBody") == 2 and "manual（按需采集）" in cmp_html
          and "periodic（周期上报）" in cmp_html,
          "rows=%d" % tbody_rows(dom, "cmpBody"))
    check("compare manual row traced to task",
          ("%s…%s" % (rid_seed[:6], rid_seed[-4:])) in cmp_html, rid_seed)

    # 11) 任务历史表：seed 的已完成任务与页面自建任务都在表里（按创建时间倒序）
    hist_html = tbody_html(dom, "taskHistoryBody")
    check("history table has rows", tbody_rows(dom, "taskHistoryBody") >= 2,
          "rows=%d" % tbody_rows(dom, "taskHistoryBody"))
    check("history header counts completed",
          "已完成 1 条" in field(dom, "taskHistoryInfo"),
          field(dom, "taskHistoryInfo"))
    check("history lists page task", rid_page in hist_html and
          ("%s…%s" % (rid_page[:6], rid_page[-4:])) in hist_html, rid_page)
    st, task_detail = get_json("/api/v1/tasks/%s" % rid_seed)
    check("history lists completed upload_id",
          ("><td>%s</td>" % task_detail["upload"]["id"]) in hist_html.replace(" ", ""),
          "upload_id=%s" % task_detail["upload"]["id"])

    # 12) 板端领取却迟迟不回执：第二次 dump 应出现「未收到设备回执」提示（D4）
    st, body = get_json("/api/v1/tasks/next?device_id=" + DEV)
    check("page task claimed for the hint test",
          body.get("found") is True and body["task"]["request_id"] == rid_page,
          str(body)[:120])
    conn = main._connect()
    try:
        conn.execute("UPDATE tasks SET dispatched_at=? WHERE request_id=?",
                     (time.time() - 12, rid_page))
        conn.commit()
    finally:
        conn.close()
    dom2 = dump_dom(browser, BASE + "/ui/")
    check("dispatched_at rendered",
          "—（尚未下发）" not in field(dom2, "taskDispatched"),
          field(dom2, "taskDispatched"))
    hint = any_text(dom2, "taskAckHint")
    check("no-ack hint shown", "仍未收到设备回执" in hint, hint[:90])

    # 13) 板端回执后：acked_at 有值、提示消失、状态文本含 acked（D1 + D5）
    st, body = post_json("/api/v1/tasks/%s/ack" % rid_page, {})
    check("page task acked", st == 200 and body["task"]["status"] == "acked",
          str(body)[:120])
    dom3 = dump_dom(browser, BASE + "/ui/")
    check("acked_at rendered",
          "—（尚未回执）" not in field(dom3, "taskAcked"), field(dom3, "taskAcked"))
    check("no-ack hint cleared",
          "仍未收到设备回执" not in any_text(dom3, "taskAckHint"))
    check("status text mentions acked", "状态码 acked" in field(dom3, "taskStatus"),
          field(dom3, "taskStatus"))

    # 14) 周期上报控制（页面按钮代码路径）：?autopause=1&pause=90 打开页面即建一条
    #     kind=pause 任务，控制卡片/任务卡片/历史表都要按控制任务渲染
    dom4 = dump_dom(browser, BASE + "/ui/?autopause=1&pause=90")
    check("pause input clamped to server limit",
          bool(re.search(r'id="pauseInput"[^>]*max="600"[^>]*value="90"', dom4)),
          "pauseInput max=600 value=90")
    check("pause/resume buttons rendered",
          'id="pauseBtn"' in dom4 and 'id="resumeBtn"' in dom4)
    check("control card shows reporting state",
          "上报中" in field(dom4, "ctrlBadge")
          and "未暂停" in field(dom4, "ctrlRemaining"),
          "%s / %s" % (field(dom4, "ctrlBadge"), field(dom4, "ctrlRemaining")))
    check("control rid empty before any applied",
          "还没有控制任务" in field(dom4, "ctrlRid"), field(dom4, "ctrlRid"))

    rid_pause = field(dom4, "taskRid")
    check("page created a pause task", len(rid_pause) == 32 and rid_pause != rid_page,
          "rid=%s" % rid_pause)
    st, body = get_json("/api/v1/tasks?device_id=%s&limit=20" % DEV)
    pause_task = [t for t in body["tasks"] if t["request_id"] == rid_pause]
    check("pause task stored with kind/duration from form",
          bool(pause_task) and pause_task[0]["kind"] == "pause"
          and pause_task[0]["duration_s"] == 90
          and pause_task[0]["status"] == "submitted"
          and pause_task[0]["trigger"] == "control",
          str(pause_task[:1])[:160])
    check("task card renders pause spec",
          "暂停 90" in field(dom4, "taskSpec"), field(dom4, "taskSpec"))
    check("task card explains control tasks carry no batch",
          "不产生批次" in field(dom4, "taskUploadId"), field(dom4, "taskUploadId"))
    check("history shows task kind column",
          "暂停周期" in tbody_html(dom4, "taskHistoryBody"))

    # 15) 板端领取 pause 并 POST /applied → 页面控制卡片转为「停止中」并显示倒计时
    st, nx = get_json("/api/v1/tasks/next?device_id=" + DEV)
    check("board claimed the pause task",
          nx.get("found") is True and nx["task"]["request_id"] == rid_pause
          and nx["task"]["kind"] == "pause", str(nx)[:140])
    st, body = post_json("/api/v1/tasks/%s/applied" % rid_pause,
                         {"paused_until_ms": int(time.time() * 1000) + 90000})
    check("applied closes the page pause task",
          st == 200 and body["task"]["status"] == "completed"
          and body["control"]["periodic_paused"] is True, str(body)[:140])

    dom5 = dump_dom(browser, BASE + "/ui/?autoresume=1")
    check("control badge shows paused",
          "停止中" in field(dom5, "ctrlBadge")
          and "已暂停" in field(dom5, "ctrlState"),
          "%s / %s" % (field(dom5, "ctrlBadge"), field(dom5, "ctrlState")))
    check("control countdown rendered",
          "后自动恢复" in field(dom5, "ctrlRemaining"), field(dom5, "ctrlRemaining"))
    check("paused_until rendered",
          "未暂停" not in field(dom5, "ctrlUntil") and
          len(field(dom5, "ctrlUntil")) > 10, field(dom5, "ctrlUntil"))
    check("control rid traced to the pause task",
          rid_pause in field(dom5, "ctrlRid"), field(dom5, "ctrlRid"))

    rid_resume = field(dom5, "taskRid")
    check("page created a resume task", len(rid_resume) == 32 and rid_resume != rid_pause,
          "rid=%s" % rid_resume)
    st, body = get_json("/api/v1/tasks?device_id=%s&limit=20" % DEV)
    resume_task = [t for t in body["tasks"] if t["request_id"] == rid_resume]
    check("resume task stored with kind=resume",
          bool(resume_task) and resume_task[0]["kind"] == "resume"
          and resume_task[0]["duration_s"] is None
          and resume_task[0]["status"] == "submitted", str(resume_task[:1])[:160])
    check("history shows resume kind",
          "恢复周期" in tbody_html(dom5, "taskHistoryBody"))

    # 16) 板端领取 resume 并 applied → 页面回到「上报中」，任务卡片显示控制任务无批次
    st, nx = get_json("/api/v1/tasks/next?device_id=" + DEV)
    check("board claimed the resume task",
          nx["task"]["request_id"] == rid_resume and nx["task"]["kind"] == "resume",
          str(nx)[:140])
    st, body = post_json("/api/v1/tasks/%s/applied" % rid_resume, {})
    check("applied closes the resume task",
          st == 200 and body["control"]["periodic_paused"] is False
          and body["control"]["request_id"] == rid_resume, str(body)[:140])

    dom6 = dump_dom(browser, BASE + "/ui/")
    check("control badge back to reporting",
          "上报中" in field(dom6, "ctrlBadge")
          and "未暂停" in field(dom6, "ctrlRemaining"),
          "%s / %s" % (field(dom6, "ctrlBadge"), field(dom6, "ctrlRemaining")))
    check("control rid now the resume task",
          rid_resume in field(dom6, "ctrlRid"), field(dom6, "ctrlRid"))
    check("resume task card completed without batch",
          "状态码 completed" in field(dom6, "taskStatus")
          and "不产生批次" in field(dom6, "taskUploadId"),
          "%s / %s" % (field(dom6, "taskStatus"), field(dom6, "taskUploadId")))

    # 17) 实时拍照：页面建 kind=camera 任务 → 板端拍照上传 → 画廊出现缩略图与删除按钮
    dom7 = dump_dom(browser, BASE + "/ui/?autophoto=1")
    rid_photo = field(dom7, "taskRid")
    check("page created a camera task", len(rid_photo) == 32 and rid_photo != rid_resume,
          "rid=%s" % rid_photo)
    check("camera task spec rendered", "JPEG" in field(dom7, "taskSpec"),
          field(dom7, "taskSpec"))
    st, body = get_json("/api/v1/tasks?device_id=%s&limit=5" % DEV)
    cam_task = [t for t in body["tasks"] if t["request_id"] == rid_photo][0]
    check("camera task stored with kind=camera",
          cam_task["kind"] == "camera" and cam_task["kind_cn"] == "实时拍照"
          and cam_task["status"] == "submitted", str(cam_task)[:160])

    # 板端视角：领取 camera 任务（跳过更早的遗留任务）并上传一帧 JPEG
    nx = None
    for _ in range(12):
        st, cand = get_json("/api/v1/tasks/next?device_id=" + DEV)
        if not cand.get("found"):
            break
        if cand["task"]["kind"] == "camera":
            nx = cand
            break
    check("board claimed the camera task",
          nx is not None and nx["task"]["request_id"] == rid_photo, str(nx)[:140])

    payload = jpeg_bytes(512, 0x77)
    st, body = post_jpeg(
        "/api/v1/photos?device_id=%s&request_id=%s&w=640&h=480&ts_ms=%d"
        % (DEV, rid_photo, int(time.time() * 1000)), payload)
    check("photo upload accepted",
          st == 201 and body["bytes"] == len(payload) and body["idempotent"] is False,
          str(body)[:140])
    photo_id = body["photo_id"]
    st, body = get_json("/api/v1/tasks/%s" % rid_photo)
    check("camera task closed by the photo",
          body["task"]["status"] == "completed" and body["photo"]["id"] == photo_id
          and body["photo"]["width"] == 640, str(body["task"])[:140])

    dom8 = dump_dom(browser, BASE + "/ui/")
    grid = any_text(dom8, "photoGrid")
    check("gallery shows the new photo",
          ('data-photo-id="%d"' % photo_id) in grid, grid[:200])
    check("gallery renders delete action",
          ('title="DELETE /api/v1/photos/%d' % photo_id) in dom8,
          "delete button title missing")
    check("gallery renders size and dimensions",
          "640\u00d7480" in grid and "KB" in grid, grid[:200])
    check("photo count info rendered",
          "共 1 张" in field(dom8, "photoInfo"), field(dom8, "photoInfo"))
    check("photo badge shows the count", "1 张" in field(dom8, "photoBadge"),
          field(dom8, "photoBadge"))
    check("task card links the photo",
          ("照片 #%d" % photo_id) in field(dom8, "taskUploadId"),
          field(dom8, "taskUploadId"))
    check("capture auth badge shows open mode",
          "开放模式" in field(dom8, "captureAuthBadge"),
          field(dom8, "captureAuthBadge"))
    audit_text = any_text(dom8, "captureAuditBody")
    check("capture audit shows actor and permission",
          "web:anonymous" in audit_text and "开放模式" in audit_text,
          audit_text[:240])

    # 17'') 定时轮拍：服务端调度配置 → 页面显示运行中 / 进度 / 配置版本，
    #       停止后显示停止原因。这一层完全不碰固件 —— 页面只读
    #       GET /api/v1/photo-timer，任务是服务端调度线程建的。
    st, body = post_json("/api/v1/photo-timer", {
        "device_id": DEV, "interval_s": 600, "batch_limit": 5,
        "ttl_s": 120, "retention_days": 1})
    timer0 = body.get("timer") or {}
    check("photo-timer start accepted",
          st == 201 and timer0.get("enabled") is True
          and timer0.get("batch_limit") == 5, str(body)[:160])
    check("photo-timer config tag rendered",
          str(timer0.get("config_tag", "")).startswith("timer-v1-"),
          str(timer0.get("config_tag")))
    # 调度线程每 2 s 一拍，这里直接推一拍（now=+1 s），不为首拍等真实时间
    main._photo_timer_tick(now=time.time() + 1)
    st, body = get_json("/api/v1/photo-timer?device_id=" + DEV)
    timer1 = body["timer"]
    check("photo-timer fired the first shot",
          timer1["shot_count"] == 1 and timer1["enabled"] is True, str(timer1)[:200])
    st, body = get_json("/api/v1/tasks?device_id=%s&limit=5" % DEV)
    timer_tasks = [t for t in body["tasks"] if t["source"] == "web_timer"]
    check("timer task uses its own source and origin",
          len(timer_tasks) == 1 and timer_tasks[0]["origin"] == "web_timer"
          and timer_tasks[0]["retention_days"] == 1, str(timer_tasks)[:200])

    domt = dump_dom(browser, BASE + "/ui/#tab=camera")
    check("timer card shows running state",
          "运行中" in field(domt, "timerBadge"), field(domt, "timerBadge"))
    check("timer card shows progress",
          "已拍 1/5" in field(domt, "timerStatus"), field(domt, "timerStatus"))
    check("timer card shows config tag",
          "timer-v1-" in field(domt, "timerInfo"), field(domt, "timerInfo"))

    st, body = post_json("/api/v1/photo-timer/stop", {"device_id": DEV})
    check("photo-timer stop accepted",
          st == 200 and body["stopped"] is True, str(body)[:140])
    domt2 = dump_dom(browser, BASE + "/ui/#tab=camera")
    check("timer card shows stop reason",
          "手动停止" in field(domt2, "timerBadge"), field(domt2, "timerBadge"))

    # 17') 视觉 tab：照片入库就该有推理结果，页面必须把它渲染出来。
    #      深链直达 + 首屏 noRefresh ⇒ 数据要等首轮轮询拿到设备后再补刷，
    #      这里正好把那条时序也钉住（曾经停在「请先选择设备」不动）。
    domv = dump_dom(browser, BASE + "/ui/#tab=vision")
    summary = any_text(domv, "visionSummary")
    check("vision tab activated", "active" in elem_class(domv, "panel-vision"),
          elem_class(domv, "panel-vision"))
    check("vision tab renders summary", "条结果" in summary, summary[:200])
    check("vision bucket buttons present",
          all(k in any_text(domv, "visionBuckets")
              for k in ("正常", "低分", "错误", "未知")),
          any_text(domv, "visionBuckets")[:200])
    vinfo = any_text(domv, "visionInfo")
    check("vision info line shows model and backend",
          "模型" in vinfo and ("torchscript" in vinfo or "onnx" in vinfo), vinfo[:200])
    check("vision info line states runtime location and acceptance gap",
          "近端边缘" in vinfo and "目标设备验收待补" in vinfo, vinfo[:260])
    vtable = any_text(domv, "visionTableWrap")
    # 这张是合成图，模型可能解不出内容而拒识 —— 拒识同样是合法结论，
    # 断言只要求「这一行被渲染出来」，不要求某个具体标签。
    check("vision table lists the new photo", ("#%d" % photo_id) in vtable, vtable[:200])

    # 17''') 主动询问：视觉判出问题 → 服务端登记一条 vision_* 事件 → 页面给出
    #        「确认并重拍 / 忽略」两个出口，确认后真的下发 camera 任务。
    #        本机 e2e 环境没有 torch，推理必然失败，而**推理失败不询问**（那是服务端
    #        能力问题，不是画面问题），所以这里直接把结果行改写成一条 blocked 判定并
    #        登记询问：只验 UI 渲染与回应链路。登记/去重/冷却/过期由
    #        test_vision_inquiry.py 用打桩推理覆盖，两边不重复。
    ask_rid = uuid.uuid4().hex
    # 用 main._connect() 而不是裸 sqlite3.connect：服务端此刻还在跑 photo_timer
    # 后台线程 + 800 ms 轮询，裸连接会绕过 _wal_attach_lock，在 -wal 刚被删掉的
    # 瞬间拿到只读视图（Windows 上必现），把一次正常的断言变成 500。
    conn = main._connect()
    try:
        conn.execute(
            "UPDATE vision_results SET label='blocked', score=0.93, decision='ok',"
            " scene_label=NULL, scene_score=NULL, probabilities=?, error=NULL"
            " WHERE photo_id=?",
            (json.dumps({"clear": 0.02, "blocked": 0.93, "degraded": 0.05}), photo_id))
        conn.execute(
            "INSERT INTO events (request_id, device_id, source, kind, status,"
            " created_at, expires_at, note, photo_id)"
            " VALUES (?,?,'camera','vision_blocked','pending',?,?,?,?)",
            (ask_rid, DEV, time.time(), time.time() + 600,
             "镜头被遮挡：模型判定「镜头被遮挡」（置信度 93%）。确认并重拍，还是忽略？",
             photo_id))
        conn.commit()
    finally:
        conn.close()

    st, body = get_json("/api/v1/vision/inquiries?device_id=" + DEV)
    check("inquiry api lists the pending ask",
          st == 200 and body["pending"] == 1
          and body["inquiries"][0]["request_id"] == ask_rid
          and body["inquiries"][0]["photo_id"] == photo_id,
          str(body)[:200])

    doma = dump_dom(browser, BASE + "/ui/#tab=vision")
    check("vision ask badge flags the pending inquiry",
          "1 条待处理" in field(doma, "visionAskBadge"), field(doma, "visionAskBadge"))
    ask_policy = any_text(doma, "visionAskPolicy")
    check("vision ask policy states cooldown and ttl",
          "冷却" in ask_policy and "有效期" in ask_policy and "待处理" in ask_policy,
          ask_policy[:200])
    asks = any_text(doma, "visionAskList")
    check("vision ask card renders the blocked inquiry",
          "镜头被遮挡" in asks and ("照片 #%d" % photo_id) in asks, asks[:220])
    check("vision ask offers confirm and ignore",
          "确认并重拍" in asks and "忽略" in asks, asks[:220])
    check("vision ask history has a row",
          ("#%d" % photo_id) in tbody_html(doma, "visionAskHistoryBody"),
          tbody_html(doma, "visionAskHistoryBody")[:200])
    check("vision result table marks the inquiry",
          "待处理" in any_text(doma, "visionTableWrap"),
          any_text(doma, "visionTableWrap")[:220])

    # 16'') 全局可见性（第 9 周补）：询问不能只在「视觉结果」tab 里可见。
    #      横幅挂在分区之外，任何 tab 都该看到；角标挂在视觉按钮上，切页不丢。
    #      这条断言专门盯 G1：原先 refreshVision 只在 #tab=vision 激活时才跑，
    #      人停在别的分区就完全不知道板端在等回答。
    banner_cls = elem_class(doma, "inquiryBanner")
    banner_txt = any_text(doma, "inquiryBannerText")
    check("inquiry banner shows on the vision tab",
          "hidden" not in banner_cls and "镜头被遮挡" in banner_txt
          and ("照片 #%d" % photo_id) in banner_txt and "剩" in banner_txt,
          "%s | %s" % (banner_cls, banner_txt[:160]))
    check("vision tab button carries a pending badge",
          "tab-badge" in inner_html(doma, "tab-vision"),
          inner_html(doma, "tab-vision")[:200])

    # 切到「实时数据」：询问与这个分区毫无关系，但横幅和角标必须还在。
    domd = dump_dom(browser, BASE + "/ui/#tab=data")
    banner_d = any_text(domd, "inquiryBannerText")
    check("inquiry banner follows the user to another tab",
          "hidden" not in elem_class(domd, "inquiryBanner")
          and "镜头被遮挡" in banner_d and "去处理" in inner_html(domd, "inquiryBanner"),
          "%s | %s" % (elem_class(domd, "inquiryBanner"), banner_d[:160]))
    check("pending badge survives tab switch",
          "tab-badge" in inner_html(domd, "tab-vision"),
          inner_html(domd, "tab-vision")[:200])

    st, body = post_json("/api/v1/events/respond",
                         {"request_id": ask_rid, "action": "confirm", "by": "web"})
    check("confirming the inquiry dispatches a recapture task",
          st == 200 and body["event"]["status"] == "completed"
          and body["recapture_task"]["kind"] == "camera"
          and body["recapture_task"]["status"] == "submitted", str(body)[:220])
    asks2 = any_text(dump_dom(browser, BASE + "/ui/#tab=vision"), "visionAskList")
    check("closed inquiry keeps its record instead of vanishing",
          "已完成" in asks2 and "确认并重拍" in asks2 and "收口" in asks2, asks2[:220])

    # 17'') 失效历史：把这张照片倒推过硬上限 → 清理只删 JPEG，库行转墓碑。
    #       画廊必须留灰色「已自动清理」占位卡片与「彻底删除」，而不是假装照片没存在过。
    conn = main._connect()
    try:
        conn.execute("UPDATE photos SET received_at=? WHERE id=?",
                     (time.time() - 40 * 86400, photo_id))
        conn.commit()
    finally:
        conn.close()
    st, body = post_json("/api/v1/photos/cleanup", {})
    check("retention purges the aged photo",
          st == 200 and body["deleted"] == 1 and body["files_deleted"] == 1,
          str(body)[:140])
    st, body = get_json("/api/v1/photos/%d" % photo_id)   # 失效行取图就是 404 PURGED
    check("purged photo bytes return 404 PURGED",
          st == 404 and body["code"] == "PURGED", str(body)[:140])
    domp = dump_dom(browser, BASE + "/ui/")
    gridp = any_text(domp, "photoGrid")
    check("gallery keeps tombstone card",
          ('data-photo-id="%d"' % photo_id) in gridp and "已自动清理" in gridp,
          gridp[:200])
    check("tombstone card offers permanent delete", "彻底删除" in gridp, gridp[:200])
    check("photo info reports purged history",
          "1 张已自动清理" in field(domp, "photoInfo"), field(domp, "photoInfo"))
    vtable_p = any_text(dump_dom(browser, BASE + "/ui/#tab=vision"), "visionTableWrap")
    check("vision tab hides purged photo", ("#%d" % photo_id) not in vtable_p,
          vtable_p[:200])

    # 18) 彻底删除：DELETE 抹掉墓碑行后画廊回到空态、计数归零（JPEG 此前已被清理删掉）
    st, body = delete_json("/api/v1/photos/%d" % photo_id)
    check("tombstone deleted via API",
          st == 200 and body["deleted"] is True and body["file_deleted"] is False,
          str(body)[:140])
    st, body = get_json("/api/v1/photos?device_id=" + DEV)
    check("photo list empty after delete", body["total"] == 0, str(body)[:140])
    st, body = delete_json("/api/v1/photos/%d" % photo_id)
    check("deleting twice returns 404", st == 404, str(body)[:120])
    dom9 = dump_dom(browser, BASE + "/ui/")
    check("gallery empty state rendered",
          "还没有照片" in any_text(dom9, "photoGrid"),
          any_text(dom9, "photoGrid")[:200])
    check("photo info back to zero",
          "共 0 张" in field(dom9, "photoInfo"), field(dom9, "photoInfo"))

    # 19) 闭环事件（板端按键触发 → 远端显示）：用 HTTP 模拟板端按下触发键，
    #     页面应立刻出现「待处理」的卡片与流水行；再模拟板端回应，卡片转「已回应」。
    #     这一次 dump 之前先把事件造出来，保证页面读到的就是它。
    ev_rid = uuid.uuid4().hex
    st, body = post_json("/api/v1/events/trigger", {
        "device_id": DEV, "source": "qma6100p", "kind": "alert",
        "request_id": ev_rid, "ts_ms": int(time.time() * 1000),
    })
    check("board trigger accepted", st == 201 and body["event"]["status"] == "pending",
          str(body)[:160])

    dom10 = dump_dom(browser, BASE + "/ui/")
    check("event card shows the request_id",
          ev_rid in field(dom10, "eventRid"), field(dom10, "eventRid"))
    check("event card shows 待处理状态",
          "待处理" in field(dom10, "eventStatus"), field(dom10, "eventStatus"))
    check("event card shows 板端触发时刻",
          "—（板端未带时间）" not in field(dom10, "eventDeviceTs"),
          field(dom10, "eventDeviceTs"))
    check("event badge flags pending events",
          "待处理" in field(dom10, "eventBadge"), field(dom10, "eventBadge"))
    check("event history has a row",
          ev_rid[:12] in tbody_html(dom10, "eventHistoryBody"),
          tbody_html(dom10, "eventHistoryBody")[:200])

    # 两类事件隔离：同一台设备早前造过 vision_blocked 询问（第 11 步），
    # 它必须只出现在「视觉结果」tab 的询问卡里，不能混进这张按键流水，
    # 也不能混进它的计数 —— 混排时人只能靠按钮文案反推这是不是视觉事件。
    ev_hist = tbody_html(dom10, "eventHistoryBody")
    check("event history excludes vision inquiries",
          "镜头被遮挡" not in ev_hist and "画面不可用" not in ev_hist,
          ev_hist[:260])
    check("event caption separates shown vs total",
          "共 " in any_text(dom10, "eventHistoryCaption"),
          any_text(dom10, "eventHistoryCaption"))

    # 模拟板端按「回应键」（单击 = accept）：卡片应转成「已回应」
    st, body = post_json("/api/v1/events/respond",
                         {"request_id": ev_rid, "action": "accept", "by": "device"})
    check("board respond accepted", st == 200 and body["event"]["status"] == "ack",
          str(body)[:160])
    dom11 = dump_dom(browser, BASE + "/ui/")
    check("event card follows the board response",
          "已回应" in field(dom11, "eventStatus"), field(dom11, "eventStatus"))
    check("event card records who responded",
          "板端按键" in field(dom11, "eventResponded"), field(dom11, "eventResponded"))

    # 20) 数据采集历史（新增分区）：列表一行 = uploads 表一批；
    #     ?upload=<批号> 深链直接展开这一批的原始采样点 + 波形 + CSV 导出。
    st, body = get_json("/api/v1/uploads?device_id=" + DEV)
    check("uploads api lists the seeded batches",
          st == 200 and body["total"] >= 2 and body["uploads"][0]["id"] >= 1,
          "total=%s" % body.get("total"))
    up_id = body["uploads"][0]["id"]
    up_points = body["uploads"][0]["sample_count"]

    dom12 = dump_dom(browser, BASE + "/ui/#tab=history")
    check("history tab is the active panel",
          "tab-panel active" in elem_class(dom12, "panel-history"),
          elem_class(dom12, "panel-history"))
    check("history tab hides the other panels",
          "active" not in elem_class(dom12, "panel-data"),
          elem_class(dom12, "panel-data"))
    check("history table lists the batches",
          ("#%d" % up_id) in tbody_html(dom12, "histBody"),
          tbody_html(dom12, "histBody")[:200])
    check("history row offers 查看样本",
          ('data-upload-id="%d"' % up_id) in tbody_html(dom12, "histBody"),
          tbody_html(dom12, "histBody")[:200])
    check("history info shows the batch count",
          ("共 %d 批" % body["total"]) in field(dom12, "histInfo"),
          field(dom12, "histInfo"))

    dom13 = dump_dom(browser, BASE + "/ui/?upload=%d" % up_id)
    check("?upload= deep link opens the batch detail",
          "hidden" not in elem_class(dom13, "histDetailCard"),
          elem_class(dom13, "histDetailCard"))
    check("batch detail renders every sample of the batch",
          tbody_rows(dom13, "histSampleBody") == up_points,
          "%s vs %s" % (tbody_rows(dom13, "histSampleBody"), up_points))
    check("batch waveform canvas drew the batch",
          field(dom13, "histChartCount") == ("%d 点" % up_points),
          field(dom13, "histChartCount"))
    check("batch detail offers the CSV export",
          'id="histCsvBtn" type="button" disabled' not in dom13
          and 'id="histCsvBtn"' in dom13,
          "histCsvBtn")

    # 21) 语音助手：先验证控件与分区切换，再用 ?autovoice=1 走真实文字→Agent
    #     链路。headless 浏览器不一定有麦克风，所以不伪造真实语音识别。
    dom14 = dump_dom(browser, BASE + "/ui/#tab=voice")
    check("voice tab is the active panel",
          "tab-panel active" in elem_class(dom14, "panel-voice"),
          elem_class(dom14, "panel-voice"))
    check("voice tab exposes text and recording entry",
          all(('id="%s"' % eid) in dom14 for eid in
              ("voiceInput", "voiceRecordBtn", "voiceSendBtn")),
          "voiceInput / voiceRecordBtn / voiceSendBtn")
    check("voice assistant exposes stop, clear and speak-stop controls",
          all(('id="%s"' % eid) in dom14 for eid in
              ("voiceStopBtn", "voiceClearBtn", "voiceSpeakStopBtn",
               "voiceMicTestBtn")),
          "voiceStopBtn / voiceClearBtn / voiceSpeakStopBtn / voiceMicTestBtn")
    check("voice assistant states its audio source and runtime",
          "当前浏览器麦克风" in dom14 and "Web Speech API" in dom14,
          field(dom14, "voiceSupport"))
    mic_permission = field(dom14, "voiceMicPermission")
    check("voice assistant surfaces microphone permission state",
          bool(mic_permission) and mic_permission != "检测中…", mic_permission)
    check("voice assistant renders request-correlated timeline",
          "request_id" in dom14 and 'id="voiceLogBody"' in dom14,
          field(dom14, "voiceLogInfo"))

    dom15 = dump_dom(
        browser, BASE + "/ui/?autovoice=1&voice_text=" +
        urllib.parse.quote("查看系统状态"))
    check("voice assistant submits text through the Agent",
          "voice-bubble user" in dom15 and "查看系统状态" in dom15,
          "user bubble")
    check("voice assistant renders the Agent result",
          "voice-bubble assistant" in dom15 and "任务响应" in tbody_html(dom15, "voiceLogBody"),
          tbody_html(dom15, "voiceLogBody")[:220])
    check("voice assistant measures local and Agent response separately",
          "本地反馈" in field(dom15, "voiceLatency")
          and "Agent 完成" in field(dom15, "voiceLatency"),
          field(dom15, "voiceLatency"))
    nlu_mode = field(dom15, "voiceNluState")
    check("voice assistant shows the actual language-parser mode",
          "LLM" in nlu_mode or "关键词回退" in nlu_mode, nlu_mode)
    nlu_tag = re.search(r'<span[^>]*id="voiceNluState"[^>]*>', dom15)
    nlu_tag = nlu_tag.group(0) if nlu_tag else ""
    check("voice assistant stamps the parser mode returned by the Agent",
          'data-parser-mode="keyword_fallback"' in nlu_tag
          or 'data-parser-mode="llm"' in nlu_tag, nlu_tag[:220])

    # 20) 多源状态（第 10 周）：板端观测上报 → 六源四态 → 页面卡片 + 观测流水。
    #     这里用 HTTP 模拟固件的 obs_report_task（每 60s 报 network/clock/imu），
    #     因此不依赖真板子也能验完整条链路。四态判据本身由 test_sources.py 覆盖。
    #
    #     先把 imu 的证据钉死：第 12 节故意留了一个「领取却不回执」的任务，它会在
    #     TASK_DEFAULT_TIMEOUT_S（60 s）后惰性判 timeout，成为 imu 的一条失败证据，
    #     而 completed_at 记的是**判定那一刻**而不是 expires_at。整轮 UI 断言耗时
    #     不定，所以先读一次 /sources 触发惰性超时，再补一批更晚的周期上报把 imu
    #     钉回 ok。顺序反过来的话，超时判定可能落在上传之后，断言就随运行快慢时红时绿。
    #     这一步顺带在真实 HTTP 上验了「观测与数据证据谁晚谁说话」。
    #     ⚠ 只读一次 /sources 不够稳：机器跑得快时那任务还没满 60 s，超时会拖到后面
    #     的 dump 里才补判（2027-01-01 实测时红时绿）。这里把未终态 capture 任务的
    #     expires_at 拨到过去，再读 /sources 触发惰性超时，保证失败证据早于新鲜上传。
    conn = main._connect()
    try:
        conn.execute(
            "UPDATE tasks SET expires_at=? WHERE device_id=? AND kind='capture'"
            " AND status NOT IN ('completed','failed','timeout','cancelled')",
            (time.time() - 1, DEV))
        conn.commit()
    finally:
        conn.close()
    get_json("/api/v1/sources?device_id=" + DEV)
    st, body = post_json("/api/v1/upload", {
        "device_id": DEV, "source": "qma6100p", "unit": "m/s^2",
        "ts_ms": int(time.time() * 1000), "samples": make_samples(3)})
    check("fresh periodic upload pins imu evidence", st == 201, str(body)[:120])

    st, body = post_json("/api/v1/observations", {
        "device_id": DEV, "source": "network", "ok": True,
        "detail": "WiFi 已连接 RSSI=-58dBm IP=192.0.2.31",
        "metrics": {"rssi_dbm": -58, "ip": "192.0.2.31"},
        "ts_ms": int(time.time() * 1000),
    })
    check("board network observation accepted",
          st == 201 and body["source_state"]["state"] == "ok"
          and body["observation"]["clock_synced"] is True, str(body)[:220])
    st, body = post_json("/api/v1/observations", {
        "device_id": DEV, "source": "clock", "ok": False,
        "detail": "SNTP 未同步（epoch 不可信）", "ts_ms": 12345678,
    })
    check("board clock observation marks failure",
          st == 201 and body["source_state"]["state"] == "failed"
          and body["observation"]["clock_synced"] is False, str(body)[:220])

    st, body = get_json("/api/v1/sources?device_id=" + DEV)
    by_src = {s["source"]: s for s in body["sources"]}
    check("sources api derives five states per source",
          st == 200 and len(body["sources"]) == len(main.SOURCE_ORDER)
          and by_src["imu"]["state"] == "ok"
          and by_src["network"]["state"] == "ok"
          and by_src["clock"]["state"] == "failed"
          and "SNTP" in by_src["clock"]["fail_reason"], str(body)[:260])
    check("sources api reports data age and threshold",
          by_src["imu"]["age_s"] is not None
          and by_src["imu"]["stale_after_s"] == 90.0
          and by_src["imu"]["age_text"], str(by_src["imu"])[:200])
    st, body = get_json("/api/v1/devices")
    row = next(d for d in body["devices"] if d["device_id"] == DEV)
    check("devices endpoint stays lightweight",
          set(row) == {"device_id", "uploads", "photos", "last_seen",
                       "pending_tasks", "periodic_paused"}, str(row)[:200])

    doms = dump_dom(browser, BASE + "/ui/#tab=sources")
    check("sources tab is the active panel",
          "tab-panel active" in elem_class(doms, "panel-sources"),
          elem_class(doms, "panel-sources"))
    check("sources badge flags the failed source",
          "1 个源失败" in field(doms, "sourcesBadge"), field(doms, "sourcesBadge"))
    counts = any_text(doms, "sourcesCounts")
    check("sources counts show all five states",
          all(w in counts for w in ("成功", "无解", "陈旧", "失败", "未尝试")),
          counts[:200])
    grid = any_text(doms, "sourcesGrid")
    check("source cards carry per-source state",
          'data-source="network" data-state="ok"' in grid
          and 'data-source="clock" data-state="failed"' in grid
          and 'data-source="imu"' in grid, grid[:260])
    check("seventh position card starts as never",
          'data-source="position" data-state="never"' in grid, grid[:300])
    check("failed source card explains why",
          "SNTP 未同步" in grid and "最近一次证据是失败" in grid, grid[:260])
    # 第七源真造一条 no_fix：橙色「无解」与「不是设备故障」必须真的渲染出来。
    st, body = post_json("/api/v1/observations",
                         {"device_id": DEV, "source": "position",
                          "outcome": "no_fix", "detail": "该 AP 未登记位置"})
    check("position observation accepted with outcome=no_fix",
          st == 201 and body["observation"]["outcome"] == "no_fix",
          str(body)[:220])
    doms_nf = dump_dom(browser, BASE + "/ui/#tab=sources")
    grid_nf = any_text(doms_nf, "sourcesGrid")
    check("no_fix card is orange and says it is not a fault",
          'data-source="position" data-state="no_fix"' in grid_nf
          and "无解" in grid_nf and "不是设备故障" in grid_nf, grid_nf[:320])
    check("sources hint separates stale from failed",
          "陈旧不等于失败" in doms and "主动暂停" in doms, "hint")
    obs_tb = tbody_html(doms, "obsHistoryBody")
    check("observation history lists board reports",
          "RSSI=-58dBm" in obs_tb and "网络连接" in obs_tb and "时钟同步" in obs_tb,
          obs_tb[:260])
    check("observation history marks unsynced clock",
          "未对时" in obs_tb, obs_tb[:260])
    obs_tb_nf = tbody_html(doms_nf, "obsHistoryBody")
    check("observation history renders no_fix as its own chip",
          "src-chip no_fix" in obs_tb_nf and "无解" in obs_tb_nf, obs_tb_nf[:260])

    # 位置源 P1：AP 登记卡片 + network(bssid) → 服务端派生 position 观测。
    check("position card lists registration form and empty table",
          "位置源 AP 登记" in doms_nf and 'id="apLocationsBody"' in doms_nf
          and "还没有登记任何 AP" in any_text(doms_nf, "apLocationsBody"),
          any_text(doms_nf, "apLocationsBody")[:200])
    check("position card explains missing bssid for legacy firmware",
          "未携带 bssid" in any_text(doms_nf, "positionCurrent"),
          any_text(doms_nf, "positionCurrent")[:220])
    st, body = post_json("/api/v1/position/ap-locations",
                         {"bssid": "AA-BB-CC-DD-EE-01", "label": "3F-A 区",
                          "note": "答辩工位"})
    check("ap location registration normalizes bssid",
          st == 200 and body["ap_location"]["bssid"] == "aa:bb:cc:dd:ee:01"
          and body["ap_location"]["updated_by"] == "web:anonymous",
          str(body)[:220])
    st, body = post_json("/api/v1/observations", {
        "device_id": DEV, "source": "network", "ok": True,
        "detail": "WiFi 已连接 RSSI=-55dBm IP=192.0.2.31",
        "metrics": {"rssi_dbm": -55, "bssid": "aa:bb:cc:dd:ee:01",
                    "ip": "192.0.2.31"},
    })
    check("network observation with bssid derives position ok",
          st == 201 and body["position_observation"] is not None
          and body["position_observation"]["origin"] == "server_derived"
          and body["position_observation"]["detail"] == "3F-A 区"
          and body["position_state"]["state"] == "ok", str(body)[:260])
    doms_ap = dump_dom(browser, BASE + "/ui/#tab=sources")
    grid_ap = any_text(doms_ap, "sourcesGrid")
    check("registered AP flips position card to ok with region label",
          'data-source="position" data-state="ok"' in grid_ap
          and "3F-A 区" in grid_ap and "服务端派生" in grid_ap,
          grid_ap[-300:])
    cur_ap = any_text(doms_ap, "positionCurrent")
    check("position card shows current AP and registration status",
          "aa:bb:cc:dd:ee:01" in cur_ap and "已登记：3F-A 区" in cur_ap,
          cur_ap[:260])
    tbl_ap = any_text(doms_ap, "apLocationsBody")
    check("ap registration table lists row with delete action",
          "aa:bb:cc:dd:ee:01" in tbl_ap and "3F-A 区" in tbl_ap
          and "答辩工位" in tbl_ap
          and 'data-bssid="aa:bb:cc:dd:ee:01"' in tbl_ap,
          tbl_ap[:300])
    hist_ap = tbody_html(doms_ap, "obsHistoryBody")
    check("observation history marks derived position rows",
          "服务端派生" in hist_ap and "3F-A 区" in hist_ap, hist_ap[:300])

    # 21) 交互上下文（第 11 周）：三层对照 + 已知事实 / 待确认 / 冲突样例。
    #     制造两条真冲突：① 刚入库照片 vs 板端报摄像头失败（C1）；
    #     ② 板端报未对时 vs 上传带着可信 epoch（C3，第 20 节已经埋好）。
    #     冲突判据本身由 test_context.py 覆盖，这里只验真实 HTTP + 页面渲染。
    payload = jpeg_bytes(384, 0x99)
    st, body = post_jpeg(
        "/api/v1/photos?device_id=%s&w=640&h=480&ts_ms=%d"
        % (DEV, int(time.time() * 1000)), payload)
    check("context seed photo accepted", st == 201, str(body)[:140])
    st, body = post_json("/api/v1/observations", {
        "device_id": DEV, "source": "camera", "ok": False,
        "detail": "摄像头初始化失败（OV2640 未响应）",
        "ts_ms": int(time.time() * 1000),
    })
    check("context seed camera failure observation", st == 201, str(body)[:200])

    st, ctx = get_json("/api/v1/context?device_id=" + DEV)
    check("context api returns three layers",
          st == 200 and ctx["rule_version"] == "ctx-3"
          and len(ctx["derived"]) == len(main.SOURCE_ORDER) and len(ctx["raw"]) > 0
          and isinstance(ctx["decisions"], list), str(ctx)[:200])
    check("raw layer points back at concrete rows",
          all(r["layer"] == "raw" and "#" in r["evidence_id"]
              and r["received_at_str"] for r in ctx["raw"]),
          str(ctx["raw"][0])[:200])
    check("raw layer tags evidence type and time basis",
          all(r.get("evidence_type") in ("observation", "model_inference")
              and r.get("time_basis") in ("device", "server")
              and r.get("observed_at") is not None
              for r in ctx["raw"]),
          str(ctx["raw"][0])[:200])
    check("model inference is listed apart from observations",
          any(r.get("evidence_type") == "model_inference"
              and r.get("is_model_inference") is True
              and r.get("origin") == "model_inference"
              and "模型推断" in r.get("text", "")
              and "不是观测事实" in r.get("text", "")
              for r in ctx["raw"]),
          str([r for r in ctx["raw"] if r.get("is_model_inference")])[:240])
    check("derived layer carries refs window and rule",
          all(d["layer"] == "derived" and d["window_s"] > 0
              and d["rule_id"] in main.CONTEXT_RULES
              and d["rule_version"] == "ctx-3" for d in ctx["derived"]),
          str(ctx["derived"][0])[:200])
    check("imu derived state links its raw evidence",
          any(d["source"] == "imu" and d["state"] == "ok"
              and any(x.startswith("uploads#") for x in d["evidence_refs"])
              for d in ctx["derived"]), str(ctx["derived"])[:200])
    ctx_conf = {c["rule_id"]: c for c in ctx["conflicts"]}
    check("context surfaces both seeded conflicts",
          "C1" in ctx_conf and "C3" in ctx_conf, str(list(ctx_conf)))
    check("conflict names the later evidence instead of hiding one",
          "更晚" in ctx_conf["C1"]["resolution"]
          and "R2" in ctx_conf["C1"]["resolution"]
          and len(ctx_conf["C1"]["evidence_refs"]) == 2,
          str(ctx_conf["C1"])[:220])
    check("known facts cover six sources plus clock trust",
          len(ctx["known_facts"]) >= 7
          and any(f["fact_id"] == "clock#trust" for f in ctx["known_facts"]),
          str(len(ctx["known_facts"])))
    check("known facts list model inference separately from states",
          any(f["fact_id"].startswith("inference#vision_results#")
              and f["rule_id"] == "R9" for f in ctx["known_facts"]),
          str([f["fact_id"] for f in ctx["known_facts"]])[:220])
    check("reply separates known facts from open questions",
          "已知事实：" in ctx["reply"] and "待确认：" in ctx["reply"]
          and "证据互相矛盾" in ctx["reply"], ctx["reply"][:200])
    check("pending list turns each conflict into a question",
          any(p["pending_id"] == "conflict#C1" and p["options"]
              for p in ctx["pending"]), str(ctx["pending"])[:200])
    check("pending items declare whether they are answerable",
          all("answerable" in p and "answer_hint" in p for p in ctx["pending"])
          and any(p["answerable"] is True and p.get("answer_hint")
                  for p in ctx["pending"]),
          str(ctx["pending"][0])[:220])

    st, hist = get_json("/api/v1/context/conflicts?device_id=" + DEV + "&limit=5")
    check("conflict samples are archived with rule version",
          st == 200 and hist["total"] >= 2
          and all(x["rule_version"] == "ctx-3" and x["detected_at_str"]
                  and isinstance(x["evidence_refs"], list)
                  for x in hist["conflicts"]), str(hist)[:220])
    total_before = hist["total"]
    st, only_c1 = get_json("/api/v1/context/conflicts?device_id=" + DEV
                           + "&rule_id=C1")
    check("conflict history filters by rule",
          st == 200 and only_c1["count"] >= 1
          and all(x["rule_id"] == "C1" for x in only_c1["conflicts"]),
          str(only_c1)[:200])
    for _ in range(2):
        get_json("/api/v1/context?device_id=" + DEV)
    st, hist2 = get_json("/api/v1/context/conflicts?device_id=" + DEV)
    check("repeated reads do not duplicate conflict samples",
          hist2["total"] == total_before,
          "%s -> %s" % (total_before, hist2["total"]))
    st, body = get_json("/api/v1/devices")
    row = next(d for d in body["devices"] if d["device_id"] == DEV)
    check("devices endpoint unchanged after context reads",
          set(row) == {"device_id", "uploads", "photos", "last_seen",
                       "pending_tasks", "periodic_paused"}, str(row)[:200])

    domc = dump_dom(browser, BASE + "/ui/#tab=context")
    check("context tab is the active panel",
          "tab-panel active" in elem_class(domc, "panel-context"),
          elem_class(domc, "panel-context"))
    check("context badge flags the conflicts",
          "条证据冲突" in field(domc, "contextBadge"), field(domc, "contextBadge"))
    check("context panel shows the rule version",
          any_text(domc, "ctxRuleVer") == "ctx-3", any_text(domc, "ctxRuleVer"))
    rules = any_text(domc, "ctxRules")
    check("context panel lists all ten rules",
          all(("R%d" % i) in rules for i in range(1, 11)), rules[:200])
    reply = any_text(domc, "ctxReply")
    check("context reply renders known facts and questions",
          "已知事实：" in reply and "待确认：" in reply, reply[:200])
    layers = tbody_html(domc, "ctxLayerBody")
    check("three-layer table has one row per source",
          tbody_rows(domc, "ctxLayerBody") == len(main.SOURCE_ORDER)
          and 'data-source="camera"' in layers and 'data-source="imu"' in layers,
          layers[:240])
    check("three-layer table links raw evidence ids",
          "uploads#" in layers and "photos#" in layers and "窗口" in layers,
          layers[:240])
    facts = any_text(domc, "ctxFacts")
    check("known facts block renders with sources and timestamps",
          "state#imu" in facts and "clock#trust" in facts and "更新于" in facts,
          facts[:240])
    pending = any_text(domc, "ctxPending")
    check("pending block renders the follow-up question",
          "conflict#C1" in pending and "以哪条证据为准" in pending
          and "可选回答" in pending, pending[:240])
    check("pending block renders answer buttons for answerable items",
          "ctx-answer-btn" in inner_html(domc, "ctxPending")
          and 'data-pending-id="conflict#C1"' in inner_html(domc, "ctxPending"),
          inner_html(domc, "ctxPending")[:240])
    check("clarified block starts empty before any answer",
          "还没有澄清记录" in any_text(domc, "ctxClarified"),
          any_text(domc, "ctxClarified")[:200])
    conf = any_text(domc, "ctxConflicts")
    check("conflict block renders both seeded conflicts",
          "C1" in conf and "C3" in conf and "需判断" in conf, conf[:240])
    raw_tb = tbody_html(domc, "ctxRawBody")
    check("raw evidence table marks unusable board clock",
          "observations#" in raw_tb and "未对时，不可用" in raw_tb, raw_tb[:240])
    check("raw evidence table carries type and time basis columns",
          'data-evidence-type="model_inference"' in raw_tb
          and "模型推断" in raw_tb and "观测" in raw_tb
          and ("按原观测时间" in raw_tb or "按服务端接收时刻" in raw_tb),
          raw_tb[:260])
    hist_tb = tbody_html(domc, "ctxConflictHistoryBody")
    check("conflict history table shows archived samples",
          "C1" in hist_tb and "ctx-3" in hist_tb
          and "摄像头初始化失败" in hist_tb, hist_tb[:260])
    check("context hint states per-source windows not aligned sampling",
          "不要求设备端同时采样" in domc and "有效时间窗" in domc, "hint")
    check("context hint explains time basis and short-lived clarification",
          "补传按原观测时间解释" in domc and "模型推断与观测单列" in domc
          and "记录你的澄清" in domc, "hint")

    # 21') 待确认回答（第 11 周 R10）：记录回答 → 短期移入「已澄清」→ 回复带上澄清段；
    #      冲突本身仍留在「证据冲突」里，只是不再追问；不改底层源状态。
    c1_opts = next(p["options"] for p in ctx["pending"]
                   if p["pending_id"] == "conflict#C1")
    st, body = post_json("/api/v1/context/pending/answer", {
        "device_id": DEV, "pending_id": "conflict#C1",
        "answer": c1_opts[0], "by": "web"})
    check("context pending answer is accepted",
          st == 200 and body["ok"] is True
          and body["answer"]["answer"] == c1_opts[0]
          and body["answer"]["by"] == "web" and body["ttl_s"] > 0,
          str(body)[:240])
    st, ctx2 = get_json("/api/v1/context?device_id=" + DEV)
    check("answered pending moves to clarified and leaves the open list",
          any(c["pending_id"] == "conflict#C1" and c["answer"] == c1_opts[0]
              and c["answer_ttl_s"] > 0 for c in ctx2["clarified"])
          and all(p["pending_id"] != "conflict#C1" for p in ctx2["pending"])
          and "已澄清（用户回答，短期有效）：" in ctx2["reply"]
          and any(c["rule_id"] == "C1" for c in ctx2["conflicts"]),
          str(ctx2["clarified"])[:240])
    domc2 = dump_dom(browser, BASE + "/ui/#tab=context")
    clar = any_text(domc2, "ctxClarified")
    check("clarified block renders the recorded answer",
          "conflict#C1" in clar and "回答：" + c1_opts[0] in clar
          and "已回答" in clar and "TTL" in clar, clar[:260])
    check("answered item is no longer asked again",
          "conflict#C1" not in inner_html(domc2, "ctxPending")
          and "conflict#C1" in any_text(domc2, "ctxReply"),
          inner_html(domc2, "ctxPending")[:220])

    # 22) 主动提醒与用户纠错（第 12 周）：显式偏好 → 五种有限反馈 → 配置逐版留档
    #     → 回退 → 前后等长窗口对照。同第 17''' 节的理由，本机 e2e 没有 torch，
    #     推理失败不询问，所以四条待回应的提醒直接写库造出来（四个不同类型，
    #     正好一种动作配一条）；闸门本身由 test_reminders.py 用打桩推理覆盖。
    st, body = post_jpeg(
        "/api/v1/photos?device_id=%s&w=640&h=480&ts_ms=%d"
        % (DEV, int(time.time() * 1000)), jpeg_bytes(400, 0x77))
    check("reminder seed photo accepted", st == 201, str(body)[:140])
    rm_photo = body["photo_id"]

    st, prefs0 = get_json("/api/v1/reminders/prefs?device_id=" + DEV)
    check("reminder prefs start at the implicit default version",
          st == 200 and prefs0["version"] == 0 and prefs0["is_default"] is True
          and len(prefs0["actions"]) == 5 and len(prefs0["suppress_reasons"]) == 5,
          str(prefs0)[:220])
    st, body = post_json("/api/v1/reminders/prefs", {
        "device_id": DEV, "patch": {"cooldown_s": 240, "ttl_s": 600},
        "reason": "e2e 显式改偏好"})
    check("explicit prefs patch writes version one",
          st == 200 and body["version_before"] == 0 and body["version_after"] == 1
          and len(body["diff"]) == 2, str(body)[:220])
    st, body = post_json("/api/v1/reminders/prefs", {
        "device_id": DEV, "patch": {"cooldown_s": 1}})
    check("out-of-range prefs patch rejected", st == 400, str(body)[:160])

    rm_kinds = ("vision_blocked", "vision_degraded", "vision_unknown", "vision_low")
    rm_rids = [uuid.uuid4().hex for _ in rm_kinds]
    conn = main._connect()
    try:
        for rid, kind in zip(rm_rids, rm_kinds):
            conn.execute(
                "INSERT INTO events (request_id, device_id, source, kind, status,"
                " created_at, expires_at, note, photo_id)"
                " VALUES (?,?,'camera',?,'pending',?,?,?,?)",
                (rid, DEV, kind, time.time(), time.time() + 600,
                 "模型判不准这张画面，请确认实际情况。", rm_photo))
        conn.commit()
    finally:
        conn.close()

    domr = dump_dom(browser, BASE + "/ui/#tab=reminders")
    check("reminders tab is the active panel",
          "tab-panel active" in elem_class(domr, "panel-reminders"),
          elem_class(domr, "panel-reminders"))
    check("reminders badge counts the open reminders",
          "4 条待回应" in field(domr, "remindersBadge"), field(domr, "remindersBadge"))
    # 表单值断言不了：input.value / checked 是 DOM 属性，--dump-dom 只带 HTML 属性，
    # 所以改看渲染成文本的偏好条（它和表单读的是同一份 config）。
    suppress = any_text(domr, "rmSuppress")
    check("prefs chips show the effective cooldown and ttl",
          "<b>冷却</b> 240 s" in suppress and "<b>有效期</b> 600 s" in suppress
          and "<b>开关</b> 开" in suppress, suppress[:220])
    queue = any_text(domr, "rmQueue")
    check("reminder queue lists the four open reminders",
          any_text(domr, "rmQueueCount").strip() == "· 4 条"
          and "镜头被遮挡" in queue and "把握不足" in queue, queue[:240])
    check("each reminder offers the four finite feedback actions",
          all(('data-action="%s"' % a) in queue
              for a in ("confirm", "correct", "ignore", "later"))
          and 'data-role="corrected"' in queue and "画面可用" in queue, queue[:260])
    check("reminders page documents all five rules and the gate order",
          all(w in domr for w in ("确认", "纠正", "忽略", "稍后", "恢复默认",
                                  "冷却翻倍", "闸门顺序", "同类型未收口")), "hint")

    st, body = post_json("/api/v1/reminders/feedback", {
        "device_id": DEV, "action": "correct", "request_id": rm_rids[0],
        "corrected_label": "clear", "by": "web"})
    check("correct feedback silences that reminder kind",
          st == 200 and body["version_after"] == 2
          and body["event"]["status"] == "completed"
          and "vision_blocked" in body["config"]["quiet_active"], str(body)[:240])
    conn = main._connect()
    try:
        vf = conn.execute("SELECT verdict, corrected_label FROM vision_feedback"
                          " WHERE photo_id=?", (rm_photo,)).fetchone()
    finally:
        conn.close()
    check("correct feedback also records the human verdict on the photo",
          tuple(vf or ()) == ("wrong", "clear"), str(tuple(vf or ())))

    st, body = post_json("/api/v1/reminders/feedback", {
        "device_id": DEV, "action": "later", "request_id": rm_rids[1],
        "snooze_s": 120})
    check("later feedback snoozes without closing the reminder",
          st == 200 and body["version_after"] == 3
          and body["event"]["status"] == "ack"
          and body["event"]["terminal"] is False
          and body["config"]["snoozed"] is True
          and body["event"]["ttl_left_s"] > 120, str(body)[:240])
    st, body = post_json("/api/v1/reminders/feedback", {
        "device_id": DEV, "action": "ignore", "request_id": rm_rids[2]})
    check("ignore feedback backs off the cooldown",
          st == 200 and body["version_after"] == 4
          and body["event"]["status"] == "cancelled"
          and body["config"]["cooldown_s"] == 480, str(body)[:240])
    st, body = post_json("/api/v1/reminders/feedback", {
        "device_id": DEV, "action": "confirm", "request_id": rm_rids[3]})
    check("confirm feedback dispatches a recapture task without touching prefs",
          st == 200 and body["recapture_task"]["kind"] == "camera"
          and body["version_after"] == body["version_before"]
          and body["config_changed"] is False, str(body)[:240])
    st, body = post_json("/api/v1/reminders/feedback", {
        "device_id": DEV, "action": "ignore", "request_id": rm_rids[0]})
    check("terminal reminder refuses a second feedback", st == 409, str(body)[:160])

    st, fbs = get_json("/api/v1/reminders/feedback?device_id=" + DEV)
    check("feedback log records all four actions with version deltas",
          st == 200 and fbs["total"] == 4
          and {f["action"] for f in fbs["feedback"]}
          == {"confirm", "correct", "ignore", "later"}
          and all(f["detail"] and f["created_at_str"] for f in fbs["feedback"]),
          str(fbs)[:240])
    st, one = get_json("/api/v1/reminders/feedback?device_id=" + DEV + "&action=ignore")
    check("feedback log filters by action",
          st == 200 and one["count"] == 1
          and one["feedback"][0]["action"] == "ignore", str(one)[:200])
    st, vers = get_json("/api/v1/reminders/versions?device_id=" + DEV)
    check("version history keeps every change with a diff",
          st == 200 and vers["total"] == 4 and vers["versions"][0]["version"] == 4
          and all(v["changed_at_str"] and isinstance(v["diff"], list)
                  for v in vers["versions"]), str(vers)[:240])

    st, body = post_json("/api/v1/reminders/feedback",
                         {"device_id": DEV, "action": "reset_default"})
    check("reset default clears silence and snooze",
          st == 200 and body["version_after"] == 5
          and body["config"]["quiet"] == [] and body["config"]["snoozed"] is False
          and body["config"]["cooldown_s"] == prefs0["defaults"]["cooldown_s"],
          str(body)[:240])
    st, body = post_json("/api/v1/reminders/rollback",
                         {"device_id": DEV, "version": 1})
    check("rollback writes a new version instead of deleting history",
          st == 200 and body["rolled_back_to"] == 1 and body["version_after"] == 6
          and body["config"]["cooldown_s"] == 240, str(body)[:240])
    st, vers2 = get_json("/api/v1/reminders/versions?device_id=" + DEV)
    check("rollback keeps the whole history intact",
          st == 200 and vers2["total"] == 6
          and vers2["versions"][0]["action"] == "rollback", str(vers2)[:200])
    st, body = post_json("/api/v1/reminders/rollback",
                         {"device_id": DEV, "version": 6})
    check("rollback to the current version is idempotent",
          st == 200 and body["code"] == "DUPLICATE", str(body)[:160])
    st, body = post_json("/api/v1/reminders/rollback",
                         {"device_id": DEV, "version": 99})
    check("rollback to an unknown version is 404", st == 404, str(body)[:160])

    st, cmp = get_json("/api/v1/reminders/compare?device_id=" + DEV + "&window_s=600")
    check("compare uses equal windows on both sides",
          st == 200 and cmp["window_s"] == 600
          and cmp["before"]["window_s"] == cmp["after"]["window_s"]
          and cmp["split_version"] == 6 and len(cmp["by_source"]) == len(main.SOURCE_ORDER),
          str(cmp)[:240])
    check("compare counts reminders and recapture tasks",
          cmp["before"]["reminders"] >= 4 and cmp["after"]["reminders"] == 0
          and cmp["delta"]["reminders"] == -cmp["before"]["reminders"]
          and cmp["before"]["recapture_tasks"]["total"] >= 1
          and "重复提醒" in cmp["reply"], cmp["reply"][:220])
    live = next(s for s in cmp["by_source"] if s["source"] == "live")
    check("compare marks live evidence unknown instead of zero",
          live["before_evidence"] is None and live["delta"] is None
          and live["note"], str(live)[:200])
    st, body = get_json("/api/v1/reminders/compare?device_id=esp32s3-eye-none")
    check("compare without any version explains why", st == 400, str(body)[:160])
    st, body = get_json("/api/v1/devices")
    row = next(d for d in body["devices"] if d["device_id"] == DEV)
    check("devices endpoint unchanged after reminder writes",
          set(row) == {"device_id", "uploads", "photos", "last_seen",
                       "pending_tasks", "periodic_paused"}, str(row)[:200])

    domr2 = dump_dom(browser, BASE + "/ui/#tab=reminders")
    check("prefs chips follow the rolled-back version",
          "<b>冷却</b> 240 s" in any_text(domr2, "rmSuppress"),
          any_text(domr2, "rmSuppress")[:200])
    meta = any_text(domr2, "rmPrefsMeta")
    check("prefs meta names the version source and reason",
          "第 6 版" in meta and "回退到第 1 版" in meta and "共 6 个版本" in meta,
          meta[:220])
    q2 = any_text(domr2, "rmQueue")
    check("only the snoozed reminder stays open after feedback",
          any_text(domr2, "rmQueueCount").strip() == "· 1 条"
          and "已回应" in q2 and "画面不可用" in q2,
          any_text(domr2, "rmQueueCount") + " | " + q2[:200])
    # 按 request_id 判在不在队列里，不能按类型名：纠正下拉的选项本身就叫「镜头被遮挡」。
    check("closed reminders leave the queue",
          rm_rids[1] in q2
          and all(rid not in q2 for rid in (rm_rids[0], rm_rids[2], rm_rids[3])),
          "len=%d" % len(q2))
    check("rollback cleared the snooze so the badge counts reminders again",
          "1 条待回应" in field(domr2, "remindersBadge"),
          field(domr2, "remindersBadge"))
    vtb = tbody_html(domr2, "rmVersionsBody")
    check("version table lists every version with a rollback button",
          tbody_rows(domr2, "rmVersionsBody") == 6
          and 'data-version="6"' in vtb and "回退到此版" in vtb, vtb[:260])
    check("version table shows what each version changed",
          "cooldown_s：120 → 240" in vtb and "quiet_until.vision_blocked" in vtb
          and "snooze_until" in vtb, vtb[:300])
    ftb = tbody_html(domr2, "rmFeedbackBody")
    check("feedback table records the actions and their effects",
          tbody_rows(domr2, "rmFeedbackBody") == 5
          and "确认并重拍" in ftb and "冷却 240 s → 480 s" in ftb
          and "重拍任务" in ftb and "v1 → v2" in ftb, ftb[:300])
    check("compare reply and metric table render",
          "重复提醒" in any_text(domr2, "rmCompareReply")
          and tbody_rows(domr2, "rmCompareBody") == 7,
          any_text(domr2, "rmCompareReply")[:220])
    stb = tbody_html(domr2, "rmSourceBody")
    check("multi-source increment table covers six sources",
          tbody_rows(domr2, "rmSourceBody") == len(main.SOURCE_ORDER) and "查不到" in stb
          and "直播只在内存留最新一帧" in stb, stb[:260])

    # 23) 离线与补传（第 14 周）：msg_id 幂等 + 补传元数据 → 同步报告 → #tab=sync
    #     渲染（未知不冒充在线 / 队列未上报≠0 / 在线离线必须带依据 / 策略分开列）
    #     → 真闸门注入（offline 真拒绝，清除后同 msg_id 补传成功）→ 仅展示注入
    #     （不拦请求、不冒充 4G 切换）→ 清除。
    now_s = time.time()
    old_ts = int((now_s - 300) * 1000)
    st, body = post_json("/api/v1/upload", {
        "device_id": DEV, "source": "qma6100p", "unit": "m/s^2", "ts_ms": old_ts,
        "msg_id": "e2e-sync-up-0001", "samples": make_samples(2)})
    check("sync seed backfilled upload accepted",
          st == 201 and body.get("idempotent") is False
          and body.get("msg_id") == "e2e-sync-up-0001", str(body)[:160])
    st, body = post_json("/api/v1/upload", {
        "device_id": DEV, "source": "qma6100p", "unit": "m/s^2", "ts_ms": old_ts,
        "msg_id": "e2e-sync-up-0001", "samples": make_samples(2)})
    check("same msg_id resend is idempotent (200, same upload id)",
          st == 200 and body.get("idempotent") is True, str(body)[:160])
    sync_up_id = body["upload_id"]

    old_photo_ts = int((now_s - 90) * 1000)
    st, body = post_jpeg(
        "/api/v1/photos?device_id=%s&w=320&h=240&ts_ms=%d&msg_id=e2e-sync-ph-0001"
        % (DEV, old_photo_ts), jpeg_bytes(200, 0x55))
    check("sync seed backfilled photo accepted",
          st == 201 and body.get("msg_id") == "e2e-sync-ph-0001"
          and body["photo"].get("backfilled") is True, str(body)[:200])
    st, body = post_json("/api/v1/observations", {
        "device_id": DEV, "source": "clock", "ok": True,
        "detail": "SNTP 已同步（e2e 补传）", "ts_ms": int((now_s - 120) * 1000),
        "msg_id": "e2e-sync-obs-0001"})
    check("sync seed backfilled observation accepted",
          st == 201 and body.get("idempotent") is False
          and body["observation"].get("backfilled") is True, str(body)[:200])

    st, rep = post_json("/api/v1/sync/report", {
        "device_id": DEV, "event": "periodic", "link_state": "online",
        "pending": 2, "flushed": 7, "dropped": 0, "rejected": 1,
        "queue_limit": 50, "bytes_used": 2048,
        "oldest_ts_ms": old_ts, "newest_ts_ms": int(now_s * 1000),
        "detail": "E2E 周期报告", "msg_id": "e2e-sync-rep-0001"})
    check("sync report accepted", st == 201 and rep["report"]["pending"] == 2,
          str(rep)[:200])
    st, rep2 = post_json("/api/v1/sync/report", {
        "device_id": DEV, "event": "periodic", "msg_id": "e2e-sync-rep-0001"})
    check("sync report resend is idempotent",
          st == 200 and rep2.get("idempotent") is True, str(rep2)[:160])

    doms1 = dump_dom(browser, BASE + "/ui/#tab=sync")
    check("sync tab is the active panel",
          "tab-panel active" in elem_class(doms1, "panel-sync"),
          elem_class(doms1, "panel-sync"))
    b1 = field(doms1, "syncBadge")
    check("sync badge says online with device-reported basis",
          "在线（板端自述）" in b1 and "板端同步报告" in b1, b1)
    ln = any_text(doms1, "syncLink")
    check("link card states the basis (source=device_reported, self-report online)",
          "source=device_reported" in ln and "自述 online" in ln, ln[:260])
    ob = any_text(doms1, "syncOutbox")
    check("outbox card shows board-reported water marks",
          "pending 2 / 队列上限 50" in ob and "已补传 flushed 7" in ob
          and "被拒 rejected 1" in ob and "板端自报" in ob, ob[:260])
    cnt = any_text(doms1, "syncCounts")
    check("sync counts summarize link / queue / injection",
          "<b>链路</b> 在线（板端自述）" in cnt and "<b>待发</b> 2" in cnt
          and "<b>注入</b> 无" in cnt, cnt[:260])
    mtb = tbody_html(doms1, "syncMessagesBody")
    check("message flow marks the old messages as backfilled with delay",
          tbody_rows(doms1, "syncMessagesBody") >= 3
          and "msg_id e2e-sync-up-0001" in mtb and "补传" in mtb
          and "超阈值" in mtb and "按原观测时间" in mtb, mtb[:320])
    ptb = tbody_html(doms1, "syncPolicyBody")
    check("policy table separates raw retention from control ttl",
          tbody_rows(doms1, "syncPolicyBody") == 8
          and "原始数据保留" in ptb and "控制指令有效期" in ptb
          and "采样批次与样本" in ptb and "采集任务默认超时" in ptb, ptb[:300])
    selh = inner_html(doms1, "syncInjectMode")
    check("inject mode selector marks gate vs display-only modes",
          "offline" in selh and "reject503" in selh and "rate429" in selh
          and "queue_full_hint" in selh and "switching_notice" in selh
          and "[真闸门]" in selh and "[仅展示]" in selh, selh[:260])
    check("trace section exists in the sync panel",
          'id="syncTraceBody"' in doms1 and 'id="syncTraceBtn"' in doms1, "")

    st, tr = get_json("/api/v1/trace?q=e2e-sync-up-0001")
    check("trace finds the upload by msg_id",
          st == 200 and tr["count"] == 1 and tr["matches"][0]["_table"] == "uploads",
          str(tr)[:200])
    st, tr = get_json("/api/v1/trace?q=%d" % sync_up_id)
    check("trace finds the upload by row id (once, despite idempotent resend)",
          st == 200 and any(m["_table"] == "uploads" and m["id"] == sync_up_id
                            for m in tr["matches"]), str(tr)[:200])

    # 真闸门：offline 注入期间上传被真实拒绝（503 + X-Injected-Fault），清除后同 msg_id 可补传
    st, inj = post_json("/api/v1/sync/inject", {
        "device_id": DEV, "mode": "offline", "duration_s": 60,
        "reason": "E2E 模拟断网"})
    check("offline injection registered as a real gate",
          st == 201 and inj["injection"]["affects_gate"] is True
          and inj["injection"]["kind"] == "gate", str(inj)[:200])
    gate_status, gate_hdr, gate_body = 0, "", ""
    try:
        req = urllib.request.Request(
            BASE + "/api/v1/upload",
            data=json.dumps({
                "device_id": DEV, "source": "qma6100p", "unit": "m/s^2",
                "ts_ms": int(time.time() * 1000), "msg_id": "e2e-sync-gate-0001",
                "samples": make_samples(2)}).encode("utf-8"),
            method="POST", headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                gate_status = resp.status
        except urllib.error.HTTPError as exc:
            gate_status = exc.code
            gate_hdr = exc.headers.get("X-Injected-Fault", "")
            gate_body = exc.read().decode("utf-8")
    except Exception as exc:                       # noqa: BLE001
        gate_body = str(exc)
    check("offline gate really rejects an upload (503 + X-Injected-Fault)",
          gate_status == 503 and gate_hdr == "offline"
          and "INJECTED_OFFLINE" in gate_body,
          "%s %s %s" % (gate_status, gate_hdr, gate_body[:120]))

    doms2 = dump_dom(browser, BASE + "/ui/#tab=sync")
    b2 = field(doms2, "syncBadge")
    check("sync badge flips to injected offline while the gate is active",
          "离线（注入）" in b2 and "故障注入模拟" in b2, b2)
    l2 = any_text(doms2, "syncLink")
    check("link card marks the offline as injected, not observed",
          "source=injected" in l2 and "不是现场观测" in l2, l2[:260])
    ib2 = field(doms2, "syncInjectBadge")
    check("inject badge names the active gate",
          "真闸门注入中" in ib2 and "模拟断网" in ib2, ib2)
    inj2 = any_text(doms2, "syncInjection")
    check("injection card states affects_gate and display_only flags",
          "affects_gate=true" in inj2 and "display_only=false" in inj2
          and "E2E 模拟断网" in inj2, inj2[:260])

    st, cleared = delete_json("/api/v1/sync/inject/" + DEV)
    check("offline gate cleared",
          st == 200 and cleared.get("cleared") == 1, str(cleared)[:120])
    st, body = post_json("/api/v1/upload", {
        "device_id": DEV, "source": "qma6100p", "unit": "m/s^2",
        "ts_ms": old_ts, "msg_id": "e2e-sync-gate-0001",
        "samples": make_samples(2)})
    check("after clearing the gate the same msg_id uploads (backfill)",
          st == 201 and body.get("idempotent") is False, str(body)[:160])

    # 仅展示注入：不拦请求、不冒充 4G，且把刚才的 offline 行顶成 superseded
    st, inj3 = post_json("/api/v1/sync/inject", {
        "device_id": DEV, "mode": "switching_notice", "duration_s": 60})
    check("switching_notice injection is display-only",
          st == 201 and inj3["affects_gate"] is False
          and inj3["injection"]["display_only"] is True, str(inj3)[:200])
    st, body = post_json("/api/v1/upload", {
        "device_id": DEV, "source": "qma6100p", "unit": "m/s^2",
        "ts_ms": int(time.time() * 1000), "msg_id": "e2e-sync-hint-up-0001",
        "samples": make_samples(2)})
    check("display-only injection does not block uploads", st == 201,
          str(body)[:140])
    doms3 = dump_dom(browser, BASE + "/ui/#tab=sync")
    nt = any_text(doms3, "syncNotices")
    check("display-only notice is shown and marked display-only",
          "仅展示 · 不拦请求" in nt and "不会发生真实网络切换" in nt, nt[:260])
    b3 = field(doms3, "syncBadge")
    check("display-only injection does not fake an offline link",
          "在线（板端自述）" in b3 and "故障注入模拟" not in b3, b3)
    ib3 = field(doms3, "syncInjectBadge")
    check("inject badge names the display-only mode",
          "仅展示注入中" in ib3 and "网络切换提示" in ib3, ib3)
    itb = tbody_html(doms3, "syncInjectionsBody")
    check("injection history shows the cleared gate and the active hint",
          tbody_rows(doms3, "syncInjectionsBody") >= 2
          and "手动清除" in itb and "生效中" in itb, itb[:320])

    st, cleared = delete_json("/api/v1/sync/inject/" + DEV)
    check("display-only injection cleared",
          st == 200 and cleared.get("cleared") == 1, str(cleared)[:120])
    doms4 = dump_dom(browser, BASE + "/ui/#tab=sync")
    ib4 = field(doms4, "syncInjectBadge")
    inj4 = any_text(doms4, "syncInjection")
    check("after clearing, the panel shows no active injection",
          "无注入" in ib4 and "当前没有生效中的注入" in inj4,
          ib4 + " | " + inj4[:160])
    check("notices box is empty after clearing",
          "没有仅展示类注入提示" in any_text(doms4, "syncNotices"),
          any_text(doms4, "syncNotices")[:160])
    st, body = get_json("/api/v1/devices")
    row = next(d for d in body["devices"] if d["device_id"] == DEV)
    check("devices endpoint unchanged after sync writes",
          set(row) == {"device_id", "uploads", "photos", "last_seen",
                       "pending_tasks", "periodic_paused"}, str(row)[:200])

    # 20) 画廊分页：照片多于 12 张时首屏只渲染最近 12 张，更早的照片通过「加载更多」按钮翻出
    gal_ids = []
    for i in range(13):
        st, body = post_jpeg(
            "/api/v1/photos?device_id=%s&w=640&h=480&ts_ms=%d"
            % (DEV, int(time.time() * 1000)), jpeg_bytes(64 + i, 0x21 + i))
        assert st == 201, body
        gal_ids.append(body["photo_id"])
    st, full = get_json("/api/v1/photos?device_id=%s&limit=200" % DEV)
    rows_total = full["total"] + full["purged_total"]
    newest12 = sorted(gal_ids, reverse=True)[:12]
    dom_more = dump_dom(browser, BASE + "/ui/")
    grid_more = any_text(dom_more, "photoGrid")
    shown_ids = [int(x) for x in re.findall(r'data-photo-id="(\d+)"', grid_more)]
    check("gallery page 1 shows the newest 12 photos only",
          len(shown_ids) == 12 and shown_ids == newest12, str(shown_ids)[:200])
    check("13th photo waits in later page",
          ('data-photo-id="%d"' % gal_ids[0]) not in grid_more,
          "oldest of the 13 new photos should not be on page 1")
    more_btn = re.search(r'<button[^>]*id="photoMore"[^>]*>(.*?)</button>', dom_more, re.S)
    more_head = re.split(r'>', more_btn.group(0))[0] if more_btn else ""
    check("load-more button is shown with counts",
          more_btn is not None and "hidden" not in more_head
          and ("加载更多（已显示 12 / %d 条）" % rows_total) in more_btn.group(1),
          (more_btn.group(0)[:200] if more_btn else "photoMore button missing"))
    check("photo info reports the full total beyond page 1",
          ("共 %d 张有效" % full["total"]) in field(dom_more, "photoInfo"),
          field(dom_more, "photoInfo"))

    # 21) E4：断网下发按需采集。任务状态不被改写，但页面必须同时说明
    #     「当前无法下发 / 过期不补执行 / 控制任务不入 outbox / 观测可补传」。
    st, inj_e4 = post_json("/api/v1/sync/inject", {
        "device_id": DEV, "mode": "offline", "duration_s": 120,
        "reason": "E4 UI 离线任务提示回归"})
    check("E4 offline injection armed", st == 201, str(inj_e4)[:140])
    st, created_e4 = post_json("/api/v1/tasks", {
        "device_id": DEV, "source": "e4test", "sample_count": 1,
        "sample_rate_hz": 10, "unit": "m/s^2", "timeout_s": 5})
    check("E4 task created while injected offline",
          st == 201 and created_e4["task"]["status"] == "submitted", str(created_e4)[:180])
    rid_e4 = created_e4["task"]["request_id"]
    d_e4 = created_e4["task"]["dispatch"]
    check("E4 API exposes offline submit snapshot without changing task state",
          d_e4["submit_link"]["state"] == "offline"
          and d_e4["submit_link"]["source"] == "injected"
          and d_e4["current_link"]["state"] == "offline"
          and d_e4["never_dispatched"] is True, str(d_e4)[:260])
    dom_e4 = dump_dom(browser, BASE + "/ui/")
    hint_e4 = any_text(dom_e4, "taskDispatchHint")
    check("E4 offline task badge and status say cannot dispatch now",
          "设备离线" in field(dom_e4, "taskBadge")
          and "当前无法下发" in field(dom_e4, "taskStatus"),
          "%s | %s" % (field(dom_e4, "taskBadge"), field(dom_e4, "taskStatus"))[:240])
    check("E4 task-level warning separates unexpired recovery from expiry",
          "任务已提交" in hint_e4 and "若到期前未恢复" in hint_e4
          and "不会补执行" in hint_e4 and "链路未知" not in hint_e4, hint_e4[:320])
    check("E4 warning separates task commands from observation backfill",
          "任务命令不会进入 outbox" in hint_e4 and "原观测时间补传" in hint_e4
          and "观测级补传" in hint_e4 and "不会让本任务完成" in hint_e4,
          hint_e4[:360])

    # 让任务到期：即使断网仍在，页面也必须明确是「未下发即超时」，而不是采集失败。
    conn = main._connect()
    try:
        conn.execute("UPDATE tasks SET expires_at=? WHERE request_id=?",
                     (time.time() - 1, rid_e4))
        conn.commit()
    finally:
        conn.close()
    dom_e4_to = dump_dom(browser, BASE + "/ui/")
    hint_e4_to = any_text(dom_e4_to, "taskDispatchHint")
    check("E4 expired-without-dispatch task keeps truthful terminal state",
          "超时 · 未下发" in field(dom_e4_to, "taskBadge")
          and "状态码 timeout" in field(dom_e4_to, "taskStatus"),
          "%s | %s" % (field(dom_e4_to, "taskBadge"),
                       field(dom_e4_to, "taskStatus"))[:240])
    check("E4 timeout explains offline never-dispatched, not capture failure",
          "有效期内未被板端领取" in hint_e4_to
          and "不会再次下发或补执行" in hint_e4_to
          and "创建任务时判定设备离线" in hint_e4_to
          and "不是采集失败" in hint_e4_to, hint_e4_to[:360])

    # 恢复链路后，创建时的离线证据仍保留（不能拿现在的在线反推历史）。
    st, cleared_e4 = delete_json("/api/v1/sync/inject/" + DEV)
    check("E4 offline injection cleared", st == 200, str(cleared_e4)[:120])
    dom_e4_after = dump_dom(browser, BASE + "/ui/")
    hint_e4_after = any_text(dom_e4_after, "taskDispatchHint")
    check("E4 offline evidence survives link recovery",
          "超时 · 未下发" in field(dom_e4_after, "taskBadge")
          and "创建任务时判定设备离线" in hint_e4_after
          and "故障注入模拟" in hint_e4_after, hint_e4_after[:320])
    st, next_e4 = get_json("/api/v1/tasks/next?device_id=" + DEV)
    check("E4 expired offline task is never dispatched after recovery",
          st == 200 and (not next_e4.get("found")
                         or next_e4["task"]["request_id"] != rid_e4),
          str(next_e4)[:160])

    print("\nALL %d UI E2E CHECKS PASSED" % len(PASSED))


if __name__ == "__main__":
    code = 0
    try:
        main_run()
    except Exception as exc:                      # noqa: BLE001 - 自检脚本要打印原因
        print("\n[FAIL] %s: %s" % (type(exc).__name__, exc))
        code = 1
    finally:
        sys.stdout.flush()      # os._exit 不会刷新缓冲，必须手动 flush
        sys.stderr.flush()
        os._exit(code)          # 直接退出，避免 uvicorn 线程阻塞进程
