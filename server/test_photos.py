# -*- coding: utf-8 -*-
"""
实时拍照链路自测：验证「建 camera 任务 → 板端上传 JPEG → 落盘入库 → 列表/取图/删除」。

用独立的临时 SQLite 与临时照片根目录（server/data/test_photos.db +
server/data/test_photos/），不污染正式库与 server/photos/。
另外覆盖隐私保留：超过 SENSOR_PHOTO_RETENTION_DAYS 的照片被惰性清理（库行 + 磁盘 JPEG），
但每台设备至少保留最近 SENSOR_PHOTO_MIN_KEEP 张。
运行：python server/test_photos.py
"""

import hashlib
import os
import shutil
import sys
import threading
import time
import uuid

# 中文输出固定 UTF-8：中文 Windows 下控制台/重定向默认 cp936，日志会变乱码
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

_HERE = os.path.dirname(os.path.abspath(__file__))
_TEST_DB = os.path.join(_HERE, "data", "test_photos.db")
_TEST_PHOTO_DIR = os.path.join(_HERE, "data", "test_photos")


def _remove_db_files(path):
    """删库时连 WAL 副产品（-wal/-shm/-journal）一起删（理由见 test_receive.py 同名函数）。"""
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            os.remove(path + suffix)
        except OSError:
            pass


_remove_db_files(_TEST_DB)
if os.path.isdir(_TEST_PHOTO_DIR):
    shutil.rmtree(_TEST_PHOTO_DIR)

# 先指到临时库/临时照片目录，再导入 main（main 在 import 时读取这两个变量）
os.environ["SENSOR_DB"] = _TEST_DB
os.environ["SENSOR_PHOTO_DIR"] = _TEST_PHOTO_DIR
os.environ["SENSOR_HOST"] = "127.0.0.1"
os.environ.pop("SENSOR_TOKEN", None)     # 鉴权链路由 test_receive.py 覆盖

sys.path.insert(0, _HERE)
from fastapi.testclient import TestClient  # noqa: E402
import main  # noqa: E402

# 每类检查各用一个设备号：/api/v1/tasks/next 按 device 过滤，互不干扰
DIRECT_DEV = "esp32s3-eye-photo"          # 不经任务、直接上传的照片
CAM_DEV = "esp32s3-eye-cam"               # camera 任务正常链路
CAP_DEV = "esp32s3-eye-cap"               # capture 任务不能被照片收尾
MM_DEV = "esp32s3-eye-mm"                 # 设备号不匹配

# 由 main_run() 初始化；下面的辅助函数都要用它，所以放模块级
client = None


def jpeg_bytes(n=64, marker=0x11):
    """最小合法 JPEG：SOI + APP0 头 + n 字节负载 + EOI（服务端只校验 SOI）。"""
    return b"\xff\xd8\xff\xe0" + bytes([marker]) * n + b"\xff\xd9"


def post_photo(device, body=None, request_id=None, **params):
    query = {"device_id": device}
    if request_id:
        query["request_id"] = request_id
    query.update(params)
    payload = jpeg_bytes() if body is None else body
    return client.post("/api/v1/photos", params=query, content=payload,
                       headers={"Content-Type": "image/jpeg"})


def create_task(device, kind="camera"):
    body = {"device_id": device, "kind": kind}
    if kind == "capture":
        body.update({"sample_count": 10, "sample_rate_hz": 100})
    return client.post("/api/v1/tasks", json=body)


def claim_task(device):
    """板端视角领取任务：GET /api/v1/tasks/next?device_id=…"""
    return client.get("/api/v1/tasks/next", params={"device_id": device})


def photo_abs_path(device, photo_id):
    return os.path.join(main.PHOTO_DIR, main._photo_rel_path(device, photo_id))


