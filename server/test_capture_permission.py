# -*- coding: utf-8 -*-
"""第 7 周权限/审计自测：capture_sessions + capture_audit + open/token/agent 三条路径。

运行：python server/test_capture_permission.py
使用独立临时库与照片目录，不污染正式数据。
"""

import os
import shutil
import sys
import time
import uuid

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

_HERE = os.path.dirname(os.path.abspath(__file__))
_TEST_DB = os.path.join(_HERE, "data", "test_capture_permission.db")
_TEST_PHOTO_DIR = os.path.join(_HERE, "data", "test_capture_permission_photos")


def _remove_db_files(path):
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            os.remove(path + suffix)
        except OSError:
            pass


_remove_db_files(_TEST_DB)
if os.path.isdir(_TEST_PHOTO_DIR):
    shutil.rmtree(_TEST_PHOTO_DIR)

os.environ["SENSOR_DB"] = _TEST_DB
os.environ["SENSOR_PHOTO_DIR"] = _TEST_PHOTO_DIR
os.environ["SENSOR_HOST"] = "127.0.0.1"
os.environ["SENSOR_AUTH_MODE"] = "open"
os.environ["SENSOR_PHOTO_RETENTION_DAYS"] = "0"   # 自测不触发清理线程
os.environ.pop("SENSOR_TOKEN", None)
for _k in ("SENSOR_OPERATOR_TOKEN", "SENSOR_ADMIN_TOKEN", "SENSOR_VIEWER_TOKEN"):
    os.environ.pop(_k, None)

sys.path.insert(0, _HERE)
from fastapi.testclient import TestClient  # noqa: E402
import main  # noqa: E402
import capture_service as cap  # noqa: E402

client = TestClient(main.app)
_fail = 0


def check(name, cond, detail=""):
    global _fail
    print(("PASS  " if cond else "FAIL  ") + name + (("  " + str(detail)) if detail and not cond else ""))
    if not cond:
        _fail += 1


def jpeg_bytes(n=32):
    return b"\xff\xd8\xff\xe0" + b"X" * n + b"\xff\xd9"


def create_camera(dev, headers=None, **extra):
    body = {"device_id": dev, "kind": "camera"}
    body.update(extra)
    return client.post("/api/v1/tasks", json=body, headers=headers or {})


def capture_of(rid):
    r = client.get("/api/v1/captures/" + rid)
    return r.json().get("capture") if r.status_code == 200 else None


def captures(dev):
    r = client.get("/api/v1/captures?device_id=" + dev + "&limit=50")
    return r.json().get("captures", []) if r.status_code == 200 else []


