# -*- coding: utf-8 -*-
"""
ESP32-S3-EYE 真实传感数据接收与存储服务（Web 平台端，FastAPI）

本文件是"板端 -> 平台"链路中的**服务端接收程序**（本地电脑运行）：
  * 接收开发板通过 HTTP POST 上传的 IMU 传感数据批次
  * 校验 设备来源 / 单位 / 时间 等关键字段（非法返回 400 + 原因，便于板端提示）
  * 存入 SQLite（标准库，零额外 DB 依赖）
  * 提供查询接口与一个实时读库的最小 Web 页面（数值不写死）

数据约定（与板端上传逻辑保持一致）：
  POST /api/v1/upload
  {
    "device_id": "esp32s3-eye-0001",   # 本组设备唯一标识
    "source":    "qma6100p",            # 传感源型号
    "unit":      "m/s^2",               # ax/ay/az 的单位
    "ts_ms":     1767123456789,         # 板端 NTP 同步后的采样起点时间戳(epoch ms)
    "request_id": "8f3c...",            # 可选：按需采集任务 id（manual 批次才有）
    "trigger":   "manual",              # 可选：periodic(周期上报) / manual(按需采集)
    "samples": [
        {"i": 0, "t_ms": 0,    "ax": 0.02, "ay": -0.15, "az": 9.81},
        {"i": 1, "t_ms": 10,   "ax": 0.03, "ay": -0.14, "az": 9.80}
    ]
  }

按需采集任务（manual capture task）—— 对应 Web 上「采集一次最新数据」按钮：
  * Web 侧：POST /api/v1/tasks 创建任务 → GET /api/v1/tasks/{request_id} 追踪状态
  * 板端侧：GET /api/v1/tasks/next?device_id=… 轮询取任务 → 采集一次 → 带 request_id 回传
  状态机：submitted → dispatched → acked → completed；失败为 failed，过期未完成变 timeout。
  request_id 是任务主键，并贯穿任务、回执、上传与样本（uploads.request_id 部分唯一索引保证幂等：
  同一 request_id 重复上传不会重复写样本）。
  鉴权范围：Web 侧接口不做 Token 校验（与既有查询接口一致）；设备侧接口
  （/api/v1/upload、/api/v1/tasks/next、/tasks/{id}/ack、/tasks/{id}/fail）在设置了 SENSOR_TOKEN
  时才要求 Bearer Token。

实时拍照（kind=camera）—— 对应 Web 上「拍一张照片」按钮：
  * Web 侧：POST /api/v1/tasks {kind:"camera"} 创建任务 → 轮询任务详情 → 刷新画廊
  * 板端侧：领到 camera 任务后拍一帧 JPEG，POST /api/v1/photos?device_id=…&request_id=… 上传
  * 服务端：图片原样落盘 server/photos/<device_id>/<photo_id>.jpg，元数据进 photos 表，
    并在同一事务里把任务置 completed（幂等：同一 request_id 重复上传不会重复存图）
  查询/管理接口：GET /api/v1/photos（列表）· GET /api/v1/photos/{id}（JPEG 字节）
  · DELETE /api/v1/photos/{id}（删库行 + 删文件）· GET /api/v1/photos/deletions（照片去向台账）。
  隐私保留：照片默认只留 SENSOR_PHOTO_RETENTION_DAYS 天（默认 7，<=0 关闭），且每台设备
  至少保留最近 SENSOR_PHOTO_MIN_KEEP 张（默认 10）；超过 SENSOR_PHOTO_MAX_AGE_DAYS 天
  （默认 30）无条件失效。列表 / 取图 / health / 上传成功时惰性清理，另有常驻线程每
  SENSOR_PHOTO_CLEANUP_INTERVAL_S 秒（默认 3600）清一次：磁盘 JPEG 删除、库行转
  purged_at 失效墓碑（画廊显示「已失效」留历史），DELETE 才彻底抹掉库行。
  POST /api/v1/photos/cleanup 可手动清一次。
  照片去向台账：每次「照片消失」（DELETE 物理删行 / 保留期自动失效）都往 photo_deletions
  追加一行（理由、发起方 IP、删前是否已是墓碑、JPEG 是否真的删掉），只增不改。
  为什么要它：photos 行被删之后就没有任何痕迹，事后无从区分「过期自动销毁」和「有人点了删除」。

采集权限/审计（第 7 周缺口补齐）：
  * capture_sessions：一次采集一行，记录 actor/auth_mode/permission/allowed、
    requested/authorized/dispatched/acked/completed 时间、capture_ts_ms、photo_id、quality；
  * capture_audit：只追加的事件流水（requested/authorized/denied/dispatched/acked/
    completed/failed/timeout/quality/duplicate_request/backfilled），拒绝也留痕；
  * SENSOR_AUTH_MODE=open（默认）只记录不拦截；=token 时 POST /tasks（camera）要求
    Bearer：SENSOR_OPERATOR_TOKEN / SENSOR_ADMIN_TOKEN / SENSOR_VIEWER_TOKEN；
  * Agent take_photo 走进程内 create_agent_camera_task，auth_mode=agent-whitelist；
  * 查询：GET /api/v1/captures、/api/v1/captures/{request_id}、/api/v1/auth/status。

摄像头实时直播（live camera）—— 对应板端长按 Button A 的「实时画面」：
  * 板端侧：长按 Button A 开启后，live_stream_task 循环「拍一帧 JPEG → POST /api/v1/live」
    （约 2-4 fps，body 即 JPEG 字节，带 device_id/ts_ms/w/h 查询参数），再长按一次停止。
  * 服务端：**只在内存里保留每台设备的最新一帧**（不落盘、不进 photos 表、不建任务），
    Web 侧 GET /api/v1/live 看状态、GET /api/v1/live/frame 取最新一帧 JPEG，
    <img> 按 seq 轮询即形成实时画面。直播是连续流，刻意不做逐帧 ACK/幂等：
    丢一帧下一帧立刻补上，服务端重启/板端断网只是画面停在最后一帧（active=false）。
  超过 LIVE_TIMEOUT_S 没有新帧即视为「已停止推流」（板端被按键停止 / 断网 / 掉电）。
  内存里最多保留 LIVE_MAX_DEVICES 台设备的帧（每帧 ≤LIVE_MAX_FRAME_BYTES），
  超过 LIVE_STALE_EVICT_S 无新帧或超出台数上限时淘汰最久未推流的那台 ——
  否则内存只增不减，而 device_id 来自（默认免鉴权的）POST，是一处内存放大点。

运行（本地电脑）：
  python server/main.py          # 默认 http://127.0.0.1:8000
可用环境变量覆盖：SENSOR_HOST / SENSOR_PORT / SENSOR_DB / SENSOR_TOKEN
（SENSOR_TOKEN 为空=不鉴权，仅局域网联调；非空=要求 Bearer Token）
"""

import hashlib
import hmac
import html
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime

from fastapi import FastAPI, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

try:
    import capture_service as capture_svc
except ImportError:                      # 以 server.main 包布局导入时
    from server import capture_service as capture_svc

# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
HOST = os.environ.get("SENSOR_HOST", "0.0.0.0")
PORT = int(os.environ.get("SENSOR_PORT", "8000"))
# 第 15/17/18 周：版本冻结标识（/api/v1/versions 与 release_candidate 文档共用）。
SERVER_VERSION = "v1.0.0-rc1"
FW_EXPECTED_VERSION = "week18-rc1"

# 可选上传鉴权：为空则不做校验（仅局域网联调）；非空则要求 Bearer Token
SENSOR_TOKEN = os.environ.get("SENSOR_TOKEN", "").strip()

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_DATA_DIR = os.path.join(_BASE_DIR, "data")
DB_PATH = os.environ.get(
    "SENSOR_DB", os.path.join(_DATA_DIR, "upload.db")
)
# sqlite 写锁等待上限（毫秒）：与 sqlite3.connect(timeout=) 同义，显式写出来是为了
# 让「撞锁时等多久」一眼可见（真正生效的设置在 _tune_conn 里）。
DB_BUSY_TIMEOUT_MS = 10000

# 限制与常量
MAX_DEVICE_ID_LEN = 64
MAX_SOURCE_LEN = 32
MAX_SAMPLES_PER_BATCH = 2000          # 单批最多样本数（板端约 100 Hz，分批上传）
MAX_BODY_BYTES = 2 * 1024 * 1024      # 单次请求体上限 2 MB
# 通用 JSON 接口（events / tasks 这些小对象）的请求体上限。
# 这几个接口过去直接 `await request.json()`，**完全没有上限** —— 几百 MB 的 body
# 会先被读进内存，才轮到任何字段校验，等于一个免鉴权的内存放大点（见 _read_body_limited）。
MAX_JSON_BODY_BYTES = 64 * 1024       # 64 KiB
SUPPORTED_AXES = ("ax", "ay", "az")

# ---------------------------------------------------------------------------
# 板端语音（ESP32-S3-EYE 数字 I2S 麦克风 → 上传 → 电脑本地离线识别）
#   板端：BOOT 键触发 → 录 5 s 16 kHz/16 bit 单声道 → POST /api/v1/voice
#   服务端：音频落盘 server/data/voice/、识别结果入库 voice_notes
#   网页：/api/v1/voice/latest 轮询，拿到文字后填进语音助手输入框
#   识别引擎见 voice_asr.py（Vosk，无 Key、纯离线；缺库/缺模型时降级为
#   asr_unavailable，音频仍保存，不影晌其它接口）
# ---------------------------------------------------------------------------
VOICE_API_PATH = "/api/v1/voice"
VOICE_DIR = (os.environ.get("SENSOR_VOICE_DIR")
             or os.path.join(_DATA_DIR, "voice"))
MAX_VOICE_BYTES = 2 * 1024 * 1024     # 16 kHz/16 bit 单声道约 65 s，足够 5 s 录音
VOICE_DEFAULT_RATE = 16000
VOICE_SOURCE_DEVICE = "device"
VOICE_SOURCE_UPLOAD = "upload"
VOICE_MAX_LIMIT = 50                  # /api/v1/voice/latest 单次最多返回条数

# /api/v1/window（实时波形）上限：
#   300 s × 100 Hz = 30000 点，这里限 12000 点（约 120 s @100Hz）避免响应过大
MAX_WINDOW_SECONDS = 300
MAX_WINDOW_POINTS = 12000

# ---------------------------------------------------------------------------
# 按需采集任务（manual capture task）参数与状态
# ---------------------------------------------------------------------------
TASK_DEFAULT_SOURCE = "qma6100p"     # 沿用板端真实传感源
TASK_DEFAULT_UNIT = "m/s^2"
TASK_DEFAULT_RATE_HZ = 100           # QMA6100P 100 Hz → 100 点约为 1 s 数据
TASK_DEFAULT_COUNT = 100
TASK_DEFAULT_TIMEOUT_S = 60
TASK_MIN_RATE_HZ, TASK_MAX_RATE_HZ = 10, 200
TASK_MIN_TIMEOUT_S, TASK_MAX_TIMEOUT_S = 5, 600
TASK_TERMINAL_STATES = ("completed", "failed", "timeout", "cancelled")
TASK_STATUS_CN = {
    "submitted": "已提交",
    "dispatched": "已下发",
    "acked": "设备接收",
    "completed": "完成",
    "failed": "失败",
    "timeout": "超时",
    "cancelled": "已取消",
}
# 任务类型 kind（Web 三个按钮共用同一套任务链路与状态机）：
#   capture = 按需采集一批数据（「采集一次最新数据」），靠带 request_id 的上传收尾；
#   camera  = 按需拍一帧 JPEG（「拍一张照片」），靠带 request_id 的照片上传收尾；
#   pause   = 暂停板端周期上报（「暂停周期」）；
#   resume  = 提前恢复周期上报（「恢复周期」）。
# pause/resume 不产生观测数据，无法靠 upload 收尾，改由板端确认「已生效」的
# POST /api/v1/tasks/{id}/applied 收尾（完成后同事务写 device_control）。
TASK_KIND_CAPTURE = "capture"
TASK_KIND_CAMERA = "camera"
TASK_KIND_PAUSE = "pause"
TASK_KIND_RESUME = "resume"
TASK_KIND_PREVIEW = "preview"
TASK_KINDS = (TASK_KIND_CAPTURE, TASK_KIND_CAMERA, TASK_KIND_PAUSE, TASK_KIND_RESUME, TASK_KIND_PREVIEW)
TASK_KIND_CN = {
    TASK_KIND_CAPTURE: "按需采集",
    TASK_KIND_CAMERA: "实时拍照",
    TASK_KIND_PAUSE: "暂停周期上报",
    TASK_KIND_RESUME: "恢复周期上报",
    TASK_KIND_PREVIEW: "本地预览",
}
# preview 也走「控制类」收尾（板端 /applied），但不产生 device_control 状态：
# 它只切换板端 LCD 预览开关，不影响 periodic_paused。
TASK_CONTROL_KINDS = (TASK_KIND_PAUSE, TASK_KIND_RESUME, TASK_KIND_PREVIEW)

# 暂停时长（秒）：到点板端自愈恢复、服务端惰性归零，忘点「恢复周期」也不会永久哑掉。
PAUSE_DEFAULT_S = 120
PAUSE_MIN_S, PAUSE_MAX_S = 5, 600

# 实时拍照（kind=camera）：板端拍一帧 JPEG 后 POST /api/v1/photos（body 即 JPEG 字节）。
# 图片按 device_id 分目录落盘（server/photos/<device_id>/<photo_id>.jpg），
# 元数据进 photos 表；带 request_id 时在同一事务里把 camera 任务置 completed，
# 与「上传样本收尾采集任务」完全同一哲学（store_upload）。
PHOTO_DIR = os.environ.get("SENSOR_PHOTO_DIR") or os.path.join(_BASE_DIR, "photos")
MAX_PHOTO_BYTES = 512 * 1024          # 单张 JPEG 上限 512 KiB（640x480 约 20-60 KB）
PHOTO_DEFAULT_LIMIT = 20              # GET /api/v1/photos 默认返回张数
PHOTO_MAX_LIMIT = 200
PHOTO_JPEG_MAGIC = b"\xff\xd8\xff"    # JPEG SOI + 首个 marker，用于拒绝非图片 body
PHOTO_MAX_NOTE_LEN = 200
PHOTO_ID_RE = re.compile(r"^\d{1,18}$")

# 照片来源（photos.origin）。与 tasks.source（传感器源 qma6100p）不是一回事：
# source 回答「数据从哪个传感器来」，origin 回答「谁按下的快门」。
#   web_manual 网页手动单拍   web_timer 定时轮拍（第 13 周）
#   agent      自然语言 Agent device    板端直传（没有任务号的调试上传）
PHOTO_ORIGIN_WEB = "web_manual"
PHOTO_ORIGIN_TIMER = "web_timer"
PHOTO_ORIGIN_AGENT = "agent"
PHOTO_ORIGIN_DEVICE = "device"
PHOTO_ORIGINS = (PHOTO_ORIGIN_WEB, PHOTO_ORIGIN_TIMER,
                 PHOTO_ORIGIN_AGENT, PHOTO_ORIGIN_DEVICE)
PHOTO_ORIGIN_CN = {
    PHOTO_ORIGIN_WEB: "网页单拍",
    PHOTO_ORIGIN_TIMER: "定时轮拍",
    PHOTO_ORIGIN_AGENT: "Agent 拍照",
    PHOTO_ORIGIN_DEVICE: "板端直传",
}

# 单张照片的保留期（天）：由拍照任务携带，落在 photos.expires_at 上。
# 与全局 SENSOR_PHOTO_RETENTION_DAYS 并存 —— 显式指定的按 expires_at 无条件失效，
# 没指定的继续走「全局天数 + 每设备至少保留 N 张」。
PHOTO_RETENTION_MIN_DAYS, PHOTO_RETENTION_MAX_DAYS = 1, 365
PHOTO_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

# 定时轮拍（photo_timers）：服务端按固定间隔替设备建 kind=camera 任务。
# 板端只认「领任务 → 拍 → 上传」，因此固件一行都不用改 —— 调度完全在服务端。
#
# 间隔下限 60 s 是刻意留的余量：板端 3 s 轮询、单帧拍摄 + 上传通常 1-3 s，
# 但如果上一拍还没走完就发下一拍，只会在服务端去重里撞成 duplicate（白记一笔）。
# 上限 24 h 覆盖「每天一张」的长期观测。
TIMER_MIN_INTERVAL_S, TIMER_MAX_INTERVAL_S = 60, 86400
TIMER_MIN_BATCH, TIMER_MAX_BATCH = 1, 1000
# 单条指令 TTL：服务端允许 5 s 起，但 3 s 轮询 + 拍摄上传的实际情况决定
# 低于 30 s 会「还没领到就 timeout」，定时器这里直接卡到 30 s。
TIMER_MIN_TTL_S, TIMER_MAX_TTL_S = 30, 600
TIMER_DEFAULT_TTL_S = 120
TIMER_TICK_S = float(os.environ.get("SENSOR_PHOTO_TIMER_TICK_S", "2"))
# 连续建任务失败（DB 错、参数非法）达到这个次数就自动停，避免每 2 s 刷一条错误日志。
TIMER_MAX_FAIL_STREAK = 3
# 定时任务的 source 必须与网页单拍不同：POST /tasks 的去重键是
# device + source + kind，共用 source 会让「手动点一下」把排队中的定时任务顶掉
# （返回 duplicate 却不建新任务），反之亦然。
# 网页单拍沿用 TASK_DEFAULT_SOURCE（qma6100p），这里用独立的 web_timer。
TIMER_SOURCE = "web_timer"
TIMER_CONFIG_PREFIX = "timer-v1"

# 隐私保留：照片只在服务器上留一段时间（默认 7 天，<=0 表示关闭自动清理），
# 且**每台设备至少保留最近 N 张** —— 即使全部超期也不会把画廊清空。
# 清理由读路径（列表 / 取图 / health）与上传成功后惰性触发，另加一条常驻定时线程
# 兜底：没有任何请求的安静服务上惰性清理永远不跑，老照片就永远删不掉。
# 删除动作幂等（第二遍删不到东西、文件缺失只记日志），多 worker / reload 下
# 各跑各的循环也不破坏正确性。删的是「库行 + 磁盘 JPEG」两处，缺一不可。
PHOTO_RETENTION_DAYS = float(os.environ.get("SENSOR_PHOTO_RETENTION_DAYS", "7"))
PHOTO_RETENTION_MIN_KEEP = int(os.environ.get("SENSOR_PHOTO_MIN_KEEP", "10"))
# 硬上限：超过即无条件删（含最少保留豁免内的老照片），0 = 关闭。
PHOTO_MAX_AGE_DAYS = float(os.environ.get("SENSOR_PHOTO_MAX_AGE_DAYS", "30"))
PHOTO_CLEANUP_INTERVAL_S = float(os.environ.get("SENSOR_PHOTO_CLEANUP_INTERVAL_S", "3600"))

# 数据采集历史（GET /api/v1/uploads*）：uploads 一行 = 一批采集数据
# （周期上报一批 / 手动采集一批）。/api/v1/latest 只回答「最近一批」，
# 这两个接口回答「历史上都采过哪些批、每批采到了什么」。
UPLOAD_DEFAULT_LIMIT = 20              # 列表默认返回批次数
UPLOAD_MAX_LIMIT = 200
UPLOAD_SAMPLE_DEFAULT_LIMIT = 2000     # 单批样本默认返回条数（板端单批上限 600 点）
UPLOAD_SAMPLE_MAX_LIMIT = 5000
UPLOAD_ID_RE = re.compile(r"^\d{1,18}$")

# request_id 允许的字符集（uuid4().hex 天然满足，也兼容自定 id）
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,64}$")

# device_id 允许的字符集：与 _safe_device_dir() 的落盘规则保持一致（字母/数字/点/横线/下划线）。
# 为什么要在这里卡住：device_id 由板端上报，会被拼进首页 HTML（index()）和
# server/photos/<device_id>/ 目录名 —— 白名单一次同时挡住存储型 XSS 与目录穿越，
# 比在每个输出点补转义更不容易漏（板端 id 形如 esp32s3-eye-0001，天然满足）。
DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")

# 「板端时钟是否可信」的判据。
# 板端 SNTP 成功之前 gettimeofday() 返回的只是**开机以来的时间**，不是真实 epoch
# （固件 main.c:5820-5824 的会话锚点就是这么取的），因此它约等于 0 而不是 1.7e12。
# 拿这种 ts_ms 去和 task.created_at 比大小没有任何意义：判据恒成立，
# 「网段里没有可用 NTP」的现场就永远做不了按需采集（会被误判成「上传的数据是陈旧的」）。
# 固件侧对所有「本地消费 epoch」的地方都用 s_time_synced 守卫过
# （main.c:4042 / 4191 / 4505），但上报给服务端的 ts_ms 本身无法自卫 ——
# 所以这条判据只服务端兜得住：看起来不像真实毫秒时间的 ts_ms 一律不参与新鲜度比较。
EPOCH_SANE_MS = 1_600_000_000_000   # 2020-09-13；低于它视为「板端时钟未同步」
# 第 10 周补传口径：板端时钟可信且不超前于服务端接收时刻（允许少量时钟偏差）时，
# 状态新鲜度/数据年龄/上下文时间窗都按**原观测时刻**（ts_ms）解释，补传的旧数据
# 回看当时而不是被当成刚发生；未对时或明显超前（时钟不可信）时回退 received_at。
CLOCK_SKEW_TOL_S = float(os.environ.get("SENSOR_CLOCK_SKEW_TOL_S", "5"))


def _observation_clock(ts_ms, received_at):
    """一条证据的 (观测时刻, 时间依据)：'device' 用原观测时刻 / 'server' 用接收时刻。"""
    recv = float(received_at) if received_at is not None else None
    if ts_ms is None or recv is None:
        return recv, "server"
    try:
        ts = float(ts_ms)
    except (TypeError, ValueError):
        return recv, "server"
    t = ts / 1000.0
    if ts_ms < EPOCH_SANE_MS or t > recv + CLOCK_SKEW_TOL_S:
        return recv, "server"
    return min(t, recv), "device"


def _observation_time(ts_ms, received_at):
    """一条证据用于新鲜度/窗口比较的时刻（SQL 侧对应 _obs_time_sql）。"""
    return _observation_clock(ts_ms, received_at)[0]


def _obs_time_sql(ts_col="ts_ms", recv_col="received_at"):
    """与 _observation_clock 等价的 SQL 表达式（聚合 MAX/ORDER BY 共用）。"""
    return (
        "CASE WHEN {ts} IS NOT NULL AND {ts} >= {sane}"
        " AND ({ts} / 1000.0) <= {recv} + {tol}"
        " THEN MIN({ts} / 1000.0, {recv}) ELSE {recv} END"
    ).format(ts=ts_col, recv=recv_col, sane=int(EPOCH_SANE_MS),
             tol=CLOCK_SKEW_TOL_S)


# ---------------------------------------------------------------------------
# 第 14 周：离线与补传（outbox / msg_id 幂等 / 补传元数据 / 同步状态 / 故障注入）
#
# 核心口径（与第 10 周的观察时钟一致）：
#   * 板端把「还没发出去的东西」放进自己的待发队列（outbox），断网也不丢；
#   * 每条消息带 msg_id，重试/补传时服务端按 (device_id, msg_id) 幂等去重，
#     板端不知道上次到底有没有写成功也没关系 —— 重发同一 msg_id 即可；
#   * 补传不伪装成「刚刚发生」：ts_ms 可信时 origin_at = 原观测时间，
#     received_at 仍是到达服务端的时间，backfill_s = received_at - origin_at，
#     超过 BACKFILL_FLAG_S 就标 backfilled=true（界面显示「补传」）；
#   * 「在线/离线」必须标明依据：server_observed（服务端最近收到过证据）、
#     device_reported（板端同步报告自述）、injected（故障注入模拟）三者不混淆；
#   * 故障注入分两类：
#       - 真闸门（offline / reject503 / rate429）：命中期间真的拒绝板端请求
#         （503/429 + X-Injected-Fault 头），响应体带 source=injected；
#       - 仅展示（queue_full_hint / switching_notice）：「队列满提示」「4G 切换
#         提示」只登记给页面看，不拦任何请求、不改链路，也绝不宣称真的切了 4G
#         （本项目没有 4G 模块，这是硬边界）。
#   * 原始数据保留期 与 控制指令有效期 是两件事：/sync/policy 分开列出，不混成
#     一个「过期时间」。
# ---------------------------------------------------------------------------
SYNC_POLICY_VERSION = "sync-v1"
# 补传判定阈值（秒）：原观测时间与接收时间相差超过它即视为补传。
BACKFILL_FLAG_S = float(os.environ.get("SENSOR_BACKFILL_FLAG_S", "15"))
# 多久没有收到设备任何证据、且板端也没自述在线，就不再声称「在线」。
SYNC_ONLINE_WINDOW_S = float(os.environ.get("SENSOR_SYNC_ONLINE_WINDOW_S", "180"))
SYNC_DEFAULT_LIMIT = 20
SYNC_MAX_LIMIT = 100
SYNC_REPORT_RETENTION_S = 7 * 86400.0      # 同步报告是运行日志，留 7 天足够排查
SYNC_REPORT_MAX_ROWS = 500                 # 单设备最多保留条数（兜底，防刷）
SYNC_REPORT_EVENT_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
SYNC_MAX_DETAIL_LEN = 300

SYNC_INJECTION_MODES = ("offline", "reject503", "rate429",
                        "queue_full_hint", "switching_notice")
# 真闸门：命中期间板端请求真的被拒（503/429 + X-Injected-Fault）。
SYNC_INJECTION_GATE_MODES = ("offline", "reject503", "rate429")
# 仅展示：只登记给页面看，不拦任何请求。
SYNC_INJECTION_HINT_MODES = ("queue_full_hint", "switching_notice")
SYNC_INJECTION_MODE_CN = {
    "offline": "模拟断网（板端侧无网络）",
    "reject503": "服务端不可用（503）",
    "rate429": "服务端限流（429）",
    "queue_full_hint": "待发队列已满提示（仅展示，不拦请求）",
    "switching_notice": "网络切换提示（仅展示，不真的切换 4G）",
}
SYNC_INJECTION_HINT_NOTE = {
    "queue_full_hint": "仅展示注入：页面据此提示「队列满时会丢最旧消息」，不代表板端队列现在真的满了",
    "switching_notice": "仅展示注入：本设备没有 4G 模块，不会发生真实网络切换；这条只用于展示提示样式",
}
SYNC_INJECTION_DEFAULT_DURATION_S = 120.0
SYNC_INJECTION_MAX_DURATION_S = 3600.0

# 同步消息流水里的「消息种类」中文名（uploads/photos/observations/events/voice）。
SYNC_MESSAGE_KIND_CN = {
    "upload": "采样批次",
    "photo": "照片",
    "observation": "板端观测",
    "event": "闭环事件",
    "voice": "语音留言",
}
SYNC_REPORT_EVENT_CN = {
    "hello": "固件上线",
    "periodic": "周期同步报告",
    "offline": "进入离线",
    "online": "恢复在线",
    "flush": "补传完成",
    "queue_full": "队列已满",
    "drop": "丢弃最旧消息",
    "tx_error": "发送失败",
    "tx_rejected": "被服务端拒绝",
    "upload": "实时上传后同步",
}
SYNC_MSG_ID_RULE = "expect 6-64 chars of [A-Za-z0-9_-]"


def _parse_msg_id(raw):
    """校验可选幂等键 msg_id：返回 (ok, value|error)。空/缺省 = None（向后兼容）。"""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return True, None
    if not isinstance(raw, str):
        return False, f"invalid 'msg_id' ({SYNC_MSG_ID_RULE})"
    value = raw.strip()
    if not REQUEST_ID_RE.match(value):
        return False, f"invalid 'msg_id' ({SYNC_MSG_ID_RULE})"
    return True, value


def _backfill_meta(ts_ms, received_at, late_for_task=False):
    """补传元数据：原观测时间 / 时间依据 / 接收时间 / 补传延迟 / 是否补传 / 是否迟到。

    与 _observation_clock 同一口径：ts_ms 可信且不超前时按原观测时间，
    否则按接收时刻（time_basis='server'，此时 backfill_s 无意义 = None）。
    backfill_s 只在 time_basis='device' 时给出；大于 BACKFILL_FLAG_S 才标补传。
    late_for_task：第 15 周口径 —— 数据虽已入库，但所属任务在到达前已是终态
    （timeout/cancelled/failed），只作历史留档、不回改任务状态。
    """
    origin_at, basis = _observation_clock(ts_ms, received_at)
    recv = float(received_at) if received_at is not None else None
    delay = None
    if basis == "device" and origin_at is not None and recv is not None:
        delay = round(max(0.0, recv - origin_at), 1)
    return {
        "origin_at": origin_at,
        "origin_at_str": _fmt_time(origin_at),
        "time_basis": basis,
        "time_basis_cn": ("按原观测时间" if basis == "device"
                          else "按服务端接收时刻"),
        "received_at": recv,
        "received_at_str": _fmt_time(recv),
        "backfill_s": delay,
        "backfilled": bool(delay is not None and delay > BACKFILL_FLAG_S),
        "late_for_task": bool(late_for_task),
    }

# 摄像头实时直播（板端长按 Button A 开启）：
#   板端循环 POST /api/v1/live（body 即 JPEG 字节）→ 服务端只在内存里保留每台设备的
#   「最新一帧」，供 Web「摄像头实时画面」卡片按 seq 轮询取图（<img> 即实时画面）。
#   刻意不落盘、不进 photos 表、不产生任务：直播是连续流，逐帧 ACK/幂等只会拖慢节拍。
LIVE_TIMEOUT_S = float(os.environ.get("SENSOR_LIVE_TIMEOUT_S", "5"))   # 无新帧超过该秒数 = 已停止
LIVE_MAX_FRAME_BYTES = MAX_PHOTO_BYTES          # 单帧上限沿用拍照（512 KiB）
LIVE_JPEG_MAGIC = PHOTO_JPEG_MAGIC              # 同样用 JPEG SOI 拒绝非图片 body
LIVE_DEFAULT_FPS = 4.0                          # 板端 LIVE_FRAME_INTERVAL_MS=250 的名义帧率
# 内存里最多保留几台设备的帧、多久没新帧就彻底丢掉。
# 不设上限的后果是**内存单调增长**：每条最多 LIVE_MAX_FRAME_BYTES（512 KiB），
# 任何能访问 POST /api/v1/live 的客户端都能用随机 device_id 把它灌满；
# 板端停推流后最后一帧也会永久驻留（没有淘汰点）。上限 8 台 ≈ 4 MiB，多板联调够用。
LIVE_MAX_DEVICES = 8
LIVE_STALE_EVICT_S = 600                        # 10 分钟没有新帧 ⇒ 连最后一帧也放掉
_live_lock = threading.Lock()
# device_id -> {"jpeg": bytes, "width":…, "height":…, "ts_ms":…, "received_at":…, "seq":…, "ip":…}
_live_frames = {}
_live_seq = 0                                   # 全局单调帧序号（Web 侧用它判断“有新帧了”）

# ---------------------------------------------------------------------------
# 闭环事件（loop event）—— 板端按键触发 → 本地反馈 → 远端显示 → 回应/取消
#
# 与 tasks（Web 下发、板端执行）方向正好相反：这里是**板端发起、Web 接收**。
# 因此不复用 tasks 表（tasks 的主键语义是「服务端派发的任务」，把板端发起的事件
# 塞进去会让 /tasks/next 把它当成待执行任务下发给板子，形成回环）。
#
# 状态机（互斥、单向，除 pending 外都不可回退）：
#
#        ┌──────────── trigger ────────────┐
#        │                                 ▼
#      (板端按键)                        pending ── respond(cancel) ──▶ cancelled
#                                          │  │
#                                          │  └── respond(accept) ──▶ ack ──┐
#                                          │                               │
#                                          └── respond(confirm) ──────────┴──▶ completed
#
#   pending   板端已触发，等远端（Web）处理 —— 页面显示「待处理」
#   ack       板端/远端已回应「受理」 —— 页面显示「已回应」
#   cancelled 被取消（板端长按取消键，或页面点「取消」）
#   completed 闭环完成（页面点「确认完成」，或板端在已 ack 后再次回应）
# 板端把 ack / cancelled / completed 都视为「远端已回来」，随即回到 IDLE。
# ---------------------------------------------------------------------------
EVENT_STATUS_PENDING = "pending"
EVENT_STATUS_ACK = "ack"
EVENT_STATUS_CANCELLED = "cancelled"
EVENT_STATUS_COMPLETED = "completed"
EVENT_STATUS_EXPIRED = "expired"
EVENT_STATUSES = (EVENT_STATUS_PENDING, EVENT_STATUS_ACK,
                  EVENT_STATUS_CANCELLED, EVENT_STATUS_COMPLETED,
                  EVENT_STATUS_EXPIRED)
EVENT_TERMINAL_STATES = (EVENT_STATUS_CANCELLED, EVENT_STATUS_COMPLETED,
                         EVENT_STATUS_EXPIRED)
EVENT_STATUS_CN = {
    EVENT_STATUS_PENDING: "待处理",
    EVENT_STATUS_ACK: "已回应",
    EVENT_STATUS_CANCELLED: "已取消",
    EVENT_STATUS_COMPLETED: "已完成",
    EVENT_STATUS_EXPIRED: "已过期",
}
# respond 的 action → 目标状态。accept/cancel/confirm 三个动作共用一条接口，
# 所以「板端回应/取消」和「Web 远端确认」走的是同一个 POST /api/v1/events/respond。
EVENT_ACTION_TO_STATUS = {
    "accept": EVENT_STATUS_ACK,
    "cancel": EVENT_STATUS_CANCELLED,
    "confirm": EVENT_STATUS_COMPLETED,
}
EVENT_DEFAULT_KIND = "alert"      # 板端按键触发的默认类型（视觉询问另有 vision_* 类型）
EVENT_MAX_KIND_LEN = 32
EVENT_MAX_NOTE_LEN = 200
EVENT_DEFAULT_LIMIT = 20          # GET /api/v1/events 默认返回条数
EVENT_MAX_LIMIT = 200
# 事件有效期：超过即惰性判为过期（板端掉电/断网后不会永远挂在「待处理」）。
# 与 tasks 的惰性超时同一哲学，不引入后台线程。
EVENT_DEFAULT_TTL_S = float(os.environ.get("SENSOR_EVENT_TTL_S", "300"))

# ---------------------------------------------------------------------------
# 第 9 周：视觉事件 → 主动询问
#
# 第 8 周把推理结果变成了「可理解反馈」，但反馈是被动的：人不打开视觉 tab 就
# 永远不知道镜头被挡住了。这里让服务端在判出问题时**主动登记一条询问**，
# 复用上面那条已经跑通的闭环（pending → confirm/cancel → 终态），不再造第二套
# 状态机 —— 询问就是一条 kind=vision_* 的 event，因此 TTL 过期、幂等响应、
# 板端/Web 共用 respond 接口这些性质全部自动继承。
#
#   确认（confirm）→ completed，并顺手建一条 kind=camera 重拍任务
#   忽略（cancel） → cancelled，什么都不做
#   无人处理       → 超过 TTL 惰性判 expired（与板端按键事件同一口径）
#
# 冷却与去重是必需的：镜头被挡住时板端每 30 s 拍一张，不做抑制就会每张照片
# 刷一条询问。两道闸门（见 _ask_vision_inquiry）：
#   1) 同设备同类型已有未终态询问 → 不再新建（人还没回答，别催）
#   2) 距上一条同类型询问不足冷却秒数 → 不再新建（问题持续时按节拍重问）
EVENT_KIND_CN = {
    EVENT_DEFAULT_KIND: "按键呼叫",
    "vision_blocked": "镜头被遮挡",
    "vision_degraded": "画面不可用",
    "vision_unknown": "画面未知",
    "vision_low": "把握不足",
}
VISION_INQUIRY_PREFIX = "vision_"
# 查询用精确 IN 列表而不是 LIKE 'vision_%'：LIKE 里的 '_' 是单字符通配符，
# 用它做前缀匹配会顺带命中 visionX 之类将来可能出现的其它类型。
VISION_INQUIRY_KINDS = tuple(k for k in EVENT_KIND_CN
                             if k.startswith(VISION_INQUIRY_PREFIX))
# 询问来源固定填 camera：events.source 语义是「数据源」，与 photos/live 同源，
# 第 10 周的按来源状态视图也据此把询问归到摄像头这一源。
VISION_INQUIRY_SOURCE = "camera"
VISION_INQUIRY_COOLDOWN_S = float(
    os.environ.get("SENSOR_VISION_INQUIRY_COOLDOWN_S", "120"))
VISION_INQUIRY_ENABLED = os.environ.get("SENSOR_VISION_INQUIRY", "1").strip().lower() \
    not in ("0", "false", "no", "off")


def _vision_inquiry_kind(label, decision):
    """推理结论 → 询问类型；返回 None 表示这张照片不需要问人。

    label 优先于 decision：内容判断（被遮挡）比把握档位更有行动意义，
    所以「低分 + blocked」仍归 vision_blocked，而不是 vision_low。
    推理失败（error 非空、label/decision 皆空）不在这里询问 —— 那是服务端
    能力问题，让人「确认重拍」也修不好缺模型，它由 vision_results.error 承担。
    """
    if label in ("blocked", "degraded"):
        return VISION_INQUIRY_PREFIX + label
    if decision == "rejected" or not label:
        return VISION_INQUIRY_PREFIX + "unknown"
    if decision == "low":
        return VISION_INQUIRY_PREFIX + "low"
    return None


# ---------------------------------------------------------------------------
# 第 10 周：多源状态区分 —— 未尝试 / 失败 / 无解 / 成功 / 陈旧
#
# 为什么 /devices 的聚合数不够用：uploads=0 既可能是「板子还没开始采」，也可能是
# 「IMU 初始化失败」，还可能是「采过、但已经三小时没上报」。三种情况在页面上长得
# 一模一样，排障只能靠猜。这里给每个源单独算一个状态 + 数据年龄 + 归因明细。
#
# 五态判据（互斥，由「最近一次证据」决定，见 _source_state）：
#   never  未尝试 —— 没有任何成功、失败或无解证据
#   failed 失败   —— 最近一次证据是失败（失败任务 / 识别失败 / 板端观测 ok=0）
#   no_fix 无解   —— 尝试过、链路正常，但本次没拿到结果（第 13 周新增）
#   ok     成功   —— 最近一次证据是成功，且年龄 <= 该源的陈旧阈值
#   stale  陈旧   —— 最近一次证据是成功，但年龄 > 阈值
#
# 「无解」为什么不能并进别的态：并进 failed 会让人去修一个没坏的能力；并进 stale
# 是明明刚拿到新观测却说数据旧；并进 never 是明明试过却说没试。三句都是错话。
# 典型来源是「网络在线但位置未更新」—— AP 连着（链路判决没问题），但这个 AP 没
# 登记过区域，于是位置这一源只能诚实地说「本次无解」。界面上用橙色，不许用红色。
#
# 「陈旧」刻意不等于「失败」：主动暂停周期上报、板子断电、WiFi 掉线都会让数据变
# 陈旧，但最后一次采集本身是成功的。混成一个红灯就会把正常暂停误报成故障。
# 首页 "/" 的三态（FRESH/STALE/NO_DATA）是同一思路的早期版本，这里把它扩成五态
# 并推广到全部源；两处判据保持独立，不改动老页面。
# ---------------------------------------------------------------------------
SOURCE_STATE_NEVER = "never"
SOURCE_STATE_FAILED = "failed"
SOURCE_STATE_NO_FIX = "no_fix"
SOURCE_STATE_OK = "ok"
SOURCE_STATE_STALE = "stale"
SOURCE_STATES = (SOURCE_STATE_NEVER, SOURCE_STATE_FAILED, SOURCE_STATE_NO_FIX,
                 SOURCE_STATE_OK, SOURCE_STATE_STALE)
SOURCE_STATE_CN = {
    SOURCE_STATE_NEVER: "未尝试",
    SOURCE_STATE_FAILED: "失败",
    SOURCE_STATE_NO_FIX: "无解",
    SOURCE_STATE_OK: "成功",
    SOURCE_STATE_STALE: "陈旧",
}

# 源注册表：中文名 / 成功证据来自哪 / 陈旧阈值（秒）。
#   evidence=uploads|photos|voice_notes → 数据源，成功=数据入库，失败=任务失败或识别失败
#   evidence=memory                     → 直播，证据只在内存（见下方已知限制）
#   evidence=observations               → 观测源，本身不产数据批次，只由板端上报健康
# 阈值按源的天然节拍定：IMU 每秒一批（90s 没动静就不正常）；照片/语音是按需的
# （一天没拍很正常，不该报陈旧）；直播 5s 无帧即停；网络/时钟每 60s 观测一次。
# position 是本项目第一个「真会无解」的源：它派生自 network 观测的 BSSID 查表，
# 网络通着也可能查不到区域（该 AP 未登记）。阈值 300s 与它的上报节拍无关 ——
# 位置不需要秒级刷新，5 分钟没新结论才算陈旧。
SOURCE_SPECS = {
    "imu":      {"cn": "惯性数据", "evidence": "uploads",      "stale_after_s": 90.0},
    "camera":   {"cn": "环境照片", "evidence": "photos",       "stale_after_s": 86400.0},
    "live":     {"cn": "实时画面", "evidence": "memory",       "stale_after_s": LIVE_TIMEOUT_S},
    "voice":    {"cn": "语音留言", "evidence": "voice_notes",  "stale_after_s": 86400.0},
    "network":  {"cn": "网络连接", "evidence": "observations", "stale_after_s": 180.0},
    "clock":    {"cn": "时钟同步", "evidence": "observations", "stale_after_s": 180.0},
    "position": {"cn": "位置",     "evidence": "observations", "stale_after_s": 300.0,
                 # 可选：无解保鲜期，缺省等于 stale_after_s（见 _source_state）。
                 "no_fix_hold_s": 300.0},
}
SOURCE_ORDER = ("imu", "camera", "live", "voice", "network", "clock", "position")

# 阈值可用 SENSOR_SOURCE_STALE_S="imu=30,clock=600" 覆盖（逗号分隔 k=v）。
# 只接受注册表里已有的源和正数：写错的键静默忽略，不让一个笔误把整张表打回默认。
for _part in os.environ.get("SENSOR_SOURCE_STALE_S", "").split(","):
    _k, _sep, _v = _part.partition("=")
    if not _sep:
        continue
    _k = _k.strip().lower()
    try:
        _val = float(_v)
    except ValueError:
        continue
    if _k in SOURCE_SPECS and _val > 0:
        SOURCE_SPECS[_k]["stale_after_s"] = _val

# 板端观测（POST /api/v1/observations）：网络 / 时钟 / IMU 自检这类「不产生数据
# 批次」的健康事实。没有它，「为什么没有数据」永远只能靠推断。
OBS_RETENTION_S = float(os.environ.get("SENSOR_OBS_RETENTION_S", "86400"))
OBS_MAX_DETAIL_LEN = 200
OBS_MAX_METRICS_LEN = 1024
OBS_SOURCES = SOURCE_ORDER          # 数据源也允许上报健康（如摄像头初始化失败）

# 观测的三种结果。为什么要单独一列而不是复用 ok：
#   ok      = 1  成功拿到结果
#   fail    = 0  尝试了、但失败（能力坏了 / 调用报错）→ 判 failed
#   no_fix  = 0  尝试了、能力也正常，但本次没有结果（AP 未登记位置）→ 判 no_fix
# 后两者在库里 ok 都是 0，只看布尔列永远分不开 —— 这正是「网络在线但位置未更新」
# 这个需求的核心缺口。老固件不写 outcome 时按 ok 推导（1→ok / 0→fail）。
OBS_OUTCOMES = ("ok", "fail", "no_fix")


def _source_state(last_ok_at, last_fail_at, stale_after_s, now,
                  last_no_fix_at=None, no_fix_hold_s=None):
    """五态判据的唯一实现（/sources 与观测回执共用，避免两处各写一套）。

    顺序写死，保证互斥：
      无任何证据                                   → never
      最近一次尝试是失败（fail 不早于 ok / no_fix）  → failed
      no_fix 晚于最近成功，且仍在保鲜期内            → no_fix
      从未成功过（但有尝试）                         → stale
      距最近成功 > 阈值                              → stale
      其余                                          → ok

    两个刻意的细节：
      * 失败与成功同一时刻时判失败（>=）：宁可多报一次故障，也不要把刚发生的失败
        被一条同秒的成功证据盖掉。失败与 no_fix 同刻同理 —— 一次真实的失败不该
        被同秒的「无解」稀释成橙色工况。
      * no_fix 有保鲜期（no_fix_hold_s，缺省等于该源 TTL）：5 分钟前的一次无解
        不能永远挂在界面上冒充「现在也没解」，超时后降级为 stale，并在归因里写明
        「最后一次尝试无解（X 前），此后没有新尝试」。
    """
    if last_ok_at is None and last_fail_at is None and last_no_fix_at is None:
        return SOURCE_STATE_NEVER
    if (last_fail_at is not None
            and (last_ok_at is None or last_fail_at >= last_ok_at)
            and (last_no_fix_at is None or last_fail_at >= last_no_fix_at)):
        return SOURCE_STATE_FAILED
    if (last_no_fix_at is not None
            and no_fix_hold_s is not None
            and (last_ok_at is None or last_no_fix_at >= last_ok_at)
            and (now - last_no_fix_at) <= no_fix_hold_s):
        return SOURCE_STATE_NO_FIX
    if last_ok_at is None:
        return SOURCE_STATE_STALE
    if (now - last_ok_at) > stale_after_s:
        return SOURCE_STATE_STALE
    return SOURCE_STATE_OK


# ---------------------------------------------------------------------------
# 第 11 周：根据多源证据组织交互上下文 —— 原始观测 / 派生状态 / 交互决策
#
# 第 10 周算清了「每个源现在好不好」，但那仍是一张状态表：人看到 imu=陈旧，
# 还得自己翻 uploads、翻观测、翻任务才能拼出「为什么」。这里把拼的过程固化成
# 有限规则，输出「已知事实 + 待确认信息」，每条都带证据来源、更新时间与规则版本；
# 互相矛盾或缺失的输入不静默取一条，而是显式列进 conflicts / pending。
#
# 三层关系（下层是上层的唯一依据，不跳层）：
#   raw      原始观测 —— 一条条具体记录（uploads / photos / voice_notes /
#            observations / 内存帧 / events），带表名 + id 可反查
#   derived  派生状态 —— 六源四态，由 raw 按规则算出，evidence_refs 指回 raw
#   decision 交互决策 —— 询问 / 待办任务 / 追问，由 derived + raw 推出
#
# 刻意不要求设备端同时采样：各源节拍天生不同（IMU 每秒一批、照片按需、观测每
# 60 s），关联靠**各源自己的有效时间窗**而不是时间戳对齐。窗口内的证据算「当前」，
# 窗口外的只作历史参考并标 within_window=false —— 这样「照片是 3 分钟前拍的、
# 网络观测是 10 秒前报的」也能放进同一份上下文，不必等它们凑到同一秒。
CONTEXT_RULE_VERSION = "ctx-3"      # 规则口径变更时递增；旧冲突记录靠它保持可解释
                                    # ctx-1 → ctx-2：第 12 周加入 R7（用户纠错优先）
                                    # ctx-2 → ctx-3：R9 模型推断单列、R10 待确认回答短期
                                    #                留档、R3 补传按原观测时间解释
CONTEXT_LAYER_RAW = "raw"
CONTEXT_LAYER_DERIVED = "derived"
CONTEXT_LAYER_DECISION = "decision"
CONTEXT_LAYER_CN = {
    CONTEXT_LAYER_RAW: "原始观测",
    CONTEXT_LAYER_DERIVED: "派生状态",
    CONTEXT_LAYER_DECISION: "交互决策",
}
CONTEXT_MAX_PENDING = 10
# 冲突样例留档：重复检出同一条不打新行（否则页面每刷新一次就刷一条历史），
# 但超过保留期的老样例会清掉，避免这张审计表无限长。
CONTEXT_CONFLICT_DEDUP_S = float(
    os.environ.get("SENSOR_CONTEXT_CONFLICT_DEDUP_S", "300"))
CONTEXT_CONFLICT_RETENTION_S = float(
    os.environ.get("SENSOR_CONTEXT_CONFLICT_RETENTION_S", "604800"))
# 第 11 周：页面对待确认项的回答只作短期澄清事实，过期后重新列为待确认。
CONTEXT_ANSWER_TTL_S = float(
    os.environ.get("SENSOR_CONTEXT_ANSWER_TTL_S", "600"))
CONTEXT_ANSWER_MAX_LEN = 500

# 有限规则集：每条事实/冲突都标 rule_id，页面与文档据此解释「凭什么这么说」。
CONTEXT_RULES = {
    "R1": "源新鲜度：距最近一次成功证据超过该源 stale_after_s 即判陈旧",
    "R2": "证据先后：成功与失败取较晚者定状态，同一时刻判失败",
    "R3": ("时钟可信：ts_ms 达到 EPOCH_SANE_MS 且不超前时按原观测时间解释"
           "（补传回看当时），否则只用服务端接收时刻"),
    "R4": "缺失不等于失败：没有任何证据判未尝试，只进待确认，不算故障",
    "R5": "冲突显式化：两条证据互相矛盾时列进 conflicts，不静默取一条",
    "R6": "可解释优先：主动暂停导致的陈旧进 explained，不算冲突",
    "R7": "用户纠错优先：人纠正或选稍后之后，抑制窗内不再重复提醒，配置变更逐版留档",
    "R8": ("无解不等于故障：尝试过、链路与能力正常但本次没拿到结果判 no_fix，"
           "超保鲜期降级陈旧，不算失败、进待确认而不进冲突"),
    "R9": ("模型推断不是观测：vision_results 单列为 model_inference 证据，"
           "只作参考，不改源状态、不替代观测；遮挡/不可用不解释为危险"),
    "R10": ("待确认回答短期有效：页面回答只留澄清事实（TTL 后重新列为待确认），"
            "不改变底层源状态"),
}
CONTEXT_CONFLICT_CN = {
    "C1": "板端报摄像头失败，但窗口内有新照片",
    "C2": "网络观测正常，但惯性数据没有更新",
    "C3": "板端报未对时，但上传带着可信 epoch",
    "C4": "视觉询问还没收口，但该源已经恢复正常",
}


@asynccontextmanager
async def _lifespan(app: FastAPI):
    """ASGI 启动钩子：建表。

    两种启动方式都要覆盖——`python main.py` 走本文件底部的 serve()（那里也会
    显式调一次 init_db()，幂等，好处是绑端口之前就能因权限/路径问题报错退出）；
    而 `uvicorn main:app` / `--reload` / gunicorn 等 ASGI 服务器**不会执行
    serve()**，只发 lifespan。少了这里，全新库上的第一个请求就是
    500 "no such table: uploads"。
    init_db 定义在文件下方：函数体在 startup 时才执行，前向引用没问题。
    """
    init_db()
    threading.Thread(target=_photo_cleanup_loop, daemon=True,
                     name="photo-retention").start()
    threading.Thread(target=_photo_timer_loop, daemon=True,
                     name="photo-timer").start()
    yield


app = FastAPI(
    title="ESP32-S3 IMU Sensor Receiver",
    description="接收并存储开发板 IMU 传感数据，提供查询接口。",
    version="1.0.0",
    lifespan=_lifespan,
)

# 交互式实时监控页（server/static 下静态文件，托管于 http://host:port/ui/）
_UI_DIR = os.path.join(_BASE_DIR, "static")
os.makedirs(_UI_DIR, exist_ok=True)
app.mount("/ui", StaticFiles(directory=_UI_DIR, html=True), name="ui")


@app.middleware("http")
async def _ui_no_store(request, call_next):
    """/ui 静态资源 no-store：服务端升级后浏览器必须立刻拿到新 app.js。

    StaticFiles 只发 Last-Modified/ETag，浏览器按启发式新鲜度缓存，窗口内
    连复验请求都不发，页面会继续跑旧 JS（无头验收里表现为断言到旧 DOM）。

    顺手记录慢请求：板端 10 s HTTP 超时到底是被哪个接口拖住的，看这一行。
    """
    t0 = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    if request.url.path.startswith("/ui"):
        response.headers["Cache-Control"] = "no-store"
    if elapsed_ms >= 1000.0:
        print(f"[sensor-server] SLOW {elapsed_ms:.0f} ms "
              f"{request.method} {request.url.path}")
    return response

# ---------------------------------------------------------------------------
# AI Agent 路由（自然语言 → 意图 → 受限工具调用）
#   * agent 包与 main.py 同级于 server/，运行期按**顶层包 agent** 导入
#     （与 server/test_*.py 里 `import main` 同一 sys.path 约定）；
#     从仓库根目录以 server.agent 布局导入时也兼容。
#   * 纯附加能力：注册失败只打印一行告警，主接收服务照常启动。
# ---------------------------------------------------------------------------
try:
    try:
        from agent.api import router as _agent_router
    except ImportError:
        from server.agent.api import router as _agent_router
    app.include_router(_agent_router)
    _AGENT_PATHS = sorted(r.path for r in _agent_router.routes)   # 自测/排障用
    print("[sensor-server] AI Agent 已挂载: " + " · ".join(_AGENT_PATHS))
except Exception as _agent_exc:                       # noqa: BLE001
    print(f"[sensor-server] [agent] AI Agent 路由注册失败"
          f"（该功能不可用，主服务不受影响）: {_agent_exc}")

# ---------------------------------------------------------------------------
# 板端语音识别模块（纯标准库封装，vosk 是可选依赖）
#   与 agent 同样的两种落点：python server/main.py 时是顶层包 voice_asr，
#   仓库根目录布局下是 server.voice_asr。
# ---------------------------------------------------------------------------
try:
    try:
        import voice_asr
    except ImportError:
        from server import voice_asr  # type: ignore
except Exception as _voice_exc:                       # noqa: BLE001
    voice_asr = None                                  # type: ignore
    print(f"[sensor-server] [voice] 语音识别模块加载失败"
          f"（该功能不可用，主服务不受影响）: {_voice_exc}")
else:
    print(f"[sensor-server] 板端语音已挂载: POST {VOICE_API_PATH}"
          f" · GET {VOICE_API_PATH}/latest · GET {VOICE_API_PATH}/status")

# sqlite 连接：多线程下为每个请求单独建连接，见 get_db()
_db_init_lock = threading.Lock()
_initialized = False

# _table_columns() 的白名单（见该函数 docstring）。
_SQL_TABLES = ("uploads", "samples", "tasks", "device_control", "photos", "events",
               "voice_notes", "vision_results", "vision_feedback", "observations",
               "sync_reports", "link_injections", "task_receipts")


# ---------------------------------------------------------------------------
# 数据库
# ---------------------------------------------------------------------------
def _tune_conn(conn):
    """连接级调优：WAL + 显式 busy_timeout。

    WAL 的必要性来自本服务的访问模式 ——「100 Hz 采样按秒批量写 + 高频读」
    （Web 每 800 ms 轮询、/api/v1/window 画波形）。默认的 rollback-journal 模式下，
    写事务提交的那一小段是 EXCLUSIVE 锁，读方会直接撞上 SQLITE_BUSY 变成 500。
    WAL 下写不阻塞读、读不阻塞写，正好对上这个模式。

    journal_mode 是**记在库文件头里的持久设置**，重复执行只是读回来确认一次，
    代价可忽略；busy_timeout 是连接级设置，所以每个连接都要设。
    """
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(f"PRAGMA busy_timeout={int(DB_BUSY_TIMEOUT_MS)}")
    except sqlite3.Error as e:
        # 只读目录 / 不支持 -wal -shm 附属文件的网络盘：不要因此起不来，
        # 退化成默认日志模式即可（功能不受影响，只是并发读写更容易撞锁）。
        print(f"[sensor-server] WAL/busy_timeout 设置失败（继续用默认日志模式）: {e}")


# 「首次附加 WAL」的串行化锁，见 _connect()。
_wal_attach_lock = threading.Lock()


def _open_conn():
    conn = sqlite3.connect(DB_PATH, timeout=DB_BUSY_TIMEOUT_MS / 1000.0)
    conn.row_factory = sqlite3.Row
    _tune_conn(conn)
    return conn


def _connect():
    """打开一个连接；-wal 不存在时把「建连接 + 首次写」整段串行化。

    WAL 的 -wal / -shm 是**随最后一个连接关闭而删除**的附属文件。库里一条连接都不剩
    时，两个线程同时建连接、同时做第一个写事务，其中一个会拿到
    `sqlite3.OperationalError: attempt to write a readonly database`（错误码 8 /
    SQLITE_READONLY）。库文件和目录都可写，这纯粹是共享内存初始化的竞态 —— 实测在
    Windows + SQLite 3.41 上必现，且只在「-wal 不存在」的那一瞬间出现。

    关键是**锁必须包住 sqlite3.connect() 本身**：先连接再抢锁是不够的，抢先建出
    -wal 的那个连接会让另一条「在 -wal 创建过程中完成 connect」的连接读到只读视图，
    它后面的 BEGIN IMMEDIATE 照样报 readonly。所以这里在锁内完成「建连接 + 空写
    事务」，空事务随后 rollback，不写任何数据；-wal 已存在时只多一次 os.path.exists，
    热路径不退化。
    """
    os.makedirs(_DATA_DIR, exist_ok=True)
    if os.path.exists(DB_PATH + "-wal"):
        return _open_conn()
    with _wal_attach_lock:
        conn = _open_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.rollback()
        except sqlite3.Error as e:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            # 这条连接可能拿到的是「只读视图」，直接交给调用方等于把隐患往后传；
            # 关掉重开一条（此时 -wal 一般已被别的线程建好，快路径直接返回可用连接）。
            try:
                conn.close()
            except sqlite3.Error:
                pass
            print(f"[sensor-server] WAL 预附加失败，已换新连接: {e}")
            return _open_conn()
        return conn


def _table_columns(conn, table):
    """读取某表已有列名，用于老库补列判断。

    表名在 SQLite 里**不能**用参数占位符（`PRAGMA table_info(?)` 不合法），只能
    拼字符串 —— 当前所有调用方都传硬编码字面量，所以是安全的。加一层白名单是为了
    让"将来有人把变量传进来"时立刻抛错，而不是静默变成注入点。
    """
    if table not in _SQL_TABLES:
        raise ValueError(f"unexpected table name for PRAGMA: {table!r}")
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _migrate_uploads_columns(conn):
    """老库补列 + 建立 request_id 唯一索引。

    CREATE TABLE IF NOT EXISTS 不会给已存在的表加字段，所以升级服务端后
    旧库必须靠 ALTER TABLE 补 request_id / trigger，否则上传会直接报错。
    """
    cols = _table_columns(conn, "uploads")
    if "request_id" not in cols:
        conn.execute("ALTER TABLE uploads ADD COLUMN request_id TEXT")
    if "trigger" not in cols:
        conn.execute(
            "ALTER TABLE uploads ADD COLUMN trigger TEXT NOT NULL DEFAULT 'periodic'"
        )
    # 一条 request_id 最多对应一条上传：同一任务重复上传不会重复写样本。
    # 必须在补列之后创建，否则老库上会因缺列失败。
    #
    # 与 _migrate_photos_index() 同一套防御：唯一的**建索引动作**只有在「没有重复行」
    # 时才执行，否则 init_db() 会整段抛 IntegrityError ⇒ 服务直接起不来。这不是假想场景：
    # 加索引之前的历史代码是「SELECT 查重 → INSERT」，并发重试确实能写出重复行
    # （photos 侧就是这么留下的重复数据，见 _migrate_photos_index 的注释）。
    # 有重复行时只告警跳过 —— 写路径有 BEGIN IMMEDIATE 串行化 + IntegrityError 幂等兜底，
    # 不依赖这个索引才正确，服务照常启动。
    dup = conn.execute(
        "SELECT request_id FROM uploads WHERE request_id IS NOT NULL"
        " GROUP BY request_id HAVING COUNT(*) > 1 LIMIT 1"
    ).fetchone()
    if dup is not None:
        print(f"[sensor-server] uploads: request_id={dup['request_id']!r} 存在重复行，"
              "跳过唯一索引（去重后可自动创建）")
        return
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_uploads_request"
        " ON uploads (request_id) WHERE request_id IS NOT NULL"
    )


def _migrate_tasks_columns(conn):
    """老库补列：任务类型、来源及创建时的链路快照。

    同 _migrate_uploads_columns：CREATE TABLE IF NOT EXISTS 不会给已存在的表
    加字段，升级服务端后旧库必须靠 ALTER TABLE 补齐，否则插入控制任务会报错。
    kind 默认 'capture'，所以历史任务在新接口下仍按「按需采集」渲染。
    创建时的链路快照允许为空：历史任务没有现场证据，不反推、不补造。
    """
    cols = _table_columns(conn, "tasks")
    if "kind" not in cols:
        conn.execute(
            "ALTER TABLE tasks ADD COLUMN kind TEXT NOT NULL DEFAULT 'capture'"
        )
    if "duration_s" not in cols:
        conn.execute("ALTER TABLE tasks ADD COLUMN duration_s REAL")
    # 第 13 周：拍照任务要记住「谁按的快门」和「这张照片留多久」。
    # 历史行保持 NULL —— 读取侧按 kind 兜底，不猜来源。
    if "origin" not in cols:
        conn.execute("ALTER TABLE tasks ADD COLUMN origin TEXT")
    if "retention_days" not in cols:
        conn.execute("ALTER TABLE tasks ADD COLUMN retention_days REAL")
    # 第 16 周 E4：任务创建时的链路判定。页面在任务超时后仍能说明
    # 「创建时设备离线」，但不能拿现在的在线状态反推历史。
    for col in ("submit_link_state", "submit_link_source", "submit_link_at"):
        if col not in cols:
            conn.execute("ALTER TABLE tasks ADD COLUMN %s %s" % (
                col, "REAL" if col == "submit_link_at" else "TEXT"))
    # 去重键从 device+source 变成 device+source+kind，补一个匹配索引。
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_tasks_device_kind"
        " ON tasks (device_id, source, kind, status)"
    )


def _migrate_events_columns(conn):
    """老库补列：events.photo_id（第 9 周视觉询问要指回具体照片）。

    同 _migrate_tasks_columns：CREATE TABLE IF NOT EXISTS 不给已存在的表加字段。
    历史按键事件 photo_id 为 NULL，渲染时按「无关联照片」处理。
    """
    cols = _table_columns(conn, "events")
    if "photo_id" not in cols:
        conn.execute("ALTER TABLE events ADD COLUMN photo_id INTEGER")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_events_device_kind"
        " ON events (device_id, kind, created_at)"
    )


def _migrate_photos_index(conn):
    """把 photos.request_id 加固成「部分唯一索引」，与 uploads 侧对齐。

    uploads 那边可以无条件 `CREATE UNIQUE INDEX`，photos 不行：老库里可能已经存在
    同一 request_id 的重复行（那正是过去没有唯一索引时并发写出来的结果），此时建唯一
    索引会整段失败，让 init_db 抛错、服务直接起不来。

    所以这里的策略是**非破坏性**的：
      * 有重复行 → 只告警、跳过（由运维决定留哪一张；服务照常启动。写路径已有
        BEGIN IMMEDIATE 串行化 + IntegrityError 幂等兜底，不依赖这个索引才正确）；
      * 没有重复行 → 建唯一索引，并顺手删掉被它完全覆盖的普通索引。
    """
    dup = conn.execute(
        "SELECT request_id FROM photos"
        " WHERE request_id IS NOT NULL AND purged_at IS NULL"
        " GROUP BY request_id HAVING COUNT(*) > 1 LIMIT 1"
    ).fetchone()
    if dup is not None:
        print(f"[sensor-server] photos: request_id={dup['request_id']!r} 存在重复行，"
              "跳过唯一索引（去重后可自动创建）")
        return
    # 失效行不参与唯一性：同一 request_id 的照片失效后允许重新上传入库
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_photos_request_uq"
        " ON photos (request_id)"
        " WHERE request_id IS NOT NULL AND purged_at IS NULL"
    )
    # idx_photos_request 是 (request_id) 上的普通索引，被上面的部分唯一索引完全覆盖。
    conn.execute("DROP INDEX IF EXISTS idx_photos_request")


def _migrate_photos_meta(conn):
    """老库补 photos.origin / sha256 / expires_at（第 13 周）。

    三列都可为 NULL：历史照片没有来源、没有入库哈希、也没有按张保留期，
    读取侧把它们当作「device 直传 + 全局保留策略」，不假装知道得更多。
    哈希列不设唯一索引：同一张图重传（不同 request_id）可以是两行。
    """
    cols = _table_columns(conn, "photos")
    if "origin" not in cols:
        conn.execute("ALTER TABLE photos ADD COLUMN origin TEXT")
    if "sha256" not in cols:
        conn.execute("ALTER TABLE photos ADD COLUMN sha256 TEXT")
    if "expires_at" not in cols:
        conn.execute("ALTER TABLE photos ADD COLUMN expires_at REAL")
    # 清理判据按 expires_at 先筛，再按 received_at 兜底；单列索引足够。
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_photos_expires"
        " ON photos (expires_at) WHERE expires_at IS NOT NULL"
    )


def _migrate_observations_columns(conn):
    """老库补 observations.outcome / origin（第 13 周，五态 + 可反查）。

    outcome：历史行只有 ok 布尔列，没有「失败」与「无解」的区别 —— 那时它们本来
    也分不出来。回填按最保守的语义做：ok=1 → 'ok'，ok=0 → 'fail'。也就是历史里
    的每一次失败仍算失败，不会因为升级服务端就突然多出一堆橙色「无解」。

    origin：区分「板端上报的事实」与「服务端算出来的结论」。位置是查表派生的，
    如果混进 observations 时不打标，第 11 周的可解释链就变成系统自己给自己作证。
    历史行一律记为 device —— 它们确实都来自板端。

    本列不做 NOT NULL：SQLite 不能给已存在的表加带默认值的非空列，
    读取侧用 COALESCE 兜住。
    """
    cols = _table_columns(conn, "observations")
    if "outcome" not in cols:
        conn.execute("ALTER TABLE observations ADD COLUMN outcome TEXT")
        conn.execute(
            "UPDATE observations SET outcome=CASE WHEN ok=1 THEN 'ok' ELSE 'fail' END"
            " WHERE outcome IS NULL"
        )
    if "origin" not in cols:
        conn.execute(
            "ALTER TABLE observations ADD COLUMN origin TEXT DEFAULT 'device'")


def _migrate_photos_purged(conn):
    """老库补 photos.purged_at：自动清理从「删行」改为「失效墓碑」。

    索引谓词随之变化（失效行不再占用 request_id 唯一性），所以先删旧索引，
    由 _migrate_photos_index 用新谓词重建。
    """
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(photos)")}
    if "purged_at" not in cols:
        conn.execute("ALTER TABLE photos ADD COLUMN purged_at REAL")
    conn.execute("DROP INDEX IF EXISTS idx_photos_request_uq")


def _migrate_sync_columns(conn):
    """第 14 周：给 uploads / photos / observations 补 msg_id + (device_id, msg_id) 唯一索引。

    老库的历史行 msg_id 为 NULL（不参与唯一性，部分唯一索引 WHERE msg_id IS NOT NULL），
    所以不需要像 request_id 那样先查重复 —— 新列一加全是 NULL，必然能建索引。
    新库建表时已带 msg_id 列，这里补列是幂等的（只在缺列时 ALTER）。
    sync_reports 的 msg_id 唯一索引也在迁移里建（老库不存在这张表由 executescript 建）。
    """
    for table in ("uploads", "photos", "observations"):
        cols = _table_columns(conn, table)
        if "msg_id" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN msg_id TEXT")
        conn.execute(
            f"CREATE UNIQUE INDEX IF NOT EXISTS idx_{table}_msg_uq"
            f" ON {table} (device_id, msg_id) WHERE msg_id IS NOT NULL"
        )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_sync_reports_msg_uq"
        " ON sync_reports (device_id, msg_id) WHERE msg_id IS NOT NULL"
    )


def _migrate_week15_columns(conn):
    """第 15 周：迟到任务标记 / 语音 msg_id 与原观测时间 / 同步报告固件版本 / 回执审计。

    late_for_task：数据入库时所属任务已是终态（timeout/cancelled/failed）——
    只作历史留档，不回改任务状态。默认 0，历史行保持 0。
    voice_notes.msg_id：与 uploads/photos/observations 同一套 (device_id, msg_id)
    幂等；ts_ms 是板端录音时刻、received_at 是服务端入库时刻，语音新鲜度按原观测
    时间口径（_obs_time_sql）计算。历史行 received_at 回填为 created_at。
    sync_reports.spool_available / fw_version / fw_build：板端 outbox 是否可用与
    固件版本自报（验收版本冻结用）。
    task_receipts：只追加的任务回执审计（applied/ack/fail/cancel 与 410 拒绝原因）。
    """
    for table in ("uploads", "photos", "observations"):
        cols = _table_columns(conn, table)
        if "late_for_task" not in cols:
            conn.execute(
                f"ALTER TABLE {table} ADD COLUMN late_for_task INTEGER NOT NULL DEFAULT 0"
            )
    cols = _table_columns(conn, "voice_notes")
    if "msg_id" not in cols:
        conn.execute("ALTER TABLE voice_notes ADD COLUMN msg_id TEXT")
    if "ts_ms" not in cols:
        conn.execute("ALTER TABLE voice_notes ADD COLUMN ts_ms INTEGER")
    if "received_at" not in cols:
        conn.execute("ALTER TABLE voice_notes ADD COLUMN received_at REAL")
    conn.execute(
        "UPDATE voice_notes SET received_at=created_at WHERE received_at IS NULL"
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_voice_notes_msg_uq"
        " ON voice_notes (device_id, msg_id) WHERE msg_id IS NOT NULL"
    )
    cols = _table_columns(conn, "sync_reports")
    if "spool_available" not in cols:
        conn.execute("ALTER TABLE sync_reports ADD COLUMN spool_available INTEGER")
    if "fw_version" not in cols:
        conn.execute("ALTER TABLE sync_reports ADD COLUMN fw_version TEXT")
    if "fw_build" not in cols:
        conn.execute("ALTER TABLE sync_reports ADD COLUMN fw_build TEXT")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS task_receipts ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " request_id TEXT,"
        " device_id TEXT,"
        " action TEXT NOT NULL,"
        " ok INTEGER NOT NULL,"
        " status_code INTEGER,"
        " code TEXT,"
        " detail TEXT,"
        " applied_at_ms INTEGER,"
        " received_at REAL NOT NULL,"
        " ip TEXT,"
        " source TEXT NOT NULL DEFAULT 'device'"
        ")"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_task_receipts_request"
        " ON task_receipts (request_id, received_at)"
    )


def _audit_task_receipt(conn, request_id, device_id, action, ok, status_code,
                        code, detail=None, applied_at_ms=None, received_at=None,
                        ip=None, source="device"):
    """追加一条任务回执审计（调用方负责 commit）。"""
    conn.execute(
        "INSERT INTO task_receipts (request_id, device_id, action, ok, status_code,"
        " code, detail, applied_at_ms, received_at, ip, source)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (request_id, device_id, action, 1 if ok else 0, status_code, code,
         detail, applied_at_ms, time.time() if received_at is None else received_at,
         ip, source),
    )


def init_db():
    """建表：uploads(每个批次) + samples(每批内的每个采样点) + tasks(按需采集任务)。"""
    global _initialized
    if _initialized:
        return
    with _db_init_lock:
        if _initialized:
            return
        conn = _connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS uploads (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id     TEXT NOT NULL,
                    source        TEXT NOT NULL,
                    unit          TEXT NOT NULL,
                    ts_ms         INTEGER NOT NULL,   -- 板端上报的批次起点时间(epoch ms)
                    received_at   REAL NOT NULL,      -- 服务端入库时间(epoch s, 带小数)
                    sample_count  INTEGER NOT NULL,
                    ip            TEXT,
                    request_id    TEXT,               -- 按需采集任务 id（manual 批次才有）
                    msg_id        TEXT,               -- 第 14 周：outbox 幂等键（断网补传重发去重）
                    trigger       TEXT NOT NULL DEFAULT 'periodic',  -- periodic / manual
                    payload       TEXT NOT NULL       -- 原始 JSON，便于追溯原始记录
                );
                CREATE INDEX IF NOT EXISTS idx_uploads_device_ts
                    ON uploads (device_id, ts_ms);
                -- /api/v1/window 按服务端入库时间做范围过滤，需要这个索引，
                -- 否则库变大后每 800ms 一次的轮询会退化成全表扫描。
                CREATE INDEX IF NOT EXISTS idx_uploads_received
                    ON uploads (received_at);
                -- 带 device_id 过滤时的窗口查询走 (device_id, received_at) 范围扫描，
                -- 代价只与「窗口内的批次数」有关，与历史总量无关。
                CREATE INDEX IF NOT EXISTS idx_uploads_device_received
                    ON uploads (device_id, received_at);
                CREATE TABLE IF NOT EXISTS samples (
                    upload_id INTEGER NOT NULL REFERENCES uploads(id),
                    device_id TEXT NOT NULL,
                    seq       INTEGER NOT NULL,       -- 板内序号 i
                    t_ms      INTEGER NOT NULL,       -- 相对批次起点的偏移(ms)
                    ax REAL, ay REAL, az REAL
                );
                CREATE INDEX IF NOT EXISTS idx_samples_upload
                    ON samples (upload_id);
                -- 按需采集任务：request_id 即任务主键，贯穿任务/回执/上传
                CREATE TABLE IF NOT EXISTS tasks (
                    request_id     TEXT PRIMARY KEY,
                    device_id      TEXT NOT NULL,
                    source         TEXT NOT NULL,
                    unit           TEXT NOT NULL,
                    sample_rate_hz INTEGER NOT NULL,
                    sample_count   INTEGER NOT NULL,
                    trigger        TEXT NOT NULL DEFAULT 'manual',
                    kind           TEXT NOT NULL DEFAULT 'capture',  -- capture/pause/resume
                    duration_s     REAL,             -- 仅 pause：暂停时长（到期板端自愈恢复）
                    origin         TEXT,             -- 仅 camera：快门来源（见 PHOTO_ORIGIN_*）
                    retention_days REAL,             -- 仅 camera：本任务产出照片的保留天数
                    submit_link_state  TEXT,          -- 创建任务时链路判定：online/offline/unknown
                    submit_link_source TEXT,          -- injected/device_reported/server_observed/none
                    submit_link_at     REAL,          -- 创建任务时的链路判定时刻
                    status         TEXT NOT NULL,   -- submitted/dispatched/acked/completed/failed/timeout
                    created_at     REAL NOT NULL,
                    dispatched_at  REAL,
                    acked_at       REAL,
                    completed_at   REAL,
                    expires_at     REAL NOT NULL,   -- 超过即判 timeout（惰性判定）
                    upload_id      INTEGER,
                    error          TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_tasks_device_status
                    ON tasks (device_id, status);
                CREATE INDEX IF NOT EXISTS idx_tasks_pending
                    ON tasks (device_id, status, created_at);
                -- 周期上报暂停状态（每个 device+source 一行）：这是「暂停是否真的生效」
                -- 的真相源，Web 直接查 /api/v1/control，不必靠「periodic 批次数为 0」反推。
                -- paused_until 到点即视为自动恢复（惰性归零，不引入后台线程）。
                CREATE TABLE IF NOT EXISTS device_control (
                    device_id       TEXT NOT NULL,
                    source          TEXT NOT NULL,
                    periodic_paused INTEGER NOT NULL DEFAULT 0,
                    paused_until    REAL,
                    request_id      TEXT,
                    updated_at      REAL,
                    PRIMARY KEY (device_id, source)
                );
                -- 实时拍照：一行 = 一张 JPEG 文件（path 是相对 server/ 的路径）。
                -- 图片字节不进库（BLOB 会让备份/查询变重），只存元数据 + 路径。
                CREATE TABLE IF NOT EXISTS photos (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id   TEXT NOT NULL,
                    request_id  TEXT,             -- 来自 kind=camera 任务（手动拍照才有）
                    msg_id      TEXT,             -- 第 14 周：outbox 幂等键
                    ts_ms       INTEGER,          -- 板端拍摄时刻(epoch ms)
                    received_at REAL NOT NULL,    -- 服务端入库时间(epoch s)
                    bytes       INTEGER NOT NULL,
                    width       INTEGER,
                    height      INTEGER,
                    ip          TEXT,
                    path        TEXT NOT NULL,    -- 相对 _BASE_DIR 的 jpg 路径
                    note        TEXT,
                    origin      TEXT,             -- 快门来源：web_manual/web_timer/agent/device
                    sha256      TEXT,             -- JPEG 字节的 SHA-256（失效后仍保留，供完整性核验）
                    expires_at  REAL,             -- 本张的绝对过期时刻；NULL=走全局保留策略
                    purged_at   REAL              -- 自动清理失效时刻；NULL=有效。字节已删、元数据留历史
                );
                CREATE INDEX IF NOT EXISTS idx_photos_device_time
                    ON photos (device_id, received_at);
                -- 定时轮拍：一台设备一行 = 一份调度配置 + 当前批次进度。
                -- 表里存的是「调度意图」，实际执行仍是普通的 kind=camera 任务，
                -- 所以板端/画廊/保留策略看到的与手动单拍完全同一条链路。
                -- enabled=0 时保留最后一轮统计（shot_count/stop_reason），
                -- 下一页还能回答「上次那批拍到第几张、为什么停的」。
                CREATE TABLE IF NOT EXISTS photo_timers (
                    device_id      TEXT PRIMARY KEY,
                    enabled        INTEGER NOT NULL DEFAULT 0,
                    interval_s     INTEGER NOT NULL,   -- 60..86400
                    batch_limit    INTEGER NOT NULL,   -- 1..1000，本批最多下发几条任务
                    ttl_s          INTEGER NOT NULL,   -- 每条 camera 任务的 timeout_s
                    retention_days REAL,               -- 本批照片的按张保留期；NULL=跟随全局
                    config_tag     TEXT NOT NULL,      -- timer-v1-<配置指纹>，配置变则变
                    shot_count     INTEGER NOT NULL DEFAULT 0,  -- 已成功下发的任务数
                    skipped_count  INTEGER NOT NULL DEFAULT 0,  -- 撞去重跳过（上一拍还没被领走）
                    failed_streak  INTEGER NOT NULL DEFAULT 0,  -- 连续建任务失败次数
                    last_error     TEXT,
                    next_due_at    REAL,               -- 下一拍的计划时刻
                    expires_at     REAL,               -- 本批自然结束时刻（纯展示/兜底）
                    stop_reason    TEXT,               -- exhausted/stopped/expired/error
                    actor          TEXT,               -- 谁启用的（审计）
                    auth_mode      TEXT,
                    created_at     REAL NOT NULL,
                    updated_at     REAL NOT NULL
                );
                -- request_id 上的索引刻意不在这里建：老库可能已有重复行，唯一索引
                -- 必须走 _migrate_photos_index() 的「先去重判断、失败只告警」路径。
                -- 闭环事件：板端按键触发 → 远端（Web）显示 → 板端回应/取消。
                -- 与 tasks 方向相反（板端发起、Web 接收），故独立成表，避免被
                -- /api/v1/tasks/next 当成待下发任务回环给板子。
                CREATE TABLE IF NOT EXISTS events (
                    request_id     TEXT PRIMARY KEY,   -- 板端生成的闭环请求号
                    device_id      TEXT NOT NULL,
                    source         TEXT NOT NULL,
                    kind           TEXT NOT NULL DEFAULT 'alert',
                    status         TEXT NOT NULL,      -- pending/ack/cancelled/completed
                    created_at     REAL NOT NULL,      -- 服务端接收触发时刻(epoch s)
                    device_ts_ms   INTEGER,            -- 板端触发时刻(epoch ms, NTP)
                    responded_at   REAL,               -- 最近一次响应时刻(epoch s)
                    response       TEXT,               -- 最近一次 action：accept/cancel/confirm
                    responded_by   TEXT,               -- device / web
                    closed_at      REAL,               -- 进入终态的时刻(epoch s)
                    expires_at     REAL NOT NULL,      -- 超过即惰性判 expired
                    ip             TEXT,
                    note           TEXT,
                    photo_id       INTEGER             -- 视觉询问指向的照片（按键事件为 NULL）
                );
                CREATE INDEX IF NOT EXISTS idx_events_device_time
                    ON events (device_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_events_status
                    ON events (status, created_at);
                -- 冷却/去重要按「同设备同类型最近一条」查，见 _ask_vision_inquiry。
                CREATE INDEX IF NOT EXISTS idx_events_device_kind
                    ON events (device_id, kind, created_at);
                -- 板端语音：一行 = 一次上传。音频文件放 server/data/voice/，
                -- 库里只存元数据 + 识别文字（同 photos：BLOB 会让备份/查询变重）。
                -- request_id 唯一：板端重试上传同一段录音不会产生两行。
                CREATE TABLE IF NOT EXISTS voice_notes (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    request_id  TEXT NOT NULL UNIQUE,
                    device_id   TEXT NOT NULL,
                    source      TEXT NOT NULL DEFAULT 'device',  -- device / upload
                    sample_rate INTEGER,
                    duration_ms INTEGER,
                    bytes       INTEGER,
                    text        TEXT,                 -- 识别结果（失败时为空）
                    status      TEXT NOT NULL,        -- ok/no_speech/asr_unavailable/...
                    engine      TEXT,                 -- vosk / none
                    error       TEXT,
                    audio_path  TEXT,                 -- 相对 server/ 的 wav 路径
                    ip          TEXT,
                    created_at  REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_voice_created
                    ON voice_notes (created_at);
                -- 视觉推理结果：一行 = 一张照片的**当前**结论（photo_id 一对一）。
                -- 用 photos.id 当主键而不是自增 id，是为了让「输入 → 结果」天然可反查，
                -- 也不会因为重跑推理而在同一张照片上堆出多条互相矛盾的历史。
                -- label 在拒识时为空：模型说"不知道"时，宁可不给标签，也不硬答一个。
                CREATE TABLE IF NOT EXISTS vision_results (
                    photo_id      INTEGER PRIMARY KEY,   -- = photos.id
                    device_id     TEXT NOT NULL,
                    label         TEXT,                  -- clear/blocked/degraded；拒识时 NULL
                    score         REAL,                  -- 该标签的 softmax 概率
                    decision      TEXT NOT NULL,         -- ok/low/rejected
                    scene_label   TEXT,                  -- indoor/outdoor；拒识/遮挡时 NULL
                    scene_score   REAL,
                    probabilities TEXT,                  -- JSON：三类概率全量留档
                    model_name    TEXT,
                    model_version TEXT,                  -- 换模型不影响旧行
                    backend       TEXT,                  -- torchscript/onnx
                    latency_ms    INTEGER,
                    error         TEXT,                  -- 推理失败原因（照片本身仍有效）
                    created_at    REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_vision_decision
                    ON vision_results (device_id, decision, created_at);
                CREATE INDEX IF NOT EXISTS idx_vision_created
                    ON vision_results (created_at);
                -- 人工反馈：一行 = 一张照片的最新人工判断（photo_id 唯一，UPSERT 覆盖）。
                -- verdict=wrong 时 corrected_label 才是"正确答案"，这是算高分误判率的依据。
                CREATE TABLE IF NOT EXISTS vision_feedback (
                    photo_id        INTEGER PRIMARY KEY,   -- = photos.id
                    verdict         TEXT NOT NULL,         -- correct/wrong/unknown
                    corrected_label TEXT,                  -- clear/blocked/degraded
                    note            TEXT,
                    created_by      TEXT DEFAULT 'web',
                    updated_at      REAL NOT NULL
                );
                -- 板端观测（第 10 周）：一行 = 一次「某源现在好不好」的上报。
                -- 与 uploads/photos 的区别：那些是**数据**，这是**关于数据源的事实**
                -- （WiFi 连上了吗 / SNTP 对时了吗 / IMU 自检过了吗）。没有它，
                -- 「为什么没有数据」只能靠推断；有了它，失败能直接归因到板端。
                -- 不做 request_id 幂等：观测是周期日志，重试多一行不影响判据
                -- （状态只看最近一条），加唯一键反而要板端维护序号。
                CREATE TABLE IF NOT EXISTS observations (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id   TEXT NOT NULL,
                    source      TEXT NOT NULL,      -- imu/camera/live/voice/network/clock/position
                    ok          INTEGER NOT NULL,   -- 1=成功 0=失败或无解
                    outcome     TEXT,               -- ok/fail/no_fix（老库回填，第 13 周）
                    origin      TEXT DEFAULT 'device',  -- device / server_derived
                    detail      TEXT,               -- 一句话原因或度量
                    metrics     TEXT,               -- JSON：rssi_dbm/ip/epoch_ms/whoami…
                    ts_ms       INTEGER,            -- 板端观测时刻（未对时时不可信）
                    received_at REAL NOT NULL,      -- 服务端入库时刻（新鲜度只认这个）
                    ip          TEXT,
                    msg_id      TEXT                -- 第 14 周：outbox 幂等键
                );
                -- 判据要按「同设备同源最近一条」查，保留策略也按这个索引删。
                CREATE INDEX IF NOT EXISTS idx_obs_device_source
                    ON observations (device_id, source, received_at);
                -- 位置源 P1：AP 的 BSSID → 区域名（人工登记，没有可导入的坐标库）。
                -- 只存区域名，不存经纬度：室内定位目标是房间级，界面不画地图。
                -- network 观测带 metrics.bssid 时服务端查本表，派生一条 position 观测
                -- （origin=server_derived）：命中 → outcome=ok，未登记 → outcome=no_fix。
                CREATE TABLE IF NOT EXISTS ap_locations (
                    bssid      TEXT PRIMARY KEY,   -- 小写冒号分隔，入库前归一化
                    label      TEXT NOT NULL,      -- 「3F-A 区」「会议室」
                    note       TEXT,
                    updated_at REAL NOT NULL,
                    updated_by TEXT
                );
                -- 冲突样例留档（第 11 周）：一行 = 一次「两条证据互相矛盾」的检出。
                -- 为什么要落库而不是只算给页面看：交付要求「冲突样例记录」，
                -- 而冲突往往是偶发的（板端刚重连、照片刚入库），刷新一次就没了。
                -- rule_version 随行存：规则口径以后改了，旧样例仍能按当时的规则解释。
                CREATE TABLE IF NOT EXISTS context_conflicts (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id    TEXT NOT NULL,
                    rule_id      TEXT NOT NULL,      -- C1/C2/C3/C4
                    rule_version TEXT NOT NULL,      -- 检出时的 CONTEXT_RULE_VERSION
                    kind         TEXT NOT NULL,
                    sources      TEXT NOT NULL,      -- 逗号分隔的涉事源
                    detail       TEXT NOT NULL,      -- 矛盾在哪
                    resolution   TEXT,               -- 按哪条规则取的谁
                    evidence     TEXT,               -- JSON：evidence_refs，可反查原始行
                    detected_at  REAL NOT NULL
                );
                -- 去重按「同设备同规则同类型最近一条」查，与视觉询问冷却同一形状。
                CREATE INDEX IF NOT EXISTS idx_ctx_conflict_device
                    ON context_conflicts (device_id, rule_id, kind, detected_at);

                -- 第 11 周：待确认项的用户澄清回答（短期有效，过 TTL 重新列为待确认）。
                -- 只留澄清事实，不改底层源状态；pending_id 沿用 src#/conflict#/events#。
                CREATE TABLE IF NOT EXISTS context_answers (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id    TEXT NOT NULL,
                    pending_id   TEXT NOT NULL,
                    answer       TEXT NOT NULL,
                    by           TEXT,
                    answered_at  REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_ctx_answer_device
                    ON context_answers (device_id, pending_id, answered_at);

                -- 第 12 周：主动提醒的显式偏好。当前生效配置一台设备一行；
                -- 每次变更都往 reminder_pref_versions 追加一版，回退也是写新版本，
                -- 历史永不删除（与 git revert 同一思路，审计链不断）。
                CREATE TABLE IF NOT EXISTS reminder_prefs (
                    device_id  TEXT PRIMARY KEY,
                    version    INTEGER NOT NULL,
                    config     TEXT NOT NULL,      -- JSON：enabled/cooldown_s/ttl_s/quiet_until/snooze_until
                    updated_at REAL NOT NULL,
                    updated_by TEXT,
                    reason     TEXT
                );
                CREATE TABLE IF NOT EXISTS reminder_pref_versions (
                    id         INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id  TEXT NOT NULL,
                    version    INTEGER NOT NULL,   -- 0 是隐含默认版，不落库
                    config     TEXT NOT NULL,
                    action     TEXT NOT NULL,      -- set/feedback/rollback
                    reason     TEXT,
                    changed_by TEXT,
                    changed_at REAL NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_reminder_version
                    ON reminder_pref_versions (device_id, version);
                -- 用户反馈记录：五种有限动作各留一行，并记下它把配置从哪版推到哪版。
                CREATE TABLE IF NOT EXISTS reminder_feedback (
                    id             INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id      TEXT NOT NULL,
                    request_id     TEXT,            -- 指向的提醒（reset_default 可为空）
                    kind           TEXT,
                    action         TEXT NOT NULL,   -- confirm/correct/ignore/later/reset_default
                    detail         TEXT,            -- 这次反馈对后续提醒做了什么
                    correction     TEXT,            -- JSON：corrected_label/snooze_s/note/recapture_request_id
                    by             TEXT,
                    version_before INTEGER NOT NULL,
                    version_after  INTEGER NOT NULL,
                    created_at     REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_reminder_feedback_device
                    ON reminder_feedback (device_id, created_at);

                -- 照片去向台账：一行 = 一次「照片从画廊消失」。只追加，永不改写。
                -- 为什么必须单独建表：photos 行被 DELETE 之后，库里再没有任何地方能
                -- 说明它存在过；墓碑行只证明「过期自动销毁」，不证明「有人点了删除」。
                -- 两者混进 photos 会让「照片还在不在」的判据变复杂，所以审计独立成表。
                CREATE TABLE IF NOT EXISTS photo_deletions (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    photo_id      INTEGER NOT NULL,  -- 原 photos.id（行已不在，只留编号）
                    device_id     TEXT,
                    request_id    TEXT,
                    bytes         INTEGER,
                    width         INTEGER,
                    height        INTEGER,
                    reason        TEXT NOT NULL,     -- manual（DELETE 接口）/ retention（保留期）
                    purged_before INTEGER NOT NULL,  -- 删之前是否已是失效墓碑（0/1）
                    file_deleted  INTEGER NOT NULL,  -- 磁盘 JPEG 是否真的删掉了（0/1）
                    actor_ip      TEXT,              -- 发起删除的客户端 IP；retention 无发起方
                    user_agent    TEXT,               -- 同上，仅供追溯
                    deleted_at    REAL NOT NULL
                );
                -- 列表默认按时间倒序取最近 N 条，按照片号反查也常用。
                CREATE INDEX IF NOT EXISTS idx_photo_deletions_time
                    ON photo_deletions (deleted_at);
                CREATE INDEX IF NOT EXISTS idx_photo_deletions_photo
                    ON photo_deletions (photo_id);

                -- 第 14 周：板端同步报告（outbox 队列水位 / 链路自述 / 补传计数）。
                -- 为什么单独一张表而不是塞 observations：observations 是「某源现在好
                -- 不好」的源状态证据；同步报告是「这条链路和待发队列现在怎么样」的
                -- 运行事实，两者保留期、判据、消费方都不同。
                -- source: device=板端上报；injected/server_derived 预留。msg_id 幂等：
                -- 报告本身也走 outbox，断网后补报不会在流水里刷出重复行。
                CREATE TABLE IF NOT EXISTS sync_reports (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id    TEXT NOT NULL,
                    event        TEXT NOT NULL,   -- hello/periodic/offline/online/flush/queue_full/drop/...
                    link_state   TEXT,            -- online / offline（板端自述，可空）
                    pending      INTEGER,         -- 待发送条数
                    flushed      INTEGER,         -- 累计已发出条数（板端口径）
                    dropped      INTEGER,         -- 因队列满/超龄丢弃的条数
                    rejected     INTEGER,         -- 4xx 被服务端拒绝（不再重试）的条数
                    queue_limit  INTEGER,         -- 队列容量上限（条）
                    bytes_used   INTEGER,         -- 队列当前占用字节
                    oldest_ts_ms INTEGER,         -- 队列中最旧一条的原观测时刻
                    newest_ts_ms INTEGER,         -- 队列中最新一条的原观测时刻
                    detail       TEXT,
                    ts_ms        INTEGER,         -- 板端生成报告时刻
                    msg_id       TEXT,
                    source       TEXT NOT NULL DEFAULT 'device',
                    received_at  REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_sync_reports_device
                    ON sync_reports (device_id, received_at);
                -- 第 14 周：链路故障注入台账。真闸门（offline/reject503/rate429）
                -- 命中期间真的拒绝板端请求；仅展示（queue_full_hint/switching_notice）
                -- 只登记给页面看。expires_at 到点自动失效（惰性判定，无后台线程）。
                CREATE TABLE IF NOT EXISTS link_injections (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id    TEXT NOT NULL,
                    mode         TEXT NOT NULL,
                    reason       TEXT,
                    duration_s   REAL,
                    expires_at   REAL,            -- NULL=不过期（需手动清除）
                    created_by   TEXT,
                    created_at   REAL NOT NULL,
                    cleared_at   REAL,            -- 非空=已手工/替代清除
                    clear_reason TEXT             -- manual / superseded
                );
                CREATE INDEX IF NOT EXISTS idx_link_inj_device
                    ON link_injections (device_id, id);
                """
            )
            _migrate_uploads_columns(conn)
            _migrate_tasks_columns(conn)
            _migrate_events_columns(conn)
            _migrate_photos_meta(conn)
            _migrate_photos_purged(conn)
            _migrate_photos_index(conn)
            _migrate_observations_columns(conn)
            _migrate_sync_columns(conn)
            _migrate_week15_columns(conn)
            # 第 7 周权限/审计：采集会话 + 只追加流水；首次启动回填历史 camera 任务。
            capture_svc.ensure_schema(conn)
            capture_svc.backfill(conn)
            conn.commit()
        finally:
            conn.close()
        _initialized = True


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------
def _normalize_unit(raw):
    """把板端可能的不同写法归一成 m/s^2，未知单位返回 None。"""
    if not isinstance(raw, str):
        return None
    s = re.sub(r"\s+", "", raw).strip()
    if s in ("m/s^2", "m/s2", "m/s\u00b2", "ms^-2"):
        return "m/s^2"
    if s in ("g",):
        return "g"
    return None


def _device_id_ok(device_id):
    """device_id 字符白名单（规则与 _safe_device_dir() 一致，见 DEVICE_ID_RE 注释）。

    调用点都在 strip() + 长度检查之后，所以这里只需再查字符集：
    device_id 会被拼进首页 HTML（index()）与 photos 目录名，卡住字符集一次
    同时消除存储型 XSS 与目录穿越，比在每处输出点补转义更不易漏。
    """
    return DEVICE_ID_RE.match(device_id) is not None


def validate_payload(payload):
    """返回 (ok, data|error_message)。"""
    if not isinstance(payload, dict):
        return False, "payload must be a JSON object"

    device_id = payload.get("device_id")
    if not isinstance(device_id, str) or not device_id.strip():
        return False, "missing or empty 'device_id'"
    device_id = device_id.strip()
    if len(device_id) > MAX_DEVICE_ID_LEN:
        return False, f"'device_id' too long (max {MAX_DEVICE_ID_LEN})"
    if not _device_id_ok(device_id):
        return False, ("invalid 'device_id' (only letters, digits, '.', '-' and '_'"
                       " are accepted)")

    source = payload.get("source")
    if not isinstance(source, str) or not source.strip():
        return False, "missing or empty 'source'"
    source = source.strip()[:MAX_SOURCE_LEN]

    unit = _normalize_unit(payload.get("unit"))
    if unit is None:
        return False, "invalid or missing 'unit' (expected m/s^2 or g)"

    ts_ms = payload.get("ts_ms")
    if not isinstance(ts_ms, int) and not (
        isinstance(ts_ms, float) and ts_ms.is_integer()
    ):
        return False, "missing or non-integer 'ts_ms'"
    ts_ms = int(ts_ms)
    if ts_ms <= 0:
        return False, "'ts_ms' must be a positive epoch millisecond"

    samples = payload.get("samples")
    if not isinstance(samples, list) or len(samples) == 0:
        return False, "missing or empty 'samples' list"
    if len(samples) > MAX_SAMPLES_PER_BATCH:
        return False, f"'samples' too large (max {MAX_SAMPLES_PER_BATCH})"

    cleaned = []
    for idx, s in enumerate(samples):
        if not isinstance(s, dict):
            return False, f"samples[{idx}] is not an object"
        try:
            vals = {axis: float(s[axis]) for axis in SUPPORTED_AXES}
        except (KeyError, TypeError, ValueError):
            return False, f"samples[{idx}] must have numeric ax/ay/az"
        t_ms = s.get("t_ms", 0)
        try:
            t_ms = int(t_ms)
        except (TypeError, ValueError):
            return False, f"samples[{idx}].t_ms must be an integer"
        seq = s.get("i", idx)
        # 与 ts_ms 同一套判据：只接受整数（或整数值的 float）。过去这里直接透传，
        # 字符串/对象会一路写进 samples.seq；查询侧（/api/v1/window、首页 latest_az
        # 的 ORDER BY seq）依赖它排序，SQLite 的类型亲和性会让非数值变成字符串比较，
        # 排序结果就错了。
        if not isinstance(seq, int) and not (
            isinstance(seq, float) and seq.is_integer()
        ):
            return False, f"samples[{idx}].i must be an integer"
        cleaned.append({"i": int(seq), "t_ms": t_ms, **vals})

    # 可选字段 request_id / trigger：按需采集任务才有；
    # 缺省时行为与旧版完全一致（trigger 归一为 periodic）。
    request_id = payload.get("request_id")
    if request_id is not None:
        if not isinstance(request_id, str) or not REQUEST_ID_RE.match(request_id.strip()):
            return False, "invalid 'request_id' (expect 6-64 chars of [A-Za-z0-9_-])"
        request_id = request_id.strip()

    trigger = payload.get("trigger")
    if isinstance(trigger, str) and trigger.strip() in ("periodic", "manual"):
        trigger = trigger.strip()
    else:
        trigger = "manual" if request_id else "periodic"

    ok, msg_id = _parse_msg_id(payload.get("msg_id"))
    if not ok:
        return False, msg_id

    return True, {
        "device_id": device_id,
        "source": source,
        "unit": unit,
        "ts_ms": ts_ms,
        "samples": cleaned,
        "request_id": request_id,
        "trigger": trigger,
        "msg_id": msg_id,
    }


def validate_photo_payload(payload):
    """校验 POST /api/v1/photos 的参数，返回 (ok, data|error_message)。

    payload 是「查询参数 + body」拼出来的 dict：
      device_id(必填) / request_id(可选) / ts_ms(可选) / width,height(可选)
      / note(可选) / jpeg(body 原始字节) / ip。
    """
    if not isinstance(payload, dict):
        return False, "payload must be a mapping"

    device_id = payload.get("device_id")
    if not isinstance(device_id, str) or not device_id.strip():
        return False, "missing or empty 'device_id'"
    device_id = device_id.strip()
    if len(device_id) > MAX_DEVICE_ID_LEN:
        return False, f"'device_id' too long (max {MAX_DEVICE_ID_LEN})"
    if not _device_id_ok(device_id):
        return False, ("invalid 'device_id' (only letters, digits, '.', '-' and '_'"
                       " are accepted)")

    jpeg = payload.get("jpeg")
    if not isinstance(jpeg, (bytes, bytearray)) or len(jpeg) < 4:
        return False, "empty request body (expected raw JPEG bytes)"
    if len(jpeg) > MAX_PHOTO_BYTES:
        return False, (f"photo too large ({len(jpeg)} > {MAX_PHOTO_BYTES} bytes)")
    # 只接受 JPEG：服务端按 .jpg 落盘并原样回吐给 <img>，非图片 body 一律拒绝
    if bytes(jpeg[:len(PHOTO_JPEG_MAGIC)]) != PHOTO_JPEG_MAGIC:
        return False, "body is not a JPEG image (expected SOI marker FF D8 FF)"

    request_id = payload.get("request_id")
    if request_id is not None:
        if not isinstance(request_id, str) or not REQUEST_ID_RE.match(request_id.strip()):
            return False, "invalid 'request_id'"
        request_id = request_id.strip() or None

    raw_ts = payload.get("ts_ms")
    if raw_ts in (None, ""):
        ts_ms = None
    else:
        try:
            ts_ms = int(raw_ts)
        except (TypeError, ValueError):
            return False, "invalid 'ts_ms'"
        if ts_ms < 0:
            return False, "invalid 'ts_ms'"

    dims = {}
    for name in ("width", "height"):
        raw = payload.get(name)
        if raw in (None, ""):
            dims[name] = None
            continue
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return False, f"invalid '{name}'"
        if value <= 0 or value > 8192:
            return False, f"invalid '{name}' (expect 1-8192)"
        dims[name] = value

    note = payload.get("note")
    if note is not None and not isinstance(note, str):
        return False, "invalid 'note'"
    note = (note or "").strip()[:PHOTO_MAX_NOTE_LEN] or None

    ok, msg_id = _parse_msg_id(payload.get("msg_id"))
    if not ok:
        return False, msg_id

    return True, {
        "device_id": device_id,
        "request_id": request_id,
        "msg_id": msg_id,
        "ts_ms": ts_ms,
        "width": dims["width"],
        "height": dims["height"],
        "note": note,
        "jpeg": bytes(jpeg),
        "ip": payload.get("ip"),
    }


def validate_task_request(payload):
    """校验 POST /api/v1/tasks 的请求体，返回 (ok, data|error_message)。"""
    if not isinstance(payload, dict):
        return False, "payload must be a JSON object"

    device_id = payload.get("device_id")
    if not isinstance(device_id, str) or not device_id.strip():
        return False, "missing or empty 'device_id'"
    device_id = device_id.strip()
    if len(device_id) > MAX_DEVICE_ID_LEN:
        return False, f"'device_id' too long (max {MAX_DEVICE_ID_LEN})"
    if not _device_id_ok(device_id):
        return False, ("invalid 'device_id' (only letters, digits, '.', '-' and '_'"
                       " are accepted)")

    source = payload.get("source") or TASK_DEFAULT_SOURCE
    if not isinstance(source, str) or not source.strip():
        return False, "'source' must be a non-empty string"
    source = source.strip()[:MAX_SOURCE_LEN]

    unit = _normalize_unit(payload.get("unit") or TASK_DEFAULT_UNIT)
    if unit is None:
        return False, "invalid 'unit' (expected m/s^2 or g)"

    limits = (
        ("sample_rate_hz", TASK_DEFAULT_RATE_HZ, TASK_MIN_RATE_HZ, TASK_MAX_RATE_HZ),
        ("sample_count", TASK_DEFAULT_COUNT, 1, MAX_SAMPLES_PER_BATCH),
        ("timeout_s", TASK_DEFAULT_TIMEOUT_S, TASK_MIN_TIMEOUT_S, TASK_MAX_TIMEOUT_S),
    )
    parsed = {}
    for name, default, low, high in limits:
        raw = payload.get(name, default)
        if isinstance(raw, bool):
            return False, f"invalid '{name}'"
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return False, f"invalid '{name}'"
        if value < low or value > high:
            return False, (
                f"invalid '{name}' (sample_rate_hz {TASK_MIN_RATE_HZ}-{TASK_MAX_RATE_HZ},"
                f" sample_count 1-{MAX_SAMPLES_PER_BATCH},"
                f" timeout_s {TASK_MIN_TIMEOUT_S}-{TASK_MAX_TIMEOUT_S})"
            )
        parsed[name] = value

    # kind：capture（缺省，兼容旧客户端）/ pause / resume。
    # 控制任务的 sample_count / sample_rate_hz 对板端无意义（不采数据），
    # 但仍照常校验默认值，保证 tasks 表的 NOT NULL 字段有合法值。
    raw_kind = payload.get("kind")
    if raw_kind is None or (isinstance(raw_kind, str) and not raw_kind.strip()):
        task_kind = TASK_KIND_CAPTURE
    elif isinstance(raw_kind, str) and raw_kind.strip() in TASK_KINDS:
        task_kind = raw_kind.strip()
    else:
        return False, (
            f"invalid 'kind' (expect one of {'/'.join(TASK_KINDS)})"
        )

    # duration_s：仅 pause 有效（到点板端自愈恢复）；capture/resume 恒为 None。
    duration_s = None
    if task_kind == TASK_KIND_PAUSE:
        raw_dur = payload.get("duration_s", PAUSE_DEFAULT_S)
        if isinstance(raw_dur, bool):
            return False, "invalid 'duration_s'"
        try:
            duration_s = float(raw_dur)
        except (TypeError, ValueError):
            return False, "invalid 'duration_s'"
        if duration_s < PAUSE_MIN_S or duration_s > PAUSE_MAX_S:
            return False, (
                f"invalid 'duration_s' (expect {PAUSE_MIN_S}-{PAUSE_MAX_S} seconds)"
            )

    # retention_days：仅 camera 有效。缺省 NULL = 跟随全局保留策略；
    # 显式给值就落成 photos.expires_at，按张无条件失效（见 _expire_stale_photos）。
    retention_days = None
    raw_ret = payload.get("retention_days")
    if task_kind == TASK_KIND_CAMERA and raw_ret not in (None, ""):
        if isinstance(raw_ret, bool):
            return False, "invalid 'retention_days'"
        try:
            retention_days = int(raw_ret)
        except (TypeError, ValueError):
            return False, "invalid 'retention_days'"
        if isinstance(raw_ret, float) and raw_ret != retention_days:
            return False, "invalid 'retention_days' (expect whole days)"
        if not (PHOTO_RETENTION_MIN_DAYS <= retention_days
                <= PHOTO_RETENTION_MAX_DAYS):
            return False, (
                f"invalid 'retention_days' (expect"
                f" {PHOTO_RETENTION_MIN_DAYS}-{PHOTO_RETENTION_MAX_DAYS} days)"
            )

    return True, {
        "device_id": device_id,
        "source": source,
        "unit": unit,
        "sample_rate_hz": parsed["sample_rate_hz"],
        "sample_count": parsed["sample_count"],
        "timeout_s": parsed["timeout_s"],
        "kind": task_kind,
        "duration_s": duration_s,
        "retention_days": retention_days,
    }


def _validate_timer_payload(payload):
    """校验 POST /api/v1/photo-timer 的请求体，返回 (ok, data|error)。

    TTL 下限刻意比 POST /tasks 的 5 s 高到 30 s：定时器每条任务都要等板端
    3 s 轮询 + 拍摄上传，5 s 的指令大概率还没被领到就 timeout。
    """
    if not isinstance(payload, dict):
        return False, "payload must be a JSON object"

    device_id = payload.get("device_id")
    if not isinstance(device_id, str) or not device_id.strip():
        return False, "missing or empty 'device_id'"
    device_id = device_id.strip()
    if len(device_id) > MAX_DEVICE_ID_LEN:
        return False, f"'device_id' too long (max {MAX_DEVICE_ID_LEN})"
    if not _device_id_ok(device_id):
        return False, ("invalid 'device_id' (only letters, digits, '.', '-' and '_'"
                       " are accepted)")

    parsed = {}
    for name, low, high, default in (
        ("interval_s", TIMER_MIN_INTERVAL_S, TIMER_MAX_INTERVAL_S, None),
        ("batch_limit", TIMER_MIN_BATCH, TIMER_MAX_BATCH, None),
        ("ttl_s", TIMER_MIN_TTL_S, TIMER_MAX_TTL_S, TIMER_DEFAULT_TTL_S),
    ):
        raw = payload.get(name, default)
        if raw in (None, ""):
            return False, f"missing '{name}'"
        if isinstance(raw, bool):
            return False, f"invalid '{name}'"
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return False, f"invalid '{name}'"
        if isinstance(raw, float) and raw != value:
            return False, f"invalid '{name}' (expect whole number)"
        if value < low or value > high:
            note = ""
            if name == "interval_s":
                note = f" = {low // 60}-{high // 60} minutes"
            return False, f"invalid '{name}' (expect {low}-{high}{note})"
        parsed[name] = value

    retention_days = None
    raw_ret = payload.get("retention_days")
    if raw_ret not in (None, ""):
        if isinstance(raw_ret, bool):
            return False, "invalid 'retention_days'"
        try:
            retention_days = int(raw_ret)
        except (TypeError, ValueError):
            return False, "invalid 'retention_days'"
        if isinstance(raw_ret, float) and raw_ret != retention_days:
            return False, "invalid 'retention_days' (expect whole days)"
        if not (PHOTO_RETENTION_MIN_DAYS <= retention_days
                <= PHOTO_RETENTION_MAX_DAYS):
            return False, (
                f"invalid 'retention_days' (expect"
                f" {PHOTO_RETENTION_MIN_DAYS}-{PHOTO_RETENTION_MAX_DAYS} days)")

    return True, {
        "device_id": device_id,
        "interval_s": parsed["interval_s"],
        "batch_limit": parsed["batch_limit"],
        "ttl_s": parsed["ttl_s"],
        "retention_days": retention_days,
    }


# ---------------------------------------------------------------------------
# 业务
# ---------------------------------------------------------------------------
def store_upload(data, ip=None):
    """一个事务内写 uploads + samples；带 request_id 时联动 tasks 收尾。

    返回 (upload_id, idempotent)。idempotent=True 表示该 request_id 之前已入库，
    本次没有写任何行（板端重试 / 重复点击不会重复写样本）。
    """
    request_id = data.get("request_id")
    msg_id = data.get("msg_id")
    trigger = data.get("trigger") or ("manual" if request_id else "periodic")
    conn = _connect()
    try:
        # 显式 BEGIN IMMEDIATE：把「查重 → 插入」整体放进同一把写锁里。
        # 否则两个并发重试（板端重发 + Web 重复点击）可能同时通过上面的 SELECT，
        # 后一个 INSERT 撞上 uploads 的 request_id 部分唯一索引 → IntegrityError
        # → 500，而契约要求幂等返回 200/201。
        conn.execute("BEGIN IMMEDIATE")
        # 先把过期未终态任务惰性判 timeout：否则「任务其实已过有效期、但还没人
        # 查过它」时，迟到上传会把它错误地置成 completed（第 15 周）。
        _expire_stale_tasks(conn, data["device_id"])
        if request_id:
            row = conn.execute(
                "SELECT id FROM uploads WHERE request_id=?", (request_id,)
            ).fetchone()
            if row is not None:
                conn.rollback()      # 未写任何行，回滚只是保险
                return row["id"], True
        if msg_id:
            # 第 14 周：outbox 重试/补传按 (device_id, msg_id) 幂等 —— 板端断网时
            # 不知道上次是否写成功，重发同一 msg_id 不会重复入库样本。
            row = conn.execute(
                "SELECT id FROM uploads WHERE device_id=? AND msg_id=?",
                (data["device_id"], msg_id),
            ).fetchone()
            if row is not None:
                conn.rollback()
                return row["id"], True

        # 第 15 周：任务已是终态（timeout/cancelled/failed）时仍接收数据作历史，
        # 标 late_for_task=1，但不回改任务状态（已完成/已取消/已超时的结论不被迟到
        # 数据翻案；由 /tasks/{id}/cancel 与超时判定负责终态语义）。
        late = False
        if request_id:
            trow = conn.execute(
                "SELECT status FROM tasks WHERE request_id=?", (request_id,)
            ).fetchone()
            if trow is not None and trow["status"] in TASK_TERMINAL_STATES:
                late = True

        samples = data["samples"]
        payload_json = json.dumps(
            {
                "device_id": data["device_id"],
                "source": data["source"],
                "unit": data["unit"],
                "ts_ms": data["ts_ms"],
                "request_id": request_id,
                "msg_id": msg_id,
                "trigger": trigger,
                "samples": samples,
            },
            ensure_ascii=False,
        )
        cur = conn.execute(
            "INSERT INTO uploads (device_id, source, unit, ts_ms, received_at,"
            " sample_count, ip, payload, request_id, msg_id, trigger, late_for_task)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                data["device_id"],
                data["source"],
                data["unit"],
                data["ts_ms"],
                time.time(),
                len(samples),
                ip,
                payload_json,
                request_id,
                msg_id,
                trigger,
                1 if late else 0,
            ),
        )
        upload_id = cur.lastrowid
        conn.executemany(
            "INSERT INTO samples (upload_id, device_id, seq, t_ms, ax, ay, az)"
            " VALUES (?,?,?,?,?,?,?)",
            [
                (upload_id, data["device_id"], s["i"], s["t_ms"],
                 s["ax"], s["ay"], s["az"])
                for s in samples
            ],
        )
        if request_id and not late:
            # 任务收尾与数据入库放在同一事务：要么都成功，要么都不写，
            # 不会出现「任务已完成但没有数据」或反之。
            conn.execute(
                "UPDATE tasks SET status='completed', completed_at=?,"
                " upload_id=?, error=NULL WHERE request_id=?"
                " AND status NOT IN ('completed','failed','timeout','cancelled')",
                (time.time(), upload_id, request_id),
            )
        conn.commit()
        return upload_id, False
    except sqlite3.IntegrityError:
        # 兜底（BEGIN IMMEDIATE 已经把窗口堵住，这里是双保险）：唯一索引拒绝说明
        # 另一路并发请求刚写了同一个 request_id / msg_id —— 按幂等契约回它已落库
        # 的 id，而不是把 500 丢给正在重试的板端。
        conn.rollback()
        if request_id:
            row = conn.execute(
                "SELECT id FROM uploads WHERE request_id=?", (request_id,)
            ).fetchone()
            if row is not None:
                return row["id"], True
        if msg_id:
            row = conn.execute(
                "SELECT id FROM uploads WHERE device_id=? AND msg_id=?",
                (data["device_id"], msg_id),
            ).fetchone()
            if row is not None:
                return row["id"], True
        raise
    except sqlite3.Error:
        conn.rollback()
        raise
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 实时拍照（JPEG）— 与 store_upload 同一哲学：图片落盘 + 元数据入库 + 任务收尾
# ---------------------------------------------------------------------------
def _safe_device_dir(device_id):
    """device_id → 文件系统安全的目录名（path traversal 防护）。"""
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", device_id or "")
    safe = safe.strip("._") or "unknown"
    return safe[:MAX_DEVICE_ID_LEN]


def _photo_rel_path(device_id, photo_id):
    """照片文件相对 PHOTO_DIR 的路径（存进 photos.path，换机器也能读）。"""
    return os.path.join(_safe_device_dir(device_id), f"{photo_id}.jpg")


def _photo_view(row, capture=None):
    """photos 行 → 对外结构（附可读时间、KB 与取图 URL）。

    第 13 周新增三组字段，页面不再需要自己猜：
      origin / origin_cn        谁按的快门（历史行为 NULL → 按 device 直传处理）
      sha256 / sha256_short     入库时算好的完整性指纹；失效后仍保留
      expires_at_str / expires_in_s  本张照片的绝对过期时刻（NULL=走全局策略）
    """
    photo = dict(row)
    photo["received_at_str"] = _fmt_time(photo.get("received_at"))
    photo["ts_ms_str"] = _fmt_epoch_ms(photo["ts_ms"]) if photo.get("ts_ms") else None
    photo["size_kb"] = round((photo.get("bytes") or 0) / 1024.0, 1)
    photo["url"] = f"/api/v1/photos/{photo['id']}"
    photo["purged"] = bool(photo.get("purged_at"))
    photo["purged_at_str"] = (_fmt_time(photo["purged_at"])
                              if photo.get("purged_at") else None)
    photo["origin"] = photo.get("origin") or PHOTO_ORIGIN_DEVICE
    photo["origin_cn"] = PHOTO_ORIGIN_CN.get(photo["origin"], photo["origin"])
    # 第 14 周：补传元数据（原拍摄时间 / 接收时间 / 补传延迟 / 是否补传 / 是否迟到）。
    photo.update(_backfill_meta(photo.get("ts_ms"), photo.get("received_at"),
                                late_for_task=bool(photo.get("late_for_task"))))
    digest = photo.get("sha256")
    photo["sha256"] = digest
    photo["sha256_short"] = (digest[:12] + "…") if digest else None
    photo["expires_at_str"] = (_fmt_time(photo["expires_at"])
                               if photo.get("expires_at") else None)
    photo["expires_in_s"] = (round(photo["expires_at"] - time.time(), 1)
                             if photo.get("expires_at") and not photo["purged"]
                             else None)
    if capture is not None:
        photo["capture"] = _capture_view(capture)
    return photo


def _capture_view(row):
    """capture_sessions 行 → 对外结构（补时间字符串与中文状态）。"""
    data = capture_svc.session_view(row)
    for key in ("requested_at", "authorized_at", "dispatched_at",
                "acked_at", "finished_at"):
        data[key + "_str"] = _fmt_time(data.get(key))
    data["capture_ts_str"] = (_fmt_epoch_ms(data["capture_ts_ms"])
                              if data.get("capture_ts_ms") else None)
    data["clock_synced"] = (None if data.get("clock_synced") is None
                            else bool(data["clock_synced"]))
    return data


def _capture_audit_view(row):
    data = capture_svc.audit_view(row)
    data["at_str"] = _fmt_time(data.get("at"))
    return data


def _capture_for_task(conn, request_id):
    row = capture_svc.get_session(conn, request_id)
    return _capture_view(row) if row is not None else None


def _record_photo_deletion(conn, row, reason, file_deleted=False,
                           actor_ip=None, user_agent=None):
    """向 photo_deletions 追加一行台账（调用方负责 commit）。

    写入点只有两处：DELETE /api/v1/photos/{id}（reason=manual）与保留期自动失效
    （reason=retention）。两处都在「库行已经动过」之后才写，所以这里把数据库异常
    吞掉并只打日志：审计是给人解释用的，不能反过来把一次已经生效的删除变成 500。
    """
    try:
        conn.execute(
            "INSERT INTO photo_deletions (photo_id, device_id, request_id, bytes,"
            " width, height, reason, purged_before, file_deleted, actor_ip,"
            " user_agent, deleted_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (int(row["id"]), row["device_id"], row["request_id"], row["bytes"],
             row["width"], row["height"], reason,
             1 if row["purged_at"] else 0, 1 if file_deleted else 0,
             actor_ip, user_agent, time.time()),
        )
    except sqlite3.Error as e:
        print(f"[sensor-server] photo deletion audit skipped: {e}")


def _photo_deletion_view(row):
    """photo_deletions 行 → 对外结构（时间转可读、0/1 转布尔）。"""
    d = dict(row)
    d["deleted_at_str"] = _fmt_time(d.get("deleted_at"))
    d["purged_before"] = bool(d.get("purged_before"))
    d["file_deleted"] = bool(d.get("file_deleted"))
    return d


def photo_retention_policy():
    """对外暴露的保留策略（列表接口、/health 与页面提示共用一份口径）。"""
    return {
        "enabled": PHOTO_RETENTION_DAYS > 0,
        "retention_days": PHOTO_RETENTION_DAYS,
        "min_keep_per_device": PHOTO_RETENTION_MIN_KEEP,
        "max_age_days": PHOTO_MAX_AGE_DAYS,
        "cleanup_interval_s": PHOTO_CLEANUP_INTERVAL_S,
        # 按张保留期（拍照任务可带 retention_days）：取值区间由服务端常量决定，
        # 页面不写死。显式指定的照片按 expires_at 无条件失效，不受 min_keep 豁免。
        "per_photo_days": {"min": PHOTO_RETENTION_MIN_DAYS,
                           "max": PHOTO_RETENTION_MAX_DAYS},
    }


_photo_cleanup_lock = threading.Lock()
_photo_cleanup_state = {
    "last_run": None,          # 最近一次真正跑完清理的 epoch 秒（没删东西也会更新）
    "last_deleted": 0,         # 最近一次删掉的库行数
    "last_files_deleted": 0,   # 最近一次删掉的磁盘文件数（文件已丢失时小于库行数）
    "total_deleted": 0,        # 进程生命周期内累计删掉的库行数
}


def _expire_stale_photos(conn, now=None):
    """失效到期的照片：删 JPEG 字节，库行留 purged_at 墓碑（页面显示已自动清理）。

    返回 (purged_rows, deleted_files)。三条判据命中其一即失效：
    1) 显式 expires_at 已到：按张指定的保留期，**无条件**失效；
    2) 超全局保留期且「比它新的同设备**有效**照片已经够 PHOTO_RETENTION_MIN_KEEP 张」，
       这样每台设备永远留得下最近 N 张；
    3) 超硬上限 PHOTO_MAX_AGE_DAYS：无条件失效，最少保留豁免不适用。

    判据 1 单独成一支，不受「最近 N 张」豁免：它是用户对**这一张**的明确指令，
    若也被 min_keep 挡住，页面选 1 天做测试会看起来完全没生效。全局保留期 <=0
    只关掉判据 2，不影响判据 1。

    为什么先提交再删文件：事务回滚时绝不能把**仍有效**的照片文件删掉
    （delete_photo 也是这个顺序）。文件删不掉只算磁盘垃圾，不让整次清理失败。
    墓碑行本身不再参与判据，也不会被重复失效；彻底删除走 DELETE 接口。
    """
    now = time.time() if now is None else now
    cutoff = now - PHOTO_RETENTION_DAYS * 86400
    # 硬上限关闭时不加这一支：received_at 恒为正，加了也不会命中
    clauses = ["(p.expires_at IS NOT NULL AND p.expires_at <= ?)"]
    args = [now]
    if PHOTO_RETENTION_DAYS > 0:
        clauses.append(
            "(p.expires_at IS NULL AND p.received_at < ?"
            " AND (SELECT COUNT(*) FROM photos q"
            "       WHERE q.device_id = p.device_id"
            "         AND q.purged_at IS NULL"
            "         AND (q.received_at > p.received_at"
            "              OR (q.received_at = p.received_at AND q.id > p.id))) >= ?)"
        )
        args += [cutoff, PHOTO_RETENTION_MIN_KEEP]
    if PHOTO_MAX_AGE_DAYS > 0:
        clauses.append("p.received_at < ?")
        args.append(now - PHOTO_MAX_AGE_DAYS * 86400)
    where = " AND (" + " OR ".join(clauses) + ")"
    with _photo_cleanup_lock:
        rows = conn.execute(
            "SELECT id, path, device_id, request_id, bytes, width, height, purged_at,"
            " expires_at FROM photos p WHERE p.purged_at IS NULL" + where,
            args,
        ).fetchall()
        deleted_at = time.time()
        _photo_cleanup_state["last_run"] = deleted_at
        if not rows:
            _photo_cleanup_state["last_deleted"] = 0
            _photo_cleanup_state["last_files_deleted"] = 0
            return 0, 0
        ids = [r["id"] for r in rows]
        conn.execute(
            "UPDATE photos SET purged_at=? WHERE id IN (%s)"
            % ",".join("?" * len(ids)),
            [deleted_at] + ids,
        )
        conn.commit()
        deleted_files = 0
        removed_ids = set()
        for row in rows:
            rel_path = row["path"] or ""
            if not rel_path:
                continue
            try:
                abs_path = os.path.join(PHOTO_DIR, rel_path)
                if os.path.isfile(abs_path):
                    os.remove(abs_path)
                    deleted_files += 1
                    removed_ids.add(row["id"])
            except OSError:
                pass          # 库行已失效，文件残留只是磁盘垃圾
        # 台账：过期销毁同样要留「什么时候、为什么」。墓碑行回答「它曾经存在」，
        # 台账回答「它是什么时候、因为保留策略消失的」——两者各答一半，缺一不可。
        for row in rows:
            _record_photo_deletion(conn, row, "retention",
                                   file_deleted=row["id"] in removed_ids)
        conn.commit()
    _photo_cleanup_state["last_deleted"] = len(ids)
    _photo_cleanup_state["last_files_deleted"] = deleted_files
    _photo_cleanup_state["total_deleted"] += len(ids)
    print(f"[sensor-server] photo retention: purged {len(ids)} row(s),"
          f" {deleted_files} file(s) (per-photo expiry + global"
          f" {PHOTO_RETENTION_DAYS:g} day(s), min keep"
          f" {PHOTO_RETENTION_MIN_KEEP}/device, hard cap"
          f" {PHOTO_MAX_AGE_DAYS:g} day(s); metadata + sha256 kept as history)")
    return len(ids), deleted_files


def cleanup_expired_photos():
    """在独立连接上跑一次保留期清理（上传后 / 手动接口调用）。

    读路径有自己的连接，直接调 _expire_stale_photos(conn) 即可；这里只是给
    「没有现成连接」的异步路径一个入口，并且吞掉数据库异常 —— 清理失败
    不应该让上传请求或手动触发返回 500。
    """
    try:
        conn = _connect()
    except sqlite3.Error as e:
        print(f"[sensor-server] photo retention skipped: {e}")
        return 0, 0
    try:
        return _expire_stale_photos(conn)
    except sqlite3.Error as e:
        print(f"[sensor-server] photo retention skipped: {e}")
        return 0, 0
    finally:
        conn.close()


def _photo_cleanup_loop():
    """常驻定时清理：启动先清一次，之后每 PHOTO_CLEANUP_INTERVAL_S 秒一次。"""
    while True:
        t0 = time.perf_counter()
        try:
            cleanup_expired_photos()
        except Exception as e:                      # noqa: BLE001 - 定时任务不能因一次失败死掉
            print(f"[sensor-server] photo retention loop: {e}")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if elapsed_ms >= 1000.0:
            # 清理线程如果长时间持有 SQLite 写锁，板端 upload/tasks 会 10 s 超时；
            # 这行把「是不是清理拖的」直接摆到服务端控制台。
            print(f"[sensor-server] SLOW photo retention {elapsed_ms:.0f} ms")
        time.sleep(PHOTO_CLEANUP_INTERVAL_S)


# ---------------------------------------------------------------------------
# 定时轮拍调度（photo_timers）
#
# 设计要点：调度器只做一件事 —— 到点就建一条**普通的 kind=camera 任务**。
# 板端、画廊、保留策略、审计看到的都是同一条链路，固件零改动；
# 想停就停、想改间隔就改，不需要给板子下发任何「定时配置」。
# 代价是设备离线的那一拍会丢（任务过期即 timeout），不会补拍 ——
# 断网补拍属于板端 SD 队列的范畴，跟这里的服务端调度是两件事。
# ---------------------------------------------------------------------------
TIMER_STOP_REASON_CN = {
    "exhausted": "已达批次上限",
    "stopped": "手动停止",
    "expired": "会话到期",
    "error": "连续失败自动停止",
}


def _timer_config_tag(interval_s, batch_limit, ttl_s, retention_days):
    """配置指纹：同一份配置重复启用 tag 不变，任一参数变了 tag 就变。

    它不进任务、不进照片，只作为「这批发令用的是哪版参数」的把手：
    页面上看到 timer-v1-a3f9c2 就能确认自己改的参数到底有没有生效。
    """
    raw = "|".join(str(x) for x in
                   (TIMER_CONFIG_PREFIX, interval_s, batch_limit, ttl_s,
                    retention_days if retention_days is not None else "-"))
    return TIMER_CONFIG_PREFIX + "-" + hashlib.sha1(raw.encode()).hexdigest()[:6]


def _photo_timer_view(row, device_id=None, now=None):
    """photo_timers 行 → 对外结构（附可读时间与批次进度）。row 为 None = 未配置。"""
    now = time.time() if now is None else now
    if row is None:
        return {
            "exists": False, "device_id": device_id, "enabled": False,
            "interval_s": None, "interval_min": None,
            "batch_limit": None, "ttl_s": None, "retention_days": None,
            "config_tag": None, "shot_count": 0, "skipped_count": 0,
            "failed_streak": 0, "remaining": None,
            "next_due_at": None, "next_due_at_str": None, "next_due_in_s": None,
            "expires_at": None, "expires_at_str": None,
            "stop_reason": None, "stop_reason_cn": "", "last_error": None,
            "actor": None, "auth_mode": None,
            "created_at_str": None, "updated_at_str": None,
        }
    t = dict(row)
    enabled = bool(t.get("enabled"))
    interval = t.get("interval_s")
    limit = t.get("batch_limit")
    shot = t.get("shot_count") or 0
    next_due = t.get("next_due_at")
    return {
        "exists": True,
        "device_id": t.get("device_id"),
        "enabled": enabled,
        "interval_s": interval,
        "interval_min": round(interval / 60.0, 2) if interval else None,
        "batch_limit": limit,
        "ttl_s": t.get("ttl_s"),
        "retention_days": _whole_or_none(t.get("retention_days")),
        "config_tag": t.get("config_tag"),
        "shot_count": shot,
        "skipped_count": t.get("skipped_count") or 0,
        "failed_streak": t.get("failed_streak") or 0,
        "remaining": max(0, (limit or 0) - shot) if limit else None,
        "next_due_at": next_due,
        "next_due_at_str": _fmt_time(next_due) if next_due else None,
        # 可能为负：服务端刚重启、指针还没被调度线程追上时的正常瞬时状态
        "next_due_in_s": (round(next_due - now, 1)
                          if enabled and next_due is not None else None),
        "expires_at": t.get("expires_at"),
        "expires_at_str": _fmt_time(t["expires_at"]) if t.get("expires_at") else None,
        "stop_reason": t.get("stop_reason"),
        "stop_reason_cn": TIMER_STOP_REASON_CN.get(t.get("stop_reason") or "", ""),
        "last_error": t.get("last_error"),
        "actor": t.get("actor"),
        "auth_mode": t.get("auth_mode"),
        "created_at_str": _fmt_time(t.get("created_at")),
        "updated_at_str": _fmt_time(t.get("updated_at")),
    }


def _stop_photo_timer(device_id, reason, error=None, now=None):
    """把某设备的定时器置停。返回受影响行数（0 = 本来就没在跑）。

    WHERE 带 enabled=1：已经停了的行不该被后来的一次调用改写成别的原因
    —— 手动停止之后，调度线程不得再把它改写成 exhausted。
    """
    now = time.time() if now is None else now
    conn = _connect()
    try:
        cur = conn.execute(
            "UPDATE photo_timers SET enabled=0, stop_reason=?, last_error=?,"
            " next_due_at=NULL, updated_at=?"
            " WHERE device_id=? AND enabled=1",
            (reason, error, now, device_id))
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def _photo_timer_step(timer, now):
    """推进一条定时器：到点就建一条 camera 任务，并把进度写回。

    只由 _photo_timer_tick 调用（单线程顺序执行），不额外加锁。
    """
    device_id = timer["device_id"]
    interval = int(timer["interval_s"] or TIMER_MIN_INTERVAL_S)
    limit = int(timer["batch_limit"] or TIMER_MIN_BATCH)
    shot = int(timer["shot_count"] or 0)
    skipped = int(timer["skipped_count"] or 0)
    failed = int(timer["failed_streak"] or 0)
    next_due = timer["next_due_at"]
    expires_at = timer["expires_at"]

    # ① 终止判据先于「到点」判断：拍满/到期的那一刻已置停，这里只是兜底。
    if shot >= limit:
        _stop_photo_timer(device_id, "exhausted", now=now)
        return
    if expires_at and now >= expires_at:
        _stop_photo_timer(device_id, "expired", now=now)
        return
    if next_due is None or next_due > now:
        return

    # ② 追赶：服务重启/机器休眠期间漏掉的拍次**不补拍**，只把指针推到未来。
    #    否则停机 3 天后一开机就连发几十条任务，板端要拍几小时才追平。
    behind = int((now - next_due) // interval)
    next_at = next_due + (behind + 1) * interval

    # ③ 建任务：origin 固定 web_timer，照片卡片与审计据此区分「人点的」和「定时拍的」。
    duplicate = False
    error = None
    try:
        row, decision, rid, duplicate = create_camera_task(
            device_id, capture_svc.timer_principal(),
            timeout_s=int(timer["ttl_s"] or TIMER_DEFAULT_TTL_S),
            source=TIMER_SOURCE,
            retention_days=timer["retention_days"],
            origin=PHOTO_ORIGIN_TIMER)
        if row is None:
            error = "capture denied: " + (decision.reason or "unknown")
    except (ValueError, sqlite3.Error, OSError) as e:
        error = f"{type(e).__name__}: {e}"

    # duplicate = 上一拍的任务还没被领走（板端离线/忙）。这一拍没真的拍成，
    # 所以不计入 batch_limit，只记一次 skipped；批次上限按「真下发的任务数」算。
    new_shot = shot if (duplicate or error) else shot + 1
    new_skipped = skipped + (1 if (duplicate and not error) else 0)
    new_failed = 0 if not error else failed + 1

    stop_reason = None
    if new_failed >= TIMER_MAX_FAIL_STREAK:
        stop_reason = "error"
    elif new_shot >= limit:
        stop_reason = "exhausted"

    conn = _connect()
    try:
        conn.execute(
            "UPDATE photo_timers SET shot_count=?, skipped_count=?,"
            " failed_streak=?, last_error=?, next_due_at=?, enabled=?,"
            " stop_reason=?, updated_at=?"
            " WHERE device_id=? AND enabled=1",
            (new_shot, new_skipped, new_failed, error,
             None if stop_reason else next_at,
             0 if stop_reason else 1, stop_reason, now, device_id))
        conn.commit()
    finally:
        conn.close()

    if error:
        print(f"[sensor-server] photo timer {device_id}: {error}")


def _photo_timer_tick(now=None):
    """扫一遍到点的定时器。常驻线程每 TIMER_TICK_S 调一次；自测里可直接调。"""
    now = time.time() if now is None else now
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM photo_timers WHERE enabled=1"
            " AND next_due_at IS NOT NULL AND next_due_at <= ?"
            " ORDER BY next_due_at ASC", (now,)).fetchall()
    finally:
        conn.close()
    for row in rows:
        try:
            _photo_timer_step(dict(row), now)
        except Exception as e:      # noqa: BLE001 - 一条坏配置不能拖死整轮
            print(f"[sensor-server] photo timer {row['device_id']} skipped: {e}")


def _photo_timer_loop():
    """常驻调度：每 TIMER_TICK_S 秒扫一次到点的定时器。

    与 _photo_cleanup_loop 一样是 daemon：进程退出即结束，没有优雅停机负担。
    没有在跑的定时器时，这一轮就是一条带主键索引的 SELECT，开销可忽略。
    """
    while True:
        try:
            _photo_timer_tick()
        except Exception as e:      # noqa: BLE001 - 定时任务不能因一次失败死掉
            print(f"[sensor-server] photo timer loop: {e}")
        time.sleep(TIMER_TICK_S)


def _store_photo_row(data):
    """一个事务内写 photos 行 + 落盘 JPEG；带 request_id 时联动 camera 任务收尾。

    data 由 validate_photo_payload() 产出（含已读进内存的 jpeg 字节）。
    返回 (photo_id, idempotent)。幂等规则与 store_upload 一致：同一 request_id
    已入库时不再写第二行、第二个文件 —— 板端重试/重复点击不会产生重复照片。

    文件先写 xxx.jpg.part 再 os.replace() 原子改名：进程被杀/断电不会留下
    半张 JPEG 被当成完整照片。
    """
    request_id = data.get("request_id")
    msg_id = data.get("msg_id")
    conn = _connect()
    abs_path = None
    try:
        # 同 store_upload：把「查重 → 写行 → 落盘」放进同一把写锁，避免并发的
        # 同 request_id 上传各自通过 SELECT 后撞唯一索引（→ 500 + 可能多一张图）。
        conn.execute("BEGIN IMMEDIATE")
        # 同 store_upload：迟到照片到达前先把已过期任务判 timeout，再决定 late。
        _expire_stale_tasks(conn, data["device_id"])
        if request_id:
            row = conn.execute(
                "SELECT id FROM photos WHERE request_id=? AND purged_at IS NULL"
                " ORDER BY id LIMIT 1",
                (request_id,),
            ).fetchone()
            if row is not None:
                conn.rollback()      # 未写任何行，回滚只是保险
                return row["id"], True
        if msg_id:
            # 第 14 周：outbox 重试/补传按 (device_id, msg_id) 幂等，不重复落盘。
            row = conn.execute(
                "SELECT id FROM photos WHERE device_id=? AND msg_id=?"
                " ORDER BY id LIMIT 1",
                (data["device_id"], msg_id),
            ).fetchone()
            if row is not None:
                conn.rollback()
                return row["id"], True

        received_at = time.time()
        digest = hashlib.sha256(data["jpeg"]).hexdigest()
        # 来源与按张保留期都挂在任务上：上传只带 request_id，服务端回查即可，
        # 板端不需要理解「origin / retention_days」这些展示层概念。
        # 没有任务号 = 设备直传（调试上传），来源记为 device，保留期跟随全局策略。
        origin, retention_days = PHOTO_ORIGIN_DEVICE, None
        late = False
        if request_id:
            trow = conn.execute(
                "SELECT origin, retention_days, status FROM tasks WHERE request_id=?",
                (request_id,),
            ).fetchone()
            if trow is not None:
                origin = trow["origin"] or PHOTO_ORIGIN_WEB
                retention_days = trow["retention_days"]
                # 第 15 周：任务已是终态时照片仍入库作历史，标 late_for_task=1，
                # 不回改任务状态；回执顶层带 late:true。
                if trow["status"] in TASK_TERMINAL_STATES:
                    late = True
        expires_at = (received_at + float(retention_days) * 86400.0
                      if retention_days else None)
        cur = conn.execute(
            "INSERT INTO photos (device_id, request_id, msg_id, ts_ms, received_at,"
            " bytes, width, height, ip, path, note, origin, sha256, expires_at,"
            " late_for_task)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                data["device_id"],
                request_id,
                msg_id,
                data["ts_ms"],
                received_at,
                len(data["jpeg"]),
                data["width"],
                data["height"],
                data.get("ip"),
                "",                      # 真实路径依赖自增 id，写完文件再回填
                data.get("note"),
                origin,
                digest,
                expires_at,
                1 if late else 0,
            ),
        )
        photo_id = cur.lastrowid
        rel_path = _photo_rel_path(data["device_id"], photo_id)
        abs_path = os.path.join(PHOTO_DIR, rel_path)
        os.makedirs(os.path.dirname(abs_path), exist_ok=True)
        tmp_path = abs_path + ".part"
        with open(tmp_path, "wb") as fh:
            fh.write(data["jpeg"])
        os.replace(tmp_path, abs_path)
        conn.execute("UPDATE photos SET path=? WHERE id=?", (rel_path, photo_id))

        if request_id and not late:
            # 任务收尾与图片入库同一事务：要么都成功，要么都不写，
            # 不会出现「任务已完成但没有照片」或反之（与 store_upload 相同）。
            conn.execute(
                "UPDATE tasks SET status='completed', completed_at=?, error=NULL"
                " WHERE request_id=?"
                " AND status NOT IN ('completed','failed','timeout','cancelled')",
                (received_at, request_id),
            )
        # 第 7 周：先把 photo_id 写进 capture_sessions，再 commit；
        # 这样随后 store_photo() 里的视觉推理 mark_quality() 才能按 photo_id 找到会话。
        clock_synced = bool(data["ts_ms"] and data["ts_ms"] >= EPOCH_SANE_MS)
        capture_svc.mark_photo_uploaded(
            conn, None if late else request_id, data["device_id"], photo_id,
            data["ts_ms"], clock_synced, now=received_at, ip=data.get("ip"))
        conn.commit()
        return photo_id, False
    except sqlite3.IntegrityError:
        # 并发同 request_id（见 store_upload 同名分支）：唯一索引拒绝时文件可能已经
        # 写进磁盘，先清掉临时/正式文件，再按幂等契约回已存在的那一行。
        conn.rollback()
        if abs_path:
            for path in (abs_path, abs_path + ".part"):
                try:
                    if os.path.exists(path):
                        os.remove(path)
                except OSError:
                    pass          # 清理失败不应掩盖原始错误
        if request_id:
            row = conn.execute(
                "SELECT id FROM photos WHERE request_id=? AND purged_at IS NULL"
                " ORDER BY id LIMIT 1",
                (request_id,),
            ).fetchone()
            if row is not None:
                return row["id"], True
        if msg_id:
            row = conn.execute(
                "SELECT id FROM photos WHERE device_id=? AND msg_id=?"
                " ORDER BY id LIMIT 1",
                (data["device_id"], msg_id),
            ).fetchone()
            if row is not None:
                return row["id"], True
        raise
    except (sqlite3.Error, OSError):
        conn.rollback()
        if abs_path:
            for path in (abs_path, abs_path + ".part"):
                try:
                    if os.path.exists(path):
                        os.remove(path)
                except OSError:
                    pass          # 清理失败不应掩盖原始错误
        raise
    finally:
        conn.close()


def store_photo(data):
    """photos 入库 + 立刻跑一次视觉推理。

    推理失败**绝不影响照片入库**：训练好的模型、缺 onnxruntime、JPEG 解不开……
    这些都不该让一次成功的采集在服务端变成一个 500。失败只写进
    vision_results.error，页面照常显示"推理不可用"。

    幂等命中（同一 request_id 第二次上传）不重复推理：那张图上一轮已经算过了。
    """
    photo_id, idempotent = _store_photo_row(data)
    if not idempotent:
        try:
            analyze_photo(photo_id)
        except Exception as e:                      # noqa: BLE001
            print(f"[sensor-server] vision: photo {photo_id} 推理跳过: {e}")
    return photo_id, idempotent


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------
def _fmt_time(epoch_s):
    """epoch 秒 → 本地时间串；异常值（None / 0 / 超出平台范围）不抛异常。

    与 _fmt_epoch_ms() 同口径：格式化属于展示层，不该因为库里出现一个极端时间戳就
    让整个接口 500（Windows 上 datetime.fromtimestamp 对越界值是抛 OverflowError，
    而 _fmt_time 会被 health / tasks / events / photos 等所有读路径调用）。
    """
    if not epoch_s:
        return None
    try:
        return datetime.fromtimestamp(epoch_s).strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return str(epoch_s)


def _device_auth_ok(request):
    """设备侧接口的可选鉴权。

    Web 侧接口（创建/查询任务、/devices、/latest …）不做 Token 校验，与既有
    查询接口保持一致；只有板端调用的接口（upload / tasks/next / ack / fail）
    在 SENSOR_TOKEN 非空时才要求 Bearer Token。
    """
    if not SENSOR_TOKEN:
        return True
    got = request.headers.get("authorization", "")
    want = f"Bearer {SENSOR_TOKEN}"
    return hmac.compare_digest(got.encode("utf-8"), want.encode("utf-8"))


def _unauthorized():
    return JSONResponse(
        status_code=401,
        content={"code": "UNAUTHORIZED", "ok": False,
                 "error": "missing or invalid bearer token"},
    )


def _too_large(label, limit):
    """统一的 413：消息里带上上限，便于板端/脚本一眼定位（原来四个接口各写一套）。"""
    return JSONResponse(
        status_code=413,
        content={"code": "TOO_LARGE", "ok": False,
                 "error": f"{label} too large (max {limit} bytes)"},
    )


async def _read_body_limited(request, limit, label="request body"):
    """读请求体并强制上限，返回 (raw, error_response)，二者恰有一个为 None。

    两道闸：
      ① 先看 Content-Length —— 能在**不把 body 读进内存**的前提下拒掉超大请求；
      ② 读完再量一次，兜住没有 Content-Length 的 chunked 请求。
    旧写法是「先把整个 body 读进内存，再比较长度」：body 有 1 GB 时内存先就没了，
    长度检查根本没机会执行 —— 大小上限等于形同虚设。
    """
    declared = request.headers.get("content-length")
    if declared:
        try:
            if int(declared) > limit:
                return None, _too_large(label, limit)
        except (TypeError, ValueError):
            pass                      # 头不合法就当没给，靠第 ② 道闸兜住
    raw = await request.body()
    if len(raw) > limit:
        return None, _too_large(label, limit)
    return raw, None


async def _read_json_limited(request, limit=MAX_JSON_BODY_BYTES, label="request body"):
    """读 JSON 请求体并强制上限，返回 (payload, error_response)。

    要么给出 payload，要么给出 413/400 响应；调用方只判 error_response 是否为 None。
    """
    raw, too_large = await _read_body_limited(request, limit, label)
    if too_large is not None:
        return None, too_large
    try:
        return json.loads(raw.decode("utf-8")), None
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False,
                     "error": "request body must be valid JSON"},
        )


def _expire_stale_tasks(conn, device_id=None):
    """惰性超时判定：把过了 expires_at 且未终态的任务标记为 timeout。

    不引入后台定时线程——所有创建/查询/领取路径都先调用它，因此服务重启后
    任务状态同样自洽，且过期任务绝不会被 /api/v1/tasks/next 下发。
    """
    now = time.time()
    sql = ("UPDATE tasks SET status='timeout', completed_at=?,"
           " error=COALESCE(error, 'expired before device upload')"
           " WHERE status NOT IN ('completed','failed','timeout','cancelled') AND expires_at < ?")
    args = [now, now]
    if device_id:
        sql += " AND device_id = ?"
        args.append(device_id)
    expired = conn.execute(
        "SELECT request_id FROM tasks"
        " WHERE status NOT IN ('completed','failed','timeout','cancelled') AND expires_at < ?"
        + (" AND device_id=?" if device_id else ""),
        ([now] + ([device_id] if device_id else [])),
    ).fetchall()
    changed = conn.execute(sql, args).rowcount
    for row in expired:
        capture_svc.mark_timeout(conn, row["request_id"], now=now)
    return changed


def _expire_stale_events(conn, device_id=None):
    """闭环事件的惰性过期判定：pending/ack 超过 expires_at 即视为「无人处理」。

    与 _expire_stale_tasks 同一哲学——不引入后台线程，任何读事件的路径先调用，
    因此服务重启后状态自洽，且板端掉电/断网的事件不会永远挂在「待处理」。
    """
    now = time.time()
    sql = ("UPDATE events SET status='expired', closed_at=?,"
           " note=COALESCE(note, 'no response before ttl')"
           " WHERE status IN ('pending','ack') AND expires_at < ?")
    args = [now, now]
    if device_id:
        sql += " AND device_id = ?"
        args.append(device_id)
    return conn.execute(sql, args).rowcount


def _event_late_flag(device_ts_ms, created_at):
    """板端触发时刻可信且补传到达时已超过事件 TTL → 记 late_for_task。"""
    bf = _backfill_meta(device_ts_ms, created_at)
    return bool(bf["backfilled"] and bf["origin_at"] is not None
                and bf["origin_at"] + EVENT_DEFAULT_TTL_S < created_at)


def _event_view(row):
    """events 行 → 对外结构（附中文状态、剩余 TTL 与各时刻字符串）。"""
    ev = dict(row)
    ev["status_cn"] = EVENT_STATUS_CN.get(ev["status"],
                                          ev["status"])
    ev["terminal"] = ev["status"] in EVENT_TERMINAL_STATES
    ev["needs_attention"] = ev["status"] == EVENT_STATUS_PENDING
    for key in ("created_at", "responded_at", "closed_at", "expires_at"):
        ev[f"{key}_str"] = _fmt_time(ev.get(key))
    ev["ttl_left_s"] = round(ev["expires_at"] - time.time(), 1)
    # 第 14/15 周：事件也带统一补传元数据（原触发时刻 device_ts_ms vs 接收 created_at）。
    # late_for_task：补传到达时原触发时刻已超过事件有效期（TTL），只作历史提醒。
    ev.update(_backfill_meta(
        ev.get("device_ts_ms"), ev.get("created_at"),
        late_for_task=_event_late_flag(ev.get("device_ts_ms"), ev.get("created_at"))))
    # 第 9 周：视觉询问与板端按键事件共用这张表，页面靠这两个字段区分话术与按钮
    ev["kind_cn"] = EVENT_KIND_CN.get(ev.get("kind"), ev.get("kind"))
    ev["is_vision"] = str(ev.get("kind") or "").startswith(VISION_INQUIRY_PREFIX)
    ev["photo_url"] = (f"/api/v1/photos/{ev['photo_id']}"
                       if ev.get("photo_id") else None)
    return ev


def validate_event_trigger(payload):
    """校验板端触发请求，返回 (ok, data|error)。

    与 validate_payload 风格一致：字段缺失/类型错误都给出可读原因，
    便于板端只写串口日志也能定位。
    """
    if not isinstance(payload, dict):
        return False, "payload must be a JSON object"

    device_id = payload.get("device_id")
    if not isinstance(device_id, str) or not device_id.strip():
        return False, "missing or empty 'device_id'"
    device_id = device_id.strip()
    if len(device_id) > MAX_DEVICE_ID_LEN:
        return False, f"'device_id' too long (max {MAX_DEVICE_ID_LEN})"
    if not _device_id_ok(device_id):
        return False, ("invalid 'device_id' (only letters, digits, '.', '-' and '_'"
                       " are accepted)")

    source = payload.get("source")
    if not isinstance(source, str) or not source.strip():
        return False, "missing or empty 'source'"
    source = source.strip()[:MAX_SOURCE_LEN]

    kind = payload.get("kind", EVENT_DEFAULT_KIND)
    if not isinstance(kind, str) or not kind.strip():
        kind = EVENT_DEFAULT_KIND
    kind = kind.strip()[:EVENT_MAX_KIND_LEN]

    # request_id 由**板端生成**（板端先本地亮灯、再上报，不能等服务端发号）：
    # 这样即使 HTTP 失败重试，同一次按键也只会产生一条事件（主键幂等）。
    request_id = payload.get("request_id")
    if not isinstance(request_id, str) or not REQUEST_ID_RE.match(request_id.strip()):
        return False, "invalid or missing 'request_id' (expect 6-64 chars of [A-Za-z0-9_-])"
    request_id = request_id.strip()

    device_ts_ms = payload.get("ts_ms")
    if device_ts_ms is not None:
        if not isinstance(device_ts_ms, int) and not (
            isinstance(device_ts_ms, float) and device_ts_ms.is_integer()
        ):
            return False, "'ts_ms' must be an integer epoch millisecond"
        device_ts_ms = int(device_ts_ms)

    note = payload.get("note")
    if note is not None and not isinstance(note, str):
        return False, "'note' must be a string"
    if isinstance(note, str):
        note = note.strip()[:EVENT_MAX_NOTE_LEN] or None

    return True, {
        "request_id": request_id,
        "device_id": device_id,
        "source": source,
        "kind": kind,
        "device_ts_ms": device_ts_ms,
        "note": note,
    }


def validate_observation(payload):
    """校验板端观测上报（第 10 周），返回 (ok, data|error)。

    ok 只接受布尔或 0/1：板端 cJSON 里写的是 true/false，脚本里常写 1/0，
    两种都收；但 "false" 这种字符串必须拒掉 —— 它在 Python 里是真值，
    会把一次失败观测静默记成成功，正好是四态模型最怕的假阳性。
    """
    if not isinstance(payload, dict):
        return False, "payload must be a JSON object"

    device_id = payload.get("device_id")
    if not isinstance(device_id, str) or not device_id.strip():
        return False, "missing or empty 'device_id'"
    device_id = device_id.strip()
    if len(device_id) > MAX_DEVICE_ID_LEN:
        return False, f"'device_id' too long (max {MAX_DEVICE_ID_LEN})"
    if not _device_id_ok(device_id):
        return False, ("invalid 'device_id' (only letters, digits, '.', '-' and '_'"
                       " are accepted)")

    source = payload.get("source")
    if not isinstance(source, str) or not source.strip():
        return False, "missing or empty 'source'"
    source = source.strip().lower()
    if source not in OBS_SOURCES:
        return False, (f"unknown 'source' {source!r} "
                       f"(expect one of {', '.join(OBS_SOURCES)})")

    # outcome 是「失败」与「无解」的唯一区分点（第 13 周）。缺省由 ok 推导，
    # 这样老固件、老脚本一行不改也能继续工作 —— 新语义只在需要时才显式给。
    raw_outcome = payload.get("outcome")
    outcome = None
    if raw_outcome is not None:
        if not isinstance(raw_outcome, str):
            return False, "'outcome' must be a string"
        outcome = raw_outcome.strip().lower()
        if outcome not in OBS_OUTCOMES:
            return False, (f"unknown 'outcome' {outcome!r} "
                           f"(expect one of {', '.join(OBS_OUTCOMES)})")

    raw_ok = payload.get("ok")
    if raw_ok is None and outcome in ("fail", "no_fix"):
        # 只写 outcome 时 ok 隐含为 0：板端脚本不必同时写两个相关字段。
        ok = False
    elif isinstance(raw_ok, bool):
        ok = raw_ok
    elif isinstance(raw_ok, int) and raw_ok in (0, 1):
        ok = bool(raw_ok)
    else:
        return False, "'ok' must be a boolean or 0/1"

    if outcome is None:
        outcome = "ok" if ok else "fail"
    elif ok != (outcome == "ok"):
        # ok=true + outcome=no_fix、ok=false + outcome=ok 都自相矛盾：直接拒掉，
        # 不让一句口误在库里留下一个永远解释不通的状态。
        return False, (f"'ok'={str(ok).lower()} contradicts 'outcome'={outcome!r}")

    detail = payload.get("detail")
    if detail is not None and not isinstance(detail, str):
        return False, "'detail' must be a string"
    if isinstance(detail, str):
        detail = detail.strip()[:OBS_MAX_DETAIL_LEN] or None

    # metrics 是可选的结构化度量（rssi_dbm / ip / epoch_ms / whoami）。
    # 只接受 JSON 对象并重新序列化：既卡住长度，也保证库里存的一定是合法 JSON，
    # 读路径 json.loads 不必再防一手板端塞进来的字符串。
    metrics = payload.get("metrics")
    metrics_json = None
    if metrics is not None:
        if not isinstance(metrics, dict):
            return False, "'metrics' must be a JSON object"
        metrics_json = json.dumps(metrics, ensure_ascii=False, sort_keys=True)
        if len(metrics_json) > OBS_MAX_METRICS_LEN:
            return False, f"'metrics' too long (max {OBS_MAX_METRICS_LEN} chars)"

    ts_ms = payload.get("ts_ms")
    if ts_ms is not None:
        if not isinstance(ts_ms, int) and not (
            isinstance(ts_ms, float) and ts_ms.is_integer()
        ):
            return False, "'ts_ms' must be an integer epoch millisecond"
        ts_ms = int(ts_ms)

    mid_ok, msg_id = _parse_msg_id(payload.get("msg_id"))
    if not mid_ok:
        return False, msg_id

    return True, {
        "device_id": device_id,
        "source": source,
        "ok": ok,
        "outcome": outcome,
        "detail": detail,
        "metrics": metrics_json,
        "ts_ms": ts_ms,
        "msg_id": msg_id,
    }


def validate_sync_report(payload):
    """校验板端同步报告（第 14 周），返回 (ok, data|error)。

    计数列都允许缺省（None）：老固件/半升级的板端只报 event 也能收；
    给了就必须是非负整数 —— 负的 pending/dropped 会让页面画出负条。
    """
    if not isinstance(payload, dict):
        return False, "payload must be a JSON object"

    device_id = payload.get("device_id")
    if not isinstance(device_id, str) or not device_id.strip():
        return False, "missing or empty 'device_id'"
    device_id = device_id.strip()
    if len(device_id) > MAX_DEVICE_ID_LEN:
        return False, f"'device_id' too long (max {MAX_DEVICE_ID_LEN})"
    if not _device_id_ok(device_id):
        return False, ("invalid 'device_id' (only letters, digits, '.', '-' and '_'"
                       " are accepted)")

    event = payload.get("event")
    if not isinstance(event, str) or not SYNC_REPORT_EVENT_RE.match(event.strip()):
        return False, "invalid or missing 'event' (expect 1-32 chars of [a-z0-9_])"
    event = event.strip()

    link_state = payload.get("link_state")
    if link_state is not None:
        if not isinstance(link_state, str) or link_state.strip() not in ("online", "offline"):
            return False, "invalid 'link_state' (expect 'online' or 'offline')"
        link_state = link_state.strip()

    counts = {}
    for name in ("pending", "flushed", "dropped", "rejected",
                 "queue_limit", "bytes_used", "oldest_ts_ms", "newest_ts_ms"):
        raw = payload.get(name)
        if raw is None or raw == "":
            counts[name] = None
            continue
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
            return False, f"invalid '{name}' (expect a non-negative integer)"
        counts[name] = raw

    detail = payload.get("detail")
    if detail is not None and not isinstance(detail, str):
        return False, "'detail' must be a string"
    if isinstance(detail, str):
        detail = detail.strip()[:SYNC_MAX_DETAIL_LEN] or None

    ts_ms = payload.get("ts_ms")
    if ts_ms is not None:
        if not isinstance(ts_ms, int) and not (
            isinstance(ts_ms, float) and ts_ms.is_integer()
        ):
            return False, "'ts_ms' must be an integer epoch millisecond"
        ts_ms = int(ts_ms)

    ok, msg_id = _parse_msg_id(payload.get("msg_id"))
    if not ok:
        return False, msg_id
    # 同一 msg_id 可能同时用来标记「outbox 非周期消息」；sync/report 的幂等
    # 只按 sync_reports 自己那张表的一对 (device_id, msg_id) 判断，不跨表。

    # 第 15 周：板端待发队列是否可用（存储挂载失败时不可用）与固件版本自报。
    spool_available = payload.get("spool_available")
    if spool_available is not None:
        if isinstance(spool_available, bool):
            spool_available = 1 if spool_available else 0
        elif not (isinstance(spool_available, int) and spool_available in (0, 1)):
            return False, "invalid 'spool_available' (expect a boolean or 0/1)"
    fw_fields = {}
    for name in ("fw_version", "fw_build"):
        raw = payload.get(name)
        if raw is None or raw == "":
            fw_fields[name] = None
            continue
        if not isinstance(raw, str):
            return False, f"'{name}' must be a string"
        fw_fields[name] = raw.strip()[:64] or None

    return True, {
        "device_id": device_id,
        "event": event,
        "link_state": link_state,
        "pending": counts["pending"],
        "flushed": counts["flushed"],
        "dropped": counts["dropped"],
        "rejected": counts["rejected"],
        "queue_limit": counts["queue_limit"],
        "bytes_used": counts["bytes_used"],
        "oldest_ts_ms": counts["oldest_ts_ms"],
        "newest_ts_ms": counts["newest_ts_ms"],
        "detail": detail,
        "ts_ms": ts_ms,
        "msg_id": msg_id,
        "spool_available": spool_available,
        "fw_version": fw_fields["fw_version"],
        "fw_build": fw_fields["fw_build"],
    }


def _whole_or_none(value):
    """REAL 列里存的整天数：对外把 1.0 收成 1，避免前端显示「1.0 天」。

    只用于展示字段；写入时仍按 REAL 存（老库的列类型不能改，改列要重建表）。
    """
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return value


def _task_link_view(conn, device_id, now=None):
    """当前链路判定的统一入口；只做取证，不改变任务状态。"""
    now = time.time() if now is None else now
    active = _sync_active_injection(conn, device_id, now)
    return _sync_link_view(conn, device_id, now, active)


def _task_dispatch_view(task, link=None):
    """任务下发相关证据：创建时快照 + 当前链路 + 是否从未下发。

    没有现场证据时保持未知/None，不把「没消息」当成离线或在线。
    """
    submit_at = task.get("submit_link_at")
    current = None
    if link is not None:
        current = {
            "state": link.get("state"),
            "state_cn": link.get("state_cn"),
            "source": link.get("source"),
            "source_cn": link.get("source_cn"),
            "basis": link.get("basis"),
            "window_s": link.get("window_s"),
            "last_evidence_age_s": link.get("last_evidence_age_s"),
        }
    never_dispatched = task.get("dispatched_at") is None
    return {
        "submit_link": {
            "state": task.get("submit_link_state"),
            "source": task.get("submit_link_source"),
            "at": submit_at,
            "at_str": _fmt_time(submit_at),
        },
        "current_link": current,
        "never_dispatched": never_dispatched,
        "expired_without_dispatch": (
            task.get("status") == "timeout" and never_dispatched),
    }


def _task_view(row, link=None):
    """tasks 行 → 对外结构（附中文状态与剩余有效期，便于 Web 直接展示）。"""
    task = dict(row)
    task["status_cn"] = TASK_STATUS_CN.get(task["status"], task["status"])
    task["terminal"] = task["status"] in TASK_TERMINAL_STATES
    # 老库/老客户端没有 kind 列时按 capture 处理，保持向前兼容
    if not task.get("kind"):
        task["kind"] = TASK_KIND_CAPTURE
    task["kind_cn"] = TASK_KIND_CN.get(task["kind"], task["kind"])
    task["is_control"] = task["kind"] in TASK_CONTROL_KINDS
    # 第 13 周：拍照任务的快门来源与按张保留期（历史行没有，保持 None）
    task["origin"] = task.get("origin")
    task["origin_cn"] = (PHOTO_ORIGIN_CN.get(task["origin"], task["origin"])
                         if task.get("origin") else None)
    task["retention_days"] = _whole_or_none(task.get("retention_days"))
    for key in ("created_at", "dispatched_at", "acked_at", "completed_at", "expires_at"):
        task[f"{key}_str"] = _fmt_time(task.get(key))
    task["expires_in_s"] = round(task["expires_at"] - time.time(), 1)
    task["dispatch"] = _task_dispatch_view(task, link)
    return task


def _lazy_reset_control(conn):
    """到点的暂停状态惰性归零（自动恢复），返回归零行数。

    与 _expire_stale_tasks 同一哲学：不引入后台线程，任何读控制状态的路径先调用，
    所以服务重启/长时间没人访问之后状态依然自洽。request_id 保留，便于追溯
    「上一次是哪条任务把它暂停/恢复的」。
    """
    now = time.time()
    return conn.execute(
        "UPDATE device_control SET periodic_paused=0, paused_until=NULL, updated_at=?"
        " WHERE periodic_paused=1 AND paused_until IS NOT NULL AND paused_until <= ?",
        (now, now),
    ).rowcount


def _control_view(conn, device_id, source):
    """device_control 行 → 对外结构（paused_until 到点则先惰性归零）。"""
    _lazy_reset_control(conn)
    row = conn.execute(
        "SELECT * FROM device_control WHERE device_id=? AND source=?",
        (device_id, source),
    ).fetchone()
    now = time.time()
    if row is None:
        return {
            "device_id": device_id,
            "source": source,
            "periodic_paused": False,
            "paused_until": None,
            "paused_until_str": None,
            "remaining_s": None,
            "request_id": None,
            "updated_at": None,
            "updated_at_str": None,
        }
    ctrl = dict(row)
    paused = bool(ctrl["periodic_paused"])
    remaining = None
    if paused and ctrl["paused_until"] is not None:
        remaining = round(max(0.0, ctrl["paused_until"] - now), 1)
    return {
        "device_id": ctrl["device_id"],
        "source": ctrl["source"],
        "periodic_paused": paused,
        "paused_until": ctrl["paused_until"],
        "paused_until_str": _fmt_time(ctrl["paused_until"]),
        "remaining_s": remaining,
        "request_id": ctrl["request_id"],
        "updated_at": ctrl["updated_at"],
        "updated_at_str": _fmt_time(ctrl["updated_at"]),
    }


def _paused_devices(conn):
    """当前处于暂停中的 device_id 集合（先惰性归零），供 /api/v1/devices 标注。"""
    _lazy_reset_control(conn)
    rows = conn.execute(
        "SELECT DISTINCT device_id FROM device_control WHERE periodic_paused=1"
    ).fetchall()
    return {r["device_id"] for r in rows}


def _check_task_match(request_id, data):
    """校验带 request_id 的上传是否属于该任务；不匹配则把任务置为 failed。

    返回 None 表示校验通过；否则返回应当发给板端的错误响应（4xx → 板端不重试）。
    """
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM tasks WHERE request_id=?", (request_id,)
        ).fetchone()
        if row is None:
            conn.rollback()
            return JSONResponse(
                status_code=404,
                content={"code": "TASK_NOT_FOUND", "ok": False,
                         "error": f"unknown request_id: {request_id}"},
            )
        task = dict(row)
        # 第 15 周：终态任务（timeout/cancelled/failed）的迟到上传不再 409 拒绝，
        # 照常校验归属后由 store_upload 作为历史数据入库并标 late_for_task=1，
        # 但不回改任务状态。
        # 控制任务（pause/resume）不产生观测数据，因此永远不应该收到带它 request_id
        # 的上传。板端若真这么干了，属于板端 bug，直接拒绝且不动任务状态。
        if task.get("kind") in TASK_CONTROL_KINDS:
            conn.rollback()
            return JSONResponse(
                status_code=409,
                content={"code": "WRONG_KIND", "ok": False,
                         "error": (f"request_id {request_id} belongs to a "
                                   f"'{task['kind']}' control task"
                                   " which never carries samples"),
                         "request_id": request_id},
            )
        problems = []
        if task["device_id"] != data["device_id"]:
            problems.append(
                f"device_id mismatch (task={task['device_id']}, upload={data['device_id']})"
            )
        if task["source"] != data["source"]:
            problems.append(
                f"source mismatch (task={task['source']}, upload={data['source']})"
            )
        if task["unit"] != data["unit"]:
            problems.append(
                f"unit mismatch (task={task['unit']}, upload={data['unit']})"
            )
        if len(data["samples"]) < task["sample_count"]:
            problems.append(
                f"sample_count too small ({len(data['samples'])} < {task['sample_count']})"
            )
        # 新鲜度（防回放）只在板端时钟可信时才有意义，判据见 EPOCH_SANE_MS 注释：
        # SNTP 没成功的板子 ts_ms 只是开机毫秒数，与 created_at 相比恒为「陈旧」，
        # 那样会把「该现场根本没网对时」错报成「板端上传了旧数据」，任务被置 failed
        # 且板端收到 4xx 不再重试 —— 按需采集在现场彻底不可用。
        if data["ts_ms"] >= EPOCH_SANE_MS:
            if data["ts_ms"] < int(task["created_at"] * 1000) - 5000:
                problems.append("ts_ms is older than the task creation time")
        else:
            print(f"[sensor-server] request_id={request_id}: ts_ms={data['ts_ms']} 低于"
                  f" {EPOCH_SANE_MS}，判定板端时钟未同步 -> 跳过新鲜度检查")
        if problems:
            message = "; ".join(problems)
            now = time.time()
            conn.execute(
                "UPDATE tasks SET status='failed', completed_at=?, error=?"
                " WHERE request_id=? AND status NOT IN ('completed','failed','timeout','cancelled')",
                (now, message, request_id),
            )
            capture_svc.mark_failed(conn, request_id, message, now)
            conn.commit()
            return JSONResponse(
                status_code=400,
                content={"code": "INVALID", "ok": False, "error": message,
                         "request_id": request_id},
            )
        conn.commit()
        return None
    finally:
        conn.close()


def _check_photo_task_match(request_id, data):
    """校验带 request_id 的照片是否属于该 camera 任务；不匹配则把任务置 failed。

    返回 None 表示校验通过；否则返回应当发给板端的错误响应（4xx → 板端不重试）。
    与 _check_task_match 的区别：只认 kind='camera'（采集任务必须靠样本收尾，
    照片不能替它收尾，否则会出现「任务完成但一个样本都没有」的假完成），
    并且不校验样本数/单位，只看 device_id 归属。
    """
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM tasks WHERE request_id=?", (request_id,)
        ).fetchone()
        if row is None:
            conn.rollback()
            return JSONResponse(
                status_code=404,
                content={"code": "TASK_NOT_FOUND", "ok": False,
                         "error": f"unknown request_id: {request_id}"},
            )
        task = dict(row)
        kind = task.get("kind") or TASK_KIND_CAPTURE
        # 第 15 周：已取消/已超时任务的迟到照片照常校验归属后作为历史入库
        # （late_for_task=1），不再 409 拒绝，也不改任务状态。
        if kind != TASK_KIND_CAMERA:
            conn.rollback()
            return JSONResponse(
                status_code=409,
                content={"code": "WRONG_KIND", "ok": False,
                         "error": (f"request_id {request_id} belongs to a '{kind}'"
                                   " task, not a 'camera' task"),
                         "request_id": request_id},
            )
        problems = []
        if task["device_id"] != data["device_id"]:
            problems.append(
                f"device_id mismatch (task={task['device_id']},"
                f" photo={data['device_id']})"
            )
        if problems:
            message = "; ".join(problems)
            now = time.time()
            conn.execute(
                "UPDATE tasks SET status='failed', completed_at=?, error=?"
                " WHERE request_id=? AND status NOT IN ('completed','failed','timeout','cancelled')",
                (now, message, request_id),
            )
            capture_svc.mark_failed(conn, request_id, message, now)
            conn.commit()
            return JSONResponse(
                status_code=400,
                content={"code": "INVALID", "ok": False, "error": message,
                         "request_id": request_id},
            )
        conn.commit()
        return None
    finally:
        conn.close()


@app.post("/api/v1/upload")
async def upload(request: Request):
    """接收开发板上传的传感数据批次（periodic 周期上报 / manual 按需采集）。"""
    # 可选鉴权：仅当服务端设置了 SENSOR_TOKEN 时校验（恒定时比较，避免时序侧信道）
    if not _device_auth_ok(request):
        return _unauthorized()

    # 上限校验必须在读内存之前：旧顺序是「先整包读进来，再比长度」，
    # body 有 1 GB 时内存先就没了，长度检查根本执行不到（见 _read_body_limited）。
    raw, too_large = await _read_body_limited(request, MAX_BODY_BYTES)
    if too_large is not None:
        return too_large
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JSONResponse(
            status_code=400,
            content={"code": "BAD_JSON", "ok": False,
                     "error": "request body must be valid UTF-8 JSON"},
        )

    ip = request.client.host if request.client else None
    ok, result = validate_payload(payload)
    if not ok:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False, "error": result},
        )

    request_id = result.get("request_id")
    gate = await run_in_threadpool(_sync_gate, result["device_id"])
    if gate is not None:
        return gate
    if request_id:
        # 带任务号的上传先校验归属；不匹配则把任务置 failed 并返回 4xx（板端不重试）
        mismatch = await run_in_threadpool(_check_task_match, request_id, result)
        if mismatch is not None:
            return mismatch

    # 板端时钟是否可信（见 EPOCH_SANE_MS 注释）：未同步时 ts_ms 只是开机毫秒数。
    # 回给调用方，Web 页面就能提示「板端未对时」，而不是让波形时间轴默默错到 1970。
    clock_synced = result["ts_ms"] >= EPOCH_SANE_MS

    try:
        # store_upload 是同步 sqlite 写（1 条 INSERT + N 条 executemany），直接在
        # async 处理器里调用会阻塞事件循环：板端上传与 Web 轮询会互相拖慢。
        # 丢到线程池，事件循环继续服务其他请求（sqlite 连接本身每请求独立，线程安全）。
        upload_id, idempotent = await run_in_threadpool(store_upload, result, ip)
    except sqlite3.Error as e:
        return JSONResponse(
            status_code=500,
            content={"code": "DB_ERROR", "ok": False,
                     "error": f"store failed: {e}"},
        )
    conn = _connect()
    try:
        lrow = conn.execute(
            "SELECT late_for_task FROM uploads WHERE id=?", (upload_id,)
        ).fetchone()
    finally:
        conn.close()
    late = bool(lrow["late_for_task"]) if lrow is not None else False
    # 同一 request_id / msg_id 重复上传 → 200 + idempotent=True（没有重复写样本）
    return JSONResponse(
        status_code=200 if idempotent else 201,
        content={
            "code": "OK",
            "ok": True,
            "upload_id": upload_id,
            "device_id": result["device_id"],
            "sample_count": len(result["samples"]),
            "unit": result["unit"],
            "ts_ms": result["ts_ms"],
            "request_id": request_id,
            "msg_id": result.get("msg_id"),
            "trigger": result["trigger"],
            "idempotent": idempotent,
            "clock_synced": clock_synced,
            "late": late,
        },
    )


# ---------------------------------------------------------------------------
# 实时拍照路由（POST 上传 / 列表 / 取图 / 删除）
#
# 板端 = GET /api/v1/tasks/next 领到 kind=camera 任务后拍一帧 JPEG，
# 再 POST /api/v1/photos?device_id=…&request_id=… 上传；服务端在同一事务里
# 落盘 + 入库 + 把任务置 completed（幂等：同一 request_id 重复上传不重复存）。
# 注意：/api/v1/photos/{photo_id} 与 /api/v1/tasks/{request_id} 不同前缀，
# 无路由顺序问题。
# ---------------------------------------------------------------------------
@app.post("/api/v1/photos")
async def upload_photo(request: Request):
    """接收板端拍摄的一帧 JPEG（body 即图片字节，Content-Type: image/jpeg）。

    查询参数：device_id(必填) · request_id(camera 任务号, 可选) ·
    ts_ms(板端拍摄时刻 epoch ms) · w / h(尺寸) · note(备注)。
    """
    if not _device_auth_ok(request):
        return _unauthorized()

    # 同上：先用 Content-Length 挡掉超大 body 再读（见 _read_body_limited）
    raw, too_large = await _read_body_limited(request, MAX_PHOTO_BYTES, "photo")
    if too_large is not None:
        return too_large

    qp = request.query_params
    params = {
        "device_id": qp.get("device_id"),
        "request_id": qp.get("request_id"),
        "msg_id": qp.get("msg_id"),
        "ts_ms": qp.get("ts_ms"),
        "width": qp.get("w"),
        "height": qp.get("h"),
        "note": qp.get("note"),
        "jpeg": raw,
        "ip": request.client.host if request.client else None,
    }
    ok, result = validate_photo_payload(params)
    if not ok:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False, "error": result},
        )

    request_id = result.get("request_id")
    gate = await run_in_threadpool(_sync_gate, result["device_id"])
    if gate is not None:
        return gate
    if request_id:
        # 带任务号的照片先校验归属；不匹配则把任务置 failed 并返回 4xx（板端不重试）
        mismatch = await run_in_threadpool(_check_photo_task_match, request_id, result)
        if mismatch is not None:
            return mismatch

    try:
        # 同 /api/v1/upload：store_photo 内是同步的「写库 + 落盘 JPEG」，放到线程池
        # 执行，避免一次拍照上传把事件循环（以及直播取帧）卡住。
        photo_id, idempotent = await run_in_threadpool(store_photo, result)
    except (sqlite3.Error, OSError) as e:
        return JSONResponse(
            status_code=500,
            content={"code": "STORE_ERROR", "ok": False,
                     "error": f"store photo failed: {e}"},
        )

    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM photos WHERE id=?", (photo_id,)).fetchone()
    finally:
        conn.close()

    clock_synced = bool(result["ts_ms"] and result["ts_ms"] >= EPOCH_SANE_MS)
    late = bool(row["late_for_task"]) if row is not None and "late_for_task" in row.keys() else False
    # 第 7 周：照片收口同时更新采集会话（权限/时间/板端拍摄时刻），并幂等处理重放。
    # 第 15 周：迟到照片已在 store_photo 里按历史留档处理，这里不能再拿它的
    # request_id 去补一条「completed」采集会话，否则取消/超时任务在审计里会假完成。
    conn = _connect()
    try:
        capture_svc.mark_photo_uploaded(
            conn, None if late else request_id, result["device_id"], photo_id,
            result["ts_ms"], clock_synced, ip=result.get("ip"))
        conn.commit()
    finally:
        conn.close()

    # 隐私保留：板端只要还在上传，就顺带把超期照片清掉（不必等有人打开页面）。
    # 放在线程池里跑：删库 + 删文件都是同步 IO，不能占用事件循环。
    await run_in_threadpool(cleanup_expired_photos)
    return JSONResponse(
        status_code=200 if idempotent else 201,
        content={
            "code": "OK",
            "ok": True,
            "photo_id": photo_id,
            # 板端时钟是否可信（见 EPOCH_SANE_MS）：未同步时 ts_ms 只是开机毫秒数；
            # 没带 ts_ms（None）也按「不可信」处理，页面据此提示「板端未对时」。
            "clock_synced": clock_synced,
            "device_id": result["device_id"],
            "request_id": request_id,
            "msg_id": result.get("msg_id"),
            # 顶层 bytes 取**库里那一行**的值，而不是本次请求体的长度：幂等重放时
            # 板端若重传了长度不同的字节，store_photo 会忽略新字节、只回老 photo_id，
            # 此时用 len(result["jpeg"]) 会让顶层 bytes / photo.bytes 互相矛盾。
            "bytes": row["bytes"] if row else len(result["jpeg"]),
            "idempotent": idempotent,
            "late": late,
            "photo": _photo_view(row),
        },
    )


@app.get("/api/v1/photos")
def list_photos(request: Request):
    """照片列表（新的在前）。

    ?device_id=（可选，按设备过滤）· ?limit=（可选，默认 20，范围 1-200）
    · ?offset=（可选，默认 0，>=0，用于向前翻页）
    返回 photos 元数据数组（含 url，Web 画廊直接用它做 <img src>）；
    has_more 表示 offset 之后是否还有更早的行（含已清理墓碑）。
    """
    qp = request.query_params
    device_id = (qp.get("device_id") or "").strip()
    raw_limit = qp.get("limit")
    try:
        limit = int(raw_limit) if raw_limit not in (None, "") else PHOTO_DEFAULT_LIMIT
    except (TypeError, ValueError):
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False, "error": "invalid 'limit'"},
        )
    if limit < 1 or limit > PHOTO_MAX_LIMIT:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False,
                     "error": f"invalid 'limit' (expect 1-{PHOTO_MAX_LIMIT})"},
        )
    raw_offset = qp.get("offset")
    try:
        offset = int(raw_offset) if raw_offset not in (None, "") else 0
    except (TypeError, ValueError):
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False, "error": "invalid 'offset'"},
        )
    if offset < 0:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False,
                     "error": "invalid 'offset' (expect >= 0)"},
        )

    conn = _connect()
    try:
        # 先做惰性清理，再统计：否则 total 会把刚过期、马上要失效的照片算进去
        # （与 tasks/events 的 health 口径问题同源）。
        _expire_stale_photos(conn)
        conn.commit()
        dev_where, dev_args = "", []
        if device_id:
            dev_where, dev_args = " WHERE device_id=?", [device_id]
        # total 只数有效照片；失效墓碑单独计数，列表里仍返回供页面显示历史
        total = conn.execute(
            "SELECT COUNT(*) FROM photos WHERE purged_at IS NULL"
            + (" AND device_id=?" if device_id else ""), dev_args
        ).fetchone()[0]
        purged_total = conn.execute(
            "SELECT COUNT(*) FROM photos WHERE purged_at IS NOT NULL"
            + (" AND device_id=?" if device_id else ""), dev_args
        ).fetchone()[0]
        rows = conn.execute(
            "SELECT * FROM photos" + dev_where + " ORDER BY id DESC LIMIT ? OFFSET ?",
            dev_args + [limit, offset],
        ).fetchall()
        caps = capture_svc.sessions_by_photo_ids(
            conn, [r["id"] for r in rows])
    finally:
        conn.close()
    return JSONResponse(
        status_code=200,
        content={"code": "OK", "ok": True, "count": len(rows), "total": total,
                 "purged_total": purged_total,
                 "offset": offset,
                 "has_more": offset + len(rows) < total + purged_total,
                 "device_id": device_id or None,
                 "retention": photo_retention_policy(),
                 "photos": [_photo_view(r, caps.get(int(r["id"]))) for r in rows]},
    )


@app.post("/api/v1/photos/cleanup")
async def cleanup_photos():
    """手动触发一次保留期清理（隐私：超期照片删 JPEG，库行转失效墓碑留历史）。

    日常不需要调用：列表 / 取图 / health / 上传都会惰性清理一次，另有常驻
    定时线程。这个入口用于演示、验收和「想立刻清干净」的场景。
    墓碑行要彻底抹掉走 DELETE /api/v1/photos/{id}。
    """
    deleted, files_deleted = await run_in_threadpool(cleanup_expired_photos)
    return JSONResponse(
        status_code=200,
        content={
            "code": "OK",
            "ok": True,
            "deleted": deleted,
            "files_deleted": files_deleted,
            "retention": photo_retention_policy(),
            "cleanup": dict(_photo_cleanup_state),
        },
    )


@app.get("/api/v1/photos/deletions")
def list_photo_deletions(request: Request):
    """照片去向台账（只读，新的在前）：一行 = 一次「照片从画廊消失」。

    ?device_id= · ?photo_id=（原照片号）· ?reason=manual|retention · ?limit=（默认 50，1-200）

    ⚠ 这个路由必须声明在 /api/v1/photos/{photo_id} **之前**：FastAPI 按注册顺序
    匹配，"deletions" 会先被 {photo_id} 吃掉（然后因白名单不匹配变成 404）。
    """
    qp = request.query_params
    device_id = (qp.get("device_id") or "").strip()
    raw_photo_id = (qp.get("photo_id") or "").strip()
    reason = (qp.get("reason") or "").strip()
    raw_limit = qp.get("limit")
    try:
        limit = int(raw_limit) if raw_limit not in (None, "") else 50
    except (TypeError, ValueError):
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False, "error": "invalid 'limit'"},
        )
    if limit < 1 or limit > PHOTO_MAX_LIMIT:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False,
                     "error": f"invalid 'limit' (expect 1-{PHOTO_MAX_LIMIT})"},
        )
    if reason and reason not in ("manual", "retention"):
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False,
                     "error": "invalid 'reason' (expect manual|retention)"},
        )
    if raw_photo_id and not PHOTO_ID_RE.match(raw_photo_id):
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False,
                     "error": f"invalid 'photo_id': {raw_photo_id}"},
        )

    where, args = [], []
    if device_id:
        where.append("device_id=?")
        args.append(device_id)
    if raw_photo_id:
        where.append("photo_id=?")
        args.append(int(raw_photo_id))
    if reason:
        where.append("reason=?")
        args.append(reason)
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""

    conn = _connect()
    try:
        total = conn.execute(
            "SELECT COUNT(*) FROM photo_deletions" + where_sql, args
        ).fetchone()[0]
        rows = conn.execute(
            "SELECT * FROM photo_deletions" + where_sql +
            " ORDER BY deleted_at DESC, id DESC LIMIT ?", args + [limit]
        ).fetchall()
    finally:
        conn.close()
    return JSONResponse(
        status_code=200,
        content={"code": "OK", "ok": True, "count": len(rows), "total": total,
                 "deletions": [_photo_deletion_view(r) for r in rows]},
    )


@app.get("/api/v1/photos/{photo_id}")
def get_photo(photo_id: str):
    """取一张照片的 JPEG 字节（Web 画廊的 <img src> 直接指向本接口）。

    photo_id 非法/不存在 → 404；已失效（purged）→ 404 PURGED，字节确实没了；
    库里有有效行但文件被手工删掉 → 410
    （meta 仍在，便于发现磁盘异常，而不是伪装成 404 说照片不存在）。
    """
    if not PHOTO_ID_RE.match(photo_id or ""):
        return JSONResponse(
            status_code=404,
            content={"code": "NOT_FOUND", "ok": False,
                     "error": f"unknown photo id: {photo_id}"},
        )
    conn = _connect()
    try:
        # 取图前先清理：一张刚过期的照片不应该再被当成「文件丢失(410)」返回。
        _expire_stale_photos(conn)
        conn.commit()
        row = conn.execute(
            "SELECT * FROM photos WHERE id=?", (int(photo_id),)
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return JSONResponse(
            status_code=404,
            content={"code": "NOT_FOUND", "ok": False,
                     "error": f"unknown photo id: {photo_id}"},
        )
    if row["purged_at"]:
        return JSONResponse(
            status_code=404,
            content={"code": "PURGED", "ok": False,
                     "error": f"photo {photo_id} was purged by retention policy;"
                              " metadata kept as history",
                     "photo": _photo_view(row)},
        )
    abs_path = os.path.join(PHOTO_DIR, row["path"])
    if not os.path.isfile(abs_path):
        return JSONResponse(
            status_code=410,
            content={"code": "FILE_MISSING", "ok": False,
                     "error": f"photo {photo_id} metadata exists but the JPEG file"
                              " is missing on disk",
                     "photo": _photo_view(row)},
        )
    # no-store：画廊里点删除后必须立刻看不到旧图（与 /ui 的轮询口径一致）
    return FileResponse(abs_path, media_type="image/jpeg",
                        headers={"Cache-Control": "no-store"})


@app.get("/api/v1/photos/{photo_id}/verify")
def verify_photo(photo_id: str):
    """完整性核验：重读磁盘 JPEG、重算 SHA-256，与入库指纹比对。

    这是**报告**接口不是错误接口：字节被改过（MISMATCH）也返回 200，由
    ok / code 表达结论；只有 id 非法或不存在才 404。

    code 取值：
      OK          指纹一致，字节数与入库记录也一致
      MISMATCH    指纹或长度不符（磁盘上的图被改过 / 换过）
      BACKFILLED  历史照片没有入库哈希，本次补算并写回（老库第一次核验）
      FILE_MISSING 库里有行、磁盘没文件（与 GET 的 410 同口径）
      PURGED      保留期已删字节；哈希与元数据仍在，页面可继续展示
    """
    if not PHOTO_ID_RE.match(photo_id or ""):
        return JSONResponse(
            status_code=404,
            content={"code": "NOT_FOUND", "ok": False,
                     "error": f"unknown photo id: {photo_id}"},
        )
    pid = int(photo_id)
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
        if row is None:
            conn.rollback()
            return JSONResponse(
                status_code=404,
                content={"code": "NOT_FOUND", "ok": False,
                         "error": f"unknown photo id: {photo_id}"},
            )
        stored = row["sha256"]
        base = {"ok": False, "photo_id": pid, "stored": stored,
                "computed": None, "bytes": row["bytes"],
                "verified_at": time.time()}
        if row["purged_at"]:
            base["code"] = "PURGED"
            base["error"] = ("JPEG bytes were purged by retention policy;"
                             " metadata and sha256 are kept")
            return JSONResponse(status_code=200, content=base)
        abs_path = os.path.join(PHOTO_DIR, row["path"] or "")
        if not os.path.isfile(abs_path):
            base["code"] = "FILE_MISSING"
            base["error"] = "metadata exists but the JPEG file is missing on disk"
            return JSONResponse(status_code=200, content=base)
        with open(abs_path, "rb") as fh:
            blob = fh.read()
        computed = hashlib.sha256(blob).hexdigest()
        size_ok = len(blob) == row["bytes"]
        base.update({"computed": computed, "file_bytes": len(blob),
                     "size_ok": size_ok})
        if not stored:
            # 第 13 周之前入库的照片没有指纹：第一次核验顺手补上，之后就是真比对。
            conn.execute("UPDATE photos SET sha256=? WHERE id=?", (computed, pid))
            conn.commit()
            base.update({"ok": True, "code": "BACKFILLED", "stored": computed})
            return JSONResponse(status_code=200, content=base)
        good = hmac.compare_digest(stored, computed) and size_ok
        base.update({"ok": good, "code": "OK" if good else "MISMATCH"})
        if not good:
            base["error"] = ("sha256 or byte count differs from the value"
                             " recorded at ingest")
        return JSONResponse(status_code=200, content=base)
    finally:
        conn.close()


@app.get("/api/v1/photo-timer")
def get_photo_timer(request: Request):
    """读取某设备的定时轮拍配置与当前批次进度（只读，不推进调度）。

    没有配置时返回 exists=false 的完整骨架，前端不必区分「404」与「没开」——
    打开相机 tab 时状态行永远能渲染出「未启用」而不是报错。
    """
    device_id = (request.query_params.get("device_id") or "").strip()
    if not device_id:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False, "error": "missing 'device_id'"},
        )
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM photo_timers WHERE device_id=?",
                           (device_id,)).fetchone()
    finally:
        conn.close()
    return {"ok": True, "timer": _photo_timer_view(row, device_id)}


@app.post("/api/v1/photo-timer")
async def start_photo_timer(request: Request):
    """启用（或改参数后重新启用）定时轮拍。

    幂等规则：同一份配置重复提交只返回 duplicate=true，**不重置进度**；
    任一参数变了（config_tag 变）就按新配置重开一批，计数归零。
    这样连点两次「启用」不会把已经拍了一半的批次打回 0/10。
    """
    payload, bad = await _read_json_limited(request)
    if bad is not None:
        return bad
    ok, result = _validate_timer_payload(payload)
    if not ok:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False, "error": result},
        )

    # 权限与手动单拍共用 capture.request：token 模式下 viewer 只能看，不能开定时器。
    principal = capture_svc.resolve_principal(request)
    decision = capture_svc.authorize(principal, capture_svc.CAPTURE_PERMISSION,
                                     result["device_id"])
    if not decision.allowed:
        return JSONResponse(
            status_code=decision.status_code,
            content={"code": "FORBIDDEN" if decision.status_code == 403
                     else "UNAUTHORIZED",
                     "ok": False, "error": decision.reason,
                     "permission": {"actor": principal.actor,
                                    "auth_mode": principal.auth_mode,
                                    "allowed": False,
                                    "reason": decision.reason}},
        )

    now = time.time()
    interval = result["interval_s"]
    limit = result["batch_limit"]
    tag = _timer_config_tag(interval, limit, result["ttl_s"],
                            result["retention_days"])
    # expires_at 只是「本批自然结束时刻」：interval × batch_limit 之后拍满自动停。
    # 它同时是兜底判据 —— 手工把 batch_limit 改小、或时钟被回拨时不至于一直跑。
    expires_at = now + float(interval) * float(limit)

    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute("SELECT * FROM photo_timers WHERE device_id=?",
                           (result["device_id"],)).fetchone()
        if cur is not None and cur["enabled"] and cur["config_tag"] == tag:
            conn.commit()
            return JSONResponse(status_code=200, content={
                "code": "DUPLICATE", "ok": True, "duplicate": True,
                "timer": _photo_timer_view(cur, result["device_id"], now),
            })
        if cur is None:
            conn.execute(
                "INSERT INTO photo_timers (device_id, enabled, interval_s,"
                " batch_limit, ttl_s, retention_days, config_tag, shot_count,"
                " skipped_count, failed_streak, next_due_at, expires_at, actor,"
                " auth_mode, created_at, updated_at)"
                " VALUES (?,1,?,?,?,?,?,0,0,0,?,?,?,?,?,?)",
                (result["device_id"], interval, limit, result["ttl_s"],
                 result["retention_days"], tag, now, expires_at,
                 principal.actor, principal.auth_mode, now, now))
        else:
            conn.execute(
                "UPDATE photo_timers SET enabled=1, interval_s=?, batch_limit=?,"
                " ttl_s=?, retention_days=?, config_tag=?, shot_count=0,"
                " skipped_count=0, failed_streak=0, last_error=NULL,"
                " next_due_at=?, expires_at=?, stop_reason=NULL, actor=?,"
                " auth_mode=?, updated_at=? WHERE device_id=?",
                (interval, limit, result["ttl_s"], result["retention_days"],
                 tag, now, expires_at, principal.actor, principal.auth_mode,
                 now, result["device_id"]))
        conn.commit()
        row = conn.execute("SELECT * FROM photo_timers WHERE device_id=?",
                           (result["device_id"],)).fetchone()
    except sqlite3.Error as e:
        conn.rollback()
        return JSONResponse(
            status_code=500,
            content={"code": "DB_ERROR", "ok": False,
                     "error": f"start photo timer failed: {e}"},
        )
    finally:
        conn.close()

    # 不在这里立刻拍第一张：next_due_at = now，调度线程 ≤TIMER_TICK_S 后就会下发。
    # 让「建任务」只有一条路径，避免请求线程与调度线程同时改同一行。
    return JSONResponse(status_code=201, content={
        "code": "OK", "ok": True, "duplicate": False,
        "timer": _photo_timer_view(row, result["device_id"], now),
    })


@app.post("/api/v1/photo-timer/stop")
async def stop_photo_timer(request: Request):
    """停止定时轮拍。已经停了的再停一次返回 stopped=false，不报错（幂等）。"""
    payload, bad = await _read_json_limited(request)
    if bad is not None:
        return bad
    if not isinstance(payload, dict):
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False, "error": "payload must be a JSON object"})
    device_id = payload.get("device_id")
    if not isinstance(device_id, str) or not device_id.strip():
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False, "error": "missing 'device_id'"})
    device_id = device_id.strip()
    if len(device_id) > MAX_DEVICE_ID_LEN or not _device_id_ok(device_id):
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False, "error": "invalid 'device_id'"})

    stopped = await run_in_threadpool(_stop_photo_timer, device_id, "stopped")
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM photo_timers WHERE device_id=?",
                           (device_id,)).fetchone()
    finally:
        conn.close()
    return {"ok": True, "stopped": bool(stopped),
            "timer": _photo_timer_view(row, device_id)}


@app.delete("/api/v1/photos/{photo_id}")
def delete_photo(photo_id: str, request: Request):
    """彻底删除一张照片（含失效墓碑行）：先删库行（提交事务）再删磁盘文件。

    文件已丢失不算失败（file_deleted=False），因为「库里没有这张照片了」
    才是用户看到的结果。重复删除同一个 id 返回 404：该照片确实已不存在。

    删完往 photo_deletions 写一行台账（reason=manual，带发起方 IP）：
    否则「照片怎么没了」这个问题在库里永远查不到答案。
    """
    if not PHOTO_ID_RE.match(photo_id or ""):
        return JSONResponse(
            status_code=404,
            content={"code": "NOT_FOUND", "ok": False,
                     "error": f"unknown photo id: {photo_id}"},
        )
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM photos WHERE id=?", (int(photo_id),)
        ).fetchone()
        if row is None:
            conn.rollback()
            return JSONResponse(
                status_code=404,
                content={"code": "NOT_FOUND", "ok": False,
                         "error": f"unknown photo id: {photo_id} (already deleted?)"},
            )
        photo = _photo_view(row)
        conn.execute("DELETE FROM photos WHERE id=?", (int(photo_id),))
        conn.commit()
    except sqlite3.Error as e:
        conn.rollback()
        return JSONResponse(
            status_code=500,
            content={"code": "DB_ERROR", "ok": False,
                     "error": f"delete photo failed: {e}"},
        )
    finally:
        conn.close()

    abs_path = os.path.join(PHOTO_DIR, row["path"])
    file_deleted = False
    warning = None
    try:
        if os.path.isfile(abs_path):
            os.remove(abs_path)
            file_deleted = True
    except OSError as e:
        # 库行已删，文件残留只是磁盘垃圾：不返回错误，但要告诉调用方
        warning = f"file not removed: {e}"

    # 台账：等磁盘也处理完才写，file_deleted 才是真实结果而不是预测值。
    # 用独立短连接（上面的业务连接已关），审计失败不影响这次已经生效的删除。
    try:
        audit_conn = _connect()
    except sqlite3.Error as e:
        print(f"[sensor-server] photo deletion audit skipped: {e}")
    else:
        try:
            _record_photo_deletion(
                audit_conn, row, "manual", file_deleted=file_deleted,
                actor_ip=request.client.host if request.client else None,
                user_agent=request.headers.get("user-agent"))
            audit_conn.commit()
        except sqlite3.Error as e:
            audit_conn.rollback()
            print(f"[sensor-server] photo deletion audit failed: {e}")
        finally:
            audit_conn.close()

    return JSONResponse(
        status_code=200,
        content={"code": "OK", "ok": True, "deleted": True,
                 "photo_id": int(photo_id), "file_deleted": file_deleted,
                 "warning": warning, "photo": photo},
    )


# ---------------------------------------------------------------------------
# 视觉推理路由（第 8 周：把视觉结果变成可理解、可纠正、可统计的反馈；
#               第 9 周：判出问题就主动登记询问，人确认后才重拍）
#
#   POST /api/v1/vision/analyze                        补跑推理（单张 / 某设备最新一张）
#   GET  /api/v1/vision/status                         模型就绪状态与阈值
#   GET  /api/v1/vision/results                        结果列表（按 decision/label 过滤）
#   GET  /api/v1/vision/results/{photo_id}             单张结果 + 人工反馈 + 询问
#   POST /api/v1/vision/results/{photo_id}/feedback    人工纠正（幂等 UPSERT）
#   POST /api/v1/vision/recapture                      低分/遮挡 → 建 camera 任务重拍
#   GET  /api/v1/vision/inquiries                      主动询问队列（vision_* 事件 + 判定）
#   GET  /api/v1/vision/summary                        四类计数 + 混淆矩阵 + 高分误判率 + 询问收口
#
# 设计口径（与 docs/vision_week8.md 一致）：
#   · decision 只表示**置信档位**（ok/low/rejected），label 才是内容判断；
#   · 拒识时 label 为空 —— 不确定就不硬答，这是"未知样例"的来源；
#   · 人工反馈一张照片只保留最新一条（photo_id 唯一），历史判断不进库。
# ---------------------------------------------------------------------------
try:
    from vision import DECISIONS as VISION_DECISIONS
    from vision import engine as vision_engine
    from vision.decision import describe as vision_describe
except Exception as _vision_exc:                    # noqa: BLE001 - 缺依赖不该让服务起不来
    VISION_DECISIONS = ("ok", "low", "rejected")
    vision_engine = None
    vision_describe = None
    print(f"[sensor-server] 视觉推理不可用（主服务不受影响）: {_vision_exc}")

VISION_VERDICTS = ("correct", "wrong", "unknown")
VISION_LIST_LIMIT = 200
PHOTO_ID_INT_RE = re.compile(r"^\d{1,12}$")


def vision_policy():
    """对外暴露的视觉策略（阈值 + 版本 + 运行位置），页面和 /summary 共用一份口径。"""
    if vision_engine is None:
        return {"available": False, "reason": "vision 模块导入失败",
                "runtime_location": "near_edge_host_pc",
                "runtime_location_cn": "近端边缘主机（电脑）",
                "target_device_inference": False,
                "acceptance_note": "近端边缘验证，目标设备验收待补"}
    st = vision_engine.status()
    return {
        "available": bool(st.get("ready")),
        "enabled": st.get("enabled"),
        "model_version": st.get("model_version"),
        "labels": st.get("labels"),
        "scene_labels": st.get("scene_labels"),
        "thresholds": st.get("thresholds"),
        "backend": st.get("backend"),
        "reason": st.get("error") or st.get("reason"),
        "runtime_location": st.get("runtime_location", "near_edge_host_pc"),
        "runtime_location_cn": st.get("runtime_location_cn",
                                      "近端边缘主机（电脑）"),
        "target_device_inference": bool(
            st.get("target_device_inference", False)),
        "acceptance_note": st.get("acceptance_note",
                                  "近端边缘验证，目标设备验收待补"),
    }


VISION_LABEL_CN = {"clear": "画面可用", "blocked": "镜头被遮挡",
                   "degraded": "画面不可用"}


def _vision_label_text(label):
    return VISION_LABEL_CN.get(label or "", label or "未知")


def _vision_view(row, feedback=None):
    """vision_results 行 → 对外结构（含一句人话与照片 URL）。"""
    data = dict(row)
    raw = data.pop("probabilities", None)
    if raw:
        try:
            data["probabilities"] = json.loads(raw)
        except (TypeError, ValueError):
            data["probabilities"] = None
    data["created_at_str"] = _fmt_time(data.get("created_at"))
    data["label_text"] = _vision_label_text(data.get("label"))
    data["score_pct"] = int(round((data.get("score") or 0) * 100))
    data["photo_url"] = f"/api/v1/photos/{data.get('photo_id')}"
    if vision_describe is not None:
        try:
            data["feedback"] = vision_describe(data.get("decision") or "rejected",
                                               data.get("label"),
                                               data.get("score") or 0.0)
        except Exception:                           # noqa: BLE001
            data["feedback"] = None
    data["human"] = dict(feedback) if feedback is not None else None
    return data


def _inquiries_by_photo(conn, photo_ids):
    """批量取每张照片最新一条主动询问，返回 {photo_id: 事件视图}。

    与人工反馈同样一次查回来，避免列表页 N+1。同一张照片同一类型只登记一次
    （_ask_vision_inquiry 幂等），只有模型结论变成另一类型时才可能有多条，
    这里只留最新那条 —— 页面要回答的是「现在还有没有人在等答案」。
    """
    if not photo_ids:
        return {}
    marks = ",".join("?" * len(photo_ids))
    kinds = ",".join("?" * len(VISION_INQUIRY_KINDS))
    out = {}
    for row in conn.execute(
            "SELECT * FROM events WHERE photo_id IN (%s) AND kind IN (%s)"
            " ORDER BY created_at DESC" % (marks, kinds),
            list(photo_ids) + list(VISION_INQUIRY_KINDS)):
        out.setdefault(row["photo_id"], _event_view(row))
    return out


def _vision_write_result(conn, photo_id, device_id, payload, error=None):
    """把一次推理（或一次失败）落到 vision_results。同一张照片只留最新结论。"""
    now = time.time()
    probs = json.dumps(payload.get("probabilities") or {}, ensure_ascii=False) \
        if payload else None
    conn.execute(
        "INSERT INTO vision_results (photo_id, device_id, label, score, decision,"
        " scene_label, scene_score, probabilities, model_name, model_version,"
        " backend, latency_ms, error, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
        " ON CONFLICT(photo_id) DO UPDATE SET"
        "  label=excluded.label, score=excluded.score, decision=excluded.decision,"
        "  scene_label=excluded.scene_label, scene_score=excluded.scene_score,"
        "  probabilities=excluded.probabilities, model_name=excluded.model_name,"
        "  model_version=excluded.model_version, backend=excluded.backend,"
        "  latency_ms=excluded.latency_ms, error=excluded.error,"
        "  created_at=excluded.created_at",
        (
            photo_id, device_id,
            payload.get("label") if payload else None,
            payload.get("score") if payload else None,
            payload.get("decision") if payload else "rejected",
            payload.get("scene_label") if payload else None,
            payload.get("scene_score") if payload else None,
            probs,
            payload.get("model_name") if payload else None,
            payload.get("model_version") if payload else None,
            payload.get("backend") if payload else None,
            payload.get("latency_ms") if payload else None,
            error,
            now,
        ),
    )
    capture_svc.mark_quality(
        conn, photo_id,
        payload.get("label") if payload else None,
        payload.get("decision") if payload else "rejected", now)


def _vision_inquiry_text(result, kind):
    """询问正文：类型 + 模型那句人话 + 两个可选动作。前后端口径只此一份。"""
    fb = None
    if vision_describe is not None:
        try:
            fb = vision_describe(result["decision"] or "rejected",
                                 result["label"], result["score"] or 0.0)
        except Exception:                           # noqa: BLE001
            fb = None
    head = EVENT_KIND_CN.get(kind, kind)
    body = (fb or {}).get("text") or "模型判出画面异常"
    return f"{head}：{body}。确认并重拍，还是忽略？"[:EVENT_MAX_NOTE_LEN]


def _ask_vision_inquiry(photo_id, device_id, result, device_ts_ms=None):
    """判出不可用/未知/把握不足时主动登记一条询问；返回事件视图，被抑制则 None。

    同一照片同一类型只问一次（同一事件重放不重复提醒）：重跑推理 / 重传同一张
    照片命中同 (device_id, photo_id, kind) 时直接抑制，即使上一条已终态且过了
    冷却也不再新建。

    五道抑制闸门（_reminder_gate，顺序固定）：设备关了提醒 / 用户选了稍后 /
    用户纠正过这个类型 / 同类型已有未终态询问 / 距上一条不足冷却秒数。
    先做惰性过期再判，否则一条早已 expired 的旧询问会被当成「还开着」，
    问题持续时就永远不再问第二次。

    调用方负责吞异常：询问是推理之后的附加动作，绝不能让它把一次成功的
    推理（乃至一次成功的照片上传）变成 500。
    """
    # 推理本身失败（缺 torch / 模型缺失 / JPEG 解不开）不询问：那是服务端能力问题，
    # 让人「确认重拍」也修不好，而且它会让**每一张**照片都变成 rejected，
    # 一旦放行就会把询问队列刷爆。失败原因由 vision_results.error 承担。
    if result["error"]:
        return None
    kind = _vision_inquiry_kind(result["label"], result["decision"])
    if kind is None:
        return None

    now = time.time()
    conn = _connect()
    try:
        _expire_stale_events(conn, device_id)
        same = conn.execute(
            "SELECT request_id FROM events"
            " WHERE device_id=? AND photo_id=? AND kind=?"
            " ORDER BY created_at DESC LIMIT 1",
            (device_id, int(photo_id), kind),
        ).fetchone()
        if same is not None:
            conn.commit()
            print(f"[sensor-server] vision: 询问被抑制（same_event）"
                  f" device={device_id} photo={photo_id} kind={kind}")
            return None
        prev = conn.execute(
            "SELECT status, created_at FROM events"
            " WHERE device_id=? AND kind=? ORDER BY created_at DESC LIMIT 1",
            (device_id, kind),
        ).fetchone()
        # 第 12 周：闸门读该设备的显式偏好，不再直接用模块常量。
        prefs = _reminder_prefs(conn, device_id)
        blocked = _reminder_gate(prefs, kind,
                                 prev["status"] if prev is not None else None,
                                 prev["created_at"] if prev is not None else None,
                                 now)
        if blocked is not None:
            conn.commit()
            print(f"[sensor-server] vision: 询问被抑制（{blocked}）"
                  f" device={device_id} kind={kind} v{prefs['version']}")
            return None
        request_id = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO events (request_id, device_id, source, kind, status,"
            " created_at, device_ts_ms, expires_at, ip, note, photo_id)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (request_id, device_id, VISION_INQUIRY_SOURCE, kind,
             EVENT_STATUS_PENDING, now,
             device_ts_ms if device_ts_ms and device_ts_ms >= EPOCH_SANE_MS else None,
             now + float(prefs["config"]["ttl_s"]), None,
             _vision_inquiry_text(result, kind), int(photo_id)),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM events WHERE request_id=?",
                           (request_id,)).fetchone()
    finally:
        conn.close()
    print(f"[sensor-server] vision: 主动询问 {kind} device={device_id} photo={photo_id}")
    return _event_view(row)


def analyze_photo(photo_id, jpeg=None):
    """对一张已入库照片跑推理并落库；返回结果视图（失败也返回，error 非空）。

    jpeg 为 None 时从磁盘读。调用方（store_photo）刚写完文件，直接传字节可以
    省一次读盘，也避免"文件刚 replace 完、读到的却是旧 inode"这类边角问题。

    第 9 周：推理之后顺手判一次「要不要主动问人」，结果挂在视图的 inquiry 上。
    """
    conn = _connect()
    try:
        photo = conn.execute("SELECT * FROM photos WHERE id=?", (int(photo_id),)).fetchone()
    finally:
        conn.close()
    if photo is None or photo["purged_at"]:
        raise LookupError(f"unknown or purged photo_id: {photo_id}")

    payload, error = None, None
    if vision_engine is None:
        error = "vision 模块导入失败"
    else:
        try:
            if jpeg is None:
                with open(os.path.join(PHOTO_DIR, photo["path"]), "rb") as fh:
                    jpeg = fh.read()
            payload = vision_engine.predict(jpeg)
        except Exception as e:                      # noqa: BLE001 - 任何失败都降级
            error = f"{type(e).__name__}: {e}"

    conn = _connect()
    try:
        _vision_write_result(conn, int(photo_id), photo["device_id"], payload, error)
        conn.commit()
        row = conn.execute("SELECT * FROM vision_results WHERE photo_id=?",
                           (int(photo_id),)).fetchone()
        fb = conn.execute("SELECT * FROM vision_feedback WHERE photo_id=?",
                          (int(photo_id),)).fetchone()
    finally:
        conn.close()
    view = _vision_view(row, fb)
    try:
        view["inquiry"] = _ask_vision_inquiry(int(photo_id), photo["device_id"],
                                              row, photo["ts_ms"])
    except Exception as e:                          # noqa: BLE001 - 询问失败不拖累推理
        print(f"[sensor-server] vision: photo {photo_id} 询问登记跳过: {e}")
        view["inquiry"] = None
    return view


@app.get("/api/v1/vision/status")
def vision_status():
    if vision_engine is None:
        return JSONResponse(status_code=200,
                            content={"code": "OK", "ok": True,
                                     "ready": False, "reason": "vision 模块导入失败"})
    st = vision_engine.status()
    st["code"] = "OK"
    st["ok"] = True
    return JSONResponse(status_code=200, content=st)


@app.post("/api/v1/vision/analyze")
async def vision_analyze(request: Request):
    """补跑一次推理。body: {"photo_id": 12} 或 {"device_id": "esp32s3-eye-0001"}。"""
    body_raw, too_large = await _read_body_limited(request, MAX_JSON_BODY_BYTES)
    if too_large is not None:
        return too_large
    try:
        body = json.loads(body_raw.decode("utf-8")) if body_raw else {}
    except Exception:
        return JSONResponse(status_code=400,
                            content={"code": "INVALID", "ok": False,
                                     "error": "body must be JSON"})
    if not isinstance(body, dict):
        return JSONResponse(status_code=400,
                            content={"code": "INVALID", "ok": False,
                                     "error": "body must be an object"})

    photo_id = body.get("photo_id")
    device_id = (body.get("device_id") or "").strip()
    if photo_id is None and not device_id:
        return JSONResponse(status_code=400,
                            content={"code": "INVALID", "ok": False,
                                     "error": "需要 photo_id 或 device_id"})

    conn = _connect()
    try:
        if photo_id is None:
            # 不指定照片时取该设备最新一张：这正是"重新采集后立刻复核"的用法
            row = conn.execute(
                "SELECT id FROM photos WHERE device_id=? AND purged_at IS NULL"
                " ORDER BY id DESC LIMIT 1",
                (device_id,),
            ).fetchone()
            if row is None:
                return JSONResponse(status_code=404,
                                    content={"code": "NOT_FOUND", "ok": False,
                                             "error": f"设备 {device_id} 还没有照片"})
            photo_id = row["id"]
        else:
            if not PHOTO_ID_INT_RE.match(str(photo_id)):
                return JSONResponse(status_code=400,
                                    content={"code": "INVALID", "ok": False,
                                             "error": "invalid photo_id"})
            photo_id = int(photo_id)
    finally:
        conn.close()

    try:
        result = await run_in_threadpool(analyze_photo, photo_id)
    except LookupError as e:
        return JSONResponse(status_code=404,
                            content={"code": "NOT_FOUND", "ok": False, "error": str(e)})
    return JSONResponse(status_code=200,
                        content={"code": "OK", "ok": True, "result": result})


@app.get("/api/v1/vision/results")
def vision_results(request: Request):
    device_id = (request.query_params.get("device_id") or "").strip()
    decision = (request.query_params.get("decision") or "").strip()
    label = (request.query_params.get("label") or "").strip()
    try:
        limit = int(request.query_params.get("limit") or 50)
    except (TypeError, ValueError):
        return JSONResponse(status_code=400,
                            content={"code": "INVALID", "ok": False,
                                     "error": "invalid 'limit'"})
    if limit < 1 or limit > VISION_LIST_LIMIT:
        return JSONResponse(status_code=400,
                            content={"code": "INVALID", "ok": False,
                                     "error": f"invalid 'limit' (expect 1-{VISION_LIST_LIMIT})"})
    if decision and decision not in VISION_DECISIONS:
        return JSONResponse(status_code=400,
                            content={"code": "INVALID", "ok": False,
                                     "error": f"unknown decision: {decision}"})

    where, args = [], []
    if device_id:
        where.append("r.device_id=?")
        args.append(device_id)
    if decision:
        where.append("r.decision=?")
        args.append(decision)
    if label:
        where.append("r.label=?")
        args.append(label)
    sql_where = (" WHERE " + " AND ".join(where)) if where else ""

    conn = _connect()
    try:
        # 与 photos 保持同一口径：过期照片的结论不该再出现在列表里
        _expire_stale_photos(conn)
        conn.commit()
        rows = conn.execute(
            "SELECT r.*, p.ts_ms, p.received_at, p.width, p.height, p.bytes"
            " FROM vision_results r JOIN photos p ON p.id = r.photo_id AND p.purged_at IS NULL"
            + sql_where + " ORDER BY r.photo_id DESC LIMIT ?", args + [limit],
        ).fetchall()
        total = conn.execute(
            "SELECT COUNT(*) FROM vision_results r JOIN photos p ON p.id = r.photo_id AND p.purged_at IS NULL"
            + sql_where, args).fetchone()[0]
        fbs = {}
        inqs = {}
        if rows:
            ids = [r["photo_id"] for r in rows]
            for fb in conn.execute(
                    "SELECT * FROM vision_feedback WHERE photo_id IN (%s)"
                    % ",".join("?" * len(ids)), ids):
                fbs[fb["photo_id"]] = fb
            inqs = _inquiries_by_photo(conn, ids)
    finally:
        conn.close()
    results = []
    for r in rows:
        view = _vision_view(r, fbs.get(r["photo_id"]))
        view["inquiry"] = inqs.get(r["photo_id"])
        results.append(view)
    return JSONResponse(status_code=200,
                        content={"code": "OK", "ok": True, "count": len(rows),
                                 "total": total, "policy": vision_policy(),
                                 "results": results})


@app.get("/api/v1/vision/results/{photo_id}")
def vision_result_detail(photo_id: str):
    if not PHOTO_ID_INT_RE.match(photo_id or ""):
        return JSONResponse(status_code=404,
                            content={"code": "NOT_FOUND", "ok": False,
                                     "error": f"unknown photo id: {photo_id}"})
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM vision_results WHERE photo_id=?",
                           (int(photo_id),)).fetchone()
        fb = conn.execute("SELECT * FROM vision_feedback WHERE photo_id=?",
                          (int(photo_id),)).fetchone()
        ph = conn.execute("SELECT purged_at FROM photos WHERE id=?",
                          (int(photo_id),)).fetchone()
        _expire_stale_events(conn)
        conn.commit()
        inq = _inquiries_by_photo(conn, [int(photo_id)]).get(int(photo_id))
    finally:
        conn.close()
    if row is None:
        return JSONResponse(status_code=404,
                            content={"code": "NOT_FOUND", "ok": False,
                                     "error": f"photo {photo_id} 还没有推理结果"})
    if ph is None or ph["purged_at"]:
        return JSONResponse(status_code=404,
                            content={"code": "PURGED", "ok": False,
                                     "error": f"photo {photo_id} 已失效，推理结果不再对外"})
    view = _vision_view(row, fb)
    view["inquiry"] = inq
    return JSONResponse(status_code=200,
                        content={"code": "OK", "ok": True, "result": view})


@app.post("/api/v1/vision/results/{photo_id}/feedback")
async def vision_feedback(photo_id: str, request: Request):
    """人工纠正。verdict: correct（模型对）/ wrong（模型错，必须给 corrected_label）
    / unknown（人也判断不了）。同一张照片只保留最新一条。"""
    if not PHOTO_ID_INT_RE.match(photo_id or ""):
        return JSONResponse(status_code=404,
                            content={"code": "NOT_FOUND", "ok": False,
                                     "error": f"unknown photo id: {photo_id}"})
    body_raw, too_large = await _read_body_limited(request, MAX_JSON_BODY_BYTES)
    if too_large is not None:
        return too_large
    try:
        body = json.loads(body_raw.decode("utf-8")) if body_raw else {}
    except Exception:
        return JSONResponse(status_code=400,
                            content={"code": "INVALID", "ok": False,
                                     "error": "body must be JSON"})
    if not isinstance(body, dict):
        return JSONResponse(status_code=400,
                            content={"code": "INVALID", "ok": False,
                                     "error": "body must be an object"})

    verdict = (body.get("verdict") or "").strip()
    if verdict not in VISION_VERDICTS:
        return JSONResponse(status_code=400,
                            content={"code": "INVALID", "ok": False,
                                     "error": f"verdict 必须是 {list(VISION_VERDICTS)}"})
    labels = (vision_policy().get("labels") or [])
    corrected = body.get("corrected_label")
    if corrected is not None:
        corrected = str(corrected).strip() or None
        if corrected and labels and corrected not in labels:
            return JSONResponse(status_code=400,
                                content={"code": "INVALID", "ok": False,
                                         "error": f"unknown corrected_label: {corrected}"})
    if verdict == "wrong" and not corrected:
        return JSONResponse(status_code=400,
                            content={"code": "INVALID", "ok": False,
                                     "error": "verdict=wrong 必须给 corrected_label"})
    note = (body.get("note") or "")
    note = note.strip()[:256] if isinstance(note, str) else None

    pid = int(photo_id)
    conn = _connect()
    try:
        ph = conn.execute("SELECT purged_at FROM photos WHERE id=?",
                          (pid,)).fetchone()
        if ph is None or ph["purged_at"]:
            return JSONResponse(status_code=404,
                                content={"code": "PURGED", "ok": False,
                                         "error": f"photo {pid} 已失效或不存在，无法反馈"})
        if conn.execute("SELECT 1 FROM vision_results WHERE photo_id=?",
                        (pid,)).fetchone() is None:
            return JSONResponse(status_code=404,
                                content={"code": "NOT_FOUND", "ok": False,
                                         "error": f"photo {pid} 还没有推理结果"})
        conn.execute(
            "INSERT INTO vision_feedback (photo_id, verdict, corrected_label, note,"
            " created_by, updated_at) VALUES (?,?,?,?,?,?)"
            " ON CONFLICT(photo_id) DO UPDATE SET"
            "  verdict=excluded.verdict, corrected_label=excluded.corrected_label,"
            "  note=excluded.note, updated_at=excluded.updated_at",
            (pid, verdict, corrected, note, "web", time.time()),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM vision_results WHERE photo_id=?",
                           (pid,)).fetchone()
        fb = conn.execute("SELECT * FROM vision_feedback WHERE photo_id=?",
                          (pid,)).fetchone()
    finally:
        conn.close()
    return JSONResponse(status_code=200,
                        content={"code": "OK", "ok": True,
                                 "result": _vision_view(row, fb)})


def _insert_task_row(conn, result, kind, trigger, now, request_id=None, origin=None):
    """统一的 tasks 插入；camera/capture/控制任务共用同一字段口径。"""
    rid = request_id or uuid.uuid4().hex
    link = _task_link_view(conn, result["device_id"], now)
    conn.execute(
        "INSERT INTO tasks (request_id, device_id, source, unit, sample_rate_hz,"
        " sample_count, trigger, kind, duration_s, origin, retention_days,"
        " status, created_at, expires_at, submit_link_state, submit_link_source,"
        " submit_link_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (rid, result["device_id"], result["source"], result["unit"],
         result["sample_rate_hz"], result["sample_count"], trigger,
         kind, result["duration_s"], origin, result.get("retention_days"),
         "submitted", now, now + result["timeout_s"],
         link.get("state"), link.get("source"), now))
    return rid


def create_camera_task(device_id, principal, *, timeout_s=None, source=None,
                       unit=None, retention_days=None, origin=PHOTO_ORIGIN_WEB,
                       ip=None, user_agent=None):
    """创建一条 kind=camera 任务，并同步写 capture_sessions / capture_audit。

    返回 (task_row | None, decision, request_id, duplicate)。
    task_row is None 表示权限拒绝（decision.allowed=False）。

    origin 只由服务端内部传入（网页单拍 / 定时轮拍 / Agent），不接受客户端
    自报 —— 它是展示与审计字段，不能让调用方随便写成别人的来源。
    """
    payload = {"device_id": device_id, "kind": TASK_KIND_CAMERA}
    if timeout_s is not None:
        payload["timeout_s"] = timeout_s
    if source:
        payload["source"] = source
    if unit:
        payload["unit"] = unit
    if retention_days is not None:
        payload["retention_days"] = retention_days
    ok, result = validate_task_request(payload)
    if not ok:
        raise ValueError(result)

    decision = capture_svc.authorize(principal, capture_svc.CAPTURE_PERMISSION,
                                     result["device_id"])
    now = time.time()
    conn = _connect()
    try:
        _expire_stale_tasks(conn, result["device_id"])
        if not decision.allowed:
            rid = capture_svc.new_request_id()
            capture_svc.mark_denied(conn, rid, result["device_id"], principal,
                                    decision, now, ip, user_agent)
            conn.commit()
            return None, decision, rid, False

        existing = conn.execute(
            "SELECT * FROM tasks WHERE device_id=? AND source=? AND kind=?"
            " AND status NOT IN ('completed','failed','timeout','cancelled')"
            " ORDER BY created_at ASC LIMIT 1",
            (result["device_id"], result["source"], result["kind"]),
        ).fetchone()
        if existing is not None:
            # 老任务可能没有 session（本功能上线前创建）：补一条 requested，
            # 让后续 ack/photo 仍有地方落权限与时间。
            if capture_svc.get_session(conn, existing["request_id"]) is None:
                capture_svc.create_session(
                    conn, existing["request_id"], result["device_id"],
                    principal, decision, now, ip, user_agent)
            capture_svc.record_duplicate(conn, existing["request_id"],
                                         principal, now, ip)
            conn.commit()
            return existing, decision, existing["request_id"], True

        rid = _insert_task_row(conn, result, TASK_KIND_CAMERA, "manual", now,
                               origin=origin)
        capture_svc.create_session(conn, rid, result["device_id"], principal,
                                   decision, now, ip, user_agent)
        conn.commit()
        row = conn.execute("SELECT * FROM tasks WHERE request_id=?",
                           (rid,)).fetchone()
        return row, decision, rid, False
    finally:
        conn.close()


def create_agent_camera_task(device_id, allowed_devices):
    """Agent 的 take_photo 走这里：权限依据 = AGENT_ALLOWED_DEVICES，审计可查。"""
    principal = capture_svc.agent_principal(allowed_devices)
    row, decision, rid, duplicate = create_camera_task(
        device_id, principal, origin=PHOTO_ORIGIN_AGENT)
    if row is None:
        raise PermissionError(decision.reason or "capture denied")
    return row, duplicate


def mark_capture_failed(request_id, reason):
    """Agent 取消等旁路：只更新审计会话，任务本身由调用方更新。"""
    conn = _connect()
    try:
        capture_svc.mark_failed(conn, request_id, reason)
        conn.commit()
    finally:
        conn.close()


def record_agent_denied(device_id, reason, ip=None):
    """Agent 在 validate_params 阶段就被白名单挡下时，也要写一条 denied 审计。

    没有 task（工具根本没执行），因此用独立 request_id；页面审计表能看到
    「agent:take_photo / agent-whitelist / 拒绝 / 原因」。
    """
    principal = capture_svc.Principal(
        "agent:take_photo", "agent", "agent-whitelist", "operator", True,
        frozenset())
    decision = capture_svc.Decision(False, 403, reason, principal)
    rid = capture_svc.new_request_id()
    conn = _connect()
    try:
        capture_svc.mark_denied(conn, rid, device_id, principal, decision,
                                time.time(), ip, None)
        conn.commit()
    finally:
        conn.close()
    return rid


def _create_recapture_task(device_id, principal=None):
    """建一条 kind=camera 重拍任务，返回 tasks 行；校验/权限失败抛异常。

    两个入口共用：POST /vision/recapture（人点「重新采集」）与
    POST /events/respond 的 confirm（人回答主动询问「确认并重拍」）。
    走的是板端同一条拍照链路，所以重拍完会自动再跑一次推理。
    """
    principal = principal or capture_svc.system_principal()
    row, decision, _rid, _dup = create_camera_task(device_id, principal)
    if row is None:
        raise PermissionError(decision.reason or "capture denied")
    return row


@app.post("/api/v1/vision/recapture")
async def vision_recapture(request: Request):
    """对一张不理想的照片发起重拍：建 kind=camera 任务，走的是同一条拍照链路。"""
    body_raw, too_large = await _read_body_limited(request, MAX_JSON_BODY_BYTES)
    if too_large is not None:
        return too_large
    try:
        body = json.loads(body_raw.decode("utf-8")) if body_raw else {}
    except Exception:
        return JSONResponse(status_code=400,
                            content={"code": "INVALID", "ok": False,
                                     "error": "body must be JSON"})
    photo_id = (body or {}).get("photo_id")
    if not PHOTO_ID_INT_RE.match(str(photo_id or "")):
        return JSONResponse(status_code=400,
                            content={"code": "INVALID", "ok": False,
                                     "error": "invalid photo_id"})
    conn = _connect()
    try:
        photo = conn.execute("SELECT * FROM photos WHERE id=?",
                             (int(photo_id),)).fetchone()
    finally:
        conn.close()
    if photo is None:
        return JSONResponse(status_code=404,
                            content={"code": "NOT_FOUND", "ok": False,
                                     "error": f"unknown photo id: {photo_id}"})
    if photo["purged_at"]:
        return JSONResponse(status_code=404,
                            content={"code": "PURGED", "ok": False,
                                     "error": f"photo {photo_id} was purged;"
                                              " recapture a new one instead"})

    try:
        task = _create_recapture_task(photo["device_id"],
                                      capture_svc.resolve_principal(request))
    except PermissionError as e:
        return JSONResponse(status_code=403,
                            content={"code": "FORBIDDEN", "ok": False,
                                     "error": str(e)})
    except ValueError as e:
        return JSONResponse(status_code=400,
                            content={"code": "INVALID", "ok": False, "error": str(e)})
    print(f"[sensor-server] vision: recapture for photo {photo_id}"
          f" -> task {task['request_id']}")
    return JSONResponse(status_code=201,
                        content={"code": "OK", "ok": True,
                                 "photo_id": int(photo_id),
                                 "task": _task_view(task)})


@app.get("/api/v1/vision/inquiries")
def vision_inquiries(request: Request):
    """主动询问队列（第 9 周）—— 视觉判出问题后服务端登记、等人确认/忽略。

    ?device_id=…  只看某台设备；?active=1 只看未终态；?limit=n（1-200，默认 20）

    每条询问都带回它指向的照片与当时的推理结论，页面不用再查一次 /vision/results。
    询问本体就是 events 行，所以响应/过期/幂等全部走已有的 /events/respond 与惰性
    过期，这里只负责「筛出 vision_* 并补上视觉上下文」。
    """
    device_id = (request.query_params.get("device_id") or "").strip()
    try:
        limit = int(request.query_params.get("limit", EVENT_DEFAULT_LIMIT))
    except (TypeError, ValueError):
        limit = EVENT_DEFAULT_LIMIT
    limit = max(1, min(EVENT_MAX_LIMIT, limit))
    only_active = (request.query_params.get("active") or "").strip() in ("1", "true", "yes")

    where = (" WHERE kind IN (%s)"
             % ",".join("?" * len(VISION_INQUIRY_KINDS)))
    where_args = list(VISION_INQUIRY_KINDS)
    if device_id:
        where += " AND device_id=?"
        where_args.append(device_id)
    if only_active:
        where += " AND status IN ('pending','ack')"

    sql = "SELECT * FROM events" + where + " ORDER BY created_at DESC LIMIT ?"
    args = where_args + [limit]

    conn = _connect()
    try:
        _expire_stale_events(conn, device_id or None)
        conn.commit()
        rows = conn.execute(sql, args).fetchall()
        # 与 /events 同口径：计数不受 limit 截断（见 list_events 注释）
        count_sql = "SELECT COUNT(*) AS n FROM events" + where
        total = conn.execute(count_sql, where_args).fetchone()["n"]
        pending = conn.execute(
            count_sql + " AND status = ?",
            where_args + [EVENT_STATUS_PENDING]).fetchone()["n"]
        ctx = {}
        if rows:
            ids = [r["photo_id"] for r in rows if r["photo_id"]]
            if ids:
                marks = ",".join("?" * len(ids))
                for v in conn.execute(
                        "SELECT r.photo_id, r.label, r.decision, r.score, r.error,"
                        " p.purged_at FROM vision_results r"
                        " JOIN photos p ON p.id=r.photo_id"
                        " WHERE r.photo_id IN (%s)" % marks, ids):
                    ctx[v["photo_id"]] = v
    finally:
        conn.close()

    inquiries = []
    for r in rows:
        ev = _event_view(r)
        v = ctx.get(r["photo_id"])
        ev["label"] = v["label"] if v else None
        ev["label_text"] = _vision_label_text(v["label"]) if v else None
        ev["decision"] = v["decision"] if v else None
        ev["score_pct"] = int(round((v["score"] or 0) * 100)) if v else None
        ev["photo_purged"] = bool(v["purged_at"]) if v else None
        inquiries.append(ev)
    return JSONResponse(
        status_code=200,
        content={"code": "OK", "ok": True, "count": len(inquiries),
                 "total": total,
                 "pending": pending,
                 "limit": limit,
                 "enabled": VISION_INQUIRY_ENABLED,
                 "cooldown_s": VISION_INQUIRY_COOLDOWN_S,
                 "ttl_s": EVENT_DEFAULT_TTL_S,
                 "inquiries": inquiries},
    )


def latest_vision_inquiry(device_id=None):
    """最新一条未终态视觉询问（events 视图）；没有则返回 None。

    这是第 9 周语音协同的唯一判据：Agent 只有在「确实有一条在等人回答的
    询问」时，才允许把「好 / 确认」解释成 confirm——否则一句「好，查一下
    昨天的数据」会被当成确认重拍。板端 15 s 轮询也走这里，两处口径一致。

    先惰性过期再取：一条早就过了 TTL 的询问不该继续挡着新一轮提问。
    """
    conn = _connect()
    try:
        _expire_stale_events(conn, device_id or None)
        sql = ("SELECT * FROM events WHERE kind IN (%s)"
               " AND status IN ('pending','ack')"
               % ",".join("?" * len(VISION_INQUIRY_KINDS)))
        args = list(VISION_INQUIRY_KINDS)
        if device_id:
            sql += " AND device_id=?"
            args.append(device_id)
        sql += " ORDER BY created_at DESC LIMIT 1"
        row = conn.execute(sql, args).fetchone()
        conn.commit()
    finally:
        conn.close()
    return _event_view(row) if row is not None else None


@app.get("/api/v1/vision/summary")
def vision_summary(request: Request):
    """四类样例计数 + 混淆矩阵 + 高分误判率 —— 第 8 周结论就出在这里。"""
    device_id = (request.query_params.get("device_id") or "").strip()
    where, args = "", []
    if device_id:
        where, args = " WHERE r.device_id=?", [device_id]

    conn = _connect()
    try:
        _expire_stale_photos(conn)
        conn.commit()
        total = conn.execute(
            "SELECT COUNT(*) FROM vision_results r JOIN photos p ON p.id=r.photo_id AND p.purged_at IS NULL"
            + where, args).fetchone()[0]
        by_decision = {row["decision"]: row["n"] for row in conn.execute(
            "SELECT r.decision, COUNT(*) AS n FROM vision_results r"
            " JOIN photos p ON p.id=r.photo_id AND p.purged_at IS NULL" + where + " GROUP BY r.decision", args)}
        by_label = {row["label"] or "unknown": row["n"] for row in conn.execute(
            "SELECT r.label, COUNT(*) AS n FROM vision_results r"
            " JOIN photos p ON p.id=r.photo_id AND p.purged_at IS NULL" + where + " GROUP BY r.label", args)}

        # 人工反馈：verdict + 模型当时的 label/decision/score，一次查回来在内存里算
        rows = conn.execute(
            "SELECT r.photo_id, r.label, r.decision, r.score, f.verdict,"
            " f.corrected_label FROM vision_results r"
            " JOIN photos p ON p.id=r.photo_id AND p.purged_at IS NULL"
            " JOIN vision_feedback f ON f.photo_id=r.photo_id" + where, args).fetchall()

        # 第 9 周：主动询问的收口情况（确认 / 忽略 / 无人处理各多少）。
        # 先惰性过期再统计，否则口径会和 /vision/inquiries 打架。
        _expire_stale_events(conn, device_id or None)
        conn.commit()
        inq_rows = conn.execute(
            "SELECT status, COUNT(*) AS n FROM events WHERE kind IN (%s)%s"
            " GROUP BY status"
            % (",".join("?" * len(VISION_INQUIRY_KINDS)),
               " AND device_id=?" if device_id else ""),
            list(VISION_INQUIRY_KINDS) + ([device_id] if device_id else [])).fetchall()
        # 第 9 周补：协同的量化证据 —— 三条通道（web / device / agent）各回答了多少、
        # 人平均多久回。responded_by 由 /events/respond（web、device）与
        # /reminders/feedback（agent）写入；ack（稍后）也算一次回应，但不收口。
        inq_scope = (" AND device_id=?" if device_id else "")
        inq_args = list(VISION_INQUIRY_KINDS) + ([device_id] if device_id else [])
        inq_ch_rows = conn.execute(
            "SELECT COALESCE(responded_by,'unknown') AS ch, COUNT(*) AS n"
            " FROM events WHERE kind IN (%s)%s AND responded_by IS NOT NULL"
            " GROUP BY ch"
            % (",".join("?" * len(VISION_INQUIRY_KINDS)), inq_scope),
            inq_args).fetchall()
        inq_resp = conn.execute(
            "SELECT COUNT(*) AS n, AVG(responded_at - created_at) AS avg_s"
            " FROM events WHERE kind IN (%s)%s"
            " AND responded_at IS NOT NULL AND responded_at >= created_at"
            % (",".join("?" * len(VISION_INQUIRY_KINDS)), inq_scope),
            inq_args).fetchone()
    finally:
        conn.close()

    labels = (vision_policy().get("labels") or [])
    reviewed = len(rows)
    correct = sum(1 for r in rows if r["verdict"] == "correct")
    wrong = sum(1 for r in rows if r["verdict"] == "wrong")
    unsure = sum(1 for r in rows if r["verdict"] == "unknown")

    # 高分误判率：只看 decision=ok（模型有把握）的那批，人工判错的比例。
    # 这是"自信地错"的量化指标 —— 比整体准确率更能说明能不能直接信模型。
    high = [r for r in rows if r["decision"] == "ok"]
    high_wrong = sum(1 for r in high if r["verdict"] == "wrong")

    confusion = {lab: {t: 0 for t in labels + ["unknown"]} for lab in labels + ["unknown"]}
    for r in rows:
        pred = r["label"] or "unknown"
        if r["verdict"] == "correct":
            truth = pred
        elif r["verdict"] == "wrong":
            truth = r["corrected_label"] or "unknown"
        else:
            truth = "unknown"
        if pred not in confusion:
            confusion[pred] = {}
        confusion.setdefault(pred, {})
        confusion[pred][truth] = confusion[pred].get(truth, 0) + 1

    inq_by_status = {r["status"]: r["n"] for r in inq_rows}
    inq_total = sum(inq_by_status.values())
    # 固定把三条通道列出来（没用到就是 0），页面不必自己补键；
    # 将来多出别的来源（例如 by=api）再动态加键，不丢数据。
    inq_by_channel = {"web": 0, "device": 0, "agent": 0}
    for r in inq_ch_rows:
        inq_by_channel[r["ch"]] = r["n"]
    inq_responded = int(inq_resp["n"] or 0)
    inq_avg_s = inq_resp["avg_s"]
    return JSONResponse(status_code=200, content={
        "code": "OK", "ok": True, "device_id": device_id or None,
        "policy": vision_policy(),
        "total": total,
        "by_decision": {d: by_decision.get(d, 0) for d in VISION_DECISIONS},
        "by_label": by_label,
        "review": {"reviewed": reviewed, "correct": correct, "wrong": wrong,
                   "unknown": unsure,
                   "accuracy": round(correct / reviewed, 4) if reviewed else None},
        "high_confidence": {
            "total": len(high), "wrong": high_wrong,
            "wrong_rate": round(high_wrong / len(high), 4) if high else None,
        },
        "confusion": confusion,
        "inquiries": {
            "total": inq_total,
            "by_status": {s: inq_by_status.get(s, 0) for s in EVENT_STATUSES},
            "pending": inq_by_status.get(EVENT_STATUS_PENDING, 0),
            "confirmed": inq_by_status.get(EVENT_STATUS_COMPLETED, 0),
            "ignored": inq_by_status.get(EVENT_STATUS_CANCELLED, 0),
            "unanswered": inq_by_status.get(EVENT_STATUS_EXPIRED, 0),
            # 「协同」的三个量化口：谁回的、回得多快、回了多少
            "by_channel": inq_by_channel,
            "responded": inq_responded,
            "responded_rate": round(inq_responded / inq_total, 4) if inq_total else None,
            "avg_response_s": round(inq_avg_s, 1) if inq_avg_s is not None else None,
            "enabled": VISION_INQUIRY_ENABLED,
            "cooldown_s": VISION_INQUIRY_COOLDOWN_S,
        },
    })


# ---------------------------------------------------------------------------
# 摄像头实时直播路由（板端长按 Button A：内存态最新帧，不落盘 / 不入库 / 不建任务）
#
#   POST /api/v1/live       板端推一帧 JPEG（body 即图片字节，Content-Type: image/jpeg）
#   GET  /api/v1/live       推流状态（active / seq / age_ms / 分辨率 / 已知设备列表）
#   GET  /api/v1/live/frame 最新一帧 JPEG 字节（Web 的 <img src> 直接指向本接口）
#
# 与 /api/v1/photos 的区别：照片是「一次事件」，要入库、要幂等、要能删；
# 直播是「连续流」，只保留最新一帧 —— 丢帧无所谓（下一帧 250 ms 后就到），
# 因此这里刻意不写数据库（否则 1-2 fps × 多设备会瞬间把库和磁盘刷爆）。
# ---------------------------------------------------------------------------
def _live_entry_view(entry, now=None):
    """内存帧 → 对外状态结构（active 由帧龄判定：超过 LIVE_TIMEOUT_S 视为已停止）。"""
    if entry is None:
        return None
    now = time.time() if now is None else now
    age = max(0.0, now - float(entry["received_at"]))
    return {
        "active": age <= LIVE_TIMEOUT_S,
        "seq": entry["seq"],
        "age_ms": int(round(age * 1000)),
        "width": entry.get("width"),
        "height": entry.get("height"),
        "bytes": len(entry.get("jpeg") or b""),
        "ts_ms": entry.get("ts_ms"),
        "ts_ms_str": _fmt_epoch_ms(entry["ts_ms"]) if entry.get("ts_ms") else None,
        "received_at": entry["received_at"],
        "received_at_str": _fmt_time(entry["received_at"]),
        "ip": entry.get("ip"),
    }


def _live_int_param(qp, name):
    """可选整数查询参数：缺失/空 → None；非法 → 'INVALID'（调用方返回 400）。"""
    value = qp.get(name)
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return "INVALID"


def _live_device_id_error(device_id):
    """直播接口的 device_id 校验（与 upload/photos/tasks/events 同一套白名单）。

    为什么直播也要卡：device_id 会被原样回吐给 Web（GET /api/v1/live 的 devices[]）。
    前端目前一律走 textContent，所以这不构成 XSS；但「只剩一层前端防线」不该是设计 ——
    服务端卡一次才是纵深防御，顺带避免同一台板子因拼写差异在内存态里被记成两台。
    """
    if len(device_id) > MAX_DEVICE_ID_LEN:
        return f"'device_id' too long (max {MAX_DEVICE_ID_LEN})"
    if not _device_id_ok(device_id):
        return ("invalid 'device_id' (only letters, digits, '.', '-' and '_'"
                " are accepted)")
    return None


def _live_prune_locked(now):
    """丢掉超龄设备（长时间没推流 ⇒ 连最后一帧也释放）。调用方必须已持有 _live_lock。"""
    for dev in [d for d, e in _live_frames.items()
                if now - float(e["received_at"]) > LIVE_STALE_EVICT_S]:
        _live_frames.pop(dev, None)
        print(f"[sensor-server] live: {dev!r} 已 {LIVE_STALE_EVICT_S}s 无新帧，释放其帧")


def _live_make_room_locked(device_id):
    """给新设备腾位置：仅当「设备是新的」且已达上限时，淘汰最久未推流的那台。

    只在写路径调用，读路径刻意不淘汰 —— 板端停推流后页面还能显示最后一帧
    （`active=false` 的「已停止（保留最后一帧）」），这是有意的 UX，见 LIVE_STALE_EVICT_S。
    """
    while device_id not in _live_frames and len(_live_frames) >= LIVE_MAX_DEVICES:
        oldest = min(_live_frames, key=lambda d: _live_frames[d]["received_at"])
        _live_frames.pop(oldest, None)
        print(f"[sensor-server] live: 设备数达上限 {LIVE_MAX_DEVICES}，淘汰最久未推流的"
              f" {oldest!r}（内存上界 ≈ {LIVE_MAX_DEVICES * LIVE_MAX_FRAME_BYTES // 1024} KiB）")


@app.post("/api/v1/live")
async def upload_live_frame(request: Request):
    """接收板端直播推流的一帧 JPEG，覆盖该设备在内存里的上一帧。

    查询参数：device_id(必填) · ts_ms(板端拍摄时刻 epoch ms, 可选) ·
    w / h(帧尺寸, 可选)。返回 201 + 全局单调 seq（Web 侧靠它判断「有新帧了」）。
    不落盘、不写库：直播状态只活在服务端进程的内存里。
    """
    if not _device_auth_ok(request):
        return _unauthorized()

    # 同上：先用 Content-Length 挡掉超大 body 再读（见 _read_body_limited）
    raw, too_large = await _read_body_limited(request, LIVE_MAX_FRAME_BYTES, "live frame")
    if too_large is not None:
        return too_large

    qp = request.query_params
    device_id = (qp.get("device_id") or "").strip()
    if not device_id:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False,
                     "error": "missing or empty 'device_id'"},
        )
    dev_err = _live_device_id_error(device_id)
    if dev_err is not None:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False, "error": dev_err},
        )
    if not raw:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False,
                     "error": "empty body (expect raw JPEG bytes)"},
        )
    if not raw.startswith(LIVE_JPEG_MAGIC):
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False,
                     "error": "body is not a JPEG (expect SOI marker FF D8 FF)"},
        )

    ts_ms = _live_int_param(qp, "ts_ms")
    width = _live_int_param(qp, "w")
    height = _live_int_param(qp, "h")
    if ts_ms == "INVALID" or width == "INVALID" or height == "INVALID":
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False,
                     "error": "ts_ms / w / h must be integers when present"},
        )
    # 范围与 /api/v1/photos 对齐（ts_ms>=0、宽高 1..8192）：这些值会原样进内存态、
    # 原样回吐给页面，负数/天文数字最终会显示成「1970-01-01」之类的东西。
    if ts_ms is not None and ts_ms < 0:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False,
                     "error": "invalid 'ts_ms' (expect a non-negative epoch ms)"},
        )
    if width is not None and not 1 <= width <= 8192:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False,
                     "error": "invalid 'w' (expect 1-8192)"},
        )
    if height is not None and not 1 <= height <= 8192:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False,
                     "error": "invalid 'h' (expect 1-8192)"},
        )

    global _live_seq
    with _live_lock:
        # 写路径是唯一腾内存的地方（读路径刻意不淘汰，见 _live_make_room_locked）：
        # 先释放超龄设备，再在设备数达上限时给新设备挤掉最久未推流的那台。
        _live_prune_locked(time.time())
        _live_make_room_locked(device_id)
        _live_seq += 1
        _live_frames[device_id] = {
            "jpeg": raw,
            "width": width,
            "height": height,
            "ts_ms": int(ts_ms) if ts_ms else int(time.time() * 1000),
            "received_at": time.time(),
            "seq": _live_seq,
            "ip": request.client.host if request.client else None,
        }
        seq = _live_seq
        entry = dict(_live_frames[device_id])

    return JSONResponse(
        status_code=201,
        content={
            "code": "OK",
            "ok": True,
            "device_id": device_id,
            "seq": seq,
            "bytes": len(raw),
            "received_at": entry["received_at"],
            "received_at_str": _fmt_time(entry["received_at"]),
        },
    )


@app.get("/api/v1/live")
def live_status(request: Request):
    """直播状态查询（Web 每轮轮询一次，决定是否刷新 <img> 与显示什么徽章）。

    ?device_id=（可选）：指定设备时，顶层字段即该设备状态（从未推流 → active=false，
    仍返回 200，页面据此显示「未推流」而不是报接口错误）。
    无论是否指定设备，devices 总列出已知设备（新帧在前），便于页面/脚本排查多设备。
    """
    qp = request.query_params
    device_id = (qp.get("device_id") or "").strip()
    if device_id:
        # 指定设备时同样走白名单（与写路径一致）：非法 device_id 不可能存在于内存态，
        # 直接 400 比回一个「从未推流」的 200 更准确。
        dev_err = _live_device_id_error(device_id)
        if dev_err is not None:
            return JSONResponse(
                status_code=400,
                content={"code": "INVALID", "ok": False, "error": dev_err},
            )

    now = time.time()
    with _live_lock:
        entries = {dev: dict(e) for dev, e in _live_frames.items()}

    view = _live_entry_view(entries.get(device_id), now) if device_id else None
    devices = []
    for dev, entry in sorted(entries.items(),
                             key=lambda kv: kv[1]["received_at"], reverse=True):
        devices.append({"device_id": dev, **_live_entry_view(entry, now)})

    return JSONResponse(
        status_code=200,
        content={
            "code": "OK",
            "ok": True,
            "device_id": device_id or None,
            "timeout_s": LIVE_TIMEOUT_S,
            "nominal_fps": LIVE_DEFAULT_FPS,
            "active": bool(view and view["active"]),
            "seq": view["seq"] if view else None,
            "age_ms": view["age_ms"] if view else None,
            "width": view["width"] if view else None,
            "height": view["height"] if view else None,
            "bytes": view["bytes"] if view else None,
            "ts_ms": view["ts_ms"] if view else None,
            "ts_ms_str": view["ts_ms_str"] if view else None,
            "received_at": view["received_at"] if view else None,
            "received_at_str": view["received_at_str"] if view else None,
            "ip": view["ip"] if view else None,
            "devices": devices,
        },
    )


@app.get("/api/v1/live/frame")
def live_frame(request: Request):
    """最新一帧 JPEG 字节（device_id 缺失/从未推流 → 400 / 404）。

    no-store：画面每帧都要重新取，浏览器缓存会让「实时画面」冻住。
    Web 侧额外带 &seq=（帧序号）做缓存兜底，服务端忽略该参数。
    """
    device_id = (request.query_params.get("device_id") or "").strip()
    if not device_id:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False,
                     "error": "missing or empty 'device_id'"},
        )
    dev_err = _live_device_id_error(device_id)
    if dev_err is not None:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False, "error": dev_err},
        )

    with _live_lock:
        entry = _live_frames.get(device_id)
        jpeg = entry["jpeg"] if entry else None
    if not jpeg:
        return JSONResponse(
            status_code=404,
            content={"code": "NO_FRAME", "ok": False,
                     "error": f"no live frame received from '{device_id}' yet"},
        )
    return Response(content=jpeg, media_type="image/jpeg",
                    headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------------------
# 按需采集任务路由（manual capture task）
#
# 注意：/api/v1/tasks/next 必须声明在 /api/v1/tasks/{request_id} 之前，
# 否则 "next" 会被当成 request_id 匹配掉（FastAPI 按声明顺序匹配路径）。
# ---------------------------------------------------------------------------
@app.post("/api/v1/tasks")
async def create_task(request: Request):
    """Web 下发任务：按需采集（capture）/ 暂停周期（pause）/ 恢复周期（resume）。

    去重：同 device + source + kind 若已有未终态任务，则不再新建，直接返回已有任务
    （duplicate=True），避免连点产生多个并行任务。去重键必须带 kind：否则一条待执行
    的 pause 会把后续的 capture 一直挡住。

    互斥：pause 与 resume 方向相反，两条同时排队会让板端按 created_at 顺序来回抖动，
    因此新建控制任务时把反方向那条未终态控制任务置 failed（superseded by newer
    control task）。
    """
    # 上限 + 解析合成一步（见 _read_json_limited）：Web 侧创建任务也没有过 body 上限。
    payload, bad = await _read_json_limited(request)
    if bad is not None:
        return bad

    ok, result = validate_task_request(payload)
    if not ok:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False, "error": result},
        )

    kind = result["kind"]
    is_control = kind in TASK_CONTROL_KINDS

    # 第 7 周：camera 任务先做权限决策，允许才建任务；拒绝也写 capture_audit。
    if kind == TASK_KIND_CAMERA:
        principal = capture_svc.resolve_principal(request)
        ip = request.client.host if request.client else None
        ua = request.headers.get("user-agent")
        try:
            row, decision, rid, duplicate = create_camera_task(
                result["device_id"], principal,
                timeout_s=result["timeout_s"], source=result["source"],
                unit=result["unit"], retention_days=result.get("retention_days"),
                origin=PHOTO_ORIGIN_WEB, ip=ip, user_agent=ua)
        except ValueError as e:
            return JSONResponse(status_code=400,
                                content={"code": "INVALID", "ok": False,
                                         "error": str(e)})
        except sqlite3.Error as e:
            return JSONResponse(status_code=500,
                                content={"code": "DB_ERROR", "ok": False,
                                         "error": f"create task failed: {e}"})
        if row is None:
            return JSONResponse(
                status_code=decision.status_code,
                content={"code": "FORBIDDEN" if decision.status_code == 403
                         else "UNAUTHORIZED",
                         "ok": False, "error": decision.reason,
                         "request_id": rid, "permission": {
                             "actor": principal.actor,
                             "auth_mode": principal.auth_mode,
                             "allowed": False,
                             "reason": decision.reason,
                         }},
            )
        conn = _connect()
        try:
            capture = _capture_for_task(conn, row["request_id"])
            link = _task_link_view(conn, result["device_id"], time.time())
        finally:
            conn.close()
        return JSONResponse(
            status_code=200 if duplicate else 201,
            content={"code": "DUPLICATE" if duplicate else "OK", "ok": True,
                     "duplicate": duplicate, "superseded": 0,
                     "task": _task_view(row, link), "capture": capture,
                     "permission": {
                         "actor": principal.actor,
                         "auth_mode": principal.auth_mode,
                         "allowed": True,
                     }},
        )

    conn = _connect()
    link = None
    try:
        # 先清超时，避免一个已过期任务把新任务挡在去重逻辑外
        _expire_stale_tasks(conn, result["device_id"])
        existing = conn.execute(
            "SELECT * FROM tasks WHERE device_id=? AND source=? AND kind=?"
            " AND status NOT IN ('completed','failed','timeout','cancelled')"
            " ORDER BY created_at ASC LIMIT 1",
            (result["device_id"], result["source"], kind),
        ).fetchone()
        if existing is not None:
            conn.commit()
            link = _task_link_view(conn, result["device_id"], time.time())
            return JSONResponse(
                status_code=200,
                content={"code": "DUPLICATE", "ok": True, "duplicate": True,
                         "task": _task_view(existing, link)},
            )

        now = time.time()
        superseded = 0
        # 互斥只对 pause/resume 这对「方向相反」的控制任务生效；preview 是独立
        # 开关，不取代任何其它控制任务，也不该被它们取代。
        if kind in (TASK_KIND_PAUSE, TASK_KIND_RESUME):
            other = (TASK_KIND_RESUME if kind == TASK_KIND_PAUSE
                     else TASK_KIND_PAUSE)
            cur = conn.execute(
                "UPDATE tasks SET status='failed', completed_at=?,"
                " error='superseded by newer control task'"
                " WHERE device_id=? AND source=? AND kind=?"
                " AND status NOT IN ('completed','failed','timeout','cancelled')",
                (now, result["device_id"], result["source"], other),
            )
            superseded = cur.rowcount

        request_id = uuid.uuid4().hex
        # trigger 供 uploads 侧统一口径：控制任务不产生批次，标记为 control。
        # 与 camera 共用 _insert_task_row，保证创建时的链路快照不会漏写。
        _insert_task_row(
            conn, result, kind,
            "manual" if not is_control else "control",
            now, request_id=request_id)
        conn.commit()
        row = conn.execute(
            "SELECT * FROM tasks WHERE request_id=?", (request_id,)
        ).fetchone()
        link = _task_link_view(conn, result["device_id"], time.time())
    except sqlite3.Error as e:
        conn.rollback()
        return JSONResponse(
            status_code=500,
            content={"code": "DB_ERROR", "ok": False,
                     "error": f"create task failed: {e}"},
        )
    finally:
        conn.close()

    return JSONResponse(
        status_code=201,
        content={"code": "OK", "ok": True, "duplicate": False,
                 "superseded": superseded,
                 "task": _task_view(row, link)},
    )


@app.get("/api/v1/tasks/next")
def next_task(request: Request):
    """板端轮询待执行任务：只返回本设备「submitted 且未过期」的最早一条。

    领取是原子的（UPDATE … WHERE status='submitted'），多板并发时也只会有一条
    成功进入 dispatched；过期任务在此既不触达也不会被下发。
    """
    if not _device_auth_ok(request):
        return _unauthorized()

    device_id = (request.query_params.get("device_id") or "").strip()
    if not device_id:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False, "error": "missing 'device_id'"},
        )
    gate = _sync_gate(device_id)
    if gate is not None:
        return gate

    conn = _connect()
    try:
        _expire_stale_tasks(conn, device_id)
        row = conn.execute(
            "SELECT request_id FROM tasks WHERE device_id=? AND status='submitted'"
            " AND expires_at >= ? ORDER BY created_at ASC LIMIT 1",
            (device_id, time.time()),
        ).fetchone()
        if row is None:
            conn.commit()
            return JSONResponse(status_code=200,
                                content={"ok": True, "found": False})
        now = time.time()
        cur = conn.execute(
            "UPDATE tasks SET status='dispatched', dispatched_at=?"
            " WHERE request_id=? AND status='submitted'",
            (now, row["request_id"]),
        )
        if cur.rowcount == 1:
            capture_svc.mark_dispatched(conn, row["request_id"], now)
        conn.commit()
        if cur.rowcount != 1:
            # 已被其它请求领走
            return JSONResponse(status_code=200,
                                content={"ok": True, "found": False})
        task = conn.execute(
            "SELECT * FROM tasks WHERE request_id=?", (row["request_id"],)
        ).fetchone()
    finally:
        conn.close()

    return JSONResponse(
        status_code=200,
        content={"ok": True, "found": True, "task": _task_view(task)},
    )


@app.get("/api/v1/tasks")
def list_tasks(request: Request):
    """任务列表（默认最近 20 条，可按 device_id 过滤），供 Web 追踪任务。"""
    device_id = (request.query_params.get("device_id") or "").strip()
    try:
        limit = int(request.query_params.get("limit", 20))
    except (TypeError, ValueError):
        limit = 20
    limit = max(1, min(100, limit))

    conn = _connect()
    try:
        _expire_stale_tasks(conn, device_id or None)
        sql = "SELECT * FROM tasks"
        args = []
        if device_id:
            sql += " WHERE device_id=?"
            args.append(device_id)
        sql += " ORDER BY created_at DESC LIMIT ?"
        args.append(limit)
        rows = conn.execute(sql, args).fetchall()
        caps = capture_svc.sessions_by_request_ids(
            conn, [r["request_id"] for r in rows])
        link = (_task_link_view(conn, device_id, time.time())
                if device_id else None)
        conn.commit()
    finally:
        conn.close()

    tasks = []
    for r in rows:
        item = _task_view(r, link)
        cap_row = caps.get(r["request_id"])
        item["capture"] = _capture_view(cap_row) if cap_row is not None else None
        tasks.append(item)
    return JSONResponse(
        status_code=200,
        content={"ok": True, "device_id": device_id or None,
                 "count": len(rows), "tasks": tasks},
    )


@app.get("/api/v1/tasks/{request_id}")
def get_task(request_id: str):
    """按 request_id 查询任务状态（含关联上传摘要），Web 轮询任务进度用。"""
    conn = _connect()
    try:
        _expire_stale_tasks(conn)
        row = conn.execute(
            "SELECT * FROM tasks WHERE request_id=?", (request_id,)
        ).fetchone()
        upload = None
        if row is not None and row["upload_id"]:
            up = conn.execute(
                "SELECT id, device_id, request_id, trigger, sample_count, ts_ms,"
                " received_at FROM uploads WHERE id=?",
                (row["upload_id"],),
            ).fetchone()
            if up is not None:
                upload = dict(up)
                upload["received_at_str"] = _fmt_time(up["received_at"])
        # camera 任务没有 upload，但有照片：把最近一张带上，页面就能直接显示缩略图
        photo = None
        if row is not None:
            ph = conn.execute(
                "SELECT id, ts_ms, received_at, bytes, width, height, note"
                " FROM photos WHERE request_id=? AND purged_at IS NULL"
                " ORDER BY id DESC LIMIT 1",
                (request_id,),
            ).fetchone()
            if ph is not None:
                photo = _photo_view(ph)
        capture = _capture_for_task(conn, request_id)
        link = (_task_link_view(conn, row["device_id"], time.time())
                if row is not None else None)
        conn.commit()
    finally:
        conn.close()

    if row is None:
        return JSONResponse(
            status_code=404,
            content={"code": "NOT_FOUND", "ok": False,
                     "error": f"unknown request_id: {request_id}"},
        )
    return JSONResponse(status_code=200,
                        content={"ok": True, "task": _task_view(row, link),
                                 "upload": upload, "photo": photo,
                                 "capture": capture})


@app.post("/api/v1/tasks/{request_id}/cancel")
def cancel_task(request_id: str, request: Request):
    """用户取消任务（第 15 周）：非终态 → cancelled 终态，幂等。

    * 已 cancelled：200 + idempotent=true（不改时间戳）；
    * 其他终态（completed/failed/timeout）：409 CONFLICT，不可回退；
    * /api/v1/tasks/next 查询本身排除终态，取消后板端不会再领到该任务；
    * 取消后若板端迟到上传/回执到达：数据作为历史入库并标 late_for_task=1，
      任务状态保持 cancelled（见 store_upload / applied_task）。
    """
    conn = _connect()
    try:
        _expire_stale_tasks(conn)
        now = time.time()
        row = conn.execute(
            "SELECT * FROM tasks WHERE request_id=?", (request_id,)
        ).fetchone()
        if row is None:
            conn.rollback()
            return JSONResponse(
                status_code=404,
                content={"code": "NOT_FOUND", "ok": False,
                         "error": f"unknown request_id: {request_id}"},
            )
        status = row["status"]
        if status == "cancelled":
            conn.commit()
            return JSONResponse(status_code=200, content={
                "code": "OK", "ok": True, "cancelled": True,
                "idempotent": True, "task": _task_view(row)})
        if status in TASK_TERMINAL_STATES:
            conn.commit()
            return JSONResponse(status_code=409, content={
                "code": "CONFLICT", "ok": False,
                "error": f"task is already {status} and cannot be cancelled",
                "task": _task_view(row)})
        cur = conn.execute(
            "UPDATE tasks SET status='cancelled', completed_at=?,"
            " error='cancelled by user' WHERE request_id=?"
            " AND status NOT IN ('completed','failed','timeout','cancelled')",
            (now, request_id),
        )
        if cur.rowcount == 1:
            capture_svc.mark_failed(conn, request_id, "cancelled by user", now)
            _audit_task_receipt(
                conn, request_id, row["device_id"], "cancel", True, 200, "OK",
                detail="cancelled by user", received_at=now,
                ip=request.client.host if request.client else None, source="web")
        conn.commit()
        row = conn.execute(
            "SELECT * FROM tasks WHERE request_id=?", (request_id,)
        ).fetchone()
    finally:
        conn.close()
    return JSONResponse(status_code=200, content={
        "code": "OK", "ok": True, "cancelled": row["status"] == "cancelled",
        "idempotent": cur.rowcount != 1, "task": _task_view(row)})


@app.get("/api/v1/captures")
def list_captures(request: Request):
    """采集权限/审计列表（第 7 周）：一次采集一行，含权限、时间和状态。"""
    qp = request.query_params
    device_id = (qp.get("device_id") or "").strip()
    state = (qp.get("state") or "").strip()
    if state and state not in capture_svc.STATE_CN:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False,
                     "error": f"invalid 'state': {state}"},
        )
    try:
        limit = int(qp.get("limit", 50))
    except (TypeError, ValueError):
        limit = 50
    limit = max(1, min(limit, 200))
    conn = _connect()
    try:
        rows = capture_svc.list_sessions(conn, device_id or None,
                                         state or None, limit)
    finally:
        conn.close()
    return JSONResponse(status_code=200, content={
        "code": "OK", "ok": True,
        "device_id": device_id or None,
        "count": len(rows),
        "captures": [_capture_view(r) for r in rows],
    })


@app.get("/api/v1/captures/{request_id}")
def capture_detail(request_id: str):
    """单条采集 + 只追加的审计流水。"""
    conn = _connect()
    try:
        row = capture_svc.get_session(conn, request_id)
        audit = capture_svc.list_audit(conn, request_id)
    finally:
        conn.close()
    if row is None:
        return JSONResponse(
            status_code=404,
            content={"code": "NOT_FOUND", "ok": False,
                     "error": f"unknown capture: {request_id}"},
        )
    return JSONResponse(status_code=200, content={
        "code": "OK", "ok": True,
        "capture": _capture_view(row),
        "audit": [_capture_audit_view(a) for a in audit],
    })


@app.get("/api/v1/auth/status")
def auth_status(request: Request):
    """当前请求的权限模式/主体；不返回任何 Token 值。"""
    principal = capture_svc.resolve_principal(request)
    return JSONResponse(status_code=200, content={
        "code": "OK", "ok": True,
        "auth": capture_svc.auth_status(principal),
    })


@app.post("/api/v1/tasks/{request_id}/ack")
def ack_task(request_id: str, request: Request):
    """板端回执「已收到任务」（可选步骤；不回执也能靠上传完成）。"""
    if not _device_auth_ok(request):
        return _unauthorized()

    conn = _connect()
    try:
        _expire_stale_tasks(conn)
        now = time.time()
        cur = conn.execute(
            "UPDATE tasks SET status='acked', acked_at=?"
            " WHERE request_id=? AND status IN ('submitted','dispatched')",
            (now, request_id),
        )
        if cur.rowcount == 1:
            capture_svc.mark_acked(conn, request_id, now)
        row = conn.execute(
            "SELECT * FROM tasks WHERE request_id=?", (request_id,)
        ).fetchone()
        if row is not None:
            # 旧回执保护（第 15 周）：已终态/已 ack 的任务不被迟到 ack 改写，只记审计。
            _audit_task_receipt(
                conn, request_id, row["device_id"], "ack",
                cur.rowcount == 1, 200 if cur.rowcount == 1 else 409,
                "OK" if cur.rowcount == 1 else "CONFLICT",
                detail=f"task status {row['status']}", received_at=now,
                ip=request.client.host if request.client else None)
        conn.commit()
    finally:
        conn.close()

    if row is None:
        return JSONResponse(
            status_code=404,
            content={"code": "NOT_FOUND", "ok": False,
                     "error": f"unknown request_id: {request_id}"},
        )
    if cur.rowcount != 1:
        return JSONResponse(
            status_code=409,
            content={"code": "CONFLICT", "ok": False,
                     "error": f"task is already {row['status']}",
                     "task": _task_view(row)},
        )
    return JSONResponse(status_code=200,
                        content={"ok": True, "updated": True,
                                 "task": _task_view(row)})


@app.post("/api/v1/tasks/{request_id}/fail")
async def fail_task(request_id: str, request: Request):
    """板端上报任务失败（达不到采集节拍 / 上传交接失败 / 任务已过期等）。"""
    if not _device_auth_ok(request):
        return _unauthorized()

    # 先卡上限再解析：body 非法（或不是对象）沿用原来的「空 reason」语义，
    # 但超大 body 直接 413 —— 这个接口过去完全没有上限（见 _read_body_limited）。
    body_raw, too_large = await _read_body_limited(request, MAX_JSON_BODY_BYTES)
    if too_large is not None:
        return too_large
    reason = ""
    try:
        body = json.loads(body_raw.decode("utf-8"))
        if isinstance(body, dict):
            reason = str(body.get("error") or body.get("reason") or "").strip()
    except Exception:
        reason = ""
    if not reason:
        reason = "device reported failure"
    reason = reason[:256]

    conn = _connect()
    try:
        _expire_stale_tasks(conn)
        now = time.time()
        cur = conn.execute(
            "UPDATE tasks SET status='failed', completed_at=?, error=?"
            " WHERE request_id=? AND status NOT IN ('completed','failed','timeout','cancelled')",
            (now, reason, request_id),
        )
        if cur.rowcount == 1:
            capture_svc.mark_failed(conn, request_id, reason, now)
        row = conn.execute(
            "SELECT * FROM tasks WHERE request_id=?", (request_id,)
        ).fetchone()
        if row is not None:
            # 终态不被迟到 fail 覆盖（第 15 周）：WHERE 已排除终态，这里记审计。
            _audit_task_receipt(
                conn, request_id, row["device_id"], "fail",
                cur.rowcount == 1, 200 if cur.rowcount == 1 else 409,
                "OK" if cur.rowcount == 1 else "CONFLICT",
                detail=reason if cur.rowcount == 1 else f"task status {row['status']}",
                received_at=now,
                ip=request.client.host if request.client else None)
        conn.commit()
    finally:
        conn.close()

    if row is None:
        return JSONResponse(
            status_code=404,
            content={"code": "NOT_FOUND", "ok": False,
                     "error": f"unknown request_id: {request_id}"},
        )
    if cur.rowcount != 1 and row["status"] not in TASK_TERMINAL_STATES:
        return JSONResponse(
            status_code=409,
            content={"code": "CONFLICT", "ok": False,
                     "error": f"task is already {row['status']}",
                     "task": _task_view(row)},
        )
    return JSONResponse(status_code=200,
                        content={"ok": True, "updated": bool(cur.rowcount),
                                 "task": _task_view(row)})


@app.post("/api/v1/tasks/{request_id}/applied")
async def applied_task(request_id: str, request: Request):
    """板端确认「控制任务已生效」（pause / resume / preview）。

    控制任务不产生观测数据，所以无法像采集任务那样靠带 request_id 的上传收尾，
    改由板端在真的切换了周期上报开关之后调用本接口。服务端在同一事务里：
      1) 把任务置 completed（终态）；
      2) 写 device_control —— 这是「当前是否真的暂停」的真相源，页面直接查它，
         而不是靠「periodic 批次数为 0」这种间接信号反推。

    可选 body: {"paused_until_ms": <epoch ms>}：板端带上自己定时器的终点，服务端
    在校验合理后优先采用，这样页面倒计时与板端自愈恢复时刻一致；不合理则回退到
    now + duration_s。

    采集任务（kind=capture）调本接口一律 409 WRONG_KIND：它必须靠上传收尾，
    否则会出现「任务 completed 但一个样本都没有」的假完成。
    """
    if not _device_auth_ok(request):
        return _unauthorized()

    # 先卡上限再解析（见 _read_body_limited）：解析失败沿用原来的「无可选 body」语义。
    body_raw, too_large = await _read_body_limited(request, MAX_JSON_BODY_BYTES)
    if too_large is not None:
        return too_large
    reported_until_ms = None
    applied_at_ms = None
    try:
        body = json.loads(body_raw.decode("utf-8"))
        if isinstance(body, dict):
            raw = body.get("paused_until_ms")
            if isinstance(raw, (int, float)) and not isinstance(raw, bool):
                reported_until_ms = float(raw)
            raw_at = body.get("applied_at_ms")
            if isinstance(raw_at, (int, float)) and not isinstance(raw_at, bool):
                applied_at_ms = int(raw_at)
    except Exception:
        reported_until_ms = None
        applied_at_ms = None

    now = time.time()
    # 板端自报「生效时刻」只有可信时钟才采信：像真实 epoch 且不超前于服务端接收时刻。
    trusted_applied_ms = None
    if (applied_at_ms is not None and applied_at_ms >= EPOCH_SANE_MS
            and (applied_at_ms / 1000.0) <= now + CLOCK_SKEW_TOL_S):
        trusted_applied_ms = int(applied_at_ms)
    ip = request.client.host if request.client else None
    conn = _connect()
    try:
        _expire_stale_tasks(conn)
        row = conn.execute(
            "SELECT * FROM tasks WHERE request_id=?", (request_id,)
        ).fetchone()
        if row is None:
            conn.rollback()
            return JSONResponse(
                status_code=404,
                content={"code": "NOT_FOUND", "ok": False,
                         "error": f"unknown request_id: {request_id}"},
            )

        task = dict(row)
        kind = task.get("kind") or TASK_KIND_CAPTURE
        if kind not in TASK_CONTROL_KINDS:
            conn.rollback()
            return JSONResponse(
                status_code=409,
                content={"code": "WRONG_KIND", "ok": False,
                         "error": (f"task {request_id} is kind='{kind}':采集任务由带"
                                   " request_id 的上传收尾（POST /api/v1/upload）"),
                         "task": _task_view(row)},
            )

        # 第 15 周：已取消任务收到 applied → 410 TASK_CANCELLED，只记审计，
        # 绝不改任务状态、绝不写 device_control（取消后的迟到回执不能把暂停/恢复
        # 翻过来）。
        if task["status"] == "cancelled":
            _audit_task_receipt(
                conn, request_id, task["device_id"], "applied", False, 410,
                "TASK_CANCELLED", detail="applied after cancel; audit only",
                applied_at_ms=trusted_applied_ms, received_at=now, ip=ip)
            conn.commit()
            return JSONResponse(
                status_code=410,
                content={
                    "code": "TASK_CANCELLED", "ok": False,
                    "error": "task was cancelled; applied receipt recorded for audit only",
                    "audit": True, "late_receipt": False,
                    "applied_at_ms": trusted_applied_ms,
                    "task": _task_view(row),
                },
            )

        # 已过期（惰性超时已置 timeout 或已过 expires_at）：只有板端可信时钟自报的
        # applied_at_ms ≤ expires_at 才作为「迟到但确实在有效期内生效」接受并记
        # late_receipt；否则 410 TASK_EXPIRED，仅审计，不碰 device_control。
        expires_ms = float(task["expires_at"]) * 1000.0
        expired_now = task["status"] == "timeout" or now > float(task["expires_at"])
        late_receipt = False
        if expired_now:
            if trusted_applied_ms is not None and trusted_applied_ms <= expires_ms:
                late_receipt = True
            else:
                _audit_task_receipt(
                    conn, request_id, task["device_id"], "applied", False, 410,
                    "TASK_EXPIRED",
                    detail=("applied after expiry; audit only"
                            if trusted_applied_ms is None
                            else "applied_at_ms beyond expires_at; audit only"),
                    applied_at_ms=trusted_applied_ms, received_at=now, ip=ip)
                conn.commit()
                return JSONResponse(
                    status_code=410,
                    content={
                        "code": "TASK_EXPIRED", "ok": False,
                        "error": ("task expired before applied receipt"
                                  " (or applied_at_ms exceeds expires_at)"),
                        "audit": True, "late_receipt": False,
                        "applied_at_ms": trusted_applied_ms,
                        "task": _task_view(row),
                    },
                )

        if task["status"] == "failed":
            _audit_task_receipt(
                conn, request_id, task["device_id"], "applied", False, 409,
                "CONFLICT", detail="task already failed",
                applied_at_ms=trusted_applied_ms, received_at=now, ip=ip)
            conn.commit()
            return JSONResponse(
                status_code=409,
                content={"code": "CONFLICT", "ok": False,
                         "error": "task is already failed",
                         "task": _task_view(row)},
            )

        if task["status"] == "timeout" and late_receipt:
            cur = conn.execute(
                "UPDATE tasks SET status='completed', completed_at=?, error=NULL"
                " WHERE request_id=? AND status='timeout'",
                (now, request_id),
            )
        else:
            cur = conn.execute(
                "UPDATE tasks SET status='completed', completed_at=?"
                " WHERE request_id=?"
                " AND status NOT IN ('completed','failed','timeout','cancelled')",
                (now, request_id),
            )
        updated = cur.rowcount == 1

        prev = conn.execute(
            "SELECT * FROM device_control WHERE device_id=? AND source=?",
            (task["device_id"], task["source"]),
        ).fetchone()
        # 幂等重放保护：板端 POST 成功但响应丢失时会重试一次同一 request_id。
        # 任务已是 completed 且控制行就是这条任务写的 → 不再重写，否则每次重试都会
        # 把 paused_until 往后推，页面倒计时会比板端真实的自动恢复时刻更晚。
        replay = (not updated
                  and prev is not None
                  and prev["request_id"] == request_id)

        # 比它更新的控制任务已存在时不再覆盖（避免旧回执翻掉新决定）。
        # 取消/超时被拒的回执在上面已经返回，走不到这里。
        newer = conn.execute(
            "SELECT request_id FROM tasks WHERE device_id=? AND source=? AND kind IN"
            " ('pause','resume') AND created_at > ? LIMIT 1",
            (task["device_id"], task["source"], task["created_at"]),
        ).fetchone()
        stale = newer is not None

        # preview 只切换 LCD 预览开关，不写 periodic_paused（也不该翻掉暂停状态）
        if kind in (TASK_KIND_PAUSE, TASK_KIND_RESUME) and not stale and not replay:
            if kind == TASK_KIND_PAUSE:
                duration = float(task["duration_s"] or PAUSE_DEFAULT_S)
                until = now + duration
                if reported_until_ms is not None:
                    cand = reported_until_ms / 1000.0
                    # 只接受「不早于现在 5 s、不晚于服务端预期 + 60 s」的报告值
                    if (now - 5.0) <= cand <= (until + 60.0):
                        until = cand
                new_paused, new_until = 1, until
            else:
                new_paused, new_until = 0, None

            cur2 = conn.execute(
                "UPDATE device_control SET periodic_paused=?, paused_until=?,"
                " request_id=?, updated_at=? WHERE device_id=? AND source=?",
                (new_paused, new_until, request_id, now,
                 task["device_id"], task["source"]),
            )
            if cur2.rowcount == 0:
                conn.execute(
                    "INSERT INTO device_control (device_id, source, periodic_paused,"
                    " paused_until, request_id, updated_at) VALUES (?,?,?,?,?,?)",
                    (task["device_id"], task["source"], new_paused, new_until,
                     request_id, now),
                )
        # commit 必须放在 _control_view() 之后：它内部的惰性归零（device_control
        # 里到点的行置回未暂停）也是一次 UPDATE，若在它之前提交，这次归零会随
        # conn.close() 一起被回滚，等于白做。
        control = _control_view(conn, task["device_id"], task["source"])
        _audit_task_receipt(
            conn, request_id, task["device_id"], "applied", True, 200, "OK",
            detail=("late receipt accepted (applied_at_ms <= expires_at)"
                    if late_receipt else
                    ("replay" if replay else
                     ("stale: newer control task exists" if stale else "applied"))),
            applied_at_ms=trusted_applied_ms, received_at=now, ip=ip)
        row = conn.execute(
            "SELECT * FROM tasks WHERE request_id=?", (request_id,)
        ).fetchone()
        conn.commit()
    finally:
        conn.close()

    return JSONResponse(
        status_code=200,
        content={"code": "OK", "ok": True, "applied": True, "updated": updated,
                 "stale": stale, "replay": replay, "kind": kind,
                 "late_receipt": late_receipt,
                 "applied_at_ms": trusted_applied_ms,
                 "control": control, "task": _task_view(row)},
    )


@app.get("/api/v1/control")
def get_control(request: Request):
    """查询板端周期上报的暂停状态（Web「周期上报控制」卡片的真相源）。

    ?device_id=（必填）·&source=（可选，默认 qma6100p）

    paused_until 到点即自动恢复：本接口先做惰性归零再返回，因此不需要后台线程，
    也不怕服务重启。`remaining_s` 为剩余秒数（停止中才非空）。
    """
    device_id = (request.query_params.get("device_id") or "").strip()
    if not device_id:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False,
                     "error": "missing 'device_id'"},
        )
    if len(device_id) > MAX_DEVICE_ID_LEN:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False,
                     "error": f"'device_id' too long (max {MAX_DEVICE_ID_LEN})"},
        )
    source = (request.query_params.get("source") or TASK_DEFAULT_SOURCE)
    source = source.strip()[:MAX_SOURCE_LEN] or TASK_DEFAULT_SOURCE

    conn = _connect()
    try:
        control = _control_view(conn, device_id, source)
        conn.commit()          # 惰性归零可能改了行，提交以免下次读到旧值
    finally:
        conn.close()

    return JSONResponse(
        status_code=200,
        content={"code": "OK", "ok": True, "control": control},
    )


@app.post("/api/v1/events/trigger")
async def trigger_event(request: Request):
    """板端按键「触发」上报 —— 闭环的第一跳。

    方向与 tasks 相反：**板端发起、Web 接收**。板端在发这条请求之前就已经把
    LED 闪了、LCD 也改了（本地反馈不等网络），所以这里只负责「把事件登记到
    服务端」，让远端页面立刻显示出来。

    request_id 由板端生成并作为主键：同一次按键重试只会命中一条事件
    （返回 200 + idempotent=true），不会在页面上刷出两条。
    """
    if not _device_auth_ok(request):
        return _unauthorized()

    # 上限 + 解析合成一步（见 _read_json_limited）：旧写法直接 await request.json()，
    # 这个接口没有任何 body 上限。
    payload, bad = await _read_json_limited(request)
    if bad is not None:
        return bad

    ok, result = validate_event_trigger(payload)
    if not ok:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False, "error": result},
        )

    gate = await run_in_threadpool(_sync_gate, result["device_id"])
    if gate is not None:
        return gate

    ip = request.client.host if request.client else None
    now = time.time()
    conn = _connect()
    try:
        _expire_stale_events(conn, result["device_id"])
        existing = conn.execute(
            "SELECT * FROM events WHERE request_id=?", (result["request_id"],)
        ).fetchone()
        if existing is not None:
            conn.commit()
            # 板端重试（同一 request_id 再发一次）：不新建、不改状态，
            # 直接把当前状态回给板端，让它自行对齐。
            return JSONResponse(
                status_code=200,
                content={"code": "DUPLICATE", "ok": True, "idempotent": True,
                         "event": _event_view(existing)},
            )

        conn.execute(
            "INSERT INTO events (request_id, device_id, source, kind, status,"
            " created_at, device_ts_ms, expires_at, ip, note)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                result["request_id"],
                result["device_id"],
                result["source"],
                result["kind"],
                EVENT_STATUS_PENDING,
                now,
                result["device_ts_ms"],
                now + EVENT_DEFAULT_TTL_S,
                ip,
                result["note"],
            ),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM events WHERE request_id=?", (result["request_id"],)
        ).fetchone()
    except sqlite3.Error as e:
        conn.rollback()
        return JSONResponse(
            status_code=500,
            content={"code": "DB_ERROR", "ok": False,
                     "error": f"create event failed: {e}"},
        )
    finally:
        conn.close()

    return JSONResponse(
        status_code=201,
        content={"code": "OK", "ok": True, "idempotent": False,
                 "event": _event_view(row)},
    )


@app.post("/api/v1/events/respond")
async def respond_event(request: Request):
    """回应 / 取消 / 确认完成 —— 闭环的收口，板端与 Web 共用这一条接口。

    body: {"request_id": "…", "action": "accept|cancel|confirm", "by": "device|web"}

      accept  → ack       （板端单击「回应键」，或页面点「回应」）
      cancel  → cancelled （板端长按「回应键」，或页面点「取消」）
      confirm → completed （页面点「确认完成」；板端也能发，语义是「我这边结束了」）

    转移规则刻意收紧：终态不可再变（重复发同一动作幂等返回 200，
    发冲突动作返回 409），避免板端连点把状态来回翻。
    """
    # 上限 + 解析合成一步（见 _read_json_limited）：这个接口过去也没有 body 上限。
    payload, bad = await _read_json_limited(request)
    if bad is not None:
        return bad

    request_id = payload.get("request_id")
    if not isinstance(request_id, str) or not request_id.strip():
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False,
                     "error": "missing or empty 'request_id'"},
        )
    request_id = request_id.strip()

    action = payload.get("action")
    if not isinstance(action, str) or action.strip().lower() not in EVENT_ACTION_TO_STATUS:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False,
                     "error": "'action' must be one of accept / cancel / confirm"},
        )
    action = action.strip().lower()
    target = EVENT_ACTION_TO_STATUS[action]

    by = payload.get("by")
    if not isinstance(by, str) or by.strip().lower() not in ("device", "web"):
        # 默认当成 Web 侧（板端会显式带 by=device）
        by = "web"
    else:
        by = by.strip().lower()

    note = payload.get("note")
    note = note.strip()[:EVENT_MAX_NOTE_LEN] if isinstance(note, str) else None

    conn = _connect()
    try:
        _expire_stale_events(conn)
        row = conn.execute(
            "SELECT * FROM events WHERE request_id=?", (request_id,)
        ).fetchone()
        if row is None:
            conn.commit()
            return JSONResponse(
                status_code=404,
                content={"code": "NOT_FOUND", "ok": False,
                         "error": f"unknown request_id '{request_id}'"},
            )

        current = row["status"]

        # 幂等：重复发同一个动作直接返回当前状态，不改任何时间戳。
        if current == target:
            conn.commit()
            return JSONResponse(
                status_code=200,
                content={"code": "DUPLICATE", "ok": True, "idempotent": True,
                         "event": _event_view(row)},
            )

        # 终态不可回退（expired 也不允许被改写）。
        if current in EVENT_TERMINAL_STATES:
            conn.commit()
            return JSONResponse(
                status_code=409,
                content={"code": "CONFLICT", "ok": False,
                         "error": f"event is already '{current}' and cannot become '{target}'",
                         "event": _event_view(row)},
            )

        now = time.time()
        terminal = target in EVENT_TERMINAL_STATES
        conn.execute(
            "UPDATE events SET status=?, responded_at=?, response=?, responded_by=?,"
            " closed_at=?, note=COALESCE(?, note) WHERE request_id=?",
            (target, now, action, by,
             now if terminal else None,
             note, request_id),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM events WHERE request_id=?", (request_id,)
        ).fetchone()
    except sqlite3.Error as e:
        conn.rollback()
        return JSONResponse(
            status_code=500,
            content={"code": "DB_ERROR", "ok": False,
                     "error": f"respond to event failed: {e}"},
        )
    finally:
        conn.close()

    # 第 9 周：回答主动询问「确认」= 确认并重拍。只有 vision_* 询问才附带建任务，
    # 板端按键事件的 confirm 语义不变（仍只是「我这边结束了」）。
    # 刻意放在 events 连接关闭之后：重拍任务自己开连接写库，不与本次响应抢写锁。
    recapture = None
    if (target == EVENT_STATUS_COMPLETED
            and str(row["kind"] or "").startswith(VISION_INQUIRY_PREFIX)):
        try:
            recapture = _task_view(_create_recapture_task(
                row["device_id"], capture_svc.resolve_principal(request)))
        except (ValueError, PermissionError, sqlite3.Error) as e:
            # 询问已收口，重拍建失败不该把响应变成 500：原因带回页面即可。
            print(f"[sensor-server] vision: 询问 {request_id} 确认后建重拍任务失败: {e}")

    return JSONResponse(
        status_code=200,
        content={"code": "OK", "ok": True, "idempotent": False,
                 "event": _event_view(row), "recapture_task": recapture},
    )


@app.get("/api/v1/events/status")
def event_status(request: Request):
    """板端轮询闭环事件的最新状态 —— 闭环的最后一跳。

    两种用法：
      ?device_id=…&request_id=…  查指定事件（板端持号轮询，最常用）
      ?device_id=…               查该设备最近一条事件（便于联调时确认板端与
                                 服务端看到的是同一条）

    为了让板端只做最简解析，响应里除了完整 event 还额外给一个顶层 `status`。
    未知 request_id 返回 200 + found=false（而不是 404）：板端每 1 s 轮询一次，
    这类「还没登记上」是正常过渡态，不该在板端日志里刷成错误。
    """
    if not _device_auth_ok(request):
        return _unauthorized()

    device_id = (request.query_params.get("device_id") or "").strip()
    if not device_id:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False, "error": "missing 'device_id'"},
        )
    request_id = (request.query_params.get("request_id") or "").strip()

    conn = _connect()
    try:
        # 惰性过期改了行就必须提交：sqlite 在 conn.close() 时会回滚未提交事务，
        # 只靠同连接内的 SELECT 是"看得见、留不下"（响应看着对，磁盘上还是 pending）。
        _expire_stale_events(conn, device_id)
        conn.commit()
        if request_id:
            row = conn.execute(
                "SELECT * FROM events WHERE request_id=? AND device_id=?",
                (request_id, device_id),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM events WHERE device_id=?"
                " ORDER BY created_at DESC LIMIT 1",
                (device_id,),
            ).fetchone()
    finally:
        conn.close()

    if row is None:
        return JSONResponse(
            status_code=200,
            content={"ok": True, "found": False, "status": None,
                     "event": None},
        )

    view = _event_view(row)
    return JSONResponse(
        status_code=200,
        content={"ok": True, "found": True, "status": view["status"],
                 "event": view},
    )


@app.get("/api/v1/events")
def list_events(request: Request):
    """闭环事件列表（新的在前）—— 供 Web「闭环事件」卡片渲染。

    ?device_id=…  只看某台设备；?limit=n（1-200，默认 20）
    ?active=1     只看未终态的（待处理/已回应），用于页面顶部「有事件待处理」提示
    ?kind=…       只看某一类型（alert=板端按键，vision_*=视觉主动询问）
    """
    device_id = (request.query_params.get("device_id") or "").strip()
    try:
        limit = int(request.query_params.get("limit", EVENT_DEFAULT_LIMIT))
    except (TypeError, ValueError):
        limit = EVENT_DEFAULT_LIMIT
    limit = max(1, min(EVENT_MAX_LIMIT, limit))

    only_active = (request.query_params.get("active") or "").strip() in ("1", "true", "yes")
    kind = (request.query_params.get("kind") or "").strip()[:EVENT_MAX_KIND_LEN]

    where = " WHERE 1=1"
    where_args = []
    if device_id:
        where += " AND device_id = ?"
        where_args.append(device_id)
    if kind:
        where += " AND kind = ?"
        where_args.append(kind)
    if only_active:
        where += " AND status IN ('pending','ack')"

    sql = "SELECT * FROM events" + where + " ORDER BY created_at DESC LIMIT ?"
    args = where_args + [limit]

    conn = _connect()
    try:
        _expire_stale_events(conn, device_id or None)
        conn.commit()          # 同上：不提交则过期状态不落库
        rows = conn.execute(sql, args).fetchall()
        # 计数走同一套 WHERE（只去掉 LIMIT），不受列表截断影响。
        # 旧实现直接数 rows：一旦待处理事件被 limit 条更新的已终态事件挤出
        # 窗口，徽章会显示绿色的"最近 N 条"，静默丢掉真正的待处理项。
        count_sql = "SELECT COUNT(*) AS n FROM events" + where
        total = conn.execute(count_sql, where_args).fetchone()["n"]
        pending = conn.execute(
            count_sql + " AND status = ?",
            where_args + [EVENT_STATUS_PENDING]).fetchone()["n"]
    finally:
        conn.close()

    events = [_event_view(r) for r in rows]
    return JSONResponse(
        status_code=200,
        content={"code": "OK", "ok": True, "count": len(events),
                 "total": total,
                 "pending": pending,
                 "limit": limit,
                 "events": events},
    )


@app.get("/api/v1/health")
def health():
    """服务健康状态 + 汇总，便于验证/排错。"""
    try:
        conn = _connect()
        try:
            # 所有统计型 SELECT 之前先做惰性过期（README 注意事项 14），且必须
            # 提交：tasks 与 events 各扫一次，否则 health 的汇总口径会和
            # GET /api/v1/tasks、GET /api/v1/events 打架（显示"待处理 2 条"、
            # 列表只返回 1 条）。不 commit 的话过期 UPDATE 会被 conn.close() 回滚，
            # 于是每条读路径都重算一遍、状态永远落不了库。
            _expire_stale_tasks(conn)
            _expire_stale_events(conn)
            _expire_stale_photos(conn)
            conn.commit()
            n_uploads = conn.execute(
                "SELECT COUNT(*) FROM uploads"
            ).fetchone()[0]
            n_samples = conn.execute(
                "SELECT COUNT(*) FROM samples"
            ).fetchone()[0]
            dev_rows = conn.execute(
                "SELECT DISTINCT device_id FROM uploads"
            ).fetchall()
            task_rows = conn.execute(
                "SELECT status, COUNT(*) AS n FROM tasks GROUP BY status"
            ).fetchall()
            n_photos = conn.execute(
                "SELECT COUNT(*) FROM photos WHERE purged_at IS NULL"
            ).fetchone()[0]
            last_photo = conn.execute(
                "SELECT id, device_id, ts_ms, received_at, bytes, width, height"
                " FROM photos WHERE purged_at IS NULL ORDER BY id DESC LIMIT 1"
            ).fetchone()
            last = conn.execute(
                "SELECT device_id, ts_ms, received_at, sample_count, source, unit"
                " FROM uploads ORDER BY received_at DESC LIMIT 1"
            ).fetchone()
            # 事件/任务的惰性过期已在函数开头统一做完（见那里的注释）。
            event_rows = conn.execute(
                "SELECT status, COUNT(*) AS n FROM events GROUP BY status"
            ).fetchall()
            last_event = conn.execute(
                "SELECT * FROM events ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error as e:
        return JSONResponse(
            status_code=500, content={"status": "error", "error": str(e)}
        )

    latest = None
    if last:
        latest = {
            "device_id": last["device_id"],
            "source": last["source"],
            "unit": last["unit"],
            "ts_ms": last["ts_ms"],
            "received_at": last["received_at"],
            "received_at_str": _fmt_time(last["received_at"]),
            "sample_count": last["sample_count"],
        }
    latest_photo = None
    if last_photo:
        latest_photo = _photo_view(last_photo)
    return JSONResponse(
        status_code=200,
        content={
            "status": "ok",
            "db": DB_PATH,
            "total_uploads": n_uploads,
            "total_samples": n_samples,
            "devices": [r["device_id"] for r in dev_rows],
            "total_tasks": sum(r["n"] for r in task_rows),
            "tasks_by_status": {r["status"]: r["n"] for r in task_rows},
            "total_photos": n_photos,
            "photo_retention": dict(photo_retention_policy(),
                                    cleanup=dict(_photo_cleanup_state)),
            "latest_photo": latest_photo,
            "total_events": sum(r["n"] for r in event_rows),
            "events_by_status": {r["status"]: r["n"] for r in event_rows},
            "latest_event": _event_view(last_event) if last_event else None,
            "latest": latest,
        },
    )


# ---------------------------------------------------------------------------
# 多源状态区分（第 10 周）
#
#   POST /api/v1/observations   板端上报「某源现在好不好」（网络/时钟/IMU 自检…）
#   GET  /api/v1/sources        某台设备六个源的四态 + 数据年龄 + 归因明细
#   GET  /api/v1/observations   观测历史（下钻排障用）
#
# 刻意不动 /api/v1/devices：那个接口被页面每 800ms 轮询，必须保持轻量。
# 四态明细是「点开才看」的下钻接口，单独一条路由、单独一个页签。
# ---------------------------------------------------------------------------
def _observation_view(row):
    """observations 行 → 对外结构（附中文源名、对时可信标记、解析好的 metrics）。"""
    d = dict(row)
    ts = d.get("ts_ms")
    metrics = None
    if d.get("metrics"):
        try:
            metrics = json.loads(d["metrics"])
        except (ValueError, TypeError):
            metrics = None
    usable = bool(ts is not None and ts >= EPOCH_SANE_MS)
    observed_at, time_basis = _observation_clock(ts, d["received_at"])
    bf = _backfill_meta(ts, d["received_at"],
                        late_for_task=bool(d.get("late_for_task")))
    return {
        "id": d["id"],
        "device_id": d["device_id"],
        "source": d["source"],
        "source_cn": SOURCE_SPECS.get(d["source"], {}).get("cn", d["source"]),
        "ok": bool(d["ok"]),
        # 老行没有 outcome（升级前的库在迁移时已回填；内存里的旧对象没有就推导）。
        "outcome": (d.get("outcome")
                    or ("ok" if d["ok"] else "fail")),
        # device = 板端上报的事实；server_derived = 服务端算出来的结论（如位置查表）。
        "origin": (d.get("origin") or "device"),
        "detail": d.get("detail"),
        "metrics": metrics,
        "ts_ms": ts,
        "ts_ms_str": _fmt_epoch_ms(ts) if ts is not None else None,
        # 与 photos 同口径：板端未对时时 ts_ms 是 1970 起的开机秒数，不能当时刻用。
        "clock_synced": usable,
        # 新鲜度/年龄按「观测时刻」算：板端时刻可信时按原观测时间（补传回看当时），
        # 否则回退服务端接收时刻。received_at 仍原样保留供审计。
        "observed_at": observed_at,
        "observed_at_str": _fmt_time(observed_at),
        "time_basis": time_basis,
        "time_basis_cn": ("按原观测时间" if time_basis == "device"
                          else "按服务端接收时刻"),
        # 第 14 周：补传元数据（backfill_s / backfilled / origin_at*/received_at*）。
        "origin_at": bf["origin_at"],
        "origin_at_str": bf["origin_at_str"],
        "backfill_s": bf["backfill_s"],
        "backfilled": bf["backfilled"],
        "late_for_task": bf["late_for_task"],
        "msg_id": d.get("msg_id"),
        "received_at": d["received_at"],
        "received_at_str": _fmt_time(d["received_at"]),
        "ip": d.get("ip"),
    }


def _obs_latest(conn, device_id, source, ok=None, exclude_outcome=None):
    """某设备某源最近一条观测（ok=None 不限成败）。走 idx_obs_device_source。

    exclude_outcome 用于「取失败原因」：no_fix 行的 ok 也是 0，若不排除，
    「最近一次失败」会把一条无解观测抓来当归因，用户会看到自相矛盾的文案。
    """
    sql = "SELECT * FROM observations WHERE device_id=? AND source=?"
    args = [device_id, source]
    if ok is not None:
        sql += " AND ok=?"
        args.append(1 if ok else 0)
    if exclude_outcome is not None:
        sql += " AND COALESCE(outcome,'')<>?"
        args.append(exclude_outcome)
    # 最近一条按「观测时刻」排：补传的旧数据不能把当前最新状态顶掉。
    sql += f" ORDER BY {_obs_time_sql()} DESC, id DESC LIMIT 1"
    return conn.execute(sql, args).fetchone()


def _prune_observations(conn, device_id, source, now):
    """观测保留策略：写入时顺手删掉超龄行（惰性，不引入后台线程）。

    与 tasks/events 的惰性过期同一套路。观测是周期日志（板端每 60s 一条），
    不清理就会单调增长；按 (device_id, source) 删，不会误删别的设备/源。
    """
    if OBS_RETENTION_S <= 0:
        return
    conn.execute(
        "DELETE FROM observations WHERE device_id=? AND source=? AND received_at<?",
        (device_id, source, now - OBS_RETENTION_S))


def _task_fail_summary(conn, device_id, kind):
    """某类任务的失败次数 / 最近失败时刻 / 最近失败原因。

    completed_at 可能为空（板端没回执就超时了），退回 created_at：
    「什么时候失败的」宁可给个近似值，也不要因为缺一个字段就判成从未失败。
    """
    row = conn.execute(
        "SELECT COUNT(*) AS n, MAX(COALESCE(completed_at, created_at)) AS t"
        " FROM tasks WHERE device_id=? AND kind=?"
        " AND status IN ('failed','timeout')", (device_id, kind)).fetchone()
    n, t = row["n"], row["t"]
    reason = None
    if t is not None:
        last = conn.execute(
            "SELECT status, error FROM tasks WHERE device_id=? AND kind=?"
            " AND status IN ('failed','timeout')"
            " ORDER BY COALESCE(completed_at, created_at) DESC LIMIT 1",
            (device_id, kind)).fetchone()
        if last is not None:
            reason = last["error"] or last["status"]
    return n, t, reason


def _max_ts(a, b):
    """两个可空时间戳取较晚者（都空则 None）。"""
    if a is None:
        return b
    if b is None:
        return a
    return max(a, b)


def _fmt_age(seconds):
    """秒 → 人话年龄（页面直接显示，不必再算一遍）。"""
    if seconds is None:
        return "未知"
    s = max(0.0, float(seconds))
    if s < 1:
        return "不到 1 秒"
    if s < 60:
        return f"{s:.0f} 秒"
    if s < 3600:
        return f"{int(s // 60)} 分 {int(s % 60)} 秒"
    if s < 86400:
        return f"{int(s // 3600)} 小时 {int(s % 3600 // 60)} 分"
    return f"{int(s // 86400)} 天 {int(s % 86400 // 3600)} 小时"


def _source_note(src, state, age_s, stale_after_s, reason, paused,
                 no_fix_age_s=None, no_fix_hold_s=None):
    """一句话归因 —— 五态本身只是标签，这里解释「为什么是这个态」。

    界面上要的是三段式：什么态 / 凭什么 / 该怎么办。前两段由 state + age 给，
    第三段全靠这里 —— 所以每一句都要说到「要不要人去修」。
    """
    if state == SOURCE_STATE_NEVER:
        if src == "live":
            return ("还没有帧。直播证据只在内存保留最新一帧，"
                    f"停推 {LIVE_STALE_EVICT_S // 60} 分钟后会被释放。")
        if SOURCE_SPECS[src]["evidence"] == "observations":
            return "板端还没上报过该源的观测，无法判断好坏（未尝试不等于失败）。"
        return "还没有任何成功或失败证据：板端没上报过，也没报过失败。"
    if state == SOURCE_STATE_FAILED:
        return f"最近一次证据是失败：{reason or '板端未给出原因'}。"
    if state == SOURCE_STATE_NO_FIX:
        # 这一句是整个五态存在的理由：能力没坏、链路也通，只是这次没有结果。
        # 必须写「不是设备故障」—— 否则第一反应是去重启板子，问题却不在那儿。
        head = ("网络在线、定位能力正常" if src == "position"
                else "链路在线、该源能力正常")
        hold = f"{no_fix_hold_s:g}s" if no_fix_hold_s is not None else "阈值"
        return (f"{head}，本次没拿到结果：{reason or '原因未知'}。"
                f"这是工况、不是设备故障，不需要修设备；"
                f"若 {hold} 内无新尝试会自动降级为「陈旧」。")
    if state == SOURCE_STATE_STALE:
        # 无解已过保鲜期：说清「最后一次尝试是什么时候、为什么没更新」，
        # 而不是含糊地只报一个「陈旧」。
        if no_fix_age_s is not None and (age_s is None or no_fix_age_s < age_s):
            head = (f"最后一次尝试无解（{_fmt_age(no_fix_age_s)}前），"
                    f"此后没有新尝试。")
            if age_s is None:
                return head + "从未成功过，需要重新尝试或检查现场。"
            return head + (f"上次成功在 {_fmt_age(age_s)}前；"
                           f"可能是暂停/断电/掉线，不是新发生的故障。")
        head = f"上次成功在 {_fmt_age(age_s)}前，超过 {stale_after_s:g}s 阈值。"
        if src == "imu" and paused:
            return head + "周期上报正被主动暂停，陈旧是预期行为，不是故障。"
        return head + "可能是暂停/断电/掉线；最后一次采集本身是成功的。"
    return f"{_fmt_age(age_s)}前刚更新。"


def _device_sources(conn, device_id, now=None):
    """一台设备 × 七个源的明细（列表，顺序 = SOURCE_ORDER）。

    每个源的成功/失败证据来自两处，取**较晚**的那条定状态：
      ① 数据证据：uploads / photos / voice_notes 入库，或 capture/camera 任务失败
      ② 板端观测：observations 里该源的 ok=1 / ok=0 / outcome=no_fix
    这样「照片刚入库、但板端同时报摄像头初始化失败」不会被数据盖掉，
    反过来「板端说网络好了、但三小时没数据」也不会被观测盖掉。
    """
    now = time.time() if now is None else now
    paused = device_id in _paused_devices(conn)
    obs_t = _obs_time_sql()
    # 语音新鲜度同样按观测时间：板端录音时刻 ts_ms 可信时按它，否则回退接收时刻
    # （历史直插行没有 received_at 时再退回 created_at，不把老数据误判成「未尝试」）。
    voice_obs_t = _obs_time_sql("ts_ms", "COALESCE(received_at, created_at)")

    up = conn.execute(
        f"SELECT COUNT(*) AS n, MAX({obs_t}) AS t"
        " FROM uploads WHERE device_id=?", (device_id,)).fetchone()
    ph = conn.execute(
        f"SELECT COUNT(*) AS n, MAX({obs_t}) AS t,"
        " SUM(CASE WHEN purged_at IS NOT NULL THEN 1 ELSE 0 END) AS purged"
        " FROM photos WHERE device_id=?", (device_id,)).fetchone()
    vo = conn.execute(
        "SELECT SUM(CASE WHEN status='ok' THEN 1 ELSE 0 END) AS ok_n,"
        f" MAX(CASE WHEN status='ok' THEN {voice_obs_t} END) AS ok_t,"
        " SUM(CASE WHEN status<>'ok' THEN 1 ELSE 0 END) AS fail_n,"
        f" MAX(CASE WHEN status<>'ok' THEN {voice_obs_t} END) AS fail_t"
        " FROM voice_notes WHERE device_id=?", (device_id,)).fetchone()
    imu_n, imu_at, imu_reason = _task_fail_summary(conn, device_id, "capture")
    cam_n, cam_at, cam_reason = _task_fail_summary(conn, device_id, "camera")

    voice_reason = None
    if vo["fail_t"] is not None:
        r = conn.execute(
            "SELECT status, error FROM voice_notes"
            " WHERE device_id=? AND status<>'ok'"
            f" ORDER BY {voice_obs_t} DESC, id DESC LIMIT 1", (device_id,)).fetchone()
        if r is not None:
            # status 是失败的**类别**（no_speech / asr_unavailable），error 是细节。
            # 两个都留：只给 error 会丢掉「到底是没说话还是识别器不可用」这个归因。
            voice_reason = r["status"] + (f"：{r['error']}" if r["error"] else "")

    # 直播读路径刻意不淘汰（与 GET /api/v1/live 一致）：停推后仍显示最后一帧。
    with _live_lock:
        entry = _live_frames.get(device_id)
        live_at = float(entry["received_at"]) if entry else None
        live_seq = entry["seq"] if entry else None

    # 五态聚合：no_fix 行的 ok 也是 0，所以失败口径必须显式排除它，
    # 否则「一次无解」会同时被算成一次失败并把 fail_t 顶到最新，
    # 判据立刻从橙色工况跳成红色故障 —— 这是最容易写错的一处。
    obs_agg = {r["source"]: r for r in conn.execute(
        "SELECT source, COUNT(*) AS n,"
        " SUM(CASE WHEN ok=1 THEN 1 ELSE 0 END) AS ok_n,"
        f" MAX(CASE WHEN ok=1 THEN {obs_t} END) AS ok_t,"
        " SUM(CASE WHEN ok=0 AND COALESCE(outcome,'')<>'no_fix'"
        "     THEN 1 ELSE 0 END) AS fail_n,"
        " MAX(CASE WHEN ok=0 AND COALESCE(outcome,'')<>'no_fix'"
        f"     THEN {obs_t} END) AS fail_t,"
        " SUM(CASE WHEN outcome='no_fix' THEN 1 ELSE 0 END) AS no_fix_n,"
        f" MAX(CASE WHEN outcome='no_fix' THEN {obs_t} END) AS no_fix_t"
        " FROM observations WHERE device_id=? GROUP BY source",
        (device_id,)).fetchall()}

    data = {
        "imu": {"ok_at": up["t"], "ok_n": up["n"],
                "fail_at": imu_at, "fail_n": imu_n, "reason": imu_reason,
                "extra": {"periodic_paused": paused}},
        "camera": {"ok_at": ph["t"], "ok_n": ph["n"],
                   "fail_at": cam_at, "fail_n": cam_n, "reason": cam_reason,
                   "extra": {"purged": ph["purged"] or 0}},
        "live": {"ok_at": live_at, "ok_n": 1 if entry else 0,
                 "fail_at": None, "fail_n": 0, "reason": None,
                 "extra": {"seq": live_seq,
                           "active": bool(live_at is not None
                                          and now - live_at <= LIVE_TIMEOUT_S)}},
        "voice": {"ok_at": vo["ok_t"], "ok_n": vo["ok_n"] or 0,
                  "fail_at": vo["fail_t"], "fail_n": vo["fail_n"] or 0,
                  "reason": voice_reason, "extra": {}},
        "network": {"ok_at": None, "ok_n": 0, "fail_at": None, "fail_n": 0,
                    "reason": None, "extra": {}},
        "clock": {"ok_at": None, "ok_n": 0, "fail_at": None, "fail_n": 0,
                  "reason": None, "extra": {}},
        # 位置不产数据批次，全部证据来自板端/服务端派生观测（BSSID 查表结果）。
        # 它也是唯一一个「网络明明通着、却经常没有结果」的源，no_fix 在这里出现。
        "position": {"ok_at": None, "ok_n": 0, "fail_at": None, "fail_n": 0,
                     "reason": None, "extra": {}},
    }

    out = []
    for src in SOURCE_ORDER:
        spec = SOURCE_SPECS[src]
        d = data[src]
        ok_at, fail_at = d["ok_at"], d["fail_at"]
        ok_n, fail_n, reason = d["ok_n"], d["fail_n"], d["reason"]
        no_fix_at, no_fix_n, no_fix_reason = None, 0, None
        oa = obs_agg.get(src)
        if oa is not None:
            ok_at = _max_ts(ok_at, oa["ok_t"])
            ok_n += oa["ok_n"] or 0
            fail_n += oa["fail_n"] or 0
            no_fix_n = oa["no_fix_n"] or 0
            no_fix_at = oa["no_fix_t"]
            if no_fix_at is not None:
                # 无解的归因与失败是两套话术，必须分别取：取错就会出现
                # 「无解：最近一次证据是失败」这种自相矛盾的句子。
                nf = conn.execute(
                    "SELECT detail FROM observations WHERE device_id=? AND source=?"
                    f" AND outcome='no_fix' ORDER BY {obs_t} DESC, id DESC LIMIT 1",
                    (device_id, src)).fetchone()
                no_fix_reason = nf["detail"] if nf is not None else None
            if oa["fail_t"] is not None and (fail_at is None or oa["fail_t"] >= fail_at):
                fail_at = oa["fail_t"]
                fo = _obs_latest(conn, device_id, src, ok=False,
                                 exclude_outcome="no_fix")
                reason = (fo["detail"] if fo is not None else None) or "板端上报失败"
        stale_after = spec["stale_after_s"]
        no_fix_hold = spec.get("no_fix_hold_s") or stale_after
        state = _source_state(ok_at, fail_at, stale_after, now,
                              last_no_fix_at=no_fix_at, no_fix_hold_s=no_fix_hold)
        age_s = round(now - ok_at, 3) if ok_at is not None else None
        no_fix_age_s = round(now - no_fix_at, 3) if no_fix_at is not None else None
        obs = _obs_latest(conn, device_id, src)
        out.append({
            "source": src,
            "name_cn": spec["cn"],
            "evidence": spec["evidence"],
            "state": state,
            "state_cn": SOURCE_STATE_CN[state],
            "age_s": age_s,
            "age_text": _fmt_age(age_s),
            "stale_after_s": stale_after,
            "last_ok_at": ok_at,
            "last_ok_at_str": _fmt_time(ok_at),
            "last_fail_at": fail_at,
            "last_fail_at_str": _fmt_time(fail_at),
            "last_no_fix_at": no_fix_at,
            "last_no_fix_at_str": _fmt_time(no_fix_at),
            "no_fix_age_s": no_fix_age_s,
            "no_fix_hold_s": no_fix_hold,
            "fail_reason": reason if state == SOURCE_STATE_FAILED else None,
            "no_fix_reason": no_fix_reason,
            "ok_count": ok_n,
            "fail_count": fail_n,
            "no_fix_count": no_fix_n,
            "note": _source_note(
                src, state, age_s, stale_after,
                no_fix_reason if state == SOURCE_STATE_NO_FIX else reason,
                paused, no_fix_age_s=no_fix_age_s, no_fix_hold_s=no_fix_hold),
            "observation": _observation_view(obs) if obs is not None else None,
            "extra": d["extra"],
        })
    return out


# ---------------------------------------------------------------------------
# 位置源 P1：BSSID 查表 → 派生 position 观测（origin=server_derived）
#
# 板端只多带一个 metrics.bssid；服务端拿它查 ap_locations：
#   命中 → position 观测 outcome=ok, detail=区域名
#   未登记 → position 观测 outcome=no_fix, detail="该 AP 未登记位置"
#   没有 bssid（未连接 / 老固件）→ 不派生（network 自己会 failed/stale）
# 派生行必须标 origin=server_derived：/context 的 L1 证据要能区分
# 「板端上报的事实」和「服务端算出来的结论」，否则可解释链变成系统自证。
# ---------------------------------------------------------------------------
BSSID_RE = re.compile(r"^[0-9a-f]{2}(?::[0-9a-f]{2}){5}$")
AP_LABEL_MAX_LEN = 64
AP_NOTE_MAX_LEN = 200
POSITION_ORIGIN_DERIVED = "server_derived"
POSITION_NO_FIX_DETAIL = "该 AP 未登记位置"


def _normalize_bssid(raw):
    """把 AA:BB:CC:DD:EE:FF / aa-bb-… / aabbccddeeff 归一成小写冒号分隔。

    非法格式返回 None（调用方决定是 400 还是静默跳过派生）。
    """
    if not isinstance(raw, str):
        return None
    s = raw.strip().lower().replace("-", ":")
    if ":" not in s and len(s) == 12:
        s = ":".join(s[i:i + 2] for i in range(0, 12, 2))
    if not BSSID_RE.match(s):
        return None
    if s == "00:00:00:00:00:00":
        return None
    return s


def _ap_location_view(row):
    d = dict(row)
    d["updated_at_str"] = _fmt_time(d["updated_at"])
    return d


def _derive_position_observation(conn, device_id, bssid, rssi_dbm, now, ip=None):
    """由一条 network 观测派生一条 position 观测；返回新行 id（bssid 非法返回 None）。"""
    norm = _normalize_bssid(bssid)
    if norm is None:
        return None
    row = conn.execute("SELECT label FROM ap_locations WHERE bssid=?",
                       (norm,)).fetchone()
    label = row["label"] if row is not None else None
    if label:
        ok_val, outcome, detail = 1, "ok", label
    else:
        ok_val, outcome, detail = 0, "no_fix", POSITION_NO_FIX_DETAIL
    metrics = {"bssid": norm}
    if isinstance(rssi_dbm, (int, float)) and not isinstance(rssi_dbm, bool):
        metrics["rssi_dbm"] = rssi_dbm
    _prune_observations(conn, device_id, "position", now)
    cur = conn.execute(
        "INSERT INTO observations (device_id, source, ok, outcome, origin,"
        " detail, metrics, ts_ms, received_at, ip)"
        " VALUES (?,?,?,?,?,?,?,?,?,?)",
        (device_id, "position", ok_val, outcome, POSITION_ORIGIN_DERIVED,
         detail, json.dumps(metrics, ensure_ascii=False, sort_keys=True),
         None, now, ip))
    return cur.lastrowid


def _obs_metrics(row):
    """observations 行 → metrics dict（非法 JSON 当空字典，不抛）。"""
    if row is None or not row["metrics"]:
        return {}
    try:
        m = json.loads(row["metrics"])
    except (ValueError, TypeError):
        return {}
    return m if isinstance(m, dict) else {}


def _position_current_ap(conn, device_id, now):
    """当前设备最近一次 network 观测里的 AP 信息：返回 (current|None, hint)。

    current 只在「最近一次 network 观测 ok 且带合法 bssid」时非空：旧固件
    （没有 bssid 字段）如实说明，不拿老数据冒充当前位置。
    """
    if not device_id:
        return None, "未指定设备"
    row = _obs_latest(conn, device_id, "network")
    if row is None:
        return None, "该设备还没有网络观测（板端每 60 s 上报一次）"
    if not row["ok"]:
        return None, "最近一次网络观测未连接（link down），没有可登记的 AP"
    m = _obs_metrics(row)
    bssid = _normalize_bssid(m.get("bssid"))
    if bssid is None:
        return None, "最近网络观测未携带 bssid（固件尚未烧录位置 P1 版本）"
    loc = conn.execute("SELECT label FROM ap_locations WHERE bssid=?",
                       (bssid,)).fetchone()
    observed_at, time_basis = _observation_clock(row["ts_ms"], row["received_at"])
    return {
        "bssid": bssid,
        "rssi_dbm": m.get("rssi_dbm"),
        "registered": loc is not None,
        "label": loc["label"] if loc is not None else None,
        "observed_at": observed_at,
        "observed_at_str": _fmt_time(observed_at),
        "time_basis": time_basis,
        "received_at": row["received_at"],
        "received_at_str": _fmt_time(row["received_at"]),
        "age_s": round(now - observed_at, 3),
    }, ""


def _recompute_position_for_bssid(conn, bssid_norm, now):
    """登记/删除 AP 后立刻重算：谁最近（180s 内）连在这个 AP 上，就给谁派生一条。

    不等下一次 60 s 周期观测，登记完刷新页面位置卡就变色；超过网络陈旧阈值
    的老观测不重算，避免拿旧链路给现在的状态背书。
    """
    touched = []
    rows = conn.execute(
        "SELECT DISTINCT device_id FROM observations"
        " WHERE source='network' ORDER BY device_id").fetchall()
    window = SOURCE_SPECS["network"]["stale_after_s"]
    for r in rows:
        did = r["device_id"]
        last = _obs_latest(conn, did, "network")
        if last is None or not last["ok"]:
            continue
        if now - _observation_time(last["ts_ms"], last["received_at"]) > window:
            continue
        m = _obs_metrics(last)
        if _normalize_bssid(m.get("bssid")) != bssid_norm:
            continue
        if _derive_position_observation(
                conn, did, bssid_norm, m.get("rssi_dbm"), now,
                last["ip"]) is not None:
            touched.append(did)
    return touched


def _position_register_auth(request):
    """位置登记写操作的权限：与采集权限同一套 Principal/Role 判据。"""
    principal = capture_svc.resolve_principal(request)
    decision = capture_svc.authorize(principal, "position.register")
    if decision.allowed:
        return principal, None
    return None, JSONResponse(
        status_code=decision.status_code,
        content={"code": ("FORBIDDEN" if decision.status_code == 403
                          else "UNAUTHORIZED"),
                 "ok": False, "error": decision.reason})


@app.post("/api/v1/observations")
async def post_observation(request: Request):
    """板端观测上报 —— 「网络连上了 / 对时成功了 / IMU 自检过了」这类健康事实。

    body: {"device_id":"…","source":"network|clock|imu|camera|live|voice",
           "ok":true,"detail":"RSSI=-62dBm","metrics":{"rssi_dbm":-62},"ts_ms":…}

    回执里带上该源**当前算出来的四态**：板端串口日志因此能直接看到
    「上报 network ok → 服务端判为成功」，联调时不必再开页面猜。
    """
    if not _device_auth_ok(request):
        return _unauthorized()
    payload, bad = await _read_json_limited(request)
    if bad is not None:
        return bad
    ok, result = validate_observation(payload)
    if not ok:
        return JSONResponse(status_code=400,
                            content={"code": "INVALID", "ok": False, "error": result})

    gate = await run_in_threadpool(_sync_gate, result["device_id"])
    if gate is not None:
        return gate

    ip = request.client.host if request.client else None
    now = time.time()
    msg_id = result.get("msg_id")
    conn = _connect()
    try:
        if msg_id:
            # 第 14 周：outbox 重试/补传按 (device_id, msg_id) 幂等，不重复写观测。
            dup = conn.execute(
                "SELECT * FROM observations WHERE device_id=? AND msg_id=?",
                (result["device_id"], msg_id)).fetchone()
            if dup is not None:
                sources = _device_sources(conn, result["device_id"], now)
                state = next((s for s in sources
                              if s["source"] == result["source"]), None)
                pos_state = next((s for s in sources
                                  if s["source"] == "position"), None)
                return JSONResponse(status_code=200,
                                    content={"code": "OK", "ok": True,
                                             "idempotent": True,
                                             "observation": _observation_view(dup),
                                             "source_state": state,
                                             "position_observation": None,
                                             "position_state": pos_state})
        _prune_observations(conn, result["device_id"], result["source"], now)
        cur = conn.execute(
            "INSERT INTO observations (device_id, source, ok, outcome, origin,"
            " detail, metrics, ts_ms, received_at, ip, msg_id)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (result["device_id"], result["source"], 1 if result["ok"] else 0,
             result["outcome"], "device", result["detail"], result["metrics"],
             result["ts_ms"], now, ip, msg_id))
        # 位置源 P1：network 连接成功且带了 bssid → 当场查表派生 position 观测。
        # 未带 bssid（老固件）、未连接，或这条是「补传的旧网络观测且已超网络
        # 陈旧阈值」时不派生：旧链路不能给当前位置背书（补传按原观测时间解释）。
        derived_pos = None
        net_obs_at = _observation_time(result["ts_ms"], now)
        if (result["source"] == "network" and result["ok"] and result["metrics"]
                and now - net_obs_at <= SOURCE_SPECS["network"]["stale_after_s"]):
            try:
                _m = json.loads(result["metrics"])
            except (ValueError, TypeError):
                _m = {}
            if isinstance(_m, dict) and _m.get("bssid"):
                pos_id = _derive_position_observation(
                    conn, result["device_id"], _m.get("bssid"),
                    _m.get("rssi_dbm"), now, ip)
                if pos_id is not None:
                    derived_pos = conn.execute(
                        "SELECT * FROM observations WHERE id=?", (pos_id,)).fetchone()
        conn.commit()
        row = conn.execute("SELECT * FROM observations WHERE id=?",
                           (cur.lastrowid,)).fetchone()
        sources = _device_sources(conn, result["device_id"], now)
    except sqlite3.IntegrityError:
        conn.rollback()
        dup = (conn.execute(
            "SELECT * FROM observations WHERE device_id=? AND msg_id=?",
            (result["device_id"], msg_id)).fetchone() if msg_id else None)
        if dup is None:
            return JSONResponse(status_code=500,
                                content={"code": "DB_ERROR", "ok": False,
                                         "error": "create observation failed"})
        return JSONResponse(status_code=200,
                            content={"code": "OK", "ok": True, "idempotent": True,
                                     "observation": _observation_view(dup),
                                     "source_state": None,
                                     "position_observation": None,
                                     "position_state": None})
    except sqlite3.Error as e:
        conn.rollback()
        return JSONResponse(status_code=500,
                            content={"code": "DB_ERROR", "ok": False,
                                     "error": f"create observation failed: {e}"})
    finally:
        conn.close()

    state = next((s for s in sources if s["source"] == result["source"]), None)
    pos_state = next((s for s in sources if s["source"] == "position"), None)
    return JSONResponse(status_code=201,
                        content={"code": "OK", "ok": True,
                                 "idempotent": False,
                                 "observation": _observation_view(row),
                                 "source_state": state,
                                 "position_observation": (
                                     _observation_view(derived_pos)
                                     if derived_pos is not None else None),
                                 "position_state": pos_state})


@app.get("/api/v1/sources")
def get_sources(request: Request):
    """多源状态明细（第 10 周）—— ?device_id=… 必填。

    返回六个源各自的四态、数据年龄、陈旧阈值、最近成功/失败时刻与一句话归因，
    外加四态计数（页面顶部徽标直接用）。device_id 必填而不是「不传就返回全部」：
    全设备 × 六源的下钻查询代价不小，而这个接口只服务「当前选中设备」的页签。
    """
    device_id = (request.query_params.get("device_id") or "").strip()
    if not device_id:
        return JSONResponse(status_code=400,
                            content={"code": "INVALID", "ok": False,
                                     "error": "missing 'device_id'"})
    if len(device_id) > MAX_DEVICE_ID_LEN or not _device_id_ok(device_id):
        return JSONResponse(status_code=400,
                            content={"code": "INVALID", "ok": False,
                                     "error": "invalid 'device_id'"})
    now = time.time()
    conn = _connect()
    try:
        # 先惰性判超时：否则早已 timeout 的采集任务仍算「待执行」，
        # 而这里要把它算成 imu 源的一次失败证据，两处口径必须一致。
        _expire_stale_tasks(conn, device_id)
        conn.commit()
        sources = _device_sources(conn, device_id, now)
    finally:
        conn.close()

    counts = {s: 0 for s in SOURCE_STATES}
    for s in sources:
        counts[s["state"]] += 1
    return JSONResponse(status_code=200, content={
        "code": "OK", "ok": True,
        "device_id": device_id,
        "generated_at": now,
        "generated_at_str": _fmt_time(now),
        "states": counts,
        "state_cn": dict(SOURCE_STATE_CN),
        "sources": sources,
    })


@app.get("/api/v1/observations")
def list_observations(request: Request):
    """观测历史（下钻排障）—— ?device_id=…&source=…&limit=n（1-200，默认 20）。"""
    device_id = (request.query_params.get("device_id") or "").strip()
    source = (request.query_params.get("source") or "").strip().lower()
    try:
        limit = int(request.query_params.get("limit", 20))
    except (TypeError, ValueError):
        limit = 20
    limit = max(1, min(200, limit))
    if source and source not in OBS_SOURCES:
        return JSONResponse(status_code=400,
                            content={"code": "INVALID", "ok": False,
                                     "error": f"unknown 'source' {source!r}"})

    sql = "SELECT * FROM observations"
    args, where = [], []
    if device_id:
        where.append("device_id=?")
        args.append(device_id)
    if source:
        where.append("source=?")
        args.append(source)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY received_at DESC, id DESC LIMIT ?"
    args.append(limit)

    conn = _connect()
    try:
        rows = conn.execute(sql, args).fetchall()
        total = conn.execute(
            "SELECT COUNT(*) AS n FROM observations"
            + (" WHERE " + " AND ".join(where) if where else ""),
            args[:-1]).fetchone()["n"]
    finally:
        conn.close()
    return JSONResponse(status_code=200, content={
        "code": "OK", "ok": True, "count": len(rows), "total": total,
        "retention_s": OBS_RETENTION_S,
        "observations": [_observation_view(r) for r in rows],
    })


# ---------------------------------------------------------------------------
# 位置源 P1：AP 位置登记（BSSID → 区域名）
#   GET    /api/v1/position/ap-locations[?device_id=…]   登记表 + 当前设备所在 AP
#   POST   /api/v1/position/ap-locations                 登记 / 更新（operator/admin）
#   DELETE /api/v1/position/ap-locations/{bssid}         注销（之后的观测判 no_fix）
# 写操作走 capture_service 同一套 open/token 权限；登记只改区域名，不存经纬度。
# ---------------------------------------------------------------------------
@app.get("/api/v1/position/ap-locations")
def list_ap_locations(request: Request):
    device_id = (request.query_params.get("device_id") or "").strip()
    if device_id and (len(device_id) > MAX_DEVICE_ID_LEN
                      or not _device_id_ok(device_id)):
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False, "error": "invalid 'device_id'"})
    now = time.time()
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM ap_locations ORDER BY updated_at DESC, bssid ASC"
        ).fetchall()
        locations = [_ap_location_view(r) for r in rows]
        current, hint = _position_current_ap(conn, device_id, now)
        position_state = None
        if device_id:
            pos = next((s for s in _device_sources(conn, device_id, now)
                        if s["source"] == "position"), None)
            if pos is not None:
                position_state = {
                    "state": pos["state"], "state_cn": pos["state_cn"],
                    "note": pos["note"], "observation": pos["observation"],
                }
    finally:
        conn.close()
    return JSONResponse(status_code=200, content={
        "code": "OK", "ok": True,
        "device_id": device_id or None,
        "generated_at": now,
        "generated_at_str": _fmt_time(now),
        "count": len(locations),
        "ap_locations": locations,
        "current": current,
        "current_hint": hint,
        "position_state": position_state,
    })


@app.post("/api/v1/position/ap-locations")
async def upsert_ap_location(request: Request):
    principal, denied = _position_register_auth(request)
    if denied is not None:
        return denied
    payload, bad = await _read_json_limited(request)
    if bad is not None:
        return bad
    if not isinstance(payload, dict):
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False,
            "error": "payload must be a JSON object"})
    bssid = _normalize_bssid(payload.get("bssid"))
    if bssid is None:
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False,
            "error": "invalid 'bssid' (expect AA:BB:CC:DD:EE:FF)"})
    label = payload.get("label")
    if not isinstance(label, str) or not label.strip():
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False, "error": "missing or empty 'label'"})
    label = label.strip()
    if len(label) > AP_LABEL_MAX_LEN:
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False,
            "error": f"'label' too long (max {AP_LABEL_MAX_LEN})"})
    note = payload.get("note")
    if note is not None and not isinstance(note, str):
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False, "error": "'note' must be a string"})
    if isinstance(note, str):
        note = note.strip()[:AP_NOTE_MAX_LEN] or None

    now = time.time()
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO ap_locations (bssid, label, note, updated_at, updated_by)"
            " VALUES (?,?,?,?,?)"
            " ON CONFLICT(bssid) DO UPDATE SET label=excluded.label,"
            " note=excluded.note, updated_at=excluded.updated_at,"
            " updated_by=excluded.updated_by",
            (bssid, label, note, now, principal.actor))
        recomputed = _recompute_position_for_bssid(conn, bssid, now)
        conn.commit()
        row = conn.execute("SELECT * FROM ap_locations WHERE bssid=?",
                           (bssid,)).fetchone()
    except sqlite3.Error as e:
        conn.rollback()
        return JSONResponse(status_code=500, content={
            "code": "DB_ERROR", "ok": False,
            "error": f"save ap location failed: {e}"})
    finally:
        conn.close()
    return JSONResponse(status_code=200, content={
        "code": "OK", "ok": True,
        "ap_location": _ap_location_view(row),
        "recomputed_for": recomputed,
    })


@app.delete("/api/v1/position/ap-locations/{bssid}")
def delete_ap_location(bssid: str, request: Request):
    _principal, denied = _position_register_auth(request)
    if denied is not None:
        return denied
    bssid = _normalize_bssid(bssid)
    if bssid is None:
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False,
            "error": "invalid 'bssid' (expect AA:BB:CC:DD:EE:FF)"})
    now = time.time()
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM ap_locations WHERE bssid=?",
                           (bssid,)).fetchone()
        if row is None:
            return JSONResponse(status_code=404, content={
                "code": "NOT_FOUND", "ok": False,
                "error": f"unknown ap location: {bssid}"})
        conn.execute("DELETE FROM ap_locations WHERE bssid=?", (bssid,))
        # 注销后仍连着这个 AP 的设备立刻重算 → position 变 no_fix，不等 60s 周期。
        recomputed = _recompute_position_for_bssid(conn, bssid, now)
        conn.commit()
    except sqlite3.Error as e:
        conn.rollback()
        return JSONResponse(status_code=500, content={
            "code": "DB_ERROR", "ok": False,
            "error": f"delete ap location failed: {e}"})
    finally:
        conn.close()
    return JSONResponse(status_code=200, content={
        "code": "OK", "ok": True, "deleted": bssid,
        "recomputed_for": recomputed,
    })


# ---------------------------------------------------------------------------
# 第 14 周：离线与补传 —— 同步面接口
#   POST   /api/v1/sync/report      板端同步报告（outbox 水位 / 链路自述 / 计数）
#   GET    /api/v1/sync/status      同步总览（链路依据 + 队列 + 消息流水 + 注入 + 策略）
#   GET    /api/v1/sync/policy      保留策略 与 控制有效期（分开列）
#   POST   /api/v1/sync/inject      登记故障注入（真闸门 / 仅展示）
#   DELETE /api/v1/sync/inject/{device_id}  立即清除该设备的注入
#   GET    /api/v1/trace?q=…        按 msg_id / request_id / 行号跨表追溯
#   GET    /api/v1/versions         各周能力版本汇总（验收留档用）
# ---------------------------------------------------------------------------
def _sync_operator_auth(request):
    """同步面写操作（故障注入）的权限：与位置登记/采集权限同一套 Principal/Role。"""
    principal = capture_svc.resolve_principal(request)
    decision = capture_svc.authorize(principal, "sync.inject")
    if decision.allowed:
        return principal, None
    return None, JSONResponse(
        status_code=decision.status_code,
        content={"code": ("FORBIDDEN" if decision.status_code == 403
                          else "UNAUTHORIZED"),
                 "ok": False, "error": decision.reason})


def _sync_active_injection(conn, device_id, now):
    """该设备当前生效的注入（至多一条；新注入会顶掉旧的，见 post_sync_inject）。"""
    return conn.execute(
        "SELECT * FROM link_injections WHERE device_id=? AND cleared_at IS NULL"
        " AND (expires_at IS NULL OR expires_at > ?) ORDER BY id DESC LIMIT 1",
        (device_id, now)).fetchone()


def _sync_injection_view(row, now=None):
    """link_injections 行 → 对外结构（标明真闸门 / 仅展示，不混淆）。"""
    now = time.time() if now is None else now
    d = dict(row)
    active = (d.get("cleared_at") is None
              and (d.get("expires_at") is None or d["expires_at"] > now))
    mode = d["mode"]
    d["mode_cn"] = SYNC_INJECTION_MODE_CN.get(mode, mode)
    is_gate = mode in SYNC_INJECTION_GATE_MODES
    d["kind"] = "gate" if is_gate else "hint"
    d["kind_cn"] = "真闸门（会拒绝板端请求）" if is_gate else "仅展示（不拦请求）"
    d["affects_gate"] = bool(active and is_gate)
    d["display_only"] = not is_gate
    d["active"] = bool(active)
    d["created_at_str"] = _fmt_time(d.get("created_at"))
    d["expires_at_str"] = (_fmt_time(d["expires_at"])
                           if d.get("expires_at") else None)
    d["expires_in_s"] = (round(d["expires_at"] - now, 1)
                         if active and d.get("expires_at") else None)
    d["cleared_at_str"] = (_fmt_time(d["cleared_at"])
                           if d.get("cleared_at") else None)
    d["note"] = (SYNC_INJECTION_HINT_NOTE.get(mode)
                 if not is_gate else
                 "真闸门：命中期间板端请求会被真实拒绝"
                 "（503/429 + X-Injected-Fault 响应头，响应体 source=injected）")
    return d


def _sync_gate(device_id):
    """故障注入闸门：命中 offline/reject503/rate429 时返回要直接回给板端的响应。

    仅展示类注入（queue_full_hint / switching_notice）不会走到拒绝分支。
    这个函数直连 SQLite，在同步处理器里请走 run_in_threadpool。
    """
    if not device_id or len(device_id) > MAX_DEVICE_ID_LEN or not _device_id_ok(device_id):
        return None
    now = time.time()
    try:
        conn = _connect()
    except sqlite3.Error:
        return None
    try:
        active = _sync_active_injection(conn, device_id, now)
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    if active is None or active["mode"] not in SYNC_INJECTION_GATE_MODES:
        return None
    mode = active["mode"]
    status = 429 if mode == "rate429" else 503
    code = {"offline": "INJECTED_OFFLINE",
            "reject503": "INJECTED_503",
            "rate429": "INJECTED_429"}[mode]
    headers = {"X-Injected-Fault": mode}
    if mode == "rate429":
        headers["Retry-After"] = "5"
    return JSONResponse(
        status_code=status,
        headers=headers,
        content={
            "code": code,
            "ok": False,
            "source": "injected",
            "injected": mode,
            "injected_cn": SYNC_INJECTION_MODE_CN[mode],
            "error": (f"故障注入进行中（{SYNC_INJECTION_MODE_CN[mode]}），"
                      "本次请求被模拟拒绝；清除注入后重发同一 msg_id 即可补传"),
            "retry_after_s": 5 if mode == "rate429" else None,
        },
    )


def _sync_report_view(row):
    """sync_reports 行 → 对外结构（附中文事件名、补传元数据）。"""
    d = dict(row)
    meta = _backfill_meta(d.get("ts_ms"), d.get("received_at"))
    d["event_cn"] = SYNC_REPORT_EVENT_CN.get(d["event"], d["event"])
    d["link_state_cn"] = ({"online": "在线", "offline": "离线"}.get(d["link_state"])
                          if d.get("link_state") else None)
    d["received_at_str"] = meta["received_at_str"]
    d["ts_ms_str"] = _fmt_epoch_ms(d["ts_ms"]) if d.get("ts_ms") else None
    d["ts_basis"] = meta["time_basis"]
    d["backfill_s"] = meta["backfill_s"]
    d["backfilled"] = meta["backfilled"]
    d["oldest_str"] = (_fmt_epoch_ms(d["oldest_ts_ms"])
                       if d.get("oldest_ts_ms") else None)
    d["newest_str"] = (_fmt_epoch_ms(d["newest_ts_ms"])
                       if d.get("newest_ts_ms") else None)
    sp = d.get("spool_available")
    d["spool_available"] = None if sp is None else bool(sp)
    d["spool_available_cn"] = (None if d.get("spool_available") is None else
                               ("可用" if d.get("spool_available") else
                                "不可用（未挂载存储，断网时无法暂存）"))
    return d


def _sync_policy():
    """同步/保留策略总览：原始数据保留期 与 控制指令有效期 分开列，不混为一谈。"""
    photos = photo_retention_policy()
    return {
        "version": SYNC_POLICY_VERSION,
        "backfill_flag_s": BACKFILL_FLAG_S,
        "clock_skew_tol_s": CLOCK_SKEW_TOL_S,
        "epoch_sane_ms": EPOCH_SANE_MS,
        "online_window_s": SYNC_ONLINE_WINDOW_S,
        "backfill_note": (
            "板端时钟可信且不超前时，按原观测时间 ts_ms 解释；接收时间与原观测时间"
            f"相差超过 {BACKFILL_FLAG_S:g} s 标为「补传」。未对时或时钟明显超前时"
            "退回服务端接收时刻，并把时间依据写明（不猜）。"),
        "raw_retention": [
            {"kind": "uploads", "label": "采样批次与样本", "retention_s": None,
             "retention_cn": "不自动清理（人工归档）",
             "note": "交付主数据，无自动删除策略"},
            {"kind": "photos", "label": "照片（字节 + 元数据）", "retention_s": None,
             "retention_days": photos["retention_days"],
             "retention_cn": (f"默认 {PHOTO_RETENTION_DAYS:g} 天后失效；每设备至少保留"
                              f"最近 {PHOTO_RETENTION_MIN_KEEP} 张，硬上限"
                              f" {PHOTO_MAX_AGE_DAYS:g} 天"),
             "note": "失效 = 删 JPEG 字节，元数据与 sha256 留墓碑"},
            {"kind": "observations", "label": "板端观测", "retention_s": OBS_RETENTION_S,
             "retention_cn": f"{OBS_RETENTION_S / 3600:g} 小时",
             "note": "写入时惰性清理"},
            {"kind": "context_conflicts", "label": "上下文冲突样例",
             "retention_s": CONTEXT_CONFLICT_RETENTION_S,
             "retention_cn": f"{CONTEXT_CONFLICT_RETENTION_S / 86400:g} 天",
             "note": "按设备清理"},
            {"kind": "voice_notes", "label": "语音留言", "retention_s": None,
             "retention_cn": "不自动清理（人工归档）", "note": "音频与元数据未设自动清理"},
            {"kind": "sync_reports", "label": "同步报告",
             "retention_s": SYNC_REPORT_RETENTION_S,
             "retention_cn": (f"{SYNC_REPORT_RETENTION_S / 86400:g} 天"
                              f"（每设备最多 {SYNC_REPORT_MAX_ROWS} 条）"),
             "note": "运行日志，滚动清理"},
        ],
        "control_ttl": {
            "task_default_timeout_s": TASK_DEFAULT_TIMEOUT_S,
            "task_timeout_range_s": [TASK_MIN_TIMEOUT_S, TASK_MAX_TIMEOUT_S],
            "event_default_ttl_s": EVENT_DEFAULT_TTL_S,
            "note": ("任务/事件的有效期回答「这条控制指令还能不能执行」：过期任务判"
                     " timeout、过期事件判 expired。它与原始数据保留期是两件事，"
                     "不能混成一个「过期时间」。"),
        },
        "link_injection": {
            "gate_modes": list(SYNC_INJECTION_GATE_MODES),
            "hint_modes": list(SYNC_INJECTION_HINT_MODES),
            "mode_cn": dict(SYNC_INJECTION_MODE_CN),
            "hint_note": dict(SYNC_INJECTION_HINT_NOTE),
            "default_duration_s": SYNC_INJECTION_DEFAULT_DURATION_S,
            "max_duration_s": SYNC_INJECTION_MAX_DURATION_S,
            "note": ("offline/reject503/rate429 是真闸门：命中期间真拒绝板端请求"
                     "（503/429 + X-Injected-Fault 头）；queue_full_hint/switching_notice "
                     "只登记给页面展示、不拦请求。本设备没有 4G 模块，切换提示不冒充真实切换。"),
        },
    }


def _sync_msg_item(kind, ref, msg_id, request_id, detail, meta):
    """同步流水的一条消息：原观测时间、接收时间、补传延迟与状态都在。"""
    return {
        "kind": kind,
        "kind_cn": SYNC_MESSAGE_KIND_CN.get(kind, kind),
        "ref": f"{kind}#{ref}",
        "id": ref,
        "msg_id": msg_id,
        "request_id": request_id,
        "detail": detail,
        "state": "backfilled" if meta["backfilled"] else "received",
        "state_cn": "补传" if meta["backfilled"] else "实时",
        **meta,
    }


def _sync_messages(conn, device_id, limit):
    """「服务端到底收到了什么、什么时候收到的、原本是什么时候的」—— 消息流水。

    五类入库消息合在一起按接收时间倒序取最近 limit 条：
    uploads / photos / observations / events / voice_notes。
    每条都带补传元数据（origin_at / received_at / backfill_s / backfilled）。
    """
    picked = []
    rows = conn.execute(
        "SELECT id, request_id, msg_id, source, ts_ms, received_at, sample_count,"
        " late_for_task FROM uploads WHERE device_id=?"
        " ORDER BY received_at DESC, id DESC LIMIT ?",
        (device_id, limit)).fetchall()
    for r in rows:
        picked.append(_sync_msg_item(
            "upload", r["id"], r["msg_id"], r["request_id"],
            f"{r['source']} × {r['sample_count']} 点",
            _backfill_meta(r["ts_ms"], r["received_at"],
                           late_for_task=bool(r["late_for_task"]))))
    rows = conn.execute(
        "SELECT id, request_id, msg_id, origin, ts_ms, received_at, bytes, purged_at,"
        " late_for_task FROM photos WHERE device_id=?"
        " ORDER BY received_at DESC, id DESC LIMIT ?",
        (device_id, limit)).fetchall()
    for r in rows:
        detail = f"{r['bytes']} B" + ("（已过期，字节已清理）" if r["purged_at"] else "")
        picked.append(_sync_msg_item(
            "photo", r["id"], r["msg_id"], r["request_id"], detail,
            _backfill_meta(r["ts_ms"], r["received_at"],
                           late_for_task=bool(r["late_for_task"]))))
    rows = conn.execute(
        "SELECT id, msg_id, source, outcome, ok, ts_ms, received_at"
        " FROM observations WHERE device_id=?"
        " ORDER BY received_at DESC, id DESC LIMIT ?",
        (device_id, limit)).fetchall()
    for r in rows:
        oc = r["outcome"] or ("ok" if r["ok"] else "fail")
        picked.append(_sync_msg_item(
            "observation", r["id"], r["msg_id"], None,
            f"{r['source']} · {oc}",
            _backfill_meta(r["ts_ms"], r["received_at"])))
    rows = conn.execute(
        "SELECT request_id, kind, status, device_ts_ms, created_at FROM events"
        " WHERE device_id=? ORDER BY created_at DESC LIMIT ?",
        (device_id, limit)).fetchall()
    for r in rows:
        picked.append(_sync_msg_item(
            "event", r["request_id"], None, r["request_id"],
            f"{r['kind']} · {r['status']}",
            _backfill_meta(r["device_ts_ms"], r["created_at"],
                           late_for_task=_event_late_flag(r["device_ts_ms"],
                                                          r["created_at"]))))
    rows = conn.execute(
        "SELECT id, request_id, msg_id, duration_ms, status, ts_ms, received_at"
        " FROM voice_notes WHERE device_id=?"
        " ORDER BY COALESCE(received_at, created_at) DESC, id DESC LIMIT ?",
        (device_id, limit)).fetchall()
    for r in rows:
        picked.append(_sync_msg_item(
            "voice", r["id"], r["msg_id"], r["request_id"],
            f"{r['duration_ms']} ms · {r['status']}",
            _backfill_meta(r["ts_ms"],
                           r["received_at"] if r["received_at"] is not None
                           else r["created_at"])))
    picked.sort(key=lambda m: (m["received_at"] or 0, str(m["ref"])), reverse=True)
    return picked[:limit]


def _sync_link_view(conn, device_id, now, active_inj):
    """在线/离线判断 + 依据。三种依据绝不混用：injected / device_reported / server_observed。"""
    window = SYNC_ONLINE_WINDOW_S
    last_seen, last_table = None, None
    for table, col in (("uploads", "received_at"), ("photos", "received_at"),
                       ("observations", "received_at"),
                       ("voice_notes", "COALESCE(received_at, created_at)"),
                       ("sync_reports", "received_at")):
        row = conn.execute(
            f"SELECT MAX({col}) AS t FROM {table} WHERE device_id=?",
            (device_id,)).fetchone()
        if row is not None and row["t"] is not None:
            if last_seen is None or row["t"] > last_seen:
                last_seen, last_table = row["t"], table
    base = {
        "last_evidence_at": last_seen,
        "last_evidence_at_str": _fmt_time(last_seen) if last_seen else None,
        "last_evidence_table": last_table,
        "last_evidence_age_s": round(now - last_seen, 1) if last_seen else None,
        "window_s": window,
        "injected": False,
        "injected_mode": None,
    }
    # 1) 真闸门注入优先：模拟断网时，服务端这侧就是「拒绝服务」
    if active_inj is not None and active_inj["mode"] in SYNC_INJECTION_GATE_MODES:
        mode = active_inj["mode"]
        return {**base,
                "state": "offline", "state_cn": "离线（注入）",
                "source": "injected", "source_cn": "故障注入模拟",
                "injected": True, "injected_mode": mode,
                "basis": (f"故障注入 {mode}（{SYNC_INJECTION_MODE_CN[mode]}）期间"
                          "板端请求被模拟拒绝 —— 这是注入出来的离线，不是现场观测")}
    # 2) 板端同步报告自述（窗口内有效）
    link_report = conn.execute(
        "SELECT * FROM sync_reports WHERE device_id=? AND link_state IS NOT NULL"
        " ORDER BY id DESC LIMIT 1", (device_id,)).fetchone()
    if link_report is not None and 0 <= (now - link_report["received_at"]) <= window:
        state = link_report["link_state"]
        return {**base,
                "state": state,
                "state_cn": "在线（板端自述）" if state == "online" else "离线（板端自述）",
                "source": "device_reported", "source_cn": "板端同步报告",
                "basis": (f"板端同步报告 #{link_report['id']}"
                          f"（{_fmt_time(link_report['received_at'])}）自述"
                          f" {state}；{window:g} s 内有效")}
    # 3) 服务端最近确实收到过该设备的证据
    if last_seen is not None and 0 <= (now - last_seen) <= window:
        return {**base,
                "state": "online", "state_cn": "在线（服务端观测）",
                "source": "server_observed", "source_cn": "服务端收到数据",
                "basis": (f"{round(now - last_seen, 1):g} s 前刚收到 {last_table}"
                          f" 的证据（窗口 {window:g} s）")}
    # 4) 没有任何依据：不把「没消息」当在线
    return {**base,
            "state": "unknown", "state_cn": "未知",
            "source": "none", "source_cn": "无依据",
            "basis": (f"最近 {window:g} s 内既没收到设备数据，也没有板端同步报告 ——"
                      "「没有消息」不能当作在线")}


def _sync_outbox_view(report):
    """板端队列水位（来自最近一条同步报告）。没有报告 ≠ 队列为空。"""
    if report is None:
        return {
            "reported": False, "report_id": None, "event": None, "event_cn": None,
            "pending": None, "flushed": None, "dropped": None, "rejected": None,
            "queue_limit": None, "bytes_used": None,
            "oldest_ts_ms": None, "newest_ts_ms": None,
            "oldest_str": None, "newest_str": None,
            "spool_available": None, "fw_version": None, "fw_build": None,
            "reported_at": None, "reported_at_str": None,
            "note": "板端尚未上报同步状态（固件未升级或尚未联网）；未知不等于 0",
        }
    r = _sync_report_view(report)
    note = "板端自报的队列水位；dropped/rejected 是板端计数，服务端无法独立复核"
    if r.get("spool_available") is False:
        note += "；板端自报待发队列不可用（未挂载存储），断网期间消息无法暂存"
    return {
        "reported": True,
        "report_id": r["id"], "event": r["event"], "event_cn": r["event_cn"],
        "pending": r["pending"], "flushed": r["flushed"],
        "dropped": r["dropped"], "rejected": r["rejected"],
        "queue_limit": r["queue_limit"], "bytes_used": r["bytes_used"],
        "oldest_ts_ms": r["oldest_ts_ms"], "newest_ts_ms": r["newest_ts_ms"],
        "oldest_str": r["oldest_str"], "newest_str": r["newest_str"],
        "spool_available": r.get("spool_available"),
        "spool_available_cn": r.get("spool_available_cn"),
        "fw_version": r.get("fw_version"), "fw_build": r.get("fw_build"),
        "detail": r.get("detail"),
        "reported_at": r["received_at"], "reported_at_str": r["received_at_str"],
        "note": note,
    }


@app.post("/api/v1/sync/report")
async def post_sync_report(request: Request):
    """板端同步报告（outbox 水位 / 链路自述 / 计数）；带 msg_id 时幂等。"""
    if not _device_auth_ok(request):
        return _unauthorized()
    payload, bad = await _read_json_limited(request)
    if bad is not None:
        return bad
    ok, result = validate_sync_report(payload)
    if not ok:
        return JSONResponse(status_code=400,
                            content={"code": "INVALID", "ok": False, "error": result})
    gate = await run_in_threadpool(_sync_gate, result["device_id"])
    if gate is not None:
        return gate

    now = time.time()
    msg_id = result.get("msg_id")
    conn = _connect()
    try:
        if msg_id:
            existing = conn.execute(
                "SELECT * FROM sync_reports WHERE device_id=? AND msg_id=?",
                (result["device_id"], msg_id)).fetchone()
            if existing is not None:
                return JSONResponse(status_code=200, content={
                    "code": "OK", "ok": True, "idempotent": True,
                    "report": _sync_report_view(existing)})
        cur = conn.execute(
            "INSERT INTO sync_reports (device_id, event, link_state, pending, flushed,"
            " dropped, rejected, queue_limit, bytes_used, oldest_ts_ms, newest_ts_ms,"
            " detail, ts_ms, msg_id, source, received_at, spool_available,"
            " fw_version, fw_build)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (result["device_id"], result["event"], result["link_state"],
             result["pending"], result["flushed"], result["dropped"],
             result["rejected"], result["queue_limit"], result["bytes_used"],
             result["oldest_ts_ms"], result["newest_ts_ms"], result["detail"],
             result["ts_ms"], msg_id, "device", now, result["spool_available"],
             result["fw_version"], result["fw_build"]))
        if SYNC_REPORT_RETENTION_S > 0:
            conn.execute(
                "DELETE FROM sync_reports WHERE device_id=? AND received_at<?",
                (result["device_id"], now - SYNC_REPORT_RETENTION_S))
        conn.execute(
            "DELETE FROM sync_reports WHERE device_id=? AND id NOT IN ("
            " SELECT id FROM sync_reports WHERE device_id=?"
            " ORDER BY id DESC LIMIT ?)",
            (result["device_id"], result["device_id"], SYNC_REPORT_MAX_ROWS))
        conn.commit()
        row = conn.execute("SELECT * FROM sync_reports WHERE id=?",
                           (cur.lastrowid,)).fetchone()
    except sqlite3.IntegrityError:
        conn.rollback()
        if msg_id:
            existing = conn.execute(
                "SELECT * FROM sync_reports WHERE device_id=? AND msg_id=?",
                (result["device_id"], msg_id)).fetchone()
            if existing is not None:
                return JSONResponse(status_code=200, content={
                    "code": "OK", "ok": True, "idempotent": True,
                    "report": _sync_report_view(existing)})
        return JSONResponse(status_code=409, content={
            "code": "CONFLICT", "ok": False, "error": "duplicate sync report"})
    except sqlite3.Error as e:
        conn.rollback()
        return JSONResponse(status_code=500, content={
            "code": "DB_ERROR", "ok": False,
            "error": f"store sync report failed: {e}"})
    finally:
        conn.close()
    return JSONResponse(status_code=201, content={
        "code": "OK", "ok": True, "idempotent": False,
        "report": _sync_report_view(row)})


@app.get("/api/v1/sync/status")
def get_sync_status(request: Request):
    """离线与补传总览：?device_id=…（必填）&limit=…（消息流水条数 1-100，默认 20）。"""
    device_id = (request.query_params.get("device_id") or "").strip()
    if not device_id:
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False, "error": "missing 'device_id'"})
    if len(device_id) > MAX_DEVICE_ID_LEN or not _device_id_ok(device_id):
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False, "error": "invalid 'device_id'"})
    raw_limit = request.query_params.get("limit")
    if raw_limit in (None, ""):
        limit = SYNC_DEFAULT_LIMIT
    else:
        try:
            limit = int(raw_limit)
        except (TypeError, ValueError):
            return JSONResponse(status_code=400, content={
                "code": "INVALID", "ok": False, "error": "invalid 'limit'"})
        if limit < 1 or limit > SYNC_MAX_LIMIT:
            return JSONResponse(status_code=400, content={
                "code": "INVALID", "ok": False,
                "error": f"invalid 'limit' (expect 1-{SYNC_MAX_LIMIT})"})

    now = time.time()
    conn = _connect()
    try:
        active = _sync_active_injection(conn, device_id, now)
        latest = conn.execute(
            "SELECT * FROM sync_reports WHERE device_id=? ORDER BY id DESC LIMIT 1",
            (device_id,)).fetchone()
        link = _sync_link_view(conn, device_id, now, active)
        outbox = _sync_outbox_view(latest)
        messages = _sync_messages(conn, device_id, limit)
        injections = [
            _sync_injection_view(r, now) for r in conn.execute(
                "SELECT * FROM link_injections WHERE device_id=?"
                " ORDER BY id DESC LIMIT 10", (device_id,)).fetchall()]
    except sqlite3.Error as e:
        return JSONResponse(status_code=500, content={
            "code": "DB_ERROR", "ok": False, "error": f"sync status failed: {e}"})
    finally:
        conn.close()

    notices = []
    if active is not None and active["mode"] in SYNC_INJECTION_HINT_MODES:
        notices.append({
            "mode": active["mode"],
            "label": SYNC_INJECTION_MODE_CN[active["mode"]],
            "note": SYNC_INJECTION_HINT_NOTE[active["mode"]],
            "source": "injected",
            "display_only": True,
            "affects_gate": False,
            "expires_at": active["expires_at"],
            "expires_at_str": (_fmt_time(active["expires_at"])
                               if active["expires_at"] else None),
            "expires_in_s": (round(active["expires_at"] - now, 1)
                             if active["expires_at"] else None),
        })
    return JSONResponse(status_code=200, content={
        "code": "OK", "ok": True,
        "device_id": device_id,
        "generated_at": now,
        "generated_at_str": _fmt_time(now),
        "link": link,
        "injection": (_sync_injection_view(active, now)
                      if active is not None else None),
        "injections": injections,
        "notices": notices,
        "outbox": outbox,
        "report": _sync_report_view(latest) if latest is not None else None,
        "messages": messages,
        "policy": _sync_policy(),
    })


@app.get("/api/v1/sync/policy")
def get_sync_policy():
    """原始数据保留期 与 控制指令有效期（/sync/status 里也带同一份）。"""
    return JSONResponse(status_code=200, content={
        "code": "OK", "ok": True, "policy": _sync_policy()})


@app.post("/api/v1/sync/inject")
async def post_sync_inject(request: Request):
    """登记链路故障注入（operator+）。真闸门会真的拒绝板端请求；仅展示类不会。

    body: {device_id, mode, duration_s?=120, reason?}
    同一设备同时只保留一条生效注入（新注入顶掉旧的，旧行记 clear_reason=superseded）。
    """
    principal, denied = _sync_operator_auth(request)
    if denied is not None:
        return denied
    payload, bad = await _read_json_limited(request)
    if bad is not None:
        return bad
    if not isinstance(payload, dict):
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False,
            "error": "payload must be a JSON object"})

    device_id = payload.get("device_id")
    if not isinstance(device_id, str) or not device_id.strip():
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False, "error": "missing or empty 'device_id'"})
    device_id = device_id.strip()
    if len(device_id) > MAX_DEVICE_ID_LEN or not _device_id_ok(device_id):
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False, "error": "invalid 'device_id'"})

    mode = payload.get("mode")
    if not isinstance(mode, str) or mode.strip() not in SYNC_INJECTION_MODES:
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False,
            "error": f"invalid 'mode' (expect one of {'/'.join(SYNC_INJECTION_MODES)})"})
    mode = mode.strip()

    raw_dur = payload.get("duration_s")
    if raw_dur in (None, ""):
        duration_s = SYNC_INJECTION_DEFAULT_DURATION_S
    else:
        if isinstance(raw_dur, bool):
            return JSONResponse(status_code=400, content={
                "code": "INVALID", "ok": False, "error": "invalid 'duration_s'"})
        try:
            duration_s = float(raw_dur)
        except (TypeError, ValueError):
            return JSONResponse(status_code=400, content={
                "code": "INVALID", "ok": False, "error": "invalid 'duration_s'"})
        if duration_s < 1 or duration_s > SYNC_INJECTION_MAX_DURATION_S:
            return JSONResponse(status_code=400, content={
                "code": "INVALID", "ok": False,
                "error": (f"invalid 'duration_s' (expect 1-"
                          f"{SYNC_INJECTION_MAX_DURATION_S:g} seconds)")})

    reason = payload.get("reason")
    if reason is not None and not isinstance(reason, str):
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False, "error": "'reason' must be a string"})
    reason = (reason or "").strip()[:200] or None

    now = time.time()
    expires_at = now + duration_s
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "UPDATE link_injections SET cleared_at=?, clear_reason='superseded'"
            " WHERE device_id=? AND cleared_at IS NULL"
            " AND (expires_at IS NULL OR expires_at > ?)",
            (now, device_id, now))
        cur = conn.execute(
            "INSERT INTO link_injections (device_id, mode, reason, duration_s,"
            " expires_at, created_by, created_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (device_id, mode, reason, duration_s, expires_at,
             principal.actor, now))
        conn.commit()
        row = conn.execute("SELECT * FROM link_injections WHERE id=?",
                           (cur.lastrowid,)).fetchone()
    except sqlite3.Error as e:
        conn.rollback()
        return JSONResponse(status_code=500, content={
            "code": "DB_ERROR", "ok": False,
            "error": f"create injection failed: {e}"})
    finally:
        conn.close()
    return JSONResponse(status_code=201, content={
        "code": "OK", "ok": True,
        "injection": _sync_injection_view(row, now),
        "affects_gate": row["mode"] in SYNC_INJECTION_GATE_MODES,
    })


@app.delete("/api/v1/sync/inject/{device_id}")
def delete_sync_inject(device_id: str, request: Request):
    """立即清除该设备当前生效的注入（幂等：没有生效注入时 cleared=0）。"""
    _principal, denied = _sync_operator_auth(request)
    if denied is not None:
        return denied
    if len(device_id) > MAX_DEVICE_ID_LEN or not _device_id_ok(device_id):
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False, "error": "invalid 'device_id'"})
    now = time.time()
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "UPDATE link_injections SET cleared_at=?, clear_reason='manual'"
            " WHERE device_id=? AND cleared_at IS NULL"
            " AND (expires_at IS NULL OR expires_at > ?)",
            (now, device_id, now))
        conn.commit()
        cleared = cur.rowcount
    except sqlite3.Error as e:
        conn.rollback()
        return JSONResponse(status_code=500, content={
            "code": "DB_ERROR", "ok": False,
            "error": f"clear injection failed: {e}"})
    finally:
        conn.close()
    return JSONResponse(status_code=200, content={
        "code": "OK", "ok": True, "device_id": device_id,
        "cleared": cleared, "cleared_at": now, "cleared_at_str": _fmt_time(now)})


# /trace 的跨表追溯表：每张表按哪些列匹配 q（text=字符串相等，int=数字相等）。
_TRACE_COLUMNS = (
    ("uploads", (("msg_id", "text"), ("request_id", "text"), ("id", "int"))),
    ("photos", (("msg_id", "text"), ("request_id", "text"), ("id", "int"))),
    ("observations", (("msg_id", "text"), ("id", "int"))),
    ("events", (("request_id", "text"),)),
    ("voice_notes", (("msg_id", "text"), ("request_id", "text"), ("id", "int"))),
    ("tasks", (("request_id", "text"), ("upload_id", "int"))),
    ("task_receipts", (("request_id", "text"), ("id", "int"))),
    ("sync_reports", (("msg_id", "text"), ("id", "int"))),
    ("vision_results", (("photo_id", "int"),)),
)
_TRACE_TIME_FIELDS = {
    "uploads": ("received_at", "ts_ms"),
    "photos": ("received_at", "ts_ms"),
    "observations": ("received_at", "ts_ms"),
    "events": ("created_at", "device_ts_ms"),
    "voice_notes": ("received_at", "ts_ms"),
    "tasks": ("created_at", None),
    "task_receipts": ("received_at", None),
    "sync_reports": ("received_at", "ts_ms"),
    "vision_results": ("created_at", None),
}


@app.get("/api/v1/trace")
def trace_lookup(request: Request):
    """按 msg_id / request_id / 行号跨表追溯一条消息的前后经过（验收排障用）。"""
    q = (request.query_params.get("q") or "").strip()
    if not q:
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False, "error": "missing 'q'"})
    if len(q) > 64:
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False, "error": "'q' too long (max 64)"})
    is_num = q.isdigit() and len(q) <= 18
    conn = _connect()
    try:
        matches = []
        for table, cols in _TRACE_COLUMNS:
            clauses, args = [], []
            for col, typ in cols:
                if typ == "int":
                    if not is_num:
                        continue
                    clauses.append(f"{col}=?")
                    args.append(int(q))
                else:
                    clauses.append(f"{col}=?")
                    args.append(q)
            if not clauses:
                continue
            rows = conn.execute(
                f"SELECT * FROM {table} WHERE " + " OR ".join(clauses)
                + " LIMIT 10", args).fetchall()
            rcol, tcol = _TRACE_TIME_FIELDS[table]
            for r in rows:
                d = dict(r)
                d["_table"] = table
                if d.get(rcol) is not None:
                    d[rcol + "_str"] = _fmt_time(d[rcol])
                if tcol and d.get(tcol) is not None:
                    d[tcol + "_str"] = _fmt_epoch_ms(d[tcol])
                matches.append(d)
    except sqlite3.Error as e:
        return JSONResponse(status_code=500, content={
            "code": "DB_ERROR", "ok": False, "error": f"trace failed: {e}"})
    finally:
        conn.close()
    return JSONResponse(status_code=200, content={
        "code": "OK", "ok": True, "q": q, "count": len(matches),
        "matches": matches})


_FILE_HASH_CACHE = {}


def _file_sha256(path):
    """文件 SHA-256（带 mtime/size 缓存）；不存在返回 None，不抛异常。"""
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (path, st.st_mtime_ns, st.st_size)
    cached = _FILE_HASH_CACHE.get(path)
    if cached is not None and cached[0] == key:
        return cached[1]
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return None
    digest = h.hexdigest()
    _FILE_HASH_CACHE[path] = (key, digest)
    return digest


def _asset_info(path, label=None):
    try:
        size = os.path.getsize(path)
    except OSError:
        size = None
    return {
        "path": label or os.path.relpath(path, _BASE_DIR).replace("\\", "/"),
        "exists": size is not None,
        "bytes": size,
        "sha256": _file_sha256(path),
    }


def _versions_payload(firmware=None):
    """各周能力版本汇总：验收时一眼看到「这份服务端带了哪些口径」。"""
    vision_dir = os.path.join(_BASE_DIR, "models", "vision")
    model_files = [
        _asset_info(os.path.join(vision_dir, "vision-mnv3-v1.2.0.ts.pt"),
                    "models/vision/vision-mnv3-v1.2.0.ts.pt"),
        _asset_info(os.path.join(vision_dir, "labels.json"),
                    "models/vision/labels.json"),
    ]
    page_assets = [
        _asset_info(os.path.join(_BASE_DIR, "static", "index.html"),
                    "static/index.html"),
        _asset_info(os.path.join(_BASE_DIR, "static", "app.js"),
                    "static/app.js"),
    ]
    return {
        "generated_at": time.time(),
        "generated_at_str": _fmt_time(time.time()),
        "server_version": SERVER_VERSION,
        "firmware_expected_version": FW_EXPECTED_VERSION,
        "firmware": firmware,
        "rule_versions": {
            "context": CONTEXT_RULE_VERSION,
            "sync_policy": SYNC_POLICY_VERSION,
            "reminders_actions": list(REMINDER_ACTIONS),
        },
        "model": {
            "name": "vision-mnv3-v1.2.0",
            "files": model_files,
        },
        "page_assets": page_assets,
        "features": [
            {"id": "multi_source", "name": "多源五态与原观测时间", "since": "week10",
             "detail": {"sources": list(SOURCE_ORDER), "states": list(SOURCE_STATES),
                        "stale_after_s": {k: v["stale_after_s"]
                                          for k, v in SOURCE_SPECS.items()},
                        "clock_skew_tol_s": CLOCK_SKEW_TOL_S}},
            {"id": "context", "name": "三层交互上下文", "since": "week11",
             "detail": {"rule_version": CONTEXT_RULE_VERSION}},
            {"id": "reminders", "name": "主动提醒与用户纠错", "since": "week12",
             "detail": {"actions": list(REMINDER_ACTIONS),
                        "quiet_s": REMINDER_QUIET_S}},
            {"id": "runtime_catalog", "name": "运行位置与能力清单", "since": "week13",
             "detail": {"runtime_location": "near_edge_host_pc",
                        "target_device_inference": False}},
            {"id": "offline_sync", "name": "离线与补传", "since": "week14",
             "detail": {"policy_version": SYNC_POLICY_VERSION,
                        "backfill_flag_s": BACKFILL_FLAG_S,
                        "msg_id_tables": ["uploads", "photos", "observations",
                                          "voice_notes", "sync_reports"],
                        "injection_modes": list(SYNC_INJECTION_MODES)}},
            {"id": "task_faults", "name": "重复、迟到、过期任务处理", "since": "week15",
             "detail": {"task_terminal_states": list(TASK_TERMINAL_STATES),
                        "cancel_endpoint": "POST /api/v1/tasks/{request_id}/cancel",
                        "late_upload": "stored as history with late_for_task=1",
                        "late_applied": "accepted only if trusted applied_at_ms <= expires_at",
                        "receipt_audit_table": "task_receipts"}},
        ],
    }


@app.get("/api/v1/versions")
def get_versions():
    """各周能力版本汇总（验收留档用）：含固件最近自报版本与模型/页面资源校验和。"""
    firmware = None
    try:
        conn = _connect()
        try:
            row = conn.execute(
                "SELECT device_id, fw_version, fw_build, received_at"
                " FROM sync_reports WHERE fw_version IS NOT NULL"
                " ORDER BY id DESC LIMIT 1").fetchone()
            if row is not None:
                firmware = {
                    "device_id": row["device_id"],
                    "fw_version": row["fw_version"],
                    "fw_build": row["fw_build"],
                    "reported_at": row["received_at"],
                    "reported_at_str": _fmt_time(row["received_at"]),
                }
        finally:
            conn.close()
    except sqlite3.Error:
        firmware = None
    return JSONResponse(status_code=200, content={
        "code": "OK", "ok": True, **_versions_payload(firmware)})


# ---------------------------------------------------------------------------
# 第 11 周：三层上下文组装。规则口径见文件头 CONTEXT_RULES / CONTEXT_CONFLICT_CN。
# 全部只读派生，唯一的写动作是把检出的冲突留档（_record_context_conflicts）。
# ---------------------------------------------------------------------------
def _vision_inference_text(row):
    """vision_results 行 → 一句明确标注「模型推断、不是观测」的证据文本（R9）。"""
    mv = row["model_version"] or row["model_name"] or "未知模型"
    if row["error"]:
        return (f"模型推断失败（{row['error']}）；这是模型推断、不是观测事实；"
                f"画面遮挡/不可用不解释为危险；模型版本 {mv}")
    label = _vision_label_text(row["label"])
    pct = int(round((row["score"] or 0) * 100))
    return (f"模型推断：{label}（{pct}%，决策 {row['decision'] or '—'}）；"
            f"这是模型推断、不是观测事实；画面遮挡/不可用不解释为危险；"
            f"模型版本 {mv}")


def _ctx_raw_item(source, table, ref, ok, text, received_at, now, window_s,
                  device_ts_ms=None, outcome=None, origin=None,
                  evidence_type="observation", late_for_task=False):
    """一条原始观测。板端时刻只在可信时才当 epoch 展示（R3）。

    outcome 与 ok 并存：ok 只有真假，分不出「失败」和「无解」。L1 是证据层，
    它必须保留这个区别，否则上层再怎么判都还原不出「网络在线但位置未更新」。
    origin 同理：`observations#12(device)` 与 `(server_derived)` 是两种证据，
    混在一起会让「凭什么说它在这」变成系统自证。
    evidence_type 区分「观测」与「模型推断」（R9）：模型推断只作参考，
    不改源状态、不替代观测。
    """
    usable = device_ts_ms is not None and device_ts_ms >= EPOCH_SANE_MS
    observed_at, time_basis = _observation_clock(device_ts_ms, received_at)
    bf = _backfill_meta(device_ts_ms, received_at, late_for_task=late_for_task)
    age = (round(now - observed_at, 3)
           if observed_at is not None else None)
    is_infer = evidence_type == "model_inference"
    return {
        "evidence_id": f"{table}#{ref}",
        "layer": CONTEXT_LAYER_RAW,
        "source": source,
        "table": table,
        "ref": str(ref),
        "ok": bool(ok),
        "outcome": outcome or ("ok" if ok else "fail"),
        "origin": origin or "device",
        "evidence_type": evidence_type,
        "evidence_type_cn": "模型推断" if is_infer else "观测",
        "is_model_inference": is_infer,
        "text": text,
        "device_ts_ms": device_ts_ms,
        "device_ts_usable": usable,
        "device_ts_str": _fmt_epoch_ms(device_ts_ms) if usable else None,
        # 观测时刻：板端时刻可信时按原观测时间（补传回看当时），否则按接收时刻。
        "observed_at": observed_at,
        "observed_at_str": _fmt_time(observed_at),
        "time_basis": time_basis,
        "time_basis_cn": ("按原观测时间" if time_basis == "device"
                          else "按服务端接收时刻"),
        "received_at": received_at,
        "received_at_str": _fmt_time(received_at),
        # 第 14/15 周：统一补传元数据（原观测时间 / 补传延迟 / 是否补传 / 是否迟到）。
        "origin_at": bf["origin_at"],
        "origin_at_str": bf["origin_at_str"],
        "backfill_s": bf["backfill_s"],
        "backfilled": bf["backfilled"],
        "late_for_task": bf["late_for_task"],
        "age_s": age,
        "age_text": _fmt_age(age),
        "window_s": window_s,
        "within_window": bool(age is not None and age <= window_s),
        "rule_id": "R9" if is_infer else "R3",
        "rule_version": CONTEXT_RULE_VERSION,
    }


def _ctx_raw_evidence(conn, device_id, now):
    """L1：每源最近一条成功 + 最近一条失败，外加该源最近一条板端观测。

    条数有上限（每源 <= 3），因此这个接口的代价与历史总量无关，只与源数有关。
    """
    out = []

    def win(src):
        return SOURCE_SPECS[src]["stale_after_s"]

    # 补传数据按原观测时间解释（R3）：按有效观测时刻取最新，补传旧批次不冒充最新。
    r = conn.execute(
        "SELECT id, ts_ms, received_at, sample_count, trigger, late_for_task FROM uploads"
        f" WHERE device_id=? ORDER BY {_obs_time_sql()} DESC, id DESC LIMIT 1",
        (device_id,)).fetchone()
    if r is not None:
        how = "按需采集" if r["trigger"] == "manual" else "周期上报"
        out.append(_ctx_raw_item(
            "imu", "uploads", r["id"], True,
            f"第 {r['id']} 批 {r['sample_count']} 点（{how}）",
            r["received_at"], now, win("imu"), r["ts_ms"],
            late_for_task=bool(r["late_for_task"])))

    p = conn.execute(
        "SELECT id, ts_ms, received_at, width, height, late_for_task FROM photos"
        " WHERE device_id=? AND purged_at IS NULL"
        f" ORDER BY {_obs_time_sql()} DESC, id DESC LIMIT 1",
        (device_id,)).fetchone()
    if p is not None:
        out.append(_ctx_raw_item(
            "camera", "photos", p["id"], True,
            f"照片 #{p['id']}（{p['width']}×{p['height']}）",
            p["received_at"], now, win("camera"), p["ts_ms"],
            late_for_task=bool(p["late_for_task"])))

    # 模型推断单列（R9）：与观测分开标 evidence_type=model_inference，
    # 只作参考，不改源状态；遮挡/不可用不解释为危险。
    vr = conn.execute(
        "SELECT vr.*, p.ts_ms AS photo_ts_ms, p.received_at AS photo_received_at"
        " FROM vision_results vr JOIN photos p ON p.id = vr.photo_id"
        " WHERE vr.device_id=? AND p.purged_at IS NULL"
        " ORDER BY vr.created_at DESC LIMIT 1", (device_id,)).fetchone()
    if vr is not None:
        infer_ok = not vr["error"]
        out.append(_ctx_raw_item(
            "camera", "vision_results", vr["photo_id"], infer_ok,
            _vision_inference_text(vr), vr["created_at"], now, win("camera"),
            None, outcome=("inference" if infer_ok else "inference_failed"),
            origin="model_inference", evidence_type="model_inference"))

    for src, kind in (("imu", "capture"), ("camera", "camera")):
        t = conn.execute(
            "SELECT request_id, status, error, completed_at, created_at FROM tasks"
            " WHERE device_id=? AND kind=? AND status IN ('failed','timeout')"
            " ORDER BY COALESCE(completed_at, created_at) DESC LIMIT 1",
            (device_id, kind)).fetchone()
        if t is not None:
            out.append(_ctx_raw_item(
                src, "tasks", t["request_id"], False,
                f"{kind} 任务 {t['status']}：{t['error'] or '未给出原因'}",
                t["completed_at"] or t["created_at"], now, win(src)))

    for ok_flag, cond in ((True, "status='ok'"), (False, "status<>'ok'")):
        v = conn.execute(
            "SELECT id, status, text, error, created_at, ts_ms, received_at"
            f" FROM voice_notes WHERE device_id=? AND {cond}"
            f" ORDER BY {_obs_time_sql('ts_ms', 'COALESCE(received_at, created_at)')}"
            " DESC, id DESC LIMIT 1",
            (device_id,)).fetchone()
        if v is not None:
            text = (f"识别到「{v['text']}」" if ok_flag else
                    f"识别失败 {v['status']}：{v['error'] or '未给出原因'}")
            out.append(_ctx_raw_item(
                "voice", "voice_notes", v["id"], ok_flag, text,
                v["received_at"] if v["received_at"] is not None else v["created_at"],
                now, win("voice"), v["ts_ms"]))

    # 直播读路径同样不淘汰（与 /live、/sources 一致）：停推后仍承认最后一帧。
    with _live_lock:
        entry = _live_frames.get(device_id)
        live = dict(entry) if entry else None
    if live is not None:
        out.append(_ctx_raw_item(
            "live", "memory", live["seq"], True,
            f"最新一帧 {live['width']}×{live['height']}（seq {live['seq']}）",
            float(live["received_at"]), now, win("live"), live.get("ts_ms")))

    for src in SOURCE_ORDER:
        o = _obs_latest(conn, device_id, src)
        if o is not None:
            oc = o["outcome"] or ("ok" if o["ok"] else "fail")
            if oc == "no_fix":
                text = o["detail"] or "本次没有拿到结果（能力正常，不是故障）"
            else:
                text = o["detail"] or ("板端自检通过" if o["ok"] else "板端自检失败")
            out.append(_ctx_raw_item(
                src, "observations", o["id"], bool(o["ok"]), text,
                o["received_at"], now, win(src), o["ts_ms"], outcome=oc,
                origin=(o["origin"] if "origin" in o.keys() else "device")))
    return out


def _ctx_derived(sources, raw):
    """L2：七源五态 + 指回 L1 的 evidence_refs。状态本身复用 _device_sources。"""
    refs = {}
    for r in raw:
        refs.setdefault(r["source"], []).append(r["evidence_id"])
    out = []
    for s in sources:
        d = dict(s)
        state = s["state"]
        d["layer"] = CONTEXT_LAYER_DERIVED
        d["evidence_refs"] = refs.get(s["source"], [])
        d["window_s"] = s["stale_after_s"]
        d["within_window"] = bool(s["age_s"] is not None
                                  and s["age_s"] <= s["stale_after_s"])
        d["rule_id"] = ("R4" if state == SOURCE_STATE_NEVER else
                        "R8" if state == SOURCE_STATE_NO_FIX else
                        "R2" if state == SOURCE_STATE_FAILED else "R1")
        d["rule_version"] = CONTEXT_RULE_VERSION
        out.append(d)
    return out


def _ctx_decisions(conn, device_id, now):
    """L3：还没收口的询问与还没执行完的任务 —— 「系统正在等人/等板子做什么」。"""
    out = []
    rows = conn.execute(
        "SELECT * FROM events WHERE device_id=? AND status IN ('pending','ack')"
        " ORDER BY created_at DESC LIMIT ?",
        (device_id, CONTEXT_MAX_PENDING)).fetchall()
    for r in rows:
        refs = []
        if r["photo_id"] is not None:
            refs.append(f"photos#{r['photo_id']}")
        if r["source"] in SOURCE_SPECS:
            refs.append(f"derived#{r['source']}")
        age = round(now - r["created_at"], 3)
        out.append({
            "decision_id": f"events#{r['request_id']}",
            "layer": CONTEXT_LAYER_DECISION,
            "kind": r["kind"],
            "kind_cn": EVENT_KIND_CN.get(r["kind"], r["kind"]),
            "source": r["source"],
            "status": r["status"],
            "status_cn": EVENT_STATUS_CN.get(r["status"], r["status"]),
            "text": r["note"] or EVENT_KIND_CN.get(r["kind"], r["kind"]),
            "actions": ["accept", "cancel", "confirm"],
            "created_at": r["created_at"],
            "created_at_str": _fmt_time(r["created_at"]),
            "age_s": age,
            "age_text": _fmt_age(age),
            "evidence_refs": refs,
            "rule_id": "R5",
            "rule_version": CONTEXT_RULE_VERSION,
        })
    tasks = conn.execute(
        "SELECT * FROM tasks WHERE device_id=?"
        " AND status NOT IN ('completed','failed','timeout','cancelled')"
        " ORDER BY created_at DESC LIMIT ?",
        (device_id, CONTEXT_MAX_PENDING)).fetchall()
    for t in tasks:
        src = {"capture": "imu", "camera": "camera"}.get(t["kind"], "imu")
        age = round(now - t["created_at"], 3)
        out.append({
            "decision_id": f"tasks#{t['request_id']}",
            "layer": CONTEXT_LAYER_DECISION,
            "kind": t["kind"],
            "kind_cn": f"{t['kind']} 任务",
            "source": src,
            "status": t["status"],
            "status_cn": TASK_STATUS_CN.get(t["status"], t["status"]),
            "text": f"等待板端执行（{t['kind']}），已等 {_fmt_age(age)}",
            "actions": [],
            "created_at": t["created_at"],
            "created_at_str": _fmt_time(t["created_at"]),
            "age_s": age,
            "age_text": _fmt_age(age),
            "evidence_refs": [f"derived#{src}"],
            "rule_id": "R5",
            "rule_version": CONTEXT_RULE_VERSION,
        })
    return out


def _ctx_conflict(rule_id, sources, detail, resolution, refs):
    return {
        "rule_id": rule_id,
        "rule_version": CONTEXT_RULE_VERSION,
        "kind": CONTEXT_CONFLICT_CN[rule_id],
        "sources": list(sources),
        "detail": detail,
        "resolution": resolution,
        "evidence_refs": list(refs),
    }


def _ctx_conflicts(derived, raw, decisions):
    """R5：固定的四条矛盾检测。命中就摆出来，绝不静默取一条当真相。"""
    by = {d["source"]: d for d in derived}

    def find(src, table, ok):
        for r in raw:
            if r["source"] == src and r["table"] == table and r["ok"] is ok:
                return r
        return None

    out = []
    cam_obs, cam_ph = find("camera", "observations", False), find("camera", "photos", True)
    if cam_obs is not None and cam_ph is not None and cam_ph["within_window"]:
        newer = "照片" if cam_ph["observed_at"] >= cam_obs["observed_at"] else "观测"
        out.append(_ctx_conflict(
            "C1", ("camera",),
            f"板端观测说摄像头失败（{cam_obs['age_text']}前：{cam_obs['text']}），"
            f"但 {cam_ph['age_text']}前刚入库照片 #{cam_ph['ref']}。",
            f"按 R2 取较晚的证据：{newer}更晚，以它为准；另一条只作历史参考。",
            (cam_obs["evidence_id"], cam_ph["evidence_id"])))

    net = find("network", "observations", True)
    imu = by.get("imu")
    if (net is not None and net["within_window"] and imu is not None
            and imu["state"] in (SOURCE_STATE_STALE, SOURCE_STATE_NEVER)):
        out.append(_ctx_conflict(
            "C2", ("network", "imu"),
            f"网络观测 {net['age_text']}前还是好的，但惯性数据是"
            f"「{imu['state_cn']}」（{imu['age_text']}）。",
            "链路通不等于在采：按 R1/R4 保留 imu 自己的状态，"
            "先确认是否主动暂停或采集任务没下发，不要据此判网络故障。",
            (net["evidence_id"], f"derived#imu")))

    clk = find("clock", "observations", False)
    sane = next((r for r in raw if r["device_ts_usable"]), None)
    if clk is not None and clk["within_window"] and sane is not None:
        out.append(_ctx_conflict(
            "C3", ("clock", sane["source"]),
            f"板端报未对时（{clk['age_text']}前），但 {sane['evidence_id']} "
            f"带着可信 epoch {sane['device_ts_str']}。",
            "按 R3 两条都留：板端时刻可信且不超前时按原观测时间解释（补传数据按原观测时间）；"
            "未对时只用服务端接收时刻；对时状态以较晚的观测为准。",
            (clk["evidence_id"], sane["evidence_id"])))

    cam = by.get("camera")
    open_vision = [d for d in decisions
                   if d["layer"] == CONTEXT_LAYER_DECISION
                   and str(d["kind"]).startswith(VISION_INQUIRY_PREFIX)]
    if cam is not None and cam["state"] == SOURCE_STATE_OK and open_vision:
        d = open_vision[0]
        out.append(_ctx_conflict(
            "C4", ("camera",),
            f"「{d['kind_cn']}」询问还挂着（{d['age_text']}前登记），"
            f"但摄像头源现在判成功（{cam['age_text']}前刚更新）。",
            "询问可能已过时：按 R2 以较晚的成功证据为准，"
            "人可以直接忽略这条询问，不必再重拍。",
            (d["decision_id"], "derived#camera")))
    return out


def _ctx_explained(derived):
    """R6：看着像故障、其实有正当理由的情况，单独列出来免得被当成冲突。"""
    out = []
    for d in derived:
        if (d["source"] == "imu" and d["state"] == SOURCE_STATE_STALE
                and d["extra"].get("periodic_paused")):
            out.append({
                "rule_id": "R6",
                "rule_version": CONTEXT_RULE_VERSION,
                "source": "imu",
                "detail": f"惯性数据陈旧（{d['age_text']}），但周期上报正被主动暂停。",
                "resolution": "陈旧是预期行为，不是故障；恢复周期上报后会自动转成功。",
                "evidence_refs": list(d["evidence_refs"]) + ["derived#imu"],
            })
    return out


def _ctx_reminders(prefs, now):
    """L2 的一部分：用户显式偏好与短期抑制窗（第 12 周，R7）。"""
    view = _reminder_config_view(prefs["config"], now)
    view.update({"version": prefs["version"], "is_default": prefs["is_default"],
                 "updated_at": prefs["updated_at"],
                 "updated_at_str": prefs["updated_at_str"],
                 "reason": prefs["reason"], "rule_id": "R7",
                 "rule_version": CONTEXT_RULE_VERSION})
    return view


def _ctx_feedback_facts(reminders, now):
    """用户表过的态也是已知事实 —— 否则页面会接着催一件人已经回答过的事。"""
    out = []
    for q in reminders["quiet"]:
        if not q["active"]:
            continue
        out.append({
            "fact_id": f"feedback#quiet#{q['kind']}",
            "text": (f"用户纠正过「{q['kind_cn']}」，{_fmt_age(q['until'] - now)}内"
                     "不再重复提醒。"),
            "layer": CONTEXT_LAYER_DERIVED,
            "source": VISION_INQUIRY_SOURCE,
            "evidence_refs": [f"reminder_prefs#v{reminders['version']}"],
            "updated_at": reminders["updated_at"],
            "updated_at_str": reminders["updated_at_str"],
            "age_s": None, "age_text": "未知",
            "window_s": REMINDER_QUIET_S,
            "within_window": True,
            "rule_id": "R7",
            "rule_version": CONTEXT_RULE_VERSION,
        })
    if reminders["snoozed"]:
        out.append({
            "fact_id": "feedback#snooze",
            "text": (f"用户选了「稍后」，{reminders['snooze_left_text']}内"
                     "不主动提醒；未收口的询问仍然保留。"),
            "layer": CONTEXT_LAYER_DECISION,
            "source": VISION_INQUIRY_SOURCE,
            "evidence_refs": [f"reminder_prefs#v{reminders['version']}"],
            "updated_at": reminders["updated_at"],
            "updated_at_str": reminders["updated_at_str"],
            "age_s": None, "age_text": "未知",
            "window_s": REMINDER_SNOOZE_S,
            "within_window": True,
            "rule_id": "R7",
            "rule_version": CONTEXT_RULE_VERSION,
        })
    if not reminders["enabled"]:
        out.append({
            "fact_id": "feedback#disabled",
            "text": "该设备已关闭主动提醒：判出问题也不会主动催，只在本页列出。",
            "layer": CONTEXT_LAYER_DECISION,
            "source": VISION_INQUIRY_SOURCE,
            "evidence_refs": [f"reminder_prefs#v{reminders['version']}"],
            "updated_at": reminders["updated_at"],
            "updated_at_str": reminders["updated_at_str"],
            "age_s": None, "age_text": "未知",
            "window_s": None, "within_window": True,
            "rule_id": "R7",
            "rule_version": CONTEXT_RULE_VERSION,
        })
    return out


def _ctx_facts(derived, raw, reminders, now):
    """已知事实：每条都带来源、更新时间、时间窗与规则号，页面可直接照着解释。"""
    out = []
    for d in derived:
        out.append({
            "fact_id": f"state#{d['source']}",
            "text": f"{d['name_cn']}：{d['state_cn']}。{d['note']}",
            "layer": CONTEXT_LAYER_DERIVED,
            "source": d["source"],
            "evidence_refs": list(d["evidence_refs"]),
            "updated_at": d["last_ok_at"] or d["last_fail_at"],
            "updated_at_str": d["last_ok_at_str"] or d["last_fail_at_str"],
            "age_s": d["age_s"],
            "age_text": d["age_text"],
            "window_s": d["window_s"],
            "within_window": d["within_window"],
            "rule_id": d["rule_id"],
            "rule_version": CONTEXT_RULE_VERSION,
        })
    sane = [r for r in raw if r["device_ts_ms"] is not None]
    if sane:
        usable = [r for r in sane if r["device_ts_usable"]]
        out.append({
            "fact_id": "clock#trust",
            "text": (f"板端时刻可信（{len(usable)}/{len(sane)} 条证据带合理 epoch）："
                     "按原观测时间解释（补传数据回看当时，不当作刚发生）；"
                     "明显超前时回退服务端接收时刻。" if usable else
                     "板端未对时：所有 ts_ms 都是 1970 起的开机秒数，"
                     "不能当时刻用，新鲜度只认服务端接收时刻。"),
            "layer": CONTEXT_LAYER_RAW,
            "source": "clock",
            "evidence_refs": [r["evidence_id"] for r in sane],
            "updated_at": max(r["received_at"] for r in sane),
            "updated_at_str": _fmt_time(max(r["received_at"] for r in sane)),
            "age_s": None, "age_text": "未知",
            "window_s": SOURCE_SPECS["clock"]["stale_after_s"],
            "within_window": bool(usable),
            "rule_id": "R3",
            "rule_version": CONTEXT_RULE_VERSION,
        })
    # 模型推断也是「已知」的一种，但必须单列并保留「不是观测事实」的措辞（R9）。
    for r in raw:
        if r.get("evidence_type") != "model_inference":
            continue
        out.append({
            "fact_id": f"inference#{r['evidence_id']}",
            "text": r["text"],
            "layer": CONTEXT_LAYER_RAW,
            "source": r["source"],
            "evidence_refs": [r["evidence_id"]],
            "updated_at": r["observed_at"],
            "updated_at_str": r["observed_at_str"],
            "age_s": r["age_s"],
            "age_text": r["age_text"],
            "window_s": r["window_s"],
            "within_window": r["within_window"],
            "rule_id": "R9",
            "rule_version": CONTEXT_RULE_VERSION,
        })
    out += _ctx_feedback_facts(reminders, now)
    return out


def _ctx_pending(derived, decisions, conflicts, reminders):
    """待确认信息：缺失/失败/矛盾都变成一句可以直接问人的话 + 可选回答。

    answerable 标记能不能在上下文页点选项记录澄清（R10）：缺失/无解/失败与
    冲突可以回答；进行中的询问/任务属于交互决策，只读展示，指向对应页面处理。
    """
    out = []
    for d in derived:
        if d["state"] == SOURCE_STATE_NEVER:
            out.append({
                "pending_id": f"src#{d['source']}",
                "source": d["source"],
                "question": f"{d['name_cn']}还没有任何证据，是没启用还是没成功过？",
                "why": d["note"],
                "options": ["这个源本来就没启用", "让板端补报一次自检", "建一个任务试一次"],
                "evidence_refs": list(d["evidence_refs"]),
                "answerable": True,
                "answer_hint": "点下面选项记录你的澄清（短期有效，不改变底层源状态）；"
                               "源本身仍需在板端或任务里补报证据。",
                "rule_id": "R4",
                "rule_version": CONTEXT_RULE_VERSION,
            })
        elif d["state"] == SOURCE_STATE_NO_FIX:
            if d["source"] == "position":
                hint = ("点选项记录你的澄清（短期有效）；位置需要在『多源状态』页的"
                        "AP 登记卡片登记后才会转成功。")
            else:
                hint = "点选项记录你的澄清（短期有效，不改变底层源状态）；必要时再重试一次。"
            out.append({
                "pending_id": f"src#{d['source']}",
                "source": d["source"],
                "question": (f"{d['name_cn']}本次没有结果（能力正常），"
                             f"要现在处理吗？"),
                "why": d["note"],
                "options": ["去登记这个 AP 的位置", "换个位置再试一次",
                            "这是正常工况，暂不处理"],
                "evidence_refs": list(d["evidence_refs"]),
                "answerable": True,
                "answer_hint": hint,
                "rule_id": "R8",
                "rule_version": CONTEXT_RULE_VERSION,
            })
        elif d["state"] == SOURCE_STATE_FAILED:
            out.append({
                "pending_id": f"src#{d['source']}",
                "source": d["source"],
                "question": f"{d['name_cn']}最近一次是失败，原因是否已经排除？",
                "why": d["note"],
                "options": ["已排除，重试一次", "还没排除，先别重试", "这不是故障，忽略"],
                "evidence_refs": list(d["evidence_refs"]),
                "answerable": True,
                "answer_hint": "点选项记录你的澄清（短期有效，不改变底层源状态）；"
                               "重试或排查后由后续证据更新状态。",
                "rule_id": "R2",
                "rule_version": CONTEXT_RULE_VERSION,
            })
    for c in conflicts:
        out.append({
            "pending_id": f"conflict#{c['rule_id']}",
            "source": c["sources"][0],
            "question": f"{c['kind']} —— 以哪条证据为准？",
            "why": c["detail"],
            "options": [c["resolution"], "两条都不对，我来纠正"],
            "evidence_refs": list(c["evidence_refs"]),
            "answerable": True,
            "answer_hint": "点选项确认采用哪条口径并记为澄清（短期有效，不改变底层证据）。",
            "rule_id": c["rule_id"],
            "rule_version": CONTEXT_RULE_VERSION,
        })
    for d in decisions:
        # R7：用户说了「稍后」，就别在静默窗内把同一条询问再问一遍。
        if reminders["snoozed"] and str(d["kind"]).startswith(VISION_INQUIRY_PREFIX):
            continue
        if d["actions"]:
            if str(d["kind"]).startswith(VISION_INQUIRY_PREFIX):
                hint = "在『提醒与纠错』页响应这条提醒（确认/纠正/忽略/稍后）。"
            else:
                hint = "在『事件闭环』页回应这条事件。"
            out.append({
                "pending_id": d["decision_id"],
                "source": d["source"],
                "question": d["text"],
                "why": f"{d['kind_cn']} · {d['status_cn']} · {d['age_text']}前登记",
                "options": ["确认并重拍", "忽略", "先受理，稍后决定"],
                "evidence_refs": list(d["evidence_refs"]),
                "answerable": False,
                "answer_hint": hint,
                "rule_id": "R5",
                "rule_version": CONTEXT_RULE_VERSION,
            })
    return out[:CONTEXT_MAX_PENDING]


def _ctx_answers(conn, device_id, now):
    """短期内的待确认回答：按 pending_id 留最新一条，超出 TTL 的自动忽略。"""
    if CONTEXT_ANSWER_TTL_S <= 0:
        return {}
    rows = conn.execute(
        "SELECT pending_id, answer, by, answered_at FROM context_answers"
        " WHERE device_id=? AND answered_at >= ?"
        " ORDER BY answered_at DESC, id DESC",
        (device_id, now - CONTEXT_ANSWER_TTL_S)).fetchall()
    out = {}
    for r in rows:
        pid = r["pending_id"]
        if pid in out:
            continue
        exp = r["answered_at"] + CONTEXT_ANSWER_TTL_S
        out[pid] = {
            "answer": r["answer"],
            "by": r["by"],
            "answered_at": r["answered_at"],
            "answered_at_str": _fmt_time(r["answered_at"]),
            "expires_at": exp,
            "expires_at_str": _fmt_time(exp),
        }
    return out


def _split_ctx_pending(pending, answers):
    """把已回答且可回答的待确认项移进 clarified；其余保持 pending。"""
    remaining, clarified = [], []
    for p in pending:
        a = answers.get(p["pending_id"]) if p.get("answerable") else None
        if a is None:
            remaining.append(p)
            continue
        item = dict(p)
        item.update({
            "clarified": True,
            "answer": a["answer"],
            "by": a["by"],
            "answered_at": a["answered_at"],
            "answered_at_str": a["answered_at_str"],
            "answer_expires_at": a["expires_at"],
            "answer_expires_at_str": a["expires_at_str"],
            "answer_ttl_s": CONTEXT_ANSWER_TTL_S,
        })
        clarified.append(item)
    return remaining, clarified


def _ctx_reply(facts, pending, conflicts, explained, clarified=None):
    """把三层拼成一段人话：先说已知，再说待确认，矛盾与豁免单独点出来。"""
    lines = ["已知事实："]
    lines += [f"· {f['text']}" for f in facts]
    if explained:
        lines.append("看着像问题但有正当理由：")
        lines += [f"· {e['detail']}{e['resolution']}" for e in explained]
    if conflicts:
        lines.append("证据互相矛盾（需要判断）：")
        lines += [f"· {c['detail']} {c['resolution']}" for c in conflicts]
    if pending:
        lines.append("待确认：")
        lines += [f"· {p['question']}" for p in pending]
    else:
        lines.append("待确认：暂无，所有源都有窗口内的证据。")
    if clarified:
        lines.append("已澄清（用户回答，短期有效）：")
        lines += [f"· {c['pending_id']}：{c['answer']}"
                  f"（{c['answered_at_str']}）" for c in clarified]
    return "\n".join(lines)


def _record_context_conflicts(conn, device_id, conflicts, now):
    """冲突留档：同设备同规则同类型在去重窗内只留一条，超保留期的清掉。

    放在读路径上写库与 _expire_stale_tasks 同一哲学（惰性、无后台线程）：
    冲突是偶发的，只有人来看的那一刻才知道它发生过，不落库就永远留不下样例。
    """
    if CONTEXT_CONFLICT_RETENTION_S > 0:
        conn.execute(
            "DELETE FROM context_conflicts WHERE device_id=? AND detected_at < ?",
            (device_id, now - CONTEXT_CONFLICT_RETENTION_S))
    for c in conflicts:
        prev = conn.execute(
            "SELECT id FROM context_conflicts"
            " WHERE device_id=? AND rule_id=? AND kind=? AND detected_at >= ?"
            " LIMIT 1",
            (device_id, c["rule_id"], c["kind"],
             now - CONTEXT_CONFLICT_DEDUP_S)).fetchone()
        if prev is not None:
            continue
        conn.execute(
            "INSERT INTO context_conflicts (device_id, rule_id, rule_version,"
            " kind, sources, detail, resolution, evidence, detected_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (device_id, c["rule_id"], c["rule_version"], c["kind"],
             ",".join(c["sources"]), c["detail"], c["resolution"],
             json.dumps(c["evidence_refs"], ensure_ascii=False), now))


def _device_context(conn, device_id, now=None):
    """一台设备的完整交互上下文（三层 + 已知事实 + 待确认 + 冲突 + 豁免）。

    先跑惰性过期再组装：否则早已 timeout 的任务会被算成「正在等板子」，
    与 /sources、/tasks 的口径互相矛盾。
    """
    now = time.time() if now is None else now
    _expire_stale_tasks(conn, device_id)
    _expire_stale_events(conn, device_id)
    sources = _device_sources(conn, device_id, now)
    raw = _ctx_raw_evidence(conn, device_id, now)
    derived = _ctx_derived(sources, raw)
    decisions = _ctx_decisions(conn, device_id, now)
    conflicts = _ctx_conflicts(derived, raw, decisions)
    explained = _ctx_explained(derived)
    reminders = _ctx_reminders(_reminder_prefs(conn, device_id), now)
    facts = _ctx_facts(derived, raw, reminders, now)
    pending_all = _ctx_pending(derived, decisions, conflicts, reminders)
    answers = _ctx_answers(conn, device_id, now)
    pending, clarified = _split_ctx_pending(pending_all, answers)
    _record_context_conflicts(conn, device_id, conflicts, now)
    conn.commit()
    return {
        "device_id": device_id,
        "rule_version": CONTEXT_RULE_VERSION,
        "rules": dict(CONTEXT_RULES),
        "generated_at": now,
        "generated_at_str": _fmt_time(now),
        "layer_cn": dict(CONTEXT_LAYER_CN),
        "raw": raw,
        "derived": derived,
        "decisions": decisions,
        "known_facts": facts,
        "pending": pending,
        "clarified": clarified,
        "answers_ttl_s": CONTEXT_ANSWER_TTL_S,
        "conflicts": conflicts,
        "explained": explained,
        "reminders": reminders,
        "reply": _ctx_reply(facts, pending, conflicts, explained, clarified),
    }


def _ctx_device_arg(request):
    """device_id 必填且合法 —— 与 /sources 同口径（不做全设备下钻）。"""
    device_id = (request.query_params.get("device_id") or "").strip()
    if not device_id:
        return None, JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False, "error": "missing 'device_id'"})
    if len(device_id) > MAX_DEVICE_ID_LEN or not _device_id_ok(device_id):
        return None, JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False, "error": "invalid 'device_id'"})
    return device_id, None


@app.get("/api/v1/context")
def get_context(request: Request):
    """交互上下文：原始观测 / 派生状态 / 交互决策三层对照 + 已知事实 + 待确认。

    ?device_id=… 必填。reply 是拼好的一段人话（Agent 与页面共用同一份，
    避免两处各写一套解释口径）。conflicts 会顺手留档，见 /context/conflicts。
    """
    device_id, bad = _ctx_device_arg(request)
    if bad is not None:
        return bad
    conn = _connect()
    try:
        ctx = _device_context(conn, device_id)
    finally:
        conn.close()
    return JSONResponse(status_code=200,
                        content={"code": "OK", "ok": True, **ctx})


@app.post("/api/v1/context/pending/answer")
async def answer_context_pending(request: Request):
    """页面回答待确认项：只记澄清事实（TTL 内有效），不改底层源状态（R10）。

    body: {"device_id":"…","pending_id":"src#voice","answer":"…","by":"web"}
    已回答过的同一 pending_id 可在 TTL 内改答（留最新一条）；过 TTL 后该 pending
    重新回到待确认，旧回答不再生效。
    """
    body, bad = await _read_json_limited(request)
    if bad is not None:
        return bad
    if not isinstance(body, dict):
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False,
            "error": "request body must be a JSON object"})
    device_id = body.get("device_id")
    if not isinstance(device_id, str) or not device_id.strip():
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False,
            "error": "missing 'device_id'"})
    device_id = device_id.strip()
    if len(device_id) > MAX_DEVICE_ID_LEN or not _device_id_ok(device_id):
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False, "error": "invalid 'device_id'"})
    pending_id = body.get("pending_id")
    if not isinstance(pending_id, str) or not pending_id.strip() \
            or len(pending_id.strip()) > 200:
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False, "error": "invalid 'pending_id'"})
    pending_id = pending_id.strip()
    answer = body.get("answer")
    if not isinstance(answer, str) or not answer.strip() \
            or len(answer.strip()) > CONTEXT_ANSWER_MAX_LEN:
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False,
            "error": "invalid 'answer' (expect 1..%d chars)"
                     % CONTEXT_ANSWER_MAX_LEN})
    answer = answer.strip()
    by = body.get("by")
    if by is None:
        by = "web"
    elif not isinstance(by, str) or len(by.strip()) > 64:
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False, "error": "invalid 'by'"})
    else:
        by = by.strip() or "web"

    now = time.time()
    conn = _connect()
    try:
        ctx = _device_context(conn, device_id, now)
        item = next((p for p in ctx["pending"]
                     if p["pending_id"] == pending_id), None)
        if item is None:
            item = next((c for c in ctx["clarified"]
                         if c["pending_id"] == pending_id), None)
        if item is None:
            return JSONResponse(status_code=404, content={
                "code": "NOT_FOUND", "ok": False,
                "error": "未知或已回答的待确认项（可能已过期）"})
        if not item.get("answerable"):
            return JSONResponse(status_code=409, content={
                "code": "NOT_ANSWERABLE", "ok": False,
                "error": "该待确认项需要在对应页面处理，不能在这里回答",
                "hint": item.get("answer_hint", "")})
        conn.execute(
            "INSERT INTO context_answers (device_id, pending_id, answer, by,"
            " answered_at) VALUES (?,?,?,?,?)",
            (device_id, pending_id, answer, by, now))
        conn.commit()
    except sqlite3.Error as e:
        conn.rollback()
        return JSONResponse(status_code=500, content={
            "code": "DB_ERROR", "ok": False,
            "error": f"answer context pending failed: {e}"})
    finally:
        conn.close()
    exp = now + CONTEXT_ANSWER_TTL_S
    return JSONResponse(status_code=200, content={
        "code": "OK", "ok": True, "device_id": device_id,
        "pending_id": pending_id,
        "answer": {
            "answer": answer, "by": by,
            "answered_at": now, "answered_at_str": _fmt_time(now),
            "expires_at": exp, "expires_at_str": _fmt_time(exp),
        },
        "ttl_s": CONTEXT_ANSWER_TTL_S,
    })


@app.get("/api/v1/context/conflicts")
def list_context_conflicts(request: Request):
    """冲突样例记录（下钻排障）：?device_id=…&rule_id=C1&limit=n（1-200，默认 20）。"""
    device_id, bad = _ctx_device_arg(request)
    if bad is not None:
        return bad
    rule_id = (request.query_params.get("rule_id") or "").strip().upper()
    if rule_id and rule_id not in CONTEXT_CONFLICT_CN:
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False,
            "error": f"unknown rule_id '{rule_id}'"})
    try:
        limit = int(request.query_params.get("limit", 20))
    except (TypeError, ValueError):
        limit = 20
    limit = max(1, min(200, limit))
    where, args = ["device_id=?"], [device_id]
    if rule_id:
        where.append("rule_id=?")
        args.append(rule_id)
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM context_conflicts WHERE " + " AND ".join(where)
            + " ORDER BY detected_at DESC, id DESC LIMIT ?",
            args + [limit]).fetchall()
        total = conn.execute(
            "SELECT COUNT(*) AS n FROM context_conflicts WHERE "
            + " AND ".join(where), args).fetchone()["n"]
    finally:
        conn.close()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["evidence_refs"] = json.loads(d.pop("evidence") or "[]")
        except (ValueError, TypeError):
            d["evidence_refs"] = []
        d["sources"] = [s for s in str(d["sources"]).split(",") if s]
        d["detected_at_str"] = _fmt_time(d["detected_at"])
        out.append(d)
    return JSONResponse(status_code=200, content={
        "code": "OK", "ok": True, "count": len(out), "total": total,
        "rule_version": CONTEXT_RULE_VERSION,
        "retention_s": CONTEXT_CONFLICT_RETENTION_S,
        "conflicts": out,
    })


# ---------------------------------------------------------------------------
# 第 12 周：让用户纠错影响后续提醒
#
# 主动提醒（= 第 9 周的 vision_* 询问）此前只有环境变量级的全局开关与冷却，
# 用户能做的只有「确认 / 忽略」，而且忽略一次不影响下一次 —— 同一个误判会一直催。
# 这一周补三件事：
#   1) 显式偏好：每台设备一份可改、可查、可回退的配置（reminder_prefs）
#   2) 五种有限反馈：确认 / 纠正 / 忽略 / 稍后 / 恢复默认（reminder_feedback）
#   3) 前后对照：以某次配置生效时刻切分，比较重复提醒次数、任务结果与各源证据增量
#
# 两个刻意的选择：
#   * 回退 = 用旧配置写一个**新版本**，不删历史。删掉版本号会让「上周为什么没提醒」
#     永远查不清，而这正是本周交付物要回答的问题。
#   * quiet_until / snooze_until 到期后**不改库**，只在判定时与 now 比较。它们是
#     「用户在 T 时刻把这类静默到 T+600」这条事实，本身有审计价值；读路径改库反而
#     会把版本号刷成一堆无意义的自增。
# ---------------------------------------------------------------------------
REMINDER_ACTIONS = ("confirm", "correct", "ignore", "later", "reset_default")
REMINDER_ACTION_CN = {
    "confirm": "确认并重拍",
    "correct": "纠正（模型判错了）",
    "ignore": "忽略（这次不用管）",
    "later": "稍后（先别催我）",
    "reset_default": "恢复默认",
}
REMINDER_COOLDOWN_MIN_S = 5.0
REMINDER_COOLDOWN_MAX_S = 3600.0
REMINDER_TTL_MIN_S = 30.0
REMINDER_TTL_MAX_S = 86400.0
REMINDER_IGNORE_BACKOFF = 2.0     # 每忽略一次冷却翻倍，上限 REMINDER_COOLDOWN_MAX_S
REMINDER_QUIET_S = float(os.environ.get("SENSOR_REMINDER_QUIET_S", "600"))
REMINDER_SNOOZE_S = float(os.environ.get("SENSOR_REMINDER_SNOOZE_S", "300"))
REMINDER_SNOOZE_MAX_S = 86400.0
REMINDER_COMPARE_MAX_WINDOW_S = 30 * 86400.0
REMINDER_SUPPRESS_CN = {
    "disabled": "该设备已关闭主动提醒",
    "snoozed": "用户选了「稍后」，还在静默窗内",
    "quiet": "用户纠正过这个类型，还在抑制窗内",
    "duplicate": "同类型已有未收口的提醒，不重复催",
    "cooldown": "距上一条同类型提醒不足冷却秒数",
}
REMINDER_PREF_ACTIONS = ("set", "feedback", "rollback")


def _reminder_defaults():
    """默认偏好 = 环境变量口径。version 0 是这一份，刻意不落库。"""
    return {
        "enabled": bool(VISION_INQUIRY_ENABLED),
        "cooldown_s": float(VISION_INQUIRY_COOLDOWN_S),
        "ttl_s": float(EVENT_DEFAULT_TTL_S),
        "quiet_until": {},
        "snooze_until": 0.0,
    }


def _reminder_config_view(cfg, now):
    """配置 → 对外视图：把「静默到某时刻」翻译成「现在还静不静」。"""
    quiet = []
    for kind, until in sorted((cfg.get("quiet_until") or {}).items()):
        until = float(until)
        quiet.append({
            "kind": kind,
            "kind_cn": EVENT_KIND_CN.get(kind, kind),
            "until": until,
            "until_str": _fmt_time(until),
            "active": until > now,
            "left_text": _fmt_age(until - now) if until > now else "已到期",
        })
    snooze = float(cfg.get("snooze_until") or 0.0)
    return {
        "enabled": bool(cfg.get("enabled")),
        "cooldown_s": float(cfg.get("cooldown_s")),
        "ttl_s": float(cfg.get("ttl_s")),
        "quiet": quiet,
        "quiet_active": [q["kind"] for q in quiet if q["active"]],
        "snooze_until": snooze,
        "snooze_until_str": _fmt_time(snooze) if snooze else None,
        "snoozed": snooze > now,
        "snooze_left_text": _fmt_age(snooze - now) if snooze > now else None,
    }


def _reminder_prefs(conn, device_id):
    """当前生效偏好 + 版本号。没有行就是默认版（version 0）。"""
    row = conn.execute("SELECT * FROM reminder_prefs WHERE device_id=?",
                       (device_id,)).fetchone()
    if row is None:
        return {"device_id": device_id, "version": 0,
                "config": _reminder_defaults(), "is_default": True,
                "updated_at": None, "updated_at_str": None,
                "updated_by": None, "reason": "默认口径（还没改过）"}
    return {"device_id": device_id, "version": int(row["version"]),
            "config": json.loads(row["config"]), "is_default": False,
            "updated_at": row["updated_at"],
            "updated_at_str": _fmt_time(row["updated_at"]),
            "updated_by": row["updated_by"], "reason": row["reason"]}


def _reminder_save(conn, device_id, config, action, reason, by, now):
    """写一个新版本：prefs 覆盖 + versions 追加。返回 (before, after)。"""
    prev = conn.execute("SELECT version FROM reminder_prefs WHERE device_id=?",
                        (device_id,)).fetchone()
    before = int(prev["version"]) if prev is not None else 0
    after = before + 1
    blob = json.dumps(config, ensure_ascii=False, sort_keys=True)
    conn.execute(
        "INSERT INTO reminder_prefs (device_id, version, config, updated_at,"
        " updated_by, reason) VALUES (?,?,?,?,?,?)"
        " ON CONFLICT(device_id) DO UPDATE SET version=excluded.version,"
        " config=excluded.config, updated_at=excluded.updated_at,"
        " updated_by=excluded.updated_by, reason=excluded.reason",
        (device_id, after, blob, now, by, reason))
    conn.execute(
        "INSERT INTO reminder_pref_versions (device_id, version, config, action,"
        " reason, changed_by, changed_at) VALUES (?,?,?,?,?,?,?)",
        (device_id, after, blob, action, reason, by, now))
    return before, after


def _reminder_gate(prefs, kind, prev_status, prev_created_at, now):
    """返回抑制原因（None = 放行）。顺序固定，便于解释「这次为什么没提醒」。"""
    cfg = prefs["config"]
    if not cfg.get("enabled"):
        return "disabled"
    if float(cfg.get("snooze_until") or 0.0) > now:
        return "snoozed"
    if float((cfg.get("quiet_until") or {}).get(kind, 0.0)) > now:
        return "quiet"
    if prev_status is not None and prev_status not in EVENT_TERMINAL_STATES:
        return "duplicate"
    if (prev_created_at is not None
            and now - prev_created_at < float(cfg["cooldown_s"])):
        return "cooldown"
    return None


def _reminder_patch_validate(patch):
    """显式改偏好：只认三个字段，越界一律 400。返回 (clean, error)。"""
    if not isinstance(patch, dict) or not patch:
        return None, "'patch' must be a non-empty object"
    allowed = {"enabled", "cooldown_s", "ttl_s"}
    unknown = set(patch) - allowed
    if unknown:
        return None, f"unknown patch keys: {sorted(unknown)}"
    clean = {}
    if "enabled" in patch:
        if not isinstance(patch["enabled"], bool):
            return None, "'enabled' must be a boolean"
        clean["enabled"] = patch["enabled"]
    for key, lo, hi in (("cooldown_s", REMINDER_COOLDOWN_MIN_S, REMINDER_COOLDOWN_MAX_S),
                        ("ttl_s", REMINDER_TTL_MIN_S, REMINDER_TTL_MAX_S)):
        if key not in patch:
            continue
        v = patch[key]
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return None, f"'{key}' must be a number"
        if not lo <= float(v) <= hi:
            return None, f"'{key}' must be within [{lo}, {hi}]"
        clean[key] = float(v)
    return clean, None


def _reminder_version_view(row):
    d = dict(row)
    d["config"] = json.loads(d["config"])
    d["changed_at_str"] = _fmt_time(d["changed_at"])
    d["action_cn"] = {"set": "显式改偏好", "feedback": "用户反馈",
                      "rollback": "回退到旧版本"}.get(d["action"], d["action"])
    return d


def _reminder_feedback_view(row):
    d = dict(row)
    try:
        d["correction"] = json.loads(d.pop("correction") or "{}")
    except (ValueError, TypeError):
        d["correction"] = {}
    d["action_cn"] = REMINDER_ACTION_CN.get(d["action"], d["action"])
    d["kind_cn"] = EVENT_KIND_CN.get(d["kind"], d["kind"])
    d["created_at_str"] = _fmt_time(d["created_at"])
    return d


def _reminder_diff(before, after):
    """两版配置的差异，逐字段列出来 —— 「配置变化记录」要能一眼看懂改了什么。"""
    out = []
    for key in ("enabled", "cooldown_s", "ttl_s", "snooze_until"):
        a, b = before.get(key), after.get(key)
        if a != b:
            out.append({"field": key, "before": a, "after": b})
    qa, qb = before.get("quiet_until") or {}, after.get("quiet_until") or {}
    for kind in sorted(set(qa) | set(qb)):
        if qa.get(kind) != qb.get(kind):
            out.append({"field": f"quiet_until.{kind}",
                        "before": qa.get(kind), "after": qb.get(kind)})
    return out


def _reminder_window_metrics(conn, device_id, start, end, window_s):
    """一个时间窗内的交互指标。窗口是 [start, end)，两端都不含 end。"""
    kinds = list(VISION_INQUIRY_KINDS)
    marks = ",".join("?" * len(kinds))
    rows = conn.execute(
        f"SELECT request_id, kind, source, status, created_at FROM events"
        f" WHERE device_id=? AND kind IN ({marks})"
        f" AND created_at>=? AND created_at<? ORDER BY created_at",
        [device_id] + kinds + [start, end]).fetchall()
    by_kind, by_src, seen, repeats = {}, {}, set(), 0
    for r in rows:
        by_kind[r["kind"]] = by_kind.get(r["kind"], 0) + 1
        by_src[r["source"]] = by_src.get(r["source"], 0) + 1
        if r["kind"] in seen:
            repeats += 1
        seen.add(r["kind"])
    fb = conn.execute(
        "SELECT action, correction FROM reminder_feedback"
        " WHERE device_id=? AND created_at>=? AND created_at<?",
        (device_id, start, end)).fetchall()
    by_action = {a: 0 for a in REMINDER_ACTIONS}
    recapture_ids = []
    for f in fb:
        by_action[f["action"]] = by_action.get(f["action"], 0) + 1
        try:
            rid = (json.loads(f["correction"] or "{}") or {}).get("recapture_request_id")
        except (ValueError, TypeError):
            rid = None
        if rid:
            recapture_ids.append(rid)
    tasks = {s: 0 for s in TASK_STATUS_CN}
    if recapture_ids:
        qs = ",".join("?" * len(recapture_ids))
        for t in conn.execute(
                f"SELECT status FROM tasks WHERE request_id IN ({qs})",
                recapture_ids):
            tasks[t["status"]] = tasks.get(t["status"], 0) + 1
    conflicts = conn.execute(
        "SELECT COUNT(*) AS n FROM context_conflicts"
        " WHERE device_id=? AND detected_at>=? AND detected_at<?",
        (device_id, start, end)).fetchone()["n"]
    return {
        "start": start, "start_str": _fmt_time(start),
        "end": end, "end_str": _fmt_time(end),
        "window_s": round(window_s, 3),
        "reminders": len(rows),
        "repeat_reminders": repeats,
        "by_kind": by_kind,
        "by_source": by_src,
        "unanswered": sum(1 for r in rows if r["status"] == EVENT_STATUS_EXPIRED),
        "feedback": by_action,
        "feedback_total": len(fb),
        "recapture_tasks": {"total": len(recapture_ids), "by_status": tasks},
        "conflicts": conflicts,
    }


def _reminder_source_evidence(conn, device_id, start, end):
    """各源在窗口内新增了多少条证据 —— 「多源交互增量」看的是这个。

    live 没有历史（只在内存留最新一帧），所以给 None 而不是 0：
    0 会被读成「这段时间没推流」，而事实是「查不到」。
    """
    out = {}
    queries = {
        "imu": ("SELECT COUNT(*) AS n FROM uploads"
                " WHERE device_id=? AND received_at>=? AND received_at<?"),
        "camera": ("SELECT COUNT(*) AS n FROM photos"
                   " WHERE device_id=? AND received_at>=? AND received_at<?"),
        "voice": ("SELECT COUNT(*) AS n FROM voice_notes"
                  " WHERE device_id=? AND created_at>=? AND created_at<?"),
    }
    for src, sql in queries.items():
        out[src] = conn.execute(sql, (device_id, start, end)).fetchone()["n"]
    for src in ("network", "clock", "position"):
        out[src] = conn.execute(
            "SELECT COUNT(*) AS n FROM observations"
            " WHERE device_id=? AND source=? AND received_at>=? AND received_at<?",
            (device_id, src, start, end)).fetchone()["n"]
    out["live"] = None
    return out


def _reminder_compare(conn, device_id, version, window_s, now):
    """以第 version 版生效时刻切分，前后各取等长窗口做对照。"""
    ver = conn.execute(
        "SELECT * FROM reminder_pref_versions WHERE device_id=? AND version=?",
        (device_id, version)).fetchone()
    if ver is None:
        return None
    split = float(ver["changed_at"])
    if window_s is None:
        window_s = max(now - split, 1.0)
    window_s = min(window_s, REMINDER_COMPARE_MAX_WINDOW_S)
    before = _reminder_window_metrics(conn, device_id, split - window_s, split, window_s)
    after = _reminder_window_metrics(conn, device_id, split, split + window_s, window_s)
    ev_before = _reminder_source_evidence(conn, device_id, split - window_s, split)
    ev_after = _reminder_source_evidence(conn, device_id, split, split + window_s)
    by_source = []
    for src in SOURCE_ORDER:
        b, a = ev_before[src], ev_after[src]
        by_source.append({
            "source": src,
            "name_cn": SOURCE_SPECS[src]["cn"],
            "before_evidence": b,
            "after_evidence": a,
            "delta": (a - b) if (a is not None and b is not None) else None,
            "before_reminders": before["by_source"].get(src, 0),
            "after_reminders": after["by_source"].get(src, 0),
            "note": "直播只在内存留最新一帧，没有历史可对照" if a is None else None,
        })
    delta = {
        "reminders": after["reminders"] - before["reminders"],
        "repeat_reminders": after["repeat_reminders"] - before["repeat_reminders"],
        "unanswered": after["unanswered"] - before["unanswered"],
        "feedback_total": after["feedback_total"] - before["feedback_total"],
        "recapture_total": (after["recapture_tasks"]["total"]
                            - before["recapture_tasks"]["total"]),
        "recapture_completed": (after["recapture_tasks"]["by_status"].get("completed", 0)
                                - before["recapture_tasks"]["by_status"].get("completed", 0)),
        "conflicts": after["conflicts"] - before["conflicts"],
    }
    reply = (
        f"以第 {version} 版偏好生效时刻（{_fmt_time(split)}）为界，前后各取 "
        f"{_fmt_age(window_s)}：提醒 {before['reminders']} → {after['reminders']} 条，"
        f"其中重复提醒 {before['repeat_reminders']} → {after['repeat_reminders']} 条；"
        f"无人处理 {before['unanswered']} → {after['unanswered']} 条；"
        f"确认后的重拍任务 {before['recapture_tasks']['total']} → "
        f"{after['recapture_tasks']['total']} 条。"
    )
    if before["reminders"] == 0:
        reply += "注意：变更前窗口内本来就没有提醒，这次对照说明不了抑制效果。"
    return {
        "device_id": device_id,
        "split_version": version,
        "split_at": split,
        "split_at_str": _fmt_time(split),
        "split_action": ver["action"],
        "split_reason": ver["reason"],
        "window_s": round(window_s, 3),
        "before": before, "after": after, "delta": delta,
        "by_source": by_source, "reply": reply,
    }


def _reminder_device_arg(request):
    device_id = (request.query_params.get("device_id") or "").strip()
    if not device_id:
        return None, JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False, "error": "missing 'device_id'"})
    if len(device_id) > MAX_DEVICE_ID_LEN or not _device_id_ok(device_id):
        return None, JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False, "error": "invalid 'device_id'"})
    return device_id, None


@app.get("/api/v1/reminders/prefs")
def get_reminder_prefs(request: Request):
    """当前生效的提醒偏好 + 默认值 + 版本号。?device_id=… 必填。"""
    device_id, bad = _reminder_device_arg(request)
    if bad is not None:
        return bad
    now = time.time()
    conn = _connect()
    try:
        prefs = _reminder_prefs(conn, device_id)
        versions = conn.execute(
            "SELECT COUNT(*) AS n FROM reminder_pref_versions WHERE device_id=?",
            (device_id,)).fetchone()["n"]
    finally:
        conn.close()
    return JSONResponse(status_code=200, content={
        "code": "OK", "ok": True,
        "device_id": device_id,
        "version": prefs["version"],
        "is_default": prefs["is_default"],
        "config": _reminder_config_view(prefs["config"], now),
        "defaults": _reminder_config_view(_reminder_defaults(), now),
        "updated_at_str": prefs["updated_at_str"],
        "updated_by": prefs["updated_by"],
        "reason": prefs["reason"],
        "versions": versions,
        "actions": dict(REMINDER_ACTION_CN),
        "suppress_reasons": dict(REMINDER_SUPPRESS_CN),
        "limits": {"cooldown_s": [REMINDER_COOLDOWN_MIN_S, REMINDER_COOLDOWN_MAX_S],
                   "ttl_s": [REMINDER_TTL_MIN_S, REMINDER_TTL_MAX_S],
                   "snooze_s": [1.0, REMINDER_SNOOZE_MAX_S]},
    })


@app.post("/api/v1/reminders/prefs")
async def set_reminder_prefs(request: Request):
    """显式改偏好：{device_id, patch:{enabled,cooldown_s,ttl_s}, reason}。

    只收这三个字段。quiet_until / snooze_until 由反馈动作推导，不接受直接写入 ——
    「用户说了什么」和「系统据此改成什么」要能对上，直接写抑制窗就断了这条链。
    """
    payload, bad = await _read_json_limited(request)
    if bad is not None:
        return bad
    device_id = str(payload.get("device_id") or "").strip()
    if not device_id or len(device_id) > MAX_DEVICE_ID_LEN or not _device_id_ok(device_id):
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False, "error": "missing or invalid 'device_id'"})
    clean, err = _reminder_patch_validate(payload.get("patch"))
    if err is not None:
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False, "error": err})
    reason = payload.get("reason")
    reason = reason.strip()[:EVENT_MAX_NOTE_LEN] if isinstance(reason, str) else "显式改偏好"
    now = time.time()
    conn = _connect()
    try:
        prefs = _reminder_prefs(conn, device_id)
        before_cfg = dict(prefs["config"])
        cfg = dict(before_cfg)
        cfg.update(clean)
        before, after = _reminder_save(conn, device_id, cfg, "set", reason, "web", now)
        conn.commit()
    finally:
        conn.close()
    return JSONResponse(status_code=200, content={
        "code": "OK", "ok": True, "device_id": device_id,
        "version_before": before, "version_after": after,
        "diff": _reminder_diff(before_cfg, cfg),
        "config": _reminder_config_view(cfg, now),
    })


@app.get("/api/v1/reminders/versions")
def list_reminder_versions(request: Request):
    """配置变化与回退记录：?device_id=…&limit=n（1-200，默认 20），新的在前。"""
    device_id, bad = _reminder_device_arg(request)
    if bad is not None:
        return bad
    try:
        limit = int(request.query_params.get("limit", 20))
    except (TypeError, ValueError):
        limit = 20
    limit = max(1, min(200, limit))
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM reminder_pref_versions WHERE device_id=?"
            " ORDER BY version DESC LIMIT ?", (device_id, limit)).fetchall()
        total = conn.execute(
            "SELECT COUNT(*) AS n FROM reminder_pref_versions WHERE device_id=?",
            (device_id,)).fetchone()["n"]
    finally:
        conn.close()
    out = [_reminder_version_view(r) for r in rows]
    defaults = _reminder_defaults()
    for i, d in enumerate(out):
        prev = out[i + 1]["config"] if i + 1 < len(out) else defaults
        d["diff"] = _reminder_diff(prev, d["config"])
    return JSONResponse(status_code=200, content={
        "code": "OK", "ok": True, "device_id": device_id,
        "count": len(out), "total": total,
        "default_version": 0, "defaults": defaults, "versions": out,
    })


@app.post("/api/v1/reminders/rollback")
async def rollback_reminder_prefs(request: Request):
    """回退到某一版：{device_id, version, reason}。version=0 表示回到默认。

    回退写的是**新版本**（配置内容等于旧版），历史一行不删。
    """
    payload, bad = await _read_json_limited(request)
    if bad is not None:
        return bad
    device_id = str(payload.get("device_id") or "").strip()
    if not device_id or len(device_id) > MAX_DEVICE_ID_LEN or not _device_id_ok(device_id):
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False, "error": "missing or invalid 'device_id'"})
    target = payload.get("version")
    if isinstance(target, bool) or not isinstance(target, int) or target < 0:
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False, "error": "'version' must be an integer >= 0"})
    reason = payload.get("reason")
    reason = reason.strip()[:EVENT_MAX_NOTE_LEN] if isinstance(reason, str) else None
    now = time.time()
    conn = _connect()
    try:
        prefs = _reminder_prefs(conn, device_id)
        if target == 0:
            cfg = _reminder_defaults()
        else:
            row = conn.execute(
                "SELECT config FROM reminder_pref_versions"
                " WHERE device_id=? AND version=?", (device_id, target)).fetchone()
            if row is None:
                return JSONResponse(status_code=404, content={
                    "code": "NOT_FOUND", "ok": False,
                    "error": f"unknown version {target} for device '{device_id}'"})
            cfg = json.loads(row["config"])
        if target == prefs["version"]:
            return JSONResponse(status_code=200, content={
                "code": "DUPLICATE", "ok": True, "idempotent": True,
                "device_id": device_id, "version": prefs["version"],
                "config": _reminder_config_view(cfg, now)})
        before, after = _reminder_save(
            conn, device_id, cfg, "rollback",
            reason or f"回退到第 {target} 版", "web", now)
        conn.commit()
    finally:
        conn.close()
    return JSONResponse(status_code=200, content={
        "code": "OK", "ok": True, "device_id": device_id,
        "rolled_back_to": target,
        "version_before": before, "version_after": after,
        "config": _reminder_config_view(cfg, now),
    })


@app.get("/api/v1/reminders/feedback")
def list_reminder_feedback(request: Request):
    """用户反馈记录：?device_id=…&action=ignore&limit=n（1-200，默认 20）。"""
    device_id, bad = _reminder_device_arg(request)
    if bad is not None:
        return bad
    action = (request.query_params.get("action") or "").strip().lower()
    if action and action not in REMINDER_ACTIONS:
        return JSONResponse(status_code=400, content={
            "code": "INVALID", "ok": False, "error": f"unknown action '{action}'"})
    try:
        limit = int(request.query_params.get("limit", 20))
    except (TypeError, ValueError):
        limit = 20
    limit = max(1, min(200, limit))
    where, args = ["device_id=?"], [device_id]
    if action:
        where.append("action=?")
        args.append(action)
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM reminder_feedback WHERE " + " AND ".join(where)
            + " ORDER BY created_at DESC, id DESC LIMIT ?", args + [limit]).fetchall()
        total = conn.execute(
            "SELECT COUNT(*) AS n FROM reminder_feedback WHERE "
            + " AND ".join(where), args).fetchone()["n"]
    finally:
        conn.close()
    return JSONResponse(status_code=200, content={
        "code": "OK", "ok": True, "device_id": device_id,
        "count": len(rows), "total": total,
        "feedback": [_reminder_feedback_view(r) for r in rows],
    })


def _reminder_feedback_apply(device_id, action, request_id=None,
                             corrected_label=None, snooze_s=None,
                             note=None, by="web", principal=None):
    """执行一次提醒反馈；返回 (http_status, payload)。

    第 12 周的反馈状态机只有这一份实现：Web 端点与第 9 周的 Agent 工具
    （respond_inquiry）都调它，避免「网页点确认」和「语音说确认」在冷却翻倍、
    静默、重拍任务这些副作用上慢慢分叉。校验也放在这里——两个入口的入参形状
    一致（都是 JSON 字段），端点再校验一遍只会让两份规则迟早不一致。

    payload 就是响应体；端点只负责包成 JSONResponse，工具直接读字段。
    """
    device_id = str(device_id or "").strip()
    if not device_id or len(device_id) > MAX_DEVICE_ID_LEN or not _device_id_ok(device_id):
        return 400, {"code": "INVALID", "ok": False,
                     "error": "missing or invalid 'device_id'"}
    action = str(action or "").strip().lower()
    if action not in REMINDER_ACTIONS:
        return 400, {"code": "INVALID", "ok": False,
                     "error": f"'action' must be one of {list(REMINDER_ACTIONS)}"}
    # agent = 语音/Agent 入口：审计上必须和 device/web 分开，
    # 否则事后查不出「这次确认是人点的网页，还是说出来的」。
    by = str(by or "web").strip().lower()
    if by not in ("device", "web", "agent"):
        by = "web"
    note = note.strip()[:EVENT_MAX_NOTE_LEN] if isinstance(note, str) else None

    corrected = None
    if action == "correct":
        corrected = str(corrected_label or "").strip()
        if corrected not in VISION_LABEL_CN:
            return 400, {"code": "INVALID", "ok": False,
                         "error": f"corrected_label 必须是 {list(VISION_LABEL_CN)}"}
    snooze = REMINDER_SNOOZE_S
    if action == "later" and snooze_s is not None:
        v = snooze_s
        if isinstance(v, bool) or not isinstance(v, (int, float)) \
                or not 1.0 <= float(v) <= REMINDER_SNOOZE_MAX_S:
            return 400, {"code": "INVALID", "ok": False,
                         "error": f"'snooze_s' must be within [1, {REMINDER_SNOOZE_MAX_S}]"}
        snooze = float(v)

    request_id = str(request_id or "").strip()
    if action != "reset_default" and not request_id:
        return 400, {"code": "INVALID", "ok": False,
                     "error": f"action '{action}' requires 'request_id'"}

    now = time.time()
    conn = _connect()
    try:
        _expire_stale_events(conn, device_id)
        prefs = _reminder_prefs(conn, device_id)
        cfg = dict(prefs["config"])
        cfg["quiet_until"] = dict(cfg.get("quiet_until") or {})
        row, kind, target = None, None, None
        detail, reason = "", ""
        vision_note = None

        if action == "reset_default":
            cfg = _reminder_defaults()
            detail = "偏好整体回默认：清掉静默与稍后，冷却与有效期回环境变量口径。"
            reason = "用户选择恢复默认"
        else:
            row = conn.execute("SELECT * FROM events WHERE request_id=?",
                               (request_id,)).fetchone()
            if row is None or row["device_id"] != device_id:
                conn.commit()
                return 404, {
                    "code": "NOT_FOUND", "ok": False,
                    "error": f"unknown request_id '{request_id}'"}
            kind = str(row["kind"] or "")
            if not kind.startswith(VISION_INQUIRY_PREFIX):
                conn.commit()
                return 400, {
                    "code": "INVALID", "ok": False,
                    "error": "只对主动提醒（vision_*）生效；按键事件请用 /events/respond"}
            if row["status"] in EVENT_TERMINAL_STATES:
                conn.commit()
                return 409, {
                    "code": "CONFLICT", "ok": False,
                    "error": f"提醒已经是 '{row['status']}'，不能再收反馈",
                    "event": _event_view(row)}
            kind_cn = EVENT_KIND_CN.get(kind, kind)
            if action == "confirm":
                target = EVENT_STATUS_COMPLETED
                detail = "确认属实：提醒收口并下发一次重拍，偏好不变。"
                reason = f"用户确认「{kind_cn}」"
            elif action == "correct":
                target = EVENT_STATUS_COMPLETED
                cfg["quiet_until"][kind] = now + REMINDER_QUIET_S
                detail = (f"人工纠正为「{VISION_LABEL_CN[corrected]}」：提醒收口，"
                          f"「{kind_cn}」静默 {_fmt_age(REMINDER_QUIET_S)}。")
                reason = f"用户纠正「{kind_cn}」→ {corrected}"
                pid = row["photo_id"]
                if pid is not None and conn.execute(
                        "SELECT 1 FROM vision_results WHERE photo_id=?",
                        (pid,)).fetchone() is not None and conn.execute(
                        "SELECT 1 FROM photos WHERE id=? AND purged_at IS NULL",
                        (pid,)).fetchone() is not None:
                    conn.execute(
                        "INSERT INTO vision_feedback (photo_id, verdict,"
                        " corrected_label, note, created_by, updated_at)"
                        " VALUES (?,?,?,?,?,?)"
                        " ON CONFLICT(photo_id) DO UPDATE SET"
                        "  verdict=excluded.verdict,"
                        "  corrected_label=excluded.corrected_label,"
                        "  note=excluded.note, updated_at=excluded.updated_at",
                        (int(pid), "wrong", corrected, note, by, now))
                else:
                    vision_note = "照片已失效或没有推理结果，只更新提醒偏好，不写人工纠正"
            elif action == "ignore":
                target = EVENT_STATUS_CANCELLED
                old = float(cfg["cooldown_s"])
                cfg["cooldown_s"] = min(old * REMINDER_IGNORE_BACKOFF,
                                        REMINDER_COOLDOWN_MAX_S)
                detail = (f"忽略一次：提醒收口，冷却 {old:g} s → "
                          f"{cfg['cooldown_s']:g} s，同类提醒会更少。")
                reason = f"用户忽略「{kind_cn}」，冷却翻倍"
            else:                                   # later
                target = EVENT_STATUS_ACK
                cfg["snooze_until"] = now + snooze
                detail = (f"稍后处理：{_fmt_age(snooze)}内不再提醒，"
                          "这条提醒保持未收口，有效期顺延。")
                reason = f"用户选择稍后 {_fmt_age(snooze)}"

        changed = cfg != prefs["config"]
        if changed:
            v_before, v_after = _reminder_save(conn, device_id, cfg, "feedback",
                                               reason, by, now)
        else:
            v_before = v_after = prefs["version"]

        if row is not None:
            terminal = target in EVENT_TERMINAL_STATES
            expires = row["expires_at"]
            if action == "later":
                expires = now + snooze + float(cfg["ttl_s"])
            conn.execute(
                "UPDATE events SET status=?, responded_at=?, response=?,"
                " responded_by=?, closed_at=?, expires_at=?,"
                " note=COALESCE(?, note) WHERE request_id=?",
                (target, now, action, by, now if terminal else None,
                 expires, note, request_id))
        correction = {"note": note}
        if corrected:
            correction["corrected_label"] = corrected
        if action == "later":
            correction["snooze_s"] = snooze
        if vision_note:
            correction["vision_note"] = vision_note
        conn.execute(
            "INSERT INTO reminder_feedback (device_id, request_id, kind, action,"
            " detail, correction, by, version_before, version_after, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (device_id, request_id or None, kind, action, detail,
             json.dumps(correction, ensure_ascii=False), by,
             v_before, v_after, now))
        conn.commit()
        fb_id = conn.execute("SELECT last_insert_rowid() AS i").fetchone()["i"]
        event = _event_view(conn.execute(
            "SELECT * FROM events WHERE request_id=?", (request_id,)).fetchone()) \
            if row is not None else None
    except sqlite3.Error as e:
        conn.rollback()
        return 500, {
            "code": "DB_ERROR", "ok": False,
            "error": f"record reminder feedback failed: {e}"}
    finally:
        conn.close()

    # 重拍任务自己开连接写库，刻意放在本次事务之外（与 /events/respond 同一处理）。
    recapture, recapture_error = None, None
    if action == "confirm":
        try:
            trow = _create_recapture_task(device_id, principal)
            recapture = _task_view(trow)
            conn = _connect()
            try:
                correction["recapture_request_id"] = trow["request_id"]
                conn.execute("UPDATE reminder_feedback SET correction=? WHERE id=?",
                             (json.dumps(correction, ensure_ascii=False), fb_id))
                conn.commit()
            finally:
                conn.close()
        except (ValueError, PermissionError, sqlite3.Error) as e:
            recapture_error = str(e)
            print(f"[sensor-server] reminder: 确认后建重拍任务失败: {e}")

    return 200, {
        "code": "OK", "ok": True,
        "device_id": device_id, "feedback_id": fb_id,
        "action": action, "action_cn": REMINDER_ACTION_CN[action],
        "detail": detail,
        "version_before": v_before, "version_after": v_after,
        "config_changed": changed,
        "config": _reminder_config_view(cfg, now),
        "event": event,
        "recapture_task": recapture,
        "recapture_error": recapture_error,
    }


@app.post("/api/v1/reminders/feedback")
async def reminder_feedback(request: Request):
    """五种有限反馈：确认 / 纠正 / 忽略 / 稍后 / 恢复默认。

    body: {device_id, action, request_id?, corrected_label?, snooze_s?, note?, by?}

    每种动作对「后续提醒」的影响是写死的，不是模型现场发挥：

      confirm       提醒收口 completed + 建重拍任务；不改偏好
      correct       提醒收口 completed + 写人工纠正 + 该类型静默 REMINDER_QUIET_S
      ignore        提醒收口 cancelled + 该设备冷却翻倍（上限 3600 s）
      later         提醒转 ack（不终态）+ 全局静默 snooze_s，有效期顺延
      reset_default 偏好整体回默认（写新版本），不动任何提醒

    只有 vision_* 询问能收这五种动作：板端按键事件的语义仍由 /events/respond
    承担，两套闭环刻意不混。

    状态机与校验都在 _reminder_feedback_apply 里，与 Agent 工具共用。
    """
    payload, bad = await _read_json_limited(request)
    if bad is not None:
        return bad
    status, content = _reminder_feedback_apply(
        payload.get("device_id"), payload.get("action"),
        request_id=payload.get("request_id"),
        corrected_label=payload.get("corrected_label"),
        snooze_s=payload.get("snooze_s"),
        note=payload.get("note"),
        by=payload.get("by") or "web",
        principal=capture_svc.resolve_principal(request),
    )
    return JSONResponse(status_code=status, content=content)


@app.get("/api/v1/reminders/compare")
def compare_reminders(request: Request):
    """前后对照：?device_id=…&version=N&window_s=…。

    以第 N 版生效时刻切分，前后取**等长**窗口。window_s 省略时取「变更至今」的
    长度，两边一样长 —— 不等长的对照会把「时间更久」说成「效果更好」。
    """
    device_id, bad = _reminder_device_arg(request)
    if bad is not None:
        return bad
    conn = _connect()
    try:
        version = request.query_params.get("version")
        if version is None:
            row = conn.execute(
                "SELECT MAX(version) AS v FROM reminder_pref_versions"
                " WHERE device_id=?", (device_id,)).fetchone()
            version = row["v"] if row else None
            if version is None:
                return JSONResponse(status_code=400, content={
                    "code": "INVALID", "ok": False,
                    "error": "该设备还没有配置变更，无法做前后对照"})
        try:
            version = int(version)
        except (TypeError, ValueError):
            return JSONResponse(status_code=400, content={
                "code": "INVALID", "ok": False, "error": "'version' must be an integer"})
        window_s = request.query_params.get("window_s")
        if window_s is not None:
            try:
                window_s = float(window_s)
            except (TypeError, ValueError):
                return JSONResponse(status_code=400, content={
                    "code": "INVALID", "ok": False, "error": "'window_s' must be a number"})
            if window_s <= 0:
                return JSONResponse(status_code=400, content={
                    "code": "INVALID", "ok": False, "error": "'window_s' must be > 0"})
        cmp = _reminder_compare(conn, device_id, version, window_s, time.time())
    finally:
        conn.close()
    if cmp is None:
        return JSONResponse(status_code=404, content={
            "code": "NOT_FOUND", "ok": False,
            "error": f"unknown version {version} for device '{device_id}'"})
    return JSONResponse(status_code=200, content={"code": "OK", "ok": True, **cmp})


@app.get("/api/v1/devices")
def devices():
    conn = _connect()
    try:
        # pending_tasks 属于统计口径：必须先惰性判超时，否则早已 timeout 的任务
        # 仍被算成待办，与 GET /api/v1/tasks 的 status=timeout 互相矛盾。
        _expire_stale_tasks(conn)
        rows = conn.execute(
            # 设备集合 = 上传过样本的设备 ∪ 拍过照片的设备（只有照片没样本的设备
            # 也必须出现在下拉里，否则画廊里会看不到它自己的照片）。
            "SELECT d.device_id AS device_id,"
            " (SELECT COUNT(*) FROM uploads u WHERE u.device_id = d.device_id) AS uploads,"
            " (SELECT MAX(u.received_at) FROM uploads u WHERE u.device_id = d.device_id)"
            "  AS last_seen,"
            " (SELECT COUNT(*) FROM photos p WHERE p.device_id = d.device_id"
            "  AND p.purged_at IS NULL) AS photos,"
            " (SELECT COUNT(*) FROM tasks t WHERE t.device_id = d.device_id"
            "  AND t.status NOT IN ('completed','failed','timeout','cancelled')) AS pending_tasks"
            " FROM (SELECT device_id FROM uploads UNION SELECT device_id FROM photos) d"
            " ORDER BY d.device_id"
        ).fetchall()
        # 暂停状态真相源：device_control 里到点的行先惰性归零，避免页面显示过期状态
        paused = _paused_devices(conn)
        conn.commit()
    finally:
        conn.close()
    return JSONResponse(
        status_code=200,
        content={
            "devices": [
                {
                    "device_id": r["device_id"],
                    "uploads": r["uploads"],
                    "photos": r["photos"],
                    "last_seen": _fmt_time(r["last_seen"]),
                    "pending_tasks": r["pending_tasks"],
                    "periodic_paused": r["device_id"] in paused,
                }
                for r in rows
            ]
        },
    )


@app.get("/api/v1/latest")
def latest(request: Request):
    """返回最近一次上报（含首末样本），用于核对采集值是否来自本组设备。

    可选 `trigger=manual|periodic`：只看按需采集批次或只看周期上报批次，
    供监控页的「手动 vs 周期」对照区各取一行。缺省时不加该条件，
    与旧调用方行为完全一致（向后兼容）。
    """
    device_id = (request.query_params.get("device_id") or "").strip()
    trigger = (request.query_params.get("trigger") or "").strip()
    if trigger and trigger not in ("manual", "periodic"):
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False,
                     "error": "invalid 'trigger' (expected manual or periodic)"},
        )
    conn = _connect()
    try:
        sql = "SELECT * FROM uploads"
        conds, args = [], []
        if device_id:
            conds.append("device_id=?")
            args.append(device_id)
        if trigger:
            conds.append("trigger=?")
            args.append(trigger)
        if conds:
            sql += " WHERE " + " AND ".join(conds)
        sql += " ORDER BY received_at DESC LIMIT 1"
        row = conn.execute(sql, args).fetchone()
        if row is None:
            return JSONResponse(
                status_code=200, content={"ok": True, "found": False}
            )
        up = dict(row)
        up.pop("payload", None)
        head = conn.execute(
            "SELECT seq, t_ms, ax, ay, az FROM samples"
            " WHERE upload_id=? ORDER BY seq ASC LIMIT 5",
            (up["id"],),
        ).fetchall()
        tail = conn.execute(
            "SELECT seq, t_ms, ax, ay, az FROM samples"
            " WHERE upload_id=? ORDER BY seq DESC LIMIT 5",
            (up["id"],),
        ).fetchall()
        up["received_at_str"] = _fmt_time(up.get("received_at"))
        up["ts_ms_str"] = _fmt_epoch_ms(up.get("ts_ms"))
        up.update(_backfill_meta(up.get("ts_ms"), up.get("received_at"),
                                 late_for_task=bool(up.get("late_for_task"))))
        return JSONResponse(
            status_code=200,
            content={
                "ok": True,
                "found": True,
                "upload": up,
                "sample_head": [dict(s) for s in head],
                "sample_tail": [dict(s) for s in reversed(tail)],
            },
        )
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 数据采集历史：uploads 一行 = 一批采集数据
#   GET /api/v1/uploads       批次列表（新→旧，可分页、可按 trigger 过滤）
#   GET /api/v1/uploads/{id}  单批详情（元数据 + 该批样本点）
# 与 /api/v1/latest 的区别：latest 只回答「最近一批」，这里回答
# 「历史上都采过哪些批、每批采到的原始采样点是什么」（监控页「历史记录」分区用）。
# ---------------------------------------------------------------------------
def _upload_view(row):
    """uploads 行 → 展示用 dict：去掉体积最大的 payload，补两个格式化时间串。"""
    up = dict(row)
    up.pop("payload", None)
    up["received_at_str"] = _fmt_time(up.get("received_at"))
    up["ts_ms_str"] = _fmt_epoch_ms(up.get("ts_ms"))
    # 第 14 周：补传元数据（原观测时间 / 接收时间 / 补传延迟 / 是否补传 / 是否迟到）。
    up.update(_backfill_meta(up.get("ts_ms"), up.get("received_at"),
                             late_for_task=bool(up.get("late_for_task"))))
    return up


@app.get("/api/v1/uploads")
def list_uploads(request: Request):
    """数据采集历史：一批一行，按 id 倒序（新的在前）。

    ?device_id=（可选，按设备过滤）· ?trigger=manual|periodic（可选，按触发方式过滤）
    ?limit=（可选，默认 20，范围 1-200）· ?offset=（可选，默认 0）
    返回 total（满足条件的总批次数）+ 当前页 uploads 元数据（不含原始 payload）。
    """
    qp = request.query_params
    device_id = (qp.get("device_id") or "").strip()
    trigger = (qp.get("trigger") or "").strip()
    if trigger and trigger not in ("manual", "periodic"):
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False,
                     "error": "invalid 'trigger' (expected manual or periodic)"},
        )
    try:
        limit = (int(qp.get("limit"))
                 if qp.get("limit") not in (None, "") else UPLOAD_DEFAULT_LIMIT)
        offset = (int(qp.get("offset"))
                  if qp.get("offset") not in (None, "") else 0)
    except (TypeError, ValueError):
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False,
                     "error": "invalid 'limit' or 'offset' (expect integers)"},
        )
    if limit < 1 or limit > UPLOAD_MAX_LIMIT:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False,
                     "error": f"invalid 'limit' (expect 1-{UPLOAD_MAX_LIMIT})"},
        )
    if offset < 0:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False,
                     "error": "invalid 'offset' (expect >= 0)"},
        )

    conn = _connect()
    try:
        conds, args = [], []
        if device_id:
            conds.append("device_id=?")
            args.append(device_id)
        if trigger:
            conds.append("trigger=?")
            args.append(trigger)
        where = (" WHERE " + " AND ".join(conds)) if conds else ""
        total = conn.execute(
            "SELECT COUNT(*) FROM uploads" + where, args
        ).fetchone()[0]
        rows = conn.execute(
            "SELECT * FROM uploads" + where + " ORDER BY id DESC LIMIT ? OFFSET ?",
            args + [limit, offset],
        ).fetchall()
    finally:
        conn.close()
    return JSONResponse(
        status_code=200,
        content={
            "code": "OK", "ok": True,
            "count": len(rows), "total": total,
            "limit": limit, "offset": offset,
            "device_id": device_id or None,
            "trigger": trigger or None,
            "uploads": [_upload_view(r) for r in rows],
        },
    )


@app.get("/api/v1/uploads/{upload_id}")
def get_upload(upload_id: str, request: Request):
    """单批详情：元数据 + 该批样本点（按 seq 升序）。

    ?limit=（可选，默认 2000，范围 1-5000）· ?offset=（可选，默认 0）
    每个样本额外带 t_abs_ms = 批次起点 ts_ms + 批内偏移 t_ms：页面直接拿它当
    绝对时间轴画波形，CSV 导出也用它，省得每个调用方各加一次。
    upload_id 非法/不存在 → 404（与 /api/v1/photos/{id} 同口径）。
    """
    if not UPLOAD_ID_RE.match(upload_id or ""):
        return JSONResponse(
            status_code=404,
            content={"code": "NOT_FOUND", "ok": False,
                     "error": f"unknown upload id: {upload_id}"},
        )
    qp = request.query_params
    try:
        limit = (int(qp.get("limit"))
                 if qp.get("limit") not in (None, "") else UPLOAD_SAMPLE_DEFAULT_LIMIT)
        offset = (int(qp.get("offset"))
                  if qp.get("offset") not in (None, "") else 0)
    except (TypeError, ValueError):
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False,
                     "error": "invalid 'limit' or 'offset' (expect integers)"},
        )
    if limit < 1 or limit > UPLOAD_SAMPLE_MAX_LIMIT:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False,
                     "error": f"invalid 'limit' (expect 1-{UPLOAD_SAMPLE_MAX_LIMIT})"},
        )
    if offset < 0:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID", "ok": False,
                     "error": "invalid 'offset' (expect >= 0)"},
        )

    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM uploads WHERE id=?", (int(upload_id),)
        ).fetchone()
        if row is None:
            return JSONResponse(
                status_code=404,
                content={"code": "NOT_FOUND", "ok": False,
                         "error": f"unknown upload id: {upload_id}"},
            )
        up = _upload_view(row)
        rows = conn.execute(
            "SELECT seq, t_ms, ax, ay, az FROM samples"
            " WHERE upload_id=? ORDER BY seq ASC LIMIT ? OFFSET ?",
            (up["id"], limit, offset),
        ).fetchall()
    finally:
        conn.close()

    base = up.get("ts_ms") or 0
    samples = []
    for r in rows:
        s = dict(r)
        s["t_abs_ms"] = base + (s.get("t_ms") or 0)
        samples.append(s)
    total = up.get("sample_count") or 0
    return JSONResponse(
        status_code=200,
        content={
            "code": "OK", "ok": True, "found": True,
            "upload": up,
            "sample_count": total,
            "count": len(samples), "limit": limit, "offset": offset,
            "truncated": (offset + len(samples)) < total,
            "samples": samples,
        },
    )


@app.get("/api/v1/window")
def window(request: Request):
    """返回某设备最近 N 秒的**连续**样本序列，供监控页画实时波形。

    与 /api/v1/latest 的区别：latest 只给最近 1 批的首末各 5 条，
    这里跨批次拼出连续时间轴（abs_ms = 批次起点 ts_ms + 批内偏移 t_ms）。

    说明：过滤条件用**服务端**接收时间 received_at 而非板端 ts_ms ——
    板端 SNTP 失败时 ts_ms 可能不可信，但数据本身仍应展示。
    """
    device_id = (request.query_params.get("device_id") or "").strip()
    try:
        seconds = int(request.query_params.get("seconds", 30))
    except (TypeError, ValueError):
        seconds = 30
    seconds = max(1, min(MAX_WINDOW_SECONDS, seconds))

    conn = _connect()
    try:
        since = time.time() - seconds
        # 用索引把「最近 N 秒」换算成主键下界：uploads.id 与 received_at 都是入库时
        # 递增的，加上 id >= ? 可让 SQLite 走主键范围扫描，避免库变大后扫描该设备的
        # 全部历史批次。received_at 条件仍然保留，查询语义不变，这里纯属性能优化。
        row = conn.execute(
            "SELECT MIN(id) FROM uploads WHERE received_at >= ?", (since,)
        ).fetchone()
        min_id = row[0] if row is not None else None

        rows = []
        if min_id is not None:
            sql = (
                "SELECT u.ts_ms + s.t_ms AS abs_ms, s.ax, s.ay, s.az"
                " FROM samples s JOIN uploads u ON u.id = s.upload_id"
                " WHERE u.received_at >= ? AND u.id >= ?"
            )
            args = [since, min_id]
            if device_id:
                sql += " AND u.device_id = ?"
                args.append(device_id)
            # 先按时间倒序取上限条，再在内存里翻正，保证拿到的是"最近"的 N 条
            sql += " ORDER BY u.received_at DESC, u.id DESC, s.seq DESC LIMIT ?"
            args.append(MAX_WINDOW_POINTS)
            rows = conn.execute(sql, args).fetchall()
    finally:
        conn.close()

    points = [
        {"t": r["abs_ms"], "ax": r["ax"], "ay": r["ay"], "az": r["az"]}
        for r in reversed(rows)
    ]
    return JSONResponse(
        status_code=200,
        content={
            "ok": True,
            "device_id": device_id or None,
            "seconds": seconds,
            "count": len(points),
            "points": points,
        },
    )


# ---------------------------------------------------------------------------
# 板端语音（ESP32-S3-EYE 数字 I2S 麦克风）
#
# 与 IMU 数据的「板端周期上报」不同，这个方向是「用户说话 → 板子录一段 →
# 上传 → 电脑本地离线识别 → 网页拿到文字后走同一条 Agent 链路」：
#   * 音频存 server/data/voice/<request_id>.wav，库表 voice_notes 只存元数据；
#   * 识别引擎在 voice_asr.py，缺 vosk/模型时降级为 asr_unavailable，
#     音频照常保存，页面能看到失败原因；
#   * request_id 唯一：板端网络抖动重试不会产生重复记录，也不会重复识别。
# ---------------------------------------------------------------------------
def _voice_note_view(row):
    """voice_notes 行 → 对外结构（页面轮询与板端回执共用）。"""
    d = dict(row)
    audio_path = d.get("audio_path")
    recv = d.get("received_at") if d.get("received_at") is not None \
        else d.get("created_at")
    bf = _backfill_meta(d.get("ts_ms"), recv)
    return {
        "note_id": d["id"],
        "request_id": d["request_id"],
        "device_id": d["device_id"],
        "source": d["source"],
        "sample_rate": d["sample_rate"],
        "duration_ms": d["duration_ms"],
        "bytes": d["bytes"],
        "text": d["text"] or "",
        "status": d["status"],
        "engine": d["engine"],
        "error": d["error"] or "",
        "created_at": d["created_at"],
        "created": _fmt_time(d["created_at"]),
        "msg_id": d.get("msg_id"),
        "ts_ms": d.get("ts_ms"),
        "ts_ms_str": _fmt_epoch_ms(d["ts_ms"]) if d.get("ts_ms") else None,
        # 第 14/15 周：补传元数据（板端录音时刻 ts_ms vs 接收 received_at）。
        "origin_at": bf["origin_at"],
        "origin_at_str": bf["origin_at_str"],
        "time_basis": bf["time_basis"],
        "time_basis_cn": bf["time_basis_cn"],
        "received_at": bf["received_at"],
        "received_at_str": bf["received_at_str"],
        "backfill_s": bf["backfill_s"],
        "backfilled": bf["backfilled"],
        "late_for_task": False,
        "audio_url": (f"{VOICE_API_PATH}/{d['id']}/audio" if audio_path else None),
    }


def _voice_bad_request(message):
    return JSONResponse(status_code=400, content={
        "code": "INVALID", "ok": False, "error": message})


@app.post(VOICE_API_PATH)
async def upload_voice(request: Request):
    """接收一段录音并做本地识别。

    查询参数：
        device_id    必填，与 IMU 接口同一套字符白名单
        request_id   可选，板端生成；重试同一个 id 直接返回已有记录（幂等）
        sample_rate  裸 PCM 的采样率，默认 16000（WAV 以文件头为准）
        source       device（默认）/ upload（网页自测）
    请求体：
        WAV（``audio/wav``）或裸 PCM16LE 单声道（``application/octet-stream``）
    """
    if not _device_auth_ok(request):
        return _unauthorized()
    if voice_asr is None:
        return JSONResponse(
            status_code=503,
            content={"code": "VOICE_UNAVAILABLE", "ok": False,
                     "error": "语音识别模块未加载，请查看服务端启动日志"},
        )

    raw, too_large = await _read_body_limited(
        request, MAX_VOICE_BYTES, "voice audio")
    if too_large is not None:
        return too_large

    params = request.query_params
    device_id = (params.get("device_id") or "").strip()
    if not device_id or len(device_id) > MAX_DEVICE_ID_LEN:
        return _voice_bad_request("missing or empty 'device_id'")
    if not _device_id_ok(device_id):
        return _voice_bad_request(
            "invalid 'device_id' (only letters, digits, '.', '-' and '_'"
            " are accepted)")

    gate = await run_in_threadpool(_sync_gate, device_id)
    if gate is not None:
        return gate

    request_id = (params.get("request_id") or "").strip()
    if request_id and not REQUEST_ID_RE.match(request_id):
        return _voice_bad_request(
            "invalid 'request_id' (expect 6-64 chars of [A-Za-z0-9_-])")
    if not request_id:
        request_id = "voice-" + uuid.uuid4().hex[:20]
    mid_ok, msg_id = _parse_msg_id(params.get("msg_id"))
    if not mid_ok:
        return _voice_bad_request(msg_id)
    ts_ms = None
    raw_ts = params.get("ts_ms")
    if raw_ts not in (None, ""):
        try:
            ts_ms = int(raw_ts)
        except (TypeError, ValueError):
            return _voice_bad_request("'ts_ms' must be an integer epoch millisecond")

    try:
        sample_rate = int(params.get("sample_rate") or VOICE_DEFAULT_RATE)
    except (TypeError, ValueError):
        return _voice_bad_request("'sample_rate' must be an integer")

    source = (params.get("source") or VOICE_SOURCE_DEVICE).strip().lower()
    if source not in (VOICE_SOURCE_DEVICE, VOICE_SOURCE_UPLOAD):
        source = VOICE_SOURCE_DEVICE

    # 幂等：板端断网重试会带同一个 request_id（第 14 周起也支持 msg_id），
    # 不重复识别、不重复落盘。
    conn = _connect()
    try:
        existing = conn.execute(
            "SELECT * FROM voice_notes WHERE request_id=?", (request_id,)
        ).fetchone()
        if existing is None and msg_id:
            existing = conn.execute(
                "SELECT * FROM voice_notes WHERE device_id=? AND msg_id=?",
                (device_id, msg_id)).fetchone()
    finally:
        conn.close()
    if existing is not None:
        return JSONResponse(status_code=200, content={
            "ok": True, "code": "DUPLICATE", "duplicate": True,
            "idempotent": True, "late": False,
            "request_id": existing["request_id"],
            "msg_id": existing["msg_id"] if "msg_id" in existing.keys() else None,
            "text": existing["text"] or "",
            "status": existing["status"],
            "note": _voice_note_view(existing),
        })

    # 识别是 CPU 密集的同步调用（Vosk 解码），必须挪出事件循环，
    # 否则识别那 1–2 秒里设备端的 /tasks/next 和页面轮询都会卡住。
    try:
        result = await run_in_threadpool(voice_asr.analyze, raw, sample_rate)
    except voice_asr.BadAudio as exc:
        return _voice_bad_request(str(exc))

    os.makedirs(VOICE_DIR, exist_ok=True)
    filename = re.sub(r"[^A-Za-z0-9_-]", "_", request_id) + ".wav"
    try:
        with open(os.path.join(VOICE_DIR, filename), "wb") as fh:
            fh.write(result["wav"])
    except OSError as exc:
        return JSONResponse(status_code=500, content={
            "code": "IO_ERROR", "ok": False,
            "error": f"save audio failed: {exc}"})

    now = time.time()
    try:
        conn = _connect()
        try:
            conn.execute(
                "INSERT OR IGNORE INTO voice_notes"
                " (request_id, device_id, source, sample_rate, duration_ms,"
                "  bytes, text, status, engine, error, audio_path, ip,"
                "  created_at, msg_id, ts_ms, received_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (request_id, device_id, source, result["sample_rate"],
                 result["duration_ms"], len(result["wav"]), result["text"],
                 result["status"], result["engine"], result["error"] or "",
                 filename, request.client.host if request.client else None,
                 now, msg_id, ts_ms, now),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM voice_notes WHERE request_id=?", (request_id,)
            ).fetchone()
            if row is None and msg_id:
                # 并发同 msg_id：INSERT OR IGNORE 没写进去，回已存在的那一行。
                row = conn.execute(
                    "SELECT * FROM voice_notes WHERE device_id=? AND msg_id=?",
                    (device_id, msg_id)).fetchone()
            if row is None:
                return JSONResponse(status_code=500, content={
                    "code": "DB_ERROR", "ok": False,
                    "error": "store voice note failed: row missing after insert"})
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return JSONResponse(status_code=500, content={
            "code": "DB_ERROR", "ok": False,
            "error": f"store voice note failed: {exc}"})
    if row["request_id"] != request_id:
        # 命中同一 msg_id 的并发/重试写入：按幂等返回已有记录。
        return JSONResponse(status_code=200, content={
            "ok": True, "code": "DUPLICATE", "duplicate": True,
            "idempotent": True, "late": False,
            "request_id": row["request_id"],
            "msg_id": msg_id,
            "text": row["text"] or "",
            "status": row["status"],
            "note": _voice_note_view(row),
        })

    ok = result["status"] == "ok"
    return JSONResponse(status_code=200, content={
        "ok": ok,
        "code": "OK" if ok else str(result["status"]).upper(),
        "duplicate": False,
        "idempotent": False,
        "late": False,
        "request_id": request_id,
        "device_id": device_id,
        "source": source,
        "msg_id": msg_id,
        "ts_ms": ts_ms,
        "text": result["text"],
        "status": result["status"],
        "duration_ms": result["duration_ms"],
        "sample_rate": result["sample_rate"],
        "engine": result["engine"],
        "error": result["error"],
        "hint": result["hint"],
        "note": _voice_note_view(row),
    })


@app.get(VOICE_API_PATH + "/latest")
def voice_latest(request: Request):
    """页面轮询：返回 id > after_id 的识别记录（按 id 升序，最多 50 条）。

    页面用 ``last_id`` 做游标，只处理新记录，避免刷新后重复把旧语音再发一遍。
    """
    params = request.query_params
    device_id = (params.get("device_id") or "").strip()
    if device_id and not _device_id_ok(device_id):
        return _voice_bad_request("invalid 'device_id'")

    try:
        after_id = int(params.get("after_id") or 0)
    except (TypeError, ValueError):
        return _voice_bad_request("'after_id' must be an integer")
    if after_id < 0:
        return _voice_bad_request("'after_id' must be >= 0")

    try:
        limit = int(params.get("limit") or 10)
    except (TypeError, ValueError):
        return _voice_bad_request("'limit' must be an integer")
    limit = max(1, min(VOICE_MAX_LIMIT, limit))

    sql = "SELECT * FROM voice_notes WHERE id > ?"
    args = [after_id]
    if device_id:
        sql += " AND device_id = ?"
        args.append(device_id)
    sql += " ORDER BY id ASC LIMIT ?"
    args.append(limit)

    conn = _connect()
    try:
        rows = conn.execute(sql, args).fetchall()
    finally:
        conn.close()

    notes = [_voice_note_view(r) for r in rows]
    return JSONResponse(status_code=200, content={
        "ok": True,
        "notes": notes,
        "last_id": rows[-1]["id"] if rows else after_id,
    })


@app.get(VOICE_API_PATH + "/status")
def voice_status(request: Request):
    """识别引擎状态 + 最近一条板端语音（页面打开时先拉一次）。"""
    if voice_asr is None:
        info = {"engine": "none", "ready": False,
                "detail": "语音识别模块未加载，请查看服务端启动日志"}
    else:
        info = voice_asr.status()

    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM voice_notes ORDER BY id DESC LIMIT 1"
        ).fetchone()
    finally:
        conn.close()

    payload = dict(info)
    payload.update({
        "ok": True,
        "api": VOICE_API_PATH,
        "last_note": _voice_note_view(row) if row is not None else None,
    })
    return JSONResponse(status_code=200, content=payload)


@app.get(VOICE_API_PATH + "/{note_id}/audio")
def voice_audio(note_id: int):
    """回放某条录音（排障用：确认板端到底录到了什么）。"""
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM voice_notes WHERE id=?", (note_id,)
        ).fetchone()
    finally:
        conn.close()
    if row is None or not row["audio_path"]:
        return JSONResponse(status_code=404, content={
            "code": "NOT_FOUND", "ok": False, "error": "voice note not found"})

    path = os.path.join(VOICE_DIR, row["audio_path"])
    if not os.path.isfile(path):
        return JSONResponse(status_code=404, content={
            "code": "NOT_FOUND", "ok": False, "error": "audio file missing"})
    return FileResponse(path, media_type="audio/wav")


def _fmt_epoch_ms(ts_ms):
    try:
        return datetime.fromtimestamp(ts_ms / 1000.0).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
    except Exception:
        return str(ts_ms)


@app.get("/", response_class=HTMLResponse)
def index():
    """最小 Web 页面：实时读库，数值不写死；展示无数据 / 未更新状态。"""
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT device_id, COUNT(*) AS uploads,"
            " MAX(received_at) AS last_seen, MAX(ts_ms) AS last_ts,"
            " (SELECT az FROM samples s WHERE s.upload_id = "
            "  (SELECT id FROM uploads u2 WHERE u2.device_id = u.device_id"
            "   ORDER BY u2.received_at DESC LIMIT 1)"
            "  ORDER BY seq DESC LIMIT 1) AS latest_az"
            " FROM uploads u GROUP BY device_id ORDER BY device_id"
        ).fetchall()
    finally:
        conn.close()

    stale_s = 30  # 超过该秒数视为"未更新"
    now = time.time()
    items = []
    for r in rows:
        last = r["last_seen"]
        age = (now - last) if last else None
        state = "NO_DATA" if age is None else ("FRESH" if age <= stale_s else "STALE")
        items.append(
            {
                "device_id": r["device_id"],
                "uploads": r["uploads"],
                "last_seen": _fmt_time(last),
                "last_ts": _fmt_epoch_ms(r["last_ts"]) if r["last_ts"] else None,
                "age_s": None if age is None else round(age, 1),
                "state": state,
                "latest_az": r["latest_az"],
            }
        )

    if not items:
        body = "<h2>尚无传感数据（NO DATA）</h2><p>等待开发板首次上传...</p>"
    else:
        body = "<h2>各设备最近上报</h2>"
        state_cn = {"FRESH": "更新中", "STALE": "未更新", "NO_DATA": "无数据"}
        color = {"FRESH": "#1a7f37", "STALE": "#d29922", "NO_DATA": "#cf222e"}
        for it in items:
            az = (
                f"{it['latest_az']:.3f} m/s^2"
                if it["latest_az"] is not None
                else "n/a"
            )
            body += (
                "<p><b>%s</b> · <span style='color:%s'>%s</span><br>"
                "最近板端采样时间：%s<br>"
                "服务端收到：%s（%s 秒前）<br>"
                "末样本 az ≈ %s<br>累计批次：%s</p>"
            ) % (
                # device_id 已由 validate_payload/_device_id_ok 白名单卡住字符集（不含
                # '<'），这里再转义一次是纵深防御：模板拼接一旦被改动，输出侧也不会
                # 直接执行板端可控的标记。
                html.escape(str(it["device_id"])),
                color[it["state"]],
                state_cn[it["state"]],
                it["last_ts"],
                it["last_seen"],
                it["age_s"],
                az,
                it["uploads"],
            )

    return (
        "<html lang='zh'><head><meta charset='utf-8'>"
        "<title>传感数据接收平台</title></head><body>"
        f"{body}<hr><p>刷新本页查看最新。接口：/api/v1/health · "
        "/api/v1/devices · /api/v1/latest?device_id=...</p>"
        "<p>实时监控面板（设备选择 / 自动刷新）："
        '<a href="/ui/">/ui/</a></p>'
        "</body></html>"
    )


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------
def serve():
    """供 python server/main.py 直接启动使用。"""
    import uvicorn

    init_db()
    print(f"[sensor-server] listening on http://{HOST}:{PORT}  db={DB_PATH}")
    uvicorn.run(app, host=HOST, port=PORT)


if __name__ == "__main__":
    serve()
