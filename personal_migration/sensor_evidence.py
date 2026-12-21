# -*- coding: utf-8 -*-
"""可迁移的传感器证据判定模块（第 17 周个人项目迁移）。

从 `server/main.py` 抽出四组与框架无关的口径，**纯标准库**（不依赖 FastAPI /
SQLite / torch），可直接拷到其它项目里用：

  1. 五态判据         ← `_source_state`（never / failed / no_fix / ok / stale）
  2. 原观测时间口径    ← `_observation_clock`（可信板端时刻按原观测时间，否则按接收时刻）
  3. 补传 / 迟到标记   ← `_backfill_meta`（backfill_s / backfilled / late_for_task）
  4. msg_id 幂等       ← `_parse_msg_id` + `(device_id, msg_id)` 去重（内存账本实现）

时间单位：`ts_ms` 为 epoch 毫秒；`received_at` / `now` / 各 `*_at` 为 epoch 秒。
"""

import re

EPOCH_SANE_MS = 1_600_000_000_000   # 2020-09-13；低于它视为板端时钟未同步
CLOCK_SKEW_TOL_S = 5.0              # 允许板端时钟超前服务端的最大秒数
BACKFILL_FLAG_S = 15.0              # 原观测时间与接收时间相差超过它才算「补传」
LIVE_TIMEOUT_S = 5.0                # 实时画面无新帧超过该秒数即视为陈旧

MSG_ID_RULE = "expect 6-64 chars of [A-Za-z0-9_-]"
MSG_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,64}$")

SOURCE_STATES = ("never", "failed", "no_fix", "ok", "stale")
SOURCE_STATE_CN = {
    "never": "未尝试",
    "failed": "失败",
    "no_fix": "无解",
    "ok": "成功",
    "stale": "陈旧",
}
SOURCE_ORDER = ("imu", "camera", "live", "voice", "network", "clock", "position")
SOURCE_SPECS = {
    "imu": {"cn": "惯性数据", "stale_after_s": 90.0},
    "camera": {"cn": "环境照片", "stale_after_s": 86400.0},
    "live": {"cn": "实时画面", "stale_after_s": LIVE_TIMEOUT_S},
    "voice": {"cn": "语音留言", "stale_after_s": 86400.0},
    "network": {"cn": "网络连接", "stale_after_s": 180.0},
    "clock": {"cn": "时钟同步", "stale_after_s": 180.0},
    "position": {"cn": "位置", "stale_after_s": 300.0, "no_fix_hold_s": 300.0},
}
OBS_OUTCOMES = ("ok", "fail", "no_fix")


def observation_clock(ts_ms, received_at,
                      clock_skew_tol_s=CLOCK_SKEW_TOL_S,
                      epoch_sane_ms=EPOCH_SANE_MS):
    """一条证据的 (观测时刻, 时间依据)：'device' 用原观测时刻 / 'server' 用接收时刻。

    与 server/main.py `_observation_clock` 同口径：
      * ts_ms 为空/不可解析，或低于 EPOCH_SANE_MS（板端未对时），或超前接收时刻
        超过容忍秒数 → 回退接收时刻，依据 'server'；
      * 否则取 min(ts_ms/1000, received_at)，依据 'device'。
    """
    recv = float(received_at) if received_at is not None else None
    if ts_ms is None or recv is None:
        return recv, "server"
    try:
        ts = float(ts_ms)
    except (TypeError, ValueError):
        return recv, "server"
    t = ts / 1000.0
    if ts < epoch_sane_ms or t > recv + clock_skew_tol_s:
        return recv, "server"
    return min(t, recv), "device"


def backfill_meta(ts_ms, received_at, late_for_task=False,
                  backfill_flag_s=BACKFILL_FLAG_S,
                  clock_skew_tol_s=CLOCK_SKEW_TOL_S,
                  epoch_sane_ms=EPOCH_SANE_MS):
    """补传元数据：原观测时间 / 时间依据 / 接收时间 / 补传延迟 / 是否补传 / 是否迟到。

    backfill_s 只在 time_basis == 'device' 时给出（未对时不计延迟）；
    延迟严格大于 backfill_flag_s 才标 backfilled。
    """
    origin_at, basis = observation_clock(
        ts_ms, received_at,
        clock_skew_tol_s=clock_skew_tol_s, epoch_sane_ms=epoch_sane_ms)
    recv = float(received_at) if received_at is not None else None
    delay = None
    if basis == "device" and origin_at is not None and recv is not None:
        delay = round(max(0.0, recv - origin_at), 1)
    return {
        "origin_at": origin_at,
        "time_basis": basis,
        "time_basis_cn": ("按原观测时间" if basis == "device" else "按服务端接收时刻"),
        "received_at": recv,
        "backfill_s": delay,
        "backfilled": bool(delay is not None and delay > backfill_flag_s),
        "late_for_task": bool(late_for_task),
    }


def parse_msg_id(raw):
    """校验可选幂等键 msg_id：返回 (ok, value|error)。空/缺省 = None（不启用去重）。"""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return True, None
    if not isinstance(raw, str):
        return False, "invalid 'msg_id' (%s)" % MSG_ID_RULE
    value = raw.strip()
    if not MSG_ID_RE.match(value):
        return False, "invalid 'msg_id' (%s)" % MSG_ID_RULE
    return True, value