def main_run():
    global client
    main.init_db()
    client = TestClient(main.app)

    # 1) 空库：health 里照片计数为 0，列表为空
    h = client.get("/api/v1/health").json()
    assert h["total_photos"] == 0 and h["latest_photo"] is None, h
    r = client.get("/api/v1/photos")
    assert r.status_code == 200 and r.json()["count"] == 0, r.text
    print("[PASS] 空库：total_photos=0，GET /api/v1/photos 返回空列表")

    # 2) 参数校验：缺 device_id / 非 JPEG / 空 body / 非法 ts_ms / 非法宽高
    r = client.post("/api/v1/photos", content=jpeg_bytes())
    assert r.status_code == 400 and r.json()["code"] == "INVALID", r.text
    r = post_photo(DIRECT_DEV, body=b"not-a-jpeg-at-all")
    assert r.status_code == 400 and "JPEG" in r.json()["error"], r.text
    r = post_photo(DIRECT_DEV, body=b"")
    assert r.status_code == 400, r.text
    r = post_photo(DIRECT_DEV, ts_ms="abc")
    assert r.status_code == 400 and "ts_ms" in r.json()["error"], r.text
    r = post_photo(DIRECT_DEV, w=0)
    assert r.status_code == 400 and "width" in r.json()["error"], r.text
    r = post_photo(DIRECT_DEV, h=99999)
    assert r.status_code == 400 and "height" in r.json()["error"], r.text
    print("[PASS] 参数校验：缺 device_id/非 JPEG/空 body/非法 ts_ms/非法宽高 全部 400")

    # 3) 超过 MAX_PHOTO_BYTES 直接 413（在读 body 之后就拒绝，不进校验分支）
    big = b"\xff\xd8\xff\xe0" + b"\x22" * main.MAX_PHOTO_BYTES
    r = post_photo(DIRECT_DEV, body=big)
    assert r.status_code == 413 and r.json()["code"] == "TOO_LARGE", r.text
    print("[PASS] 超大 JPEG 413 TOO_LARGE（上限 %s B）" % main.MAX_PHOTO_BYTES)

    # 4) 直接上传（不带 request_id）：201 + 文件落盘 + 元数据可读
    body = jpeg_bytes(128, marker=0x33)
    r = post_photo(DIRECT_DEV, body=body, w=640, h=480, ts_ms=1767123456789,
                   note="self-test")
    assert r.status_code == 201, r.text
    j = r.json()
    assert j["ok"] is True and j["idempotent"] is False and j["bytes"] == len(body)
    pid = j["photo_id"]
    photo = j["photo"]
    assert photo["device_id"] == DIRECT_DEV and photo["bytes"] == len(body)
    assert photo["width"] == 640 and photo["height"] == 480
    assert photo["note"] == "self-test" and photo["size_kb"] > 0
    assert photo["url"] == "/api/v1/photos/%s" % pid
    path = photo_abs_path(DIRECT_DEV, pid)
    assert os.path.isfile(path), path
    with open(path, "rb") as fh:
        assert fh.read() == body, "落盘内容与上传字节不一致"
    print("[PASS] 直接上传 → photo_id=%s，%s B 落盘 %s"
          % (pid, photo["bytes"], os.path.relpath(path, _HERE)))

    # 5) 取图接口：字节原样回吐，Content-Type=image/jpeg
    r = client.get(photo["url"])
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg", r.headers
    assert r.content == body, "取回的 JPEG 与上传的不一致"
    print("[PASS] GET %s 原样返回 %s B image/jpeg" % (photo["url"], len(r.content)))

    # 6) 列表：按设备过滤、limit 生效、新的在前、total 一致；offset/has_more 分页
    r = post_photo(DIRECT_DEV, body=jpeg_bytes(16, marker=0x44))
    assert r.status_code == 201, r.text
    second_id = r.json()["photo_id"]
    lst = client.get("/api/v1/photos", params={"device_id": DIRECT_DEV}).json()
    assert lst["count"] == 2 and lst["total"] == 2, lst
    assert lst["offset"] == 0 and lst["has_more"] is False, lst
    assert [p["id"] for p in lst["photos"]] == [second_id, pid], "应按 id 倒序"
    r = client.get("/api/v1/photos", params={"device_id": DIRECT_DEV, "limit": 1})
    assert r.status_code == 200 and r.json()["count"] == 1, r.text
    assert r.json()["total"] == 2, "total 应是不受 limit 影响的设备内总数"
    assert r.json()["has_more"] is True, r.json()
    page2 = client.get("/api/v1/photos",
                       params={"device_id": DIRECT_DEV, "limit": 1, "offset": 1}).json()
    assert [p["id"] for p in page2["photos"]] == [pid], "offset=1 应翻到第二条（较旧那张）"
    assert page2["offset"] == 1 and page2["has_more"] is False, page2
    tail = client.get("/api/v1/photos",
                      params={"device_id": DIRECT_DEV, "offset": 2}).json()
    assert tail["count"] == 0 and tail["has_more"] is False, tail
    for bad in ("0", "201", "abc"):
        assert client.get("/api/v1/photos", params={"limit": bad}).status_code == 400, bad
    for bad in ("-1", "abc"):
        assert client.get("/api/v1/photos", params={"offset": bad}).status_code == 400, bad
    print("[PASS] 列表：device 过滤/limit 1..200/offset 分页/has_more/倒序/total=%s 全部正确"
          % lst["total"])

    # 6b) 只有照片、没有任何样本上传的设备也必须出现在设备下拉里（/devices 是
    #     uploads ∪ photos 的并集），否则画廊按设备过滤就看不到自己的照片
    devs = {d["device_id"]: d for d in client.get("/api/v1/devices").json()["devices"]}
    assert DIRECT_DEV in devs, devs.keys()
    assert devs[DIRECT_DEV]["uploads"] == 0 and devs[DIRECT_DEV]["photos"] == 2, devs[DIRECT_DEV]
    print("[PASS] /devices 含「只有照片」的设备：%s uploads=0 photos=2"
          % DIRECT_DEV)

    # 7) 非法或未知 id：404（GET 与 DELETE 口径一致）
    for bad_id in ("abc", "-1", "0x1f"):
        assert client.get("/api/v1/photos/%s" % bad_id).status_code == 404, bad_id
        assert client.delete("/api/v1/photos/%s" % bad_id).status_code == 404, bad_id
    r = client.get("/api/v1/photos/999999")
    assert r.status_code == 404 and r.json()["code"] == "NOT_FOUND", r.text
    print("[PASS] 非法/未知 photo_id：GET 与 DELETE 都是 404 NOT_FOUND")

    # 8) camera 任务正常链路：建任务 → 板端领取 → 上传 JPEG → 任务 completed
    r = create_task(CAM_DEV, kind="camera")
    assert r.status_code == 201, r.text
    task = r.json()["task"]
    assert task["kind"] == "camera" and task["kind_cn"] == "实时拍照", task
    assert task["is_control"] is False and task["status"] == "submitted", task
    cam_rid = task["request_id"]

    got = claim_task(CAM_DEV).json()
    assert got["found"] is True and got["task"]["request_id"] == cam_rid, got
    assert got["task"]["status"] == "dispatched", got["task"]["status"]

    cam_body = jpeg_bytes(256, marker=0x55)
    r = post_photo(CAM_DEV, body=cam_body, request_id=cam_rid, w=640, h=480,
                   ts_ms=int(time.time() * 1000))
    assert r.status_code == 201, r.text
    cam_pid = r.json()["photo_id"]
    assert r.json()["request_id"] == cam_rid, r.text

    r = client.get("/api/v1/tasks/%s" % cam_rid)
    detail = r.json()
    assert detail["task"]["status"] == "completed", detail["task"]
    assert detail["task"]["upload_id"] is None, "拍照任务不产生样本批次"
    assert detail["photo"]["id"] == cam_pid, "任务详情应带上关联照片"
    assert detail["photo"]["bytes"] == len(cam_body)
    assert detail["photo"]["width"] == 640 and detail["photo"]["height"] == 480
    print("[PASS] camera 任务链路：%s → 照片 %s 上传后任务 completed（详情带 photo）"
          % (cam_rid[:8], cam_pid))

    # 9) 幂等：同一 request_id 重复上传 → 200 idempotent，不再写第二行/第二个文件
    before = client.get("/api/v1/photos", params={"device_id": CAM_DEV}).json()["total"]
    r = post_photo(CAM_DEV, body=cam_body, request_id=cam_rid)
    assert r.status_code == 200 and r.json()["idempotent"] is True, r.text
    assert r.json()["photo_id"] == cam_pid, r.text
    after = client.get("/api/v1/photos", params={"device_id": CAM_DEV}).json()["total"]
    assert before == after == 1, (before, after)
    assert client.get("/api/v1/tasks/%s" % cam_rid).json()["task"]["status"] == "completed"
    print("[PASS] 幂等：同一 request_id 重传 200 idempotent=true，照片仍只有 1 张")

    # 9b) 幂等重放**换了不同长度的字节**（板端重试时真会发生）：服务端应当忽略新
    #     字节、沿用老 photo_id，因此顶层 bytes 必须与 photo.bytes、磁盘文件一致。
    #     若顶层用本次请求体长度，就会出现「顶层 500 B、photo 26x B」的自相矛盾。
    other = jpeg_bytes(512, marker=0x66)
    assert len(other) != len(cam_body)
    r = post_photo(CAM_DEV, body=other, request_id=cam_rid, w=320, h=240)
    assert r.status_code == 200 and r.json()["idempotent"] is True, r.text
    assert r.json()["photo_id"] == cam_pid, r.text
    assert r.json()["bytes"] == len(cam_body) == r.json()["photo"]["bytes"], r.json()
    with open(photo_abs_path(CAM_DEV, cam_pid), "rb") as fh:
        assert fh.read() == cam_body, "幂等重放不该覆盖磁盘上的老图片"
    assert client.get("/api/v1/photos",
                      params={"device_id": CAM_DEV}).json()["total"] == 1
    print("[PASS] 幂等重放换不同字节：忽略新字节，顶层 bytes / photo.bytes / 文件 三者一致")

    # 10) 归属校验：capture 任务不能被照片收尾（否则会出现「完成但没有样本」）
    r = create_task(CAP_DEV, kind="capture")
    assert r.status_code == 201, r.text
    cap_rid = r.json()["task"]["request_id"]
    got = claim_task(CAP_DEV).json()
    assert got["found"] is True and got["task"]["request_id"] == cap_rid, got
    r = post_photo(CAP_DEV, request_id=cap_rid)
    assert r.status_code == 409 and r.json()["code"] == "WRONG_KIND", r.text
    cap_status = client.get("/api/v1/tasks/%s" % cap_rid).json()["task"]["status"]
    assert cap_status in ("submitted", "dispatched", "acked"), cap_status
    print("[PASS] capture 任务收到照片 → 409 WRONG_KIND，任务状态保持 %s（未被照片收尾）"
          % cap_status)

    # 11) 设备号不匹配：400 + 任务被判 failed（错误信息写进 task.error）
    r = create_task(MM_DEV, kind="camera")
    assert r.status_code == 201, r.text
    mm_rid = r.json()["task"]["request_id"]
    got = claim_task(MM_DEV).json()
    assert got["found"] is True and got["task"]["request_id"] == mm_rid, got
    r = post_photo(DIRECT_DEV, request_id=mm_rid)
    assert r.status_code == 400 and r.json()["code"] == "INVALID", r.text
    assert "device_id mismatch" in r.json()["error"], r.text
    mm_task = client.get("/api/v1/tasks/%s" % mm_rid).json()["task"]
    assert mm_task["status"] == "failed" and "device_id mismatch" in mm_task["error"], mm_task
    print("[PASS] 照片设备号不匹配 → 400 且任务 failed：%s" % mm_task["error"])

    # 12) 元数据在、文件被手工删掉 → 410 FILE_MISSING（不是伪装成 404）
    missing_path = photo_abs_path(DIRECT_DEV, second_id)
    assert os.path.isfile(missing_path), missing_path
    os.remove(missing_path)
    r = client.get("/api/v1/photos/%s" % second_id)
    assert r.status_code == 410 and r.json()["code"] == "FILE_MISSING", r.text
    assert client.delete("/api/v1/photos/%s" % second_id).status_code == 200, "删库行应成功"
    print("[PASS] 文件丢失 → GET 410 FILE_MISSING；DELETE 仍能删掉库行")

    # 13) 删除：200 + 文件真的消失 + 列表/计数同步；重复删除 404
    del_path = photo_abs_path(DIRECT_DEV, pid)
    assert os.path.isfile(del_path), del_path
    r = client.delete("/api/v1/photos/%s" % pid)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["deleted"] is True and j["file_deleted"] is True and j["photo_id"] == pid, j
    assert not os.path.exists(del_path), "删除接口必须同时删掉磁盘文件"
    assert client.get("/api/v1/photos/%s" % pid).status_code == 404
    assert client.delete("/api/v1/photos/%s" % pid).status_code == 404
    left = client.get("/api/v1/photos", params={"device_id": DIRECT_DEV}).json()
    assert left["count"] == 0 and left["total"] == 0, left
    print("[PASS] DELETE photo %s：库行+文件同删，重复删除 404，设备内照片归零"
          % pid)

    # 14) 汇总接口：health 计数/最新照片，devices 带上 photos 计数
    h = client.get("/api/v1/health").json()
    assert h["total_photos"] == 1, h["total_photos"]          # 只剩 CAM_DEV 那张
    assert h["latest_photo"]["id"] == cam_pid, h["latest_photo"]
    assert h["latest_photo"]["device_id"] == CAM_DEV
    assert h["latest_photo"]["url"] == "/api/v1/photos/%s" % cam_pid
    devs = {d["device_id"]: d for d in client.get("/api/v1/devices").json()["devices"]}
    assert devs[CAM_DEV]["photos"] == 1, devs[CAM_DEV]
    print("[PASS] health.total_photos=%s、latest_photo=%s；devices 带 photos 计数"
          % (h["total_photos"], cam_pid))

    # 15) 加固回归：photos 的 device_id 也走同一份白名单（_device_id_ok）
    for bad_dev in ("<img src=x onerror=alert(1)>", "../escape", "bad dev"):
        r = post_photo(bad_dev)
        assert r.status_code == 400 and r.json()["code"] == "INVALID", (bad_dev, r.text)
        assert "device_id" in r.json()["error"], r.text
    print("[PASS] 照片 device_id 白名单：脚本标签/路径穿越/空格 → 400")

    # 16) photos.request_id 的部分唯一索引已由 init_db() 建好，且冗余的普通索引
    #     被清掉（全新临时库不会走 _migrate_photos_index 的「有重复行就跳过」分支）
    conn = main._connect()
    try:
        uniq = conn.execute("SELECT sql FROM sqlite_master WHERE type='index'"
                            " AND name='idx_photos_request_uq'").fetchone()
        legacy = conn.execute("SELECT name FROM sqlite_master WHERE type='index'"
                              " AND name='idx_photos_request'").fetchone()
    finally:
        conn.close()
    assert uniq is not None and "UNIQUE" in (uniq["sql"] or "").upper(), uniq
    assert legacy is None, "普通索引应被部分唯一索引取代，避免 (request_id) 上重复建索引"
    print("[PASS] photos.request_id 部分唯一索引存在，冗余普通索引已清理")

    # 17) store_photo 并发竞态：两个线程同 request_id，必须只落 1 行/1 个文件，
    #     且不抛 IntegrityError（旧代码会 500，并可能多出一张重复照片）
    conc_dev = "esp32s3-eye-concpht"
    conc_body = jpeg_bytes(64, marker=0x77)
    ok_conc, conc_data = main.validate_photo_payload({
        "device_id": conc_dev,
        "request_id": uuid.uuid4().hex,
        "ts_ms": int(time.time() * 1000),
        "width": 640,
        "height": 480,
        "note": None,
        "jpeg": conc_body,
        "ip": "127.0.0.1",
    })
    assert ok_conc, conc_data
    conc_results, conc_errors = [], []

    def _store_photo_once():
        try:
            conc_results.append(main.store_photo(conc_data))
        except Exception as exc:            # noqa: BLE001 - 测试就是要抓住任何异常
            conc_errors.append(repr(exc))

    conc_threads = [threading.Thread(target=_store_photo_once) for _ in range(2)]
    for t in conc_threads:
        t.start()
    for t in conc_threads:
        t.join()
    assert not conc_errors, conc_errors
    assert len(conc_results) == 2, conc_results
    assert sorted(flag for _, flag in conc_results) == [False, True], conc_results
    assert conc_results[0][0] == conc_results[1][0], "并发重试应回同一个 photo_id"
    total = client.get("/api/v1/photos", params={"device_id": conc_dev}).json()["total"]
    assert total == 1, total
    assert os.path.isfile(photo_abs_path(conc_dev, conc_results[0][0]))
    print("[PASS] store_photo 并发同 request_id：只落 1 张图，无异常")

    # 18) 首页 HTML 转义（纵深防御）：即便库里已存在历史上写入的恶意 device_id，
    #     GET / 也必须把它转义显示，而不是当标记执行
    conn = main._connect()
    try:
        conn.execute(
            "INSERT INTO uploads (device_id, source, unit, ts_ms, received_at,"
            " sample_count, ip, payload, request_id, trigger)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("<img src=x onerror=alert(1)>", "qma6100p", "m/s^2",
             int(time.time() * 1000), time.time(), 1, "127.0.0.1", "{}", None,
             "periodic"),
        )
        conn.commit()
    finally:
        conn.close()
    r = client.get("/")
    assert r.status_code == 200, r.status_code
    assert "&lt;img src=x onerror=alert(1)&gt;" in r.text, "device_id 未被转义"
    assert "<img src=x onerror=alert(1)>" not in r.text, "device_id 被当成 HTML 插进了页面"
    print("[PASS] 首页 GET / 对 device_id 做 HTML 转义（历史脏数据也不会执行脚本）")

    # 19) 实时直播（POST/GET /api/v1/live）：内存态，不落盘、不入库。
    #     device_id 现在也走与 upload/photos/tasks/events 同一套白名单 —— 它会被原样
    #     回吐给 Web（devices[]），过去只校验长度，任意字符都能进内存态。
    def post_live(dev, body=None, **params):
        query = {"device_id": dev}
        query.update(params)
        payload = jpeg_bytes() if body is None else body
        return client.post("/api/v1/live", params=query, content=payload,
                           headers={"Content-Type": "image/jpeg"})

    r = client.get("/api/v1/live", params={"device_id": DIRECT_DEV})
    assert r.status_code == 200 and r.json()["active"] is False, r.text
    for bad_dev in ("live/dev\\..", "<img src=x onerror=alert(1)>", "a b", "设备"):
        r = post_live(bad_dev)
        assert r.status_code == 400 and r.json()["code"] == "INVALID", (bad_dev, r.text)
    assert client.get("/api/v1/live", params={"device_id": "a b"}).status_code == 400
    assert client.get("/api/v1/live/frame", params={"device_id": "a b"}).status_code == 400
    print("[PASS] 直播 device_id 白名单：路径穿越/脚本标签/空格/中文 → 400"
          "（POST 与两个 GET 口径一致）")

    # 20) 直播查询参数的范围校验（与 /api/v1/photos 对齐：ts_ms>=0、宽高 1..8192）
    for bad_params in ({"ts_ms": -1}, {"w": 0}, {"w": 99999}, {"h": -5}, {"ts_ms": "abc"}):
        r = post_live(DIRECT_DEV, **bad_params)
        assert r.status_code == 400, (bad_params, r.text)
    r = post_live(DIRECT_DEV, ts_ms=1767123456789, w=640, h=480)
    assert r.status_code == 201 and r.json()["bytes"] > 0, r.text
    print("[PASS] 直播参数校验：ts_ms<0 / w,h 越界 / 非整数 → 400；合法 640x480 → 201")

    # 21) 内存上界：超过 LIVE_MAX_DEVICES 台设备再推流，会挤掉最久未推流的那台。
    #     没有这条上界时 _live_frames 只增不减（每台最多 512 KiB），而 device_id
    #     来自未鉴权的 POST —— 任何能访问本端口的人都用它灌内存。
    for i in range(main.LIVE_MAX_DEVICES + 2):
        assert post_live("live-dev-%02d" % i).status_code == 201
    devices = client.get("/api/v1/live").json()["devices"]
    assert len(devices) <= main.LIVE_MAX_DEVICES, len(devices)
    assert len(main._live_frames) <= main.LIVE_MAX_DEVICES, list(main._live_frames)
    # 最近推流的设备必须在（淘汰的是最久没动静的，不能反过来把新帧丢掉）
    assert "live-dev-%02d" % (main.LIVE_MAX_DEVICES + 1) in main._live_frames
    print("[PASS] 直播内存上界：设备数夹在 LIVE_MAX_DEVICES=%d 以内（当前内存态 %d 条）"
          % (main.LIVE_MAX_DEVICES, len(main._live_frames)))

    # 22) 单帧上限：Content-Length 超限直接 413（在读 body 之前就拒绝）
    huge = b"\xff\xd8\xff" + b"\x33" * (main.LIVE_MAX_FRAME_BYTES + 1024)
    r = post_live(DIRECT_DEV, body=huge)
    assert r.status_code == 413 and r.json()["code"] == "TOO_LARGE", r.text
    print("[PASS] 直播单帧超限 413 TOO_LARGE（上限 %s B）" % main.LIVE_MAX_FRAME_BYTES)

    # 23) 隐私保留（照片自动清理）：超过保留期的照片被惰性失效（JPEG 删、库行留历史），
    #     但每台设备至少保留最近 PHOTO_RETENTION_MIN_KEEP 张（画廊不会被清空）。
    RET_DEV = "esp32s3-eye-retention"
    ret_ids = []
    for _ in range(main.PHOTO_RETENTION_MIN_KEEP + 3):
        r = post_photo(RET_DEV)
        assert r.status_code == 201, r.text
        ret_ids.append(r.json()["photo_id"])
    # 刚上传的照片还在保留期内，一张都不该少
    fresh = client.get("/api/v1/photos", params={"device_id": RET_DEV}).json()
    assert fresh["total"] == len(ret_ids), fresh
    assert fresh["retention"]["enabled"] is True, fresh["retention"]
    # 把这一批的回执时间整体推到保留期之外（模拟「放了很多天」）
    stale_at = time.time() - main.PHOTO_RETENTION_DAYS * 86400 - 86400
    conn = main._connect()
    try:
        conn.execute("UPDATE photos SET received_at=? WHERE device_id=?",
                     (stale_at, RET_DEV))
        conn.commit()
    finally:
        conn.close()
    r = client.post("/api/v1/photos/cleanup")
    assert r.status_code == 200 and r.json()["ok"] is True, r.text
    body = r.json()
    assert body["deleted"] == 3, body
    assert body["files_deleted"] == 3, body
    assert body["cleanup"]["last_run"] is not None, body
    kept = client.get("/api/v1/photos", params={"device_id": RET_DEV}).json()
    assert kept["total"] == main.PHOTO_RETENTION_MIN_KEEP, kept["total"]
    # 被失效的是最旧的 3 张：取图 404 PURGED，磁盘文件也不在了
    for pid in ret_ids[:3]:
        assert client.get("/api/v1/photos/%d" % pid).status_code == 404, pid
        assert not os.path.isfile(photo_abs_path(RET_DEV, pid)), pid
    # 最近 N 张连磁盘文件一起保留
    for pid in ret_ids[3:]:
        assert os.path.isfile(photo_abs_path(RET_DEV, pid)), pid
    # health 暴露同一份策略与清理状态
    h = client.get("/api/v1/health").json()
    assert h["photo_retention"]["enabled"] is True, h["photo_retention"]
    assert h["photo_retention"]["retention_days"] == main.PHOTO_RETENTION_DAYS, h
    print("[PASS] 隐私保留：超期照片自动失效（JPEG 删、元数据留历史），"
          "每台设备至少保留最近 %d 张" % main.PHOTO_RETENTION_MIN_KEEP)

    # 23b) 硬上限：超 PHOTO_MAX_AGE_DAYS 天的照片无条件删，哪怕设备总张数
    #      还在最少保留豁免线内；硬上限设 0 时退回豁免口径。
    HARD_DEV = "esp32s3-eye-hardcap"
    hard_ids = []
    for _ in range(2):
        r = post_photo(HARD_DEV)
        assert r.status_code == 201, r.text
        hard_ids.append(r.json()["photo_id"])
    old_at = time.time() - main.PHOTO_MAX_AGE_DAYS * 86400 - 86400
    conn = main._connect()
    try:
        conn.execute("UPDATE photos SET received_at=? WHERE id=?",
                     (old_at, hard_ids[0]))
        conn.commit()
    finally:
        conn.close()
    body = client.post("/api/v1/photos/cleanup").json()
    assert body["deleted"] == 1, body
    assert client.get("/api/v1/photos/%d" % hard_ids[0]).status_code == 404
    assert not os.path.isfile(photo_abs_path(HARD_DEV, hard_ids[0]))
    assert os.path.isfile(photo_abs_path(HARD_DEV, hard_ids[1]))
    saved_max = main.PHOTO_MAX_AGE_DAYS
    main.PHOTO_MAX_AGE_DAYS = 0.0
    try:
        old2 = time.time() - main.PHOTO_RETENTION_DAYS * 86400 - 86400
        conn = main._connect()
        try:
            conn.execute("UPDATE photos SET received_at=? WHERE id=?",
                         (old2, hard_ids[1]))
            conn.commit()
        finally:
            conn.close()
        body = client.post("/api/v1/photos/cleanup").json()
        assert body["deleted"] == 0, body
    finally:
        main.PHOTO_MAX_AGE_DAYS = saved_max
    print("[PASS] 硬上限：超 %g 天无条件删（覆盖最少保留豁免）；设 0 退回豁免"
          % saved_max)

    # 23c) 失效历史（墓碑）：清理只删 JPEG，库行转 purged 仍出现在列表里；
    #      取图/推理/反馈对失效行 404；DELETE 才彻底抹掉历史行；
    #      失效后同 request_id 不再占唯一性，可以重新上传入库。
    kept = client.get("/api/v1/photos", params={"device_id": RET_DEV}).json()
    assert kept["purged_total"] == 3, kept
    by_id = {p["id"]: p for p in kept["photos"]}
    for pid in ret_ids[:3]:
        assert by_id[pid]["purged"] is True, by_id[pid]
        assert by_id[pid]["purged_at_str"], by_id[pid]
        r = client.get("/api/v1/photos/%d" % pid)
        assert r.status_code == 404 and r.json()["code"] == "PURGED", r.text
    for pid in ret_ids[3:]:
        assert by_id[pid]["purged"] is False, by_id[pid]
    r = client.post("/api/v1/vision/analyze", json={"photo_id": ret_ids[0]})
    assert r.status_code == 404, r.text
    r = client.post("/api/v1/vision/results/%d/feedback" % ret_ids[0],
                    json={"verdict": "correct"})
    assert r.status_code == 404 and r.json()["code"] == "PURGED", r.text
    # DELETE 彻底抹掉墓碑行：历史计数减一，取图回到普通 404
    r = client.delete("/api/v1/photos/%d" % ret_ids[0])
    assert r.status_code == 200, r.text
    kept = client.get("/api/v1/photos", params={"device_id": RET_DEV}).json()
    assert kept["purged_total"] == 2, kept
    r = client.get("/api/v1/photos/%d" % ret_ids[0])
    assert r.status_code == 404 and r.json()["code"] == "NOT_FOUND", r.text
    # 失效行不占 request_id 唯一性：同任务号重传应落新行，而不是幂等回失效 id
    TOMB_DEV = "esp32s3-eye-tombstone"
    r = create_task(TOMB_DEV, kind="camera")
    assert r.status_code == 201, r.text
    rid = r.json()["task"]["request_id"]
    r = post_photo(TOMB_DEV, request_id=rid)
    assert r.status_code == 201, r.text
    first_id = r.json()["photo_id"]
    conn = main._connect()
    try:
        conn.execute("UPDATE photos SET received_at=? WHERE id=?",
                     (time.time() - main.PHOTO_MAX_AGE_DAYS * 86400 - 86400,
                      first_id))
        conn.commit()
    finally:
        conn.close()
    assert client.post("/api/v1/photos/cleanup").json()["deleted"] == 1
    r = post_photo(TOMB_DEV, request_id=rid)
    assert r.status_code == 201, r.text
    second_id = r.json()["photo_id"]
    assert second_id != first_id, (first_id, second_id)
    tomb = client.get("/api/v1/photos", params={"device_id": TOMB_DEV}).json()
    assert tomb["purged_total"] == 1 and tomb["total"] == 1, tomb

    # 23d) 照片去向台账：自动失效与手动删除两条路径都要能回答「这张照片怎么没了」。
    #      台账只增不改，且必须和 photos 行分开——行删了，理由还得在。
    ret_aud = client.get("/api/v1/photos/deletions",
                         params={"device_id": RET_DEV, "reason": "retention"}).json()
    assert ret_aud["count"] == 3 and ret_aud["total"] == 3, ret_aud
    for d in ret_aud["deletions"]:
        assert d["reason"] == "retention", d
        assert d["actor_ip"] is None, d            # 不是人删的，没有发起方
        assert d["purged_before"] is False, d      # 失效前还是有效照片
        assert d["file_deleted"] is True, d        # 磁盘 JPEG 确实被删掉了
        assert d["deleted_at_str"], d
    man_aud = client.get("/api/v1/photos/deletions",
                         params={"device_id": RET_DEV, "reason": "manual"}).json()
    assert man_aud["count"] == 1, man_aud
    man = man_aud["deletions"][0]
    assert man["photo_id"] == ret_ids[0], man
    assert man["purged_before"] is True, man       # 删的是墓碑行（历史记录）
    assert man["file_deleted"] is False, man       # 失效时字节已被清理删掉
    assert man["actor_ip"], man                    # 记下是谁发起的删除
    # 按照片号回查：同一张照片会留下完整去向——先过期失效，再被彻底删行。
    by_photo = client.get("/api/v1/photos/deletions",
                          params={"photo_id": ret_ids[0]}).json()
    assert by_photo["count"] == 2, by_photo
    assert [d["reason"] for d in by_photo["deletions"]] == ["manual", "retention"], by_photo
    assert client.get("/api/v1/photos/deletions",
                      params={"photo_id": "abc"}).status_code == 400
    before = client.get("/api/v1/photos/deletions").json()["total"]
    assert client.delete("/api/v1/photos/999999").status_code == 404
    assert client.get("/api/v1/photos/deletions").json()["total"] == before
    assert client.get("/api/v1/photos/deletions",
                      params={"reason": "bogus"}).status_code == 400
    assert client.get("/api/v1/photos/deletions",
                      params={"limit": 0}).status_code == 400

    print("[PASS] 失效历史：JPEG 删、库行留 purged 墓碑可查；取图/推理/反馈 404；"
          "同 request_id 失效后可重传；DELETE 彻底抹掉历史；"
          "去向台账记下 manual/retention 两种理由与发起方 IP")

    # 23e) 第 13 周 P1：来源 / 按张保留期 / sha256 完整性检验
    META_DEV = "esp32s3-eye-meta"
    r = client.post("/api/v1/tasks", json={
        "device_id": META_DEV, "kind": "camera",
        "timeout_s": 120, "retention_days": 1})
    assert r.status_code == 201, r.text
    meta_task = r.json()["task"]
    assert meta_task["origin"] == "web_manual", meta_task
    assert meta_task["origin_cn"] == "网页单拍", meta_task
    assert meta_task["retention_days"] == 1, meta_task
    meta_rid = meta_task["request_id"]
    assert claim_task(META_DEV).json()["found"] is True
    meta_body = jpeg_bytes(96, marker=0x5a)
    r = post_photo(META_DEV, body=meta_body, request_id=meta_rid, w=320, h=240,
                   ts_ms=int(time.time() * 1000))
    assert r.status_code == 201, r.text
    meta = r.json()["photo"]
    meta_pid = r.json()["photo_id"]
    expect = hashlib.sha256(meta_body).hexdigest()
    assert meta["origin"] == "web_manual" and meta["origin_cn"] == "网页单拍", meta
    assert meta["sha256"] == expect and meta["sha256_short"] == expect[:12] + "…", meta
    assert meta["expires_at_str"], meta
    assert 86390 <= meta["expires_in_s"] <= 86410, meta
    print("[PASS] camera 任务带 retention_days=1 → 照片 origin=web_manual、"
          "sha256 入库、expires_in≈24 h")

    # 校验：一致 → OK；磁盘字节被改 → MISMATCH（仍 200，结论在 ok/code）
    v = client.get("/api/v1/photos/%d/verify" % meta_pid).json()
    assert v["ok"] is True and v["code"] == "OK" and v["stored"] == expect, v
    with open(photo_abs_path(META_DEV, meta_pid), "ab") as fh:
        fh.write(b"\x00")
    v = client.get("/api/v1/photos/%d/verify" % meta_pid).json()
    assert v["ok"] is False and v["code"] == "MISMATCH", v
    assert v["size_ok"] is False, v
    print("[PASS] 完整性核验：一致 → OK；磁盘被追加字节 → MISMATCH（HTTP 仍 200）")

    # 按张保留期到期：不受 min_keep 豁免，字节删、哈希留
    conn = main._connect()
    try:
        conn.execute("UPDATE photos SET expires_at=? WHERE id=?",
                     (time.time() - 10, meta_pid))
        conn.commit()
    finally:
        conn.close()
    body = client.post("/api/v1/photos/cleanup").json()
    assert body["deleted"] == 1 and body["files_deleted"] == 1, body
    lst = client.get("/api/v1/photos", params={"device_id": META_DEV}).json()
    assert lst["purged_total"] == 1 and lst["total"] == 0, lst
    tomb = [p for p in lst["photos"] if p["id"] == meta_pid][0]
    assert tomb["purged"] is True and tomb["sha256"] == expect, tomb
    v = client.get("/api/v1/photos/%d/verify" % meta_pid).json()
    assert v["ok"] is False and v["code"] == "PURGED", v
    assert v["stored"] == expect, v
    print("[PASS] 按张保留期：到期即失效（不看 min_keep），墓碑保留 sha256")

    # 直接上传（无任务号）：origin=device，没有按张过期时间，哈希照算
    r = post_photo(DIRECT_DEV)
    assert r.status_code == 201, r.text
    direct = r.json()["photo"]
    assert direct["origin"] == "device", direct
    assert direct["expires_at_str"] is None, direct
    assert direct["sha256"] and len(direct["sha256"]) == 64, direct

    # 历史照片（sha256=NULL）：首次核验补算并写回，第二次起才是真比对
    conn = main._connect()
    try:
        conn.execute("UPDATE photos SET sha256=NULL WHERE id=?", (direct["id"],))
        conn.commit()
    finally:
        conn.close()
    v = client.get("/api/v1/photos/%d/verify" % direct["id"]).json()
    assert v["ok"] is True and v["code"] == "BACKFILLED", v
    assert len(v["stored"]) == 64, v
    assert client.get("/api/v1/photos/%d/verify" % direct["id"]).json()["code"] == "OK"
    print("[PASS] 历史照片无哈希：首次校验 BACKFILLED 补算，第二次起 OK")

    # retention_days 校验：越界 / 小数 / 布尔 / 非数字 → 400
    for bad in (0, 366, 1.5, True, "abc"):
        r = client.post("/api/v1/tasks", json={
            "device_id": META_DEV, "kind": "camera", "retention_days": bad})
        assert r.status_code == 400, (bad, r.text)
        assert "retention_days" in r.json()["error"], (bad, r.text)
    print("[PASS] retention_days 校验：0/366/1.5/true/abc 全部 400")

    # 清掉这张直接上传的照片，保持设备内计数干净
    assert client.delete("/api/v1/photos/%d" % direct["id"]).status_code == 200

    # 25) 定时轮拍：服务端按间隔替设备建 kind=camera 任务，固件完全不参与。
    #     覆盖 参数校验 / 幂等复启 / 到点才拍 / 拍满自停 / 跳过多拍只补一张 /
    #     去重不计数 / 手动单拍与定时任务互不顶掉。
    TMR_DEV = "esp32s3-eye-timer"

    def timer_state():
        return client.get("/api/v1/photo-timer",
                          params={"device_id": TMR_DEV}).json()["timer"]

    def board_shot(marker):
        """模拟板端：领一条任务并上传一帧，返回照片视图。"""
        nx = client.get("/api/v1/tasks/next", params={"device_id": TMR_DEV}).json()
        assert nx.get("found"), nx
        rid = nx["task"]["request_id"]
        r = post_photo(TMR_DEV, request_id=rid, body=jpeg_bytes(24, marker))
        assert r.status_code == 201, r.text
        return r.json()["photo"]

    # 未配置时返回完整骨架，页面不必区分「404」与「没开」
    empty = client.get("/api/v1/photo-timer",
                       params={"device_id": "esp32s3-eye-nobody"}).json()["timer"]
    assert empty["exists"] is False and empty["enabled"] is False, empty
    assert client.get("/api/v1/photo-timer").status_code == 400

    for bad, why in (
        ({"interval_s": 30, "batch_limit": 3}, "interval<60"),
        ({"interval_s": 86401, "batch_limit": 3}, "interval>86400"),
        ({"interval_s": 60, "batch_limit": 0}, "batch 0"),
        ({"interval_s": 60, "batch_limit": 1001}, "batch 1001"),
        ({"interval_s": 60, "batch_limit": 3, "ttl_s": 5}, "ttl<30"),
        ({"interval_s": 60, "batch_limit": 3, "ttl_s": 601}, "ttl>600"),
        ({"interval_s": 60, "batch_limit": 3, "retention_days": 0}, "ret 0"),
        ({"interval_s": 60, "batch_limit": 3, "retention_days": 1.5}, "ret 1.5"),
    ):
        r = client.post("/api/v1/photo-timer", json=dict(bad, device_id=TMR_DEV))
        assert r.status_code == 400, (why, r.text)
    r = client.post("/api/v1/photo-timer",
                    json={"device_id": "bad id!", "interval_s": 60, "batch_limit": 3})
    assert r.status_code == 400 and "device_id" in r.json()["error"], r.text
    print("[PASS] 定时轮拍参数校验：间隔/张数/TTL/保留期/设备号 越界全部 400")

    t0 = time.time()
    r = client.post("/api/v1/photo-timer", json={
        "device_id": TMR_DEV, "interval_s": 60, "batch_limit": 3,
        "ttl_s": 120, "retention_days": 2})
    assert r.status_code == 201, r.text
    tm = r.json()["timer"]
    assert tm["enabled"] is True and tm["shot_count"] == 0, tm
    assert tm["config_tag"].startswith("timer-v1-"), tm
    assert tm["retention_days"] == 2 and tm["interval_min"] == 1.0, tm
    tag = tm["config_tag"]
    # 同一配置重复提交：duplicate，进度不清零（连点两次不会把 3/10 打回 0/10）
    r = client.post("/api/v1/photo-timer", json={
        "device_id": TMR_DEV, "interval_s": 60, "batch_limit": 3,
        "ttl_s": 120, "retention_days": 2})
    assert r.status_code == 200 and r.json()["duplicate"] is True, r.text
    assert r.json()["timer"]["config_tag"] == tag

    # 到点前不拍
    main._photo_timer_tick(now=t0 - 1)
    assert timer_state()["shot_count"] == 0
    # 到点：建第一条任务，source/origin/retention 全对
    main._photo_timer_tick(now=t0 + 1)
    st = timer_state()
    assert st["shot_count"] == 1 and st["enabled"] is True, st
    tasks = client.get("/api/v1/tasks", params={"device_id": TMR_DEV}).json()["tasks"]
    assert len(tasks) == 1, tasks
    assert tasks[0]["source"] == "web_timer" and tasks[0]["origin"] == "web_timer"
    assert tasks[0]["retention_days"] == 2, tasks[0]
    # 定时任务拍出的照片：来源 web_timer + 按张过期时间
    photo1 = board_shot(0x51)
    assert photo1["origin"] == "web_timer" and photo1["origin_cn"] == "定时轮拍", photo1
    assert photo1["expires_at_str"], photo1

    # 未到点（+30 s）不拍；+62 s 拍第二张
    main._photo_timer_tick(now=t0 + 30)
    assert timer_state()["shot_count"] == 1
    main._photo_timer_tick(now=t0 + 62)
    assert timer_state()["shot_count"] == 2
    board_shot(0x52)

    # 第三拍后拍满 3 张，自动停并写明原因
    main._photo_timer_tick(now=t0 + 130)
    st = timer_state()
    assert st["shot_count"] == 3 and st["enabled"] is False, st
    assert st["stop_reason"] == "exhausted" and st["stop_reason_cn"], st
    board_shot(0x53)
    # 已停的定时器再 tick 不会再拍（也不会改写停止原因）
    main._photo_timer_tick(now=t0 + 900)
    st = timer_state()
    assert st["shot_count"] == 3 and st["stop_reason"] == "exhausted", st
    print("[PASS] 定时轮拍：到点才拍、拍满 3 张自动停（exhausted），"
          "照片带 origin=web_timer 与按张过期时间")

    # 跳过多拍只补一张：服务重启/机器休眠期间漏掉的拍次不补
    r = client.post("/api/v1/photo-timer", json={
        "device_id": TMR_DEV, "interval_s": 60, "batch_limit": 10})
    assert r.status_code == 201 and r.json()["timer"]["shot_count"] == 0
    assert r.json()["timer"]["retention_days"] is None
    t1 = time.time()
    main._photo_timer_tick(now=t1 + 1)
    board_shot(0x54)
    assert timer_state()["shot_count"] == 1
    main._photo_timer_tick(now=t1 + 250)      # 跳过 4 拍
    st = timer_state()
    assert st["shot_count"] == 2, "跳过多拍只能补 1 张：%s" % st["shot_count"]

    # 上一拍没被领走时再拍 → duplicate：不计入批次，只记 skipped
    main._photo_timer_tick(now=t1 + 302)
    st = timer_state()
    assert st["shot_count"] == 2, st
    assert st["skipped_count"] >= 1, st
    board_shot(0x55)                          # 领走排队的那条，清干净
    print("[PASS] 定时轮拍：跳过多拍只补 1 张（不补拍），"
          "上一拍未领取时记 skipped 而不虚增 shot_count")

    # 手动单拍与定时任务互不顶掉：去重键带 source，两条队列各自独立
    r = client.post("/api/v1/tasks", json={"device_id": TMR_DEV, "kind": "camera"})
    assert r.status_code == 201, r.text
    assert r.json()["duplicate"] is False, r.json()
    assert r.json()["task"]["source"] != "web_timer", r.json()["task"]
    print("[PASS] 定时任务（source=web_timer）与手动单拍不互相顶掉")

    # 停止幂等：第一次 true，第二次 false，停止原因固定为 stopped
    assert client.post("/api/v1/photo-timer/stop",
                       json={"device_id": TMR_DEV}).json()["stopped"] is True
    assert client.post("/api/v1/photo-timer/stop",
                       json={"device_id": TMR_DEV}).json()["stopped"] is False
    st = timer_state()
    assert st["enabled"] is False and st["stop_reason"] == "stopped", st
    assert st["next_due_at"] is None and st["next_due_in_s"] is None, st
    print("[PASS] 定时轮拍停止：幂等（true → false），停止后 next_due 清空")

    # 24) 清理临时库与临时照片目录（正式库/正式 photos 目录从未被写入）
    shutil.rmtree(_TEST_PHOTO_DIR, ignore_errors=True)
    _remove_db_files(_TEST_DB)
    print("[PASS] 临时库/临时照片目录已清理")

    print("\nALL CHECKS PASSED")


if __name__ == "__main__":
    main_run()