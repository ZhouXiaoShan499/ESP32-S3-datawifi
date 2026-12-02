# -*- coding: utf-8 -*-
"""
闭环事件（板端按键触发 → 本地反馈 → 远端显示 → 回应/取消）自测。

用独立临时库（server/data/test_events.db），不污染正式库。
运行：python server/test_events.py   （需 fastapi / httpx）

覆盖：触发校验 / 板端重试幂等 / 状态机单向性 / 终态不可回退 / 惰性过期 /
      列表过滤与分页 / 设备侧鉴权 / health 汇总。
"""

import os
import sys
import time
import uuid

# 中文输出固定 UTF-8：中文 Windows 下控制台/重定向默认 cp936，日志会变乱码
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# 先指到临时库，再导入 main（main 在 import 时读取 SENSOR_DB）
_HERE = os.path.dirname(os.path.abspath(__file__))
_TEST_DB = os.path.join(_HERE, "data", "test_events.db")


def _remove_db_files(path):
    """删库时连 WAL 副产品（-wal/-shm/-journal）一起删（理由见 test_receive.py 同名函数）。"""
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            os.remove(path + suffix)
        except OSError:
            pass


_remove_db_files(_TEST_DB)
os.environ["SENSOR_DB"] = _TEST_DB
os.environ["SENSOR_HOST"] = "127.0.0.1"

sys.path.insert(0, _HERE)
from fastapi.testclient import TestClient  # noqa: E402
import main  # noqa: E402

DEV = "esp32s3-eye-0001"
N = 0


def ok(msg):
    global N
    N += 1
    print("[PASS] %s" % msg)


def rid():
    return uuid.uuid4().hex


def trigger_body(request_id, device=DEV, **extra):
    body = {
        "device_id": device,
        "source": "qma6100p",
        "kind": "alert",
        "request_id": request_id,
        "ts_ms": int(time.time() * 1000),
    }
    body.update(extra)
    return body


def main_run():
    main.init_db()
    client = TestClient(main.app)

    # 1) 空库：列表为空
    r = client.get("/api/v1/events")
    assert r.status_code == 200, r.status_code
    assert r.json()["count"] == 0 and r.json()["events"] == []
    ok("空库时事件列表为空")

    # 2) 触发：缺 device_id / source / request_id 都拒绝
    r = client.post("/api/v1/events/trigger", json={"source": "qma6100p"})
    assert r.status_code == 400 and r.json()["code"] == "INVALID", r.text
    ok("触发缺字段被拒绝: %s" % r.json()["error"])

    # 3) 触发：request_id 非法（太短 / 含非法字符）
    r = client.post("/api/v1/events/trigger",
                    json=trigger_body("ab"))
    assert r.status_code == 400, r.text
    r = client.post("/api/v1/events/trigger",
                    json=trigger_body("bad id with spaces"))
    assert r.status_code == 400, r.text
    ok("非法 request_id 被拒绝")

    # 4) 触发：正常 → 201 pending
    r1 = rid()
    r = client.post("/api/v1/events/trigger", json=trigger_body(r1))
    assert r.status_code == 201, r.text
    ev = r.json()["event"]
    assert ev["status"] == "pending" and ev["status_cn"] == "待处理", ev
    assert ev["request_id"] == r1 and ev["device_id"] == DEV
    assert ev["terminal"] is False and ev["needs_attention"] is True
    assert ev["ttl_left_s"] > 0
    ok("触发成功: status=pending, ttl=%.1fs" % ev["ttl_left_s"])

    # 5) 板端重试（同 request_id 再发）→ 200 幂等，不新增行
    r = client.post("/api/v1/events/trigger", json=trigger_body(r1))
    assert r.status_code == 200, r.text
    assert r.json()["idempotent"] is True, r.text
    assert r.json()["event"]["status"] == "pending"
    r = client.get("/api/v1/events", params={"device_id": DEV})
    assert r.json()["count"] == 1, "重试不该产生第二条事件"
    ok("板端重试幂等：同 request_id 不重复建事件")

    # 6) 板端轮询状态：指定 request_id
    r = client.get("/api/v1/events/status",
                   params={"device_id": DEV, "request_id": r1})
    assert r.status_code == 200 and r.json()["found"] is True, r.text
    assert r.json()["status"] == "pending"
    ok("板端轮询 status=pending（顶层 status 便于板端极简解析）")

    # 7) 板端轮询：未知 request_id → 200 + found=false（不是 404，避免刷错误日志）
    r = client.get("/api/v1/events/status",
                   params={"device_id": DEV, "request_id": rid()})
    assert r.status_code == 200 and r.json()["found"] is False, r.text
    ok("未知 request_id 轮询返回 200/found=false")

    # 8) 板端轮询：不带 request_id → 返回该设备最近一条
    r = client.get("/api/v1/events/status", params={"device_id": DEV})
    assert r.json()["found"] is True and r.json()["event"]["request_id"] == r1
    ok("不带 request_id 时回该设备最近一条事件")

    # 9) respond 缺字段 / 非法 action
    r = client.post("/api/v1/events/respond", json={"request_id": r1})
    assert r.status_code == 400, r.text
    r = client.post("/api/v1/events/respond",
                    json={"request_id": r1, "action": "explode"})
    assert r.status_code == 400, r.text
    ok("respond 缺 action / 非法 action 被拒绝")

    # 10) respond 未知 request_id → 404
    r = client.post("/api/v1/events/respond",
                    json={"request_id": rid(), "action": "accept"})
    assert r.status_code == 404, r.text
    ok("respond 未知 request_id 返回 404")

    # 11) 板端回应 accept → ack（带 by=device）
    r = client.post("/api/v1/events/respond",
                    json={"request_id": r1, "action": "accept", "by": "device"})
    assert r.status_code == 200, r.text
    ev = r.json()["event"]
    assert ev["status"] == "ack" and ev["status_cn"] == "已回应", ev
    assert ev["responded_by"] == "device" and ev["response"] == "accept"
    assert ev["responded_at"] is not None
    ok("板端回应 accept → status=ack（responded_by=device）")

    # 12) 重复 accept → 200 幂等
    r = client.post("/api/v1/events/respond",
                    json={"request_id": r1, "action": "accept", "by": "device"})
    assert r.status_code == 200 and r.json()["idempotent"] is True, r.text
    ok("重复 accept 幂等返回")

    # 13) 板端轮询能看到 ack（这就是「远端已回来」的判据）
    r = client.get("/api/v1/events/status",
                   params={"device_id": DEV, "request_id": r1})
    assert r.json()["status"] == "ack", r.text
    ok("板端轮询到 ack")

    # 14) Web 远端确认完成 → completed，closed_at 落库
    r = client.post("/api/v1/events/respond",
                    json={"request_id": r1, "action": "confirm", "by": "web"})
    assert r.status_code == 200, r.text
    ev = r.json()["event"]
    assert ev["status"] == "completed" and ev["terminal"] is True, ev
    assert ev["closed_at"] is not None
    ok("远端 confirm → status=completed 且 closed_at 落库")

    # 15) 终态不可回退：再 cancel → 409
    r = client.post("/api/v1/events/respond",
                    json={"request_id": r1, "action": "cancel"})
    assert r.status_code == 409 and r.json()["code"] == "CONFLICT", r.text
    ok("终态事件不可回退（409 CONFLICT）")

    # 16) 第二条事件：板端直接取消
    r2 = rid()
    client.post("/api/v1/events/trigger", json=trigger_body(r2))
    r = client.post("/api/v1/events/respond",
                    json={"request_id": r2, "action": "cancel", "by": "device"})
    assert r.status_code == 200 and r.json()["event"]["status"] == "cancelled", r.text
    ok("板端长按取消 → status=cancelled")

    # 17) 第三、四条：留在 pending / ack，用于过滤测试
    r3, r4 = rid(), rid()
    client.post("/api/v1/events/trigger", json=trigger_body(r3))
    client.post("/api/v1/events/trigger", json=trigger_body(r4))
    client.post("/api/v1/events/respond",
                json={"request_id": r4, "action": "accept", "by": "device"})

    # 18) active=1 只返回未终态（r3 pending + r4 ack）
    r = client.get("/api/v1/events", params={"device_id": DEV, "active": "1"})
    ids = [e["request_id"] for e in r.json()["events"]]
    assert set(ids) == {r3, r4}, ids
    assert r.json()["pending"] == 1, r.json()["pending"]
    ok("active=1 只返回未终态事件（pending=1, ack=1）")

    # 19) 列表新的在前
    r = client.get("/api/v1/events", params={"device_id": DEV})
    assert r.json()["count"] == 4, r.json()["count"]
    order = [e["request_id"] for e in r.json()["events"]]
    assert order[0] == r4, order
    ok("事件列表按创建时间倒序（共 4 条）")

    # 20) limit 边界（0 → 1，超上限 → 上限）
    r = client.get("/api/v1/events", params={"device_id": DEV, "limit": 0})
    assert len(r.json()["events"]) == 1, r.text
    r = client.get("/api/v1/events", params={"device_id": DEV, "limit": 99999})
    assert len(r.json()["events"]) == 4, r.text
    ok("limit 边界被夹紧（0→1，99999→上限）")

    # 21) 惰性过期：把 r3 的 expires_at 拨到过去，读列表时应判为 expired
    conn = main._connect()
    conn.execute("UPDATE events SET expires_at=? WHERE request_id=?",
                 (time.time() - 5, r3))
    conn.commit()
    conn.close()
    r = client.get("/api/v1/events", params={"device_id": DEV})
    byid = {e["request_id"]: e for e in r.json()["events"]}
    assert byid[r3]["status"] == "expired", byid[r3]
    assert byid[r3]["status_cn"] == "已过期"
    assert byid[r3]["terminal"] is True
    ok("超 TTL 的事件惰性判为 expired（无需后台线程）")

    # 22) 过期后也不允许被 accept 改写
    r = client.post("/api/v1/events/respond",
                    json={"request_id": r3, "action": "accept"})
    assert r.status_code == 409, r.text
    ok("过期事件不可被 accept 改写")

    # 23) 设备侧鉴权：设了 SENSOR_TOKEN 后无 token 的触发被拒
    main.SENSOR_TOKEN = "s3cret"
    try:
        r = client.post("/api/v1/events/trigger", json=trigger_body(rid()))
        assert r.status_code == 401, r.text
        r = client.get("/api/v1/events/status", params={"device_id": DEV})
        assert r.status_code == 401, r.text
        # 带正确 token 就通过
        r = client.post("/api/v1/events/trigger", json=trigger_body(rid()),
                        headers={"Authorization": "Bearer s3cret"})
        assert r.status_code == 201, r.text
        # Web 侧列表不校验 token
        r = client.get("/api/v1/events")
        assert r.status_code == 200, r.text
    finally:
        main.SENSOR_TOKEN = ""
    ok("设备侧接口鉴权生效，Web 侧列表不受影响")

    # 24) health 汇总里带上事件统计
    r = client.get("/api/v1/health")
    h = r.json()
    assert h["total_events"] == 5, h["total_events"]
    assert h["events_by_status"].get("completed") == 1
    assert h["latest_event"] is not None
    ok("health 汇总事件统计: %s" % h["events_by_status"])

    # 25) 惰性过期必须**落库**：三条读路径各造一条已过期事件、只调目标接口，
    #     再用另一个连接直读 events.status。漏 conn.commit() 时接口返回完全正常
    #     （同连接能看见未提交的 UPDATE），但 conn.close() 会回滚，库里仍是 pending。
    def backdate(request_id):
        c = main._connect()
        try:
            c.execute("UPDATE events SET expires_at=? WHERE request_id=?",
                      (time.time() - 5, request_id))
            c.commit()
        finally:
            c.close()

    def stored_status(request_id):
        c = main._connect()          # 新连接 = 磁盘上的真实状态
        try:
            return c.execute("SELECT status FROM events WHERE request_id=?",
                             (request_id,)).fetchone()["status"]
        finally:
            c.close()

    dev_list, dev_status, dev_health = DEV + "-a", DEV + "-b", DEV + "-c"
    expired = {}
    for dev in (dev_list, dev_status, dev_health):
        request_id = rid()
        r = client.post("/api/v1/events/trigger",
                        json=trigger_body(request_id, device=dev))
        assert r.status_code == 201, r.text
        expired[dev] = request_id
        backdate(request_id)
    assert stored_status(expired[dev_list]) == "pending", "前置条件：过期前应是 pending"

    # a) 列表接口（带 device 过滤 → 只扫本设备）
    client.get("/api/v1/events", params={"device_id": dev_list})
    assert stored_status(expired[dev_list]) == "expired", \
        "GET /api/v1/events 的惰性过期没有落库（漏 conn.commit()）"
    assert stored_status(expired[dev_status]) == "pending", "列表接口不该动别的设备"
    ok("GET /api/v1/events 的惰性过期已落库（另开连接读到 expired，且不越界改别的设备）")

    # b) 板端轮询用的状态接口
    client.get("/api/v1/events/status",
               params={"device_id": dev_status, "request_id": expired[dev_status]})
    assert stored_status(expired[dev_status]) == "expired", \
        "GET /api/v1/events/status 的惰性过期没有落库"
    assert stored_status(expired[dev_health]) == "pending", "状态接口不该动别的设备"
    ok("GET /api/v1/events/status 的惰性过期已落库")

    # c) health（不带 device → 全库扫描，顺带证明这一步也提交了）
    client.get("/api/v1/health")
    assert stored_status(expired[dev_health]) == "expired", \
        "/api/v1/health 的惰性过期没有落库"
    ok("GET /api/v1/health 的惰性过期已落库")

    # 新增：device_id 白名单同样覆盖 /api/v1/events/trigger（事件表也按
    # device_id 过滤并在页面上显示，入口必须一致收紧）
    for bad_dev in ("<script>x</script>", "../up", "bad dev"):
        r = client.post("/api/v1/events/trigger",
                        json=trigger_body(rid(), device=bad_dev))
        assert r.status_code == 400 and r.json()["code"] == "INVALID", (bad_dev, r.text)
        assert "device_id" in r.json()["error"], r.text
    ok("events/trigger 的 device_id 白名单：脚本标签/路径穿越/空格 → 400")

    # 26) 计数口径：pending / total 不受 limit 截断（第 10 周整改 S4）
    #
    # 旧实现直接数「截断后的列表」：一条待处理事件只要被 limit 条更新的
    # 已终态事件挤出窗口，徽章就会显示绿色的「最近 8 条」，静默丢掉待处理项。
    # 这里用一台独立设备精确复现该场景（放在最后，不影响前面的总数断言）。
    dev_win = "esp32s3-eye-0002"
    r_pending = rid()
    client.post("/api/v1/events/trigger",
                json=trigger_body(r_pending, device=dev_win))
    for _ in range(9):
        r_done = rid()
        client.post("/api/v1/events/trigger",
                    json=trigger_body(r_done, device=dev_win))
        client.post("/api/v1/events/respond",
                    json={"request_id": r_done, "action": "cancel", "by": "device"})

    r = client.get("/api/v1/events", params={"device_id": dev_win, "limit": 8})
    data = r.json()
    assert data["count"] == 8, data["count"]
    assert data["total"] == 10, data["total"]
    assert data["pending"] == 1, data["pending"]
    listed = [e["request_id"] for e in data["events"]]
    assert r_pending not in listed, "前置条件不成立：待处理事件没被挤出窗口"
    ok("待处理事件被 8 条新事件挤出窗口后，pending 仍为 1（total=10，列表=8）")

    # active=1 时 total 是该过滤条件下的全量
    r = client.get("/api/v1/events",
                   params={"device_id": dev_win, "active": "1", "limit": 1})
    assert r.json()["total"] == 1 and r.json()["pending"] == 1, r.json()
    ok("active=1 时 total/pending 均为过滤后的全量（1）")

    # 无 device 过滤时同样是全库全量
    r = client.get("/api/v1/events", params={"limit": 1})
    assert r.json()["total"] >= 10 and r.json()["pending"] >= 1, r.json()
    ok("不带 device_id 时 total/pending 同样是全库全量")

    # 27) 两类事件隔离（第 9 周 UI 整改）：event 闭环 tab 只查 kind=alert，
    #     视觉主动询问走自己的 /vision/inquiries。两类共用 events 表与状态机，
    #     但列表/计数必须分开 —— 混排时「这条是按键还是视觉」只能靠按钮文案反推，
    #     两边的徽章数字也会互相污染。
    rid_vision = rid()
    _c = main._connect()
    try:
        _c.execute(
            "INSERT INTO events (request_id, device_id, source, kind, status,"
            " created_at, device_ts_ms, expires_at, ip, note, photo_id)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (rid_vision, dev_win, "vision", "vision_blocked", "pending",
             time.time(), None, time.time() + 300, None, "selftest", None))
        _c.commit()
    finally:
        _c.close()

    r = client.get("/api/v1/events",
                   params={"device_id": dev_win, "kind": "alert", "limit": 8})
    d = r.json()
    assert d["total"] == 10, d["total"]       # 视觉行不计入按键总数
    assert all(e["kind"] == "alert" for e in d["events"]), d["events"]
    ok("GET /events?kind=alert 只返回按键事件，total 也不含视觉询问")

    r = client.get("/api/v1/events", params={"device_id": dev_win, "limit": 50})
    assert r.json()["total"] == 11, r.json()["total"]
    ok("同一台设备的视觉询问仍是 events 行，只是被 kind 过滤挡在另一个列表外")

    r = client.get("/api/v1/vision/inquiries", params={"device_id": dev_win})
    d = r.json()
    assert d["total"] == 1 and d["pending"] == 1, d
    assert d["inquiries"][0]["request_id"] == rid_vision, d["inquiries"]
    ok("视觉询问只出现在 /vision/inquiries（独立队列，独立计数）")

    print("\n全部通过：%d 项断言" % N)


if __name__ == "__main__":
    main_run()