def source_state(last_ok_at, last_fail_at, stale_after_s, now,
                 last_no_fix_at=None, no_fix_hold_s=None):
    """五态判据的唯一实现（互斥，顺序写死）：

      无任何证据                                      → never
      最近一次尝试是失败（fail 不早于 ok / no_fix）     → failed
      no_fix 晚于最近成功且仍在保鲜期内                 → no_fix
      从未成功过（但有尝试）                            → stale
      距最近成功 > stale_after_s                       → stale
      其余                                             → ok

    细节：失败与成功/no_fix 同一时刻判失败（>=）；no_fix 超过保鲜期降级 stale。
    """
    if last_ok_at is None and last_fail_at is None and last_no_fix_at is None:
        return "never"
    if (last_fail_at is not None
            and (last_ok_at is None or last_fail_at >= last_ok_at)
            and (last_no_fix_at is None or last_fail_at >= last_no_fix_at)):
        return "failed"
    if (last_no_fix_at is not None
            and no_fix_hold_s is not None
            and (last_ok_at is None or last_no_fix_at >= last_ok_at)
            and (now - last_no_fix_at) <= no_fix_hold_s):
        return "no_fix"
    if last_ok_at is None:
        return "stale"
    if (now - last_ok_at) > stale_after_s:
        return "stale"
    return "ok"


class SourceHistory(object):
    """按「原观测时间」累计一个设备的各源最近证据，并给出五态。

    乱序到达时：只有观测时刻更新的证据才覆盖同类旧值（last_ok / last_fail /
    last_no_fix 各自单调取较晚者）；因此后到的旧失败不会翻掉已更新的成功。
    """

    def __init__(self, device_id=None, specs=None,
                 clock_skew_tol_s=CLOCK_SKEW_TOL_S,
                 epoch_sane_ms=EPOCH_SANE_MS):
        self.device_id = device_id
        self._specs = specs or SOURCE_SPECS
        self._clock_kw = dict(clock_skew_tol_s=clock_skew_tol_s,
                              epoch_sane_ms=epoch_sane_ms)
        self._last = {}

    def add(self, source, outcome, ts_ms=None, received_at=None):
        """记录一条源级证据（outcome: ok / fail / no_fix），返回观测时刻与依据。"""
        if outcome not in OBS_OUTCOMES:
            raise ValueError("outcome must be one of %s, got %r" % (OBS_OUTCOMES, outcome))
        t, basis = observation_clock(ts_ms, received_at, **self._clock_kw)
        if t is None:
            raise ValueError("received_at is required to place evidence on the timeline")
        rec = self._last.setdefault(source, {})
        prev = rec.get(outcome)
        if prev is None or t > prev:
            rec[outcome] = t
        return {"source": source, "outcome": outcome,
                "observation_time": t, "time_basis": basis}

    def state(self, source, now):
        spec = self._specs.get(source)
        if spec is None:
            raise KeyError("unknown source: %r" % (source,))
        rec = self._last.get(source, {})
        stale_after = float(spec["stale_after_s"])
        hold = spec.get("no_fix_hold_s") or stale_after
        st = source_state(rec.get("ok"), rec.get("fail"), stale_after, now,
                          last_no_fix_at=rec.get("no_fix"), no_fix_hold_s=hold)
        ok_at = rec.get("ok")
        return {
            "source": source,
            "state": st,
            "state_cn": SOURCE_STATE_CN[st],
            "last_ok_at": ok_at,
            "last_fail_at": rec.get("fail"),
            "last_no_fix_at": rec.get("no_fix"),
            "age_s": (round(now - ok_at, 1) if ok_at is not None else None),
        }

    def states(self, now, sources=None):
        return {s: self.state(s, now) for s in (sources or SOURCE_ORDER)}


class MessageLedger(object):
    """msg_id 幂等账本（内存版）：等价服务端 (device_id, msg_id) 唯一索引。

    * msg_id 缺省/空：不去重，每次都是新记录；
    * 同 device_id 同 msg_id 重放：返回首次记录，duplicate=True / idempotent=True；
    * 不同设备可用同一个 msg_id（跨设备隔离）；
    * msg_id 非法：rejected（accepted=False, error=...），不落记录。
    """

    def __init__(self, backfill_flag_s=BACKFILL_FLAG_S,
                 clock_skew_tol_s=CLOCK_SKEW_TOL_S,
                 epoch_sane_ms=EPOCH_SANE_MS):
        self._by_key = {}
        self._n = 0
        self._kw = dict(backfill_flag_s=backfill_flag_s,
                        clock_skew_tol_s=clock_skew_tol_s,
                        epoch_sane_ms=epoch_sane_ms)

    def accept(self, device_id, msg_id, payload, received_at,
               ts_ms=None, late_for_task=False):
        ok, value = parse_msg_id(msg_id)
        if not ok:
            return {"accepted": False, "duplicate": False, "idempotent": False,
                    "error": value}
        key = (device_id, value) if value is not None else None
        if key is not None and key in self._by_key:
            rec = self._by_key[key]
            return {"accepted": True, "duplicate": True, "idempotent": True,
                    "record": rec}
        meta = backfill_meta(ts_ms, received_at, late_for_task=late_for_task,
                             **self._kw)
        self._n += 1
        rec = {
            "id": self._n,
            "device_id": device_id,
            "msg_id": value,
            "payload": payload,
            "received_at": float(received_at) if received_at is not None else None,
            "late_for_task": bool(late_for_task),
            "backfill": meta,
        }
        if key is not None:
            self._by_key[key] = rec
        return {"accepted": True, "duplicate": False, "idempotent": False,
                "record": rec}

    def __len__(self):
        return self._n