def main_run():
    main.init_db()
    client.__enter__()

    # 1. open 模式：Web 请求 → 审计 actor=web:anonymous / auth_mode=open
    dev = "cap-open"
    r = create_camera(dev)
    check("open: create 201", r.status_code == 201, r.text)
    rid = r.json()["task"]["request_id"]
    c = capture_of(rid)
    check("open: actor web:anonymous", c and c["actor"] == "web:anonymous", c)
    check("open: auth_mode open", c and c["auth_mode"] == "open", c)
    check("open: allowed", c and c["allowed"] is True, c)
    check("open: state requested", c and c["state"] == "requested", c)

    # 2. 生命周期：next → dispatched；ack → acked；photo → completed + 时间/照片
    r = client.get("/api/v1/tasks/next?device_id=" + dev)
    check("lifecycle: next found", r.status_code == 200 and r.json().get("found") is True, r.text)
    c = capture_of(rid)
    check("lifecycle: dispatched", c and c["state"] == "dispatched", c)
    r = client.post("/api/v1/tasks/" + rid + "/ack")
    check("lifecycle: ack 200", r.status_code == 200, r.text)
    c = capture_of(rid)
    check("lifecycle: acked", c and c["state"] == "acked", c)
    r = client.post("/api/v1/photos?device_id=" + dev + "&request_id=" + rid +
                    "&ts_ms=1795960000000&w=640&h=480",
                    content=jpeg_bytes(), headers={"Content-Type": "image/jpeg"})
    check("lifecycle: photo 201", r.status_code == 201, r.text)
    photo_id = r.json().get("photo_id")
    c = capture_of(rid)
    check("lifecycle: completed", c and c["state"] == "completed", c)
    check("lifecycle: photo_id", c and c["photo_id"] == photo_id, c)
    check("lifecycle: capture_ts", c and c["capture_ts_ms"] == 1795960000000, c)
    check("lifecycle: clock_synced", c and c["clock_synced"] is True, c)
    # 幂等重放不重复写 completed 审计
    before = len(client.get("/api/v1/captures/" + rid).json()["audit"])
    client.post("/api/v1/photos?device_id=" + dev + "&request_id=" + rid +
                "&ts_ms=1795960000000&w=640&h=480",
                content=jpeg_bytes(), headers={"Content-Type": "image/jpeg"})
    after = len(client.get("/api/v1/captures/" + rid).json()["audit"])
    check("lifecycle: replay idempotent", before == after, (before, after))

    # 3. 失败：/fail → failed + error
    dev_fail = "cap-fail"
    r = create_camera(dev_fail)
    rid_fail = r.json()["task"]["request_id"]
    r = client.post("/api/v1/tasks/" + rid_fail + "/fail",
                    json={"error": "camera capture failed"})
    check("fail: /fail 200", r.status_code == 200, r.text)
    c = capture_of(rid_fail)
    check("fail: state failed", c and c["state"] == "failed", c)
    check("fail: reason", c and c["error"] == "camera capture failed", c)

    # 4. 超时：把 expires_at 改到过去，再读任务触发惰性 timeout
    dev_to = "cap-timeout"
    r = create_camera(dev_to)
    rid_to = r.json()["task"]["request_id"]
    conn = main._connect()
    conn.execute("UPDATE tasks SET expires_at=? WHERE request_id=?",
                 (time.time() - 1, rid_to))
    conn.commit()
    conn.close()
    client.get("/api/v1/tasks?device_id=" + dev_to)   # 触发 _expire_stale_tasks
    c = capture_of(rid_to)
    check("timeout: state timeout", c and c["state"] == "timeout", c)

    # 5. 视觉质量：blocked → quality=blocked / display_state=blocked
    #    走真实 upload_photo → store_photo → analyze_photo 顺序，验证 photo_id 先落会话、
    #    视觉 mark_quality 才能按 photo_id 命中（而不是测试里手工补写 vision_results）。
    dev_v = "cap-vision"
    r = create_camera(dev_v)
    rid_v = r.json()["task"]["request_id"]
    _orig_analyze = main.analyze_photo

    def _fake_analyze(photo_id):
        conn = main._connect()
        try:
            main._vision_write_result(conn, photo_id, dev_v,
                                      {"label": "blocked", "score": 0.95,
                                       "decision": "ok", "model_name": "selftest"})
            conn.commit()
        finally:
            conn.close()

    main.analyze_photo = _fake_analyze
    try:
        r = client.post("/api/v1/photos?device_id=" + dev_v + "&request_id=" + rid_v +
                        "&ts_ms=1795960001000&w=640&h=480",
                        content=jpeg_bytes(), headers={"Content-Type": "image/jpeg"})
    finally:
        main.analyze_photo = _orig_analyze
    pid_v = r.json()["photo_id"]
    c = capture_of(rid_v)
    check("vision: quality blocked", c and c["quality"] == "blocked", c)
    check("vision: display blocked", c and c["display_state"] == "blocked", c)

    # 6. token 模式：无 Token 401 / viewer 403 / operator 201；拒绝也留审计
    os.environ["SENSOR_AUTH_MODE"] = "token"
    os.environ["SENSOR_OPERATOR_TOKEN"] = "op-selftest"
    os.environ["SENSOR_VIEWER_TOKEN"] = "view-selftest"
    dev_t = "cap-token"
    r = create_camera(dev_t)
    check("token: no token 401", r.status_code == 401, r.text)
    r = create_camera(dev_t, headers={"Authorization": "Bearer view-selftest"})
    check("token: viewer 403", r.status_code == 403, r.text)
    r = create_camera(dev_t, headers={"Authorization": "Bearer op-selftest"})
    check("token: operator 201", r.status_code == 201, r.text)
    rid_t = r.json()["task"]["request_id"]
    c = capture_of(rid_t)
    check("token: actor operator", c and c["actor"] == "web:operator", c)
    check("token: auth_mode token", c and c["auth_mode"] == "token", c)
    rows = captures(dev_t)
    check("token: denied audit kept", len([x for x in rows if not x["allowed"]]) == 2, rows)
    check("token: denied actor anonymous", any(
        x["actor"] == "web:anonymous" and x["state"] == "denied" for x in rows), rows)
    check("token: viewer denied", any(
        x["actor"] == "web:viewer" and x["state"] == "denied" for x in rows), rows)
    os.environ["SENSOR_AUTH_MODE"] = "open"
    os.environ.pop("SENSOR_OPERATOR_TOKEN", None)
    os.environ.pop("SENSOR_VIEWER_TOKEN", None)

    # 7. Agent：白名单内 actor=agent；白名单外拒绝并留痕
    row, dup = main.create_agent_camera_task("cap-agent-ok", ["cap-agent-ok"])
    c = capture_of(row["request_id"])
    check("agent: actor", c and c["actor"] == "agent:take_photo", c)
    check("agent: auth_mode", c and c["auth_mode"] == "agent-whitelist", c)
    check("agent: allowed", c and c["allowed"] is True, c)
    try:
        main.create_agent_camera_task("cap-agent-deny", ["some-other-device"])
        check("agent: denied raises", False)
    except PermissionError as e:
        check("agent: denied raises", "allowed list" in str(e), e)
    rows = captures("cap-agent-deny")
    check("agent: denied audit", len(rows) == 1 and rows[0]["allowed"] is False, rows)

    # 8. 历史回填：直接插一条旧 camera task，再跑 backfill
    old_rid = uuid.uuid4().hex
    now = time.time()
    conn = main._connect()
    conn.execute(
        "INSERT INTO tasks (request_id, device_id, source, unit, sample_rate_hz,"
        " sample_count, trigger, kind, status, created_at, completed_at, expires_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (old_rid, "cap-legacy", "qma6100p", "m/s^2", 100, 1, "manual",
         "camera", "completed", now - 10, now - 5, now + 60))
    conn.commit()
    inserted = cap.backfill(conn)
    conn.commit()
    conn.close()
    c = capture_of(old_rid)
    check("backfill: inserted", inserted >= 1, inserted)
    check("backfill: legacy actor", c and c["actor"] == "legacy", c)
    check("backfill: completed", c and c["state"] == "completed", c)

    # 9. 列表/鉴权状态
    r = client.get("/api/v1/auth/status")
    check("auth status: open", r.status_code == 200 and
          r.json()["auth"]["mode"] == "open", r.text)
    r = client.get("/api/v1/captures?limit=200")
    check("captures: list", r.status_code == 200 and r.json()["count"] >= 5, r.text)

    client.__exit__(None, None, None)


if __name__ == "__main__":
    try:
        main_run()
    except Exception as e:
        import traceback
        traceback.print_exc()
        _fail += 1
    print()
    if _fail:
        print("RESULT: FAIL (%d)" % _fail)
        sys.exit(1)
    print("RESULT: OK")
