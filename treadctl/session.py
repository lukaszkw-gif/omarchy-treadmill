"""Turning a stream of treadmill samples into sessions. Pure logic, no I/O.

The tracker is fed one sample per notification and decides when a session
starts and ends. It copes with machines that differ in what they report:

* counters (time, distance) that reset on stop, or that keep their value
  until the next start;
* machines that report no elapsed time or no distance at all, in which case
  the tracker integrates them from speed;
* a reconnect in the middle of a walk, where the machine's counters carry on
  and must not be counted twice.
"""
from __future__ import annotations

import datetime as dt
from collections import Counter

COUNTERS = ("elapsed_s", "distance_m", "kcal", "steps")
MAX_GAP_S = 5.0                 # longer silences are not counted as walking time
CONTINUATION_MAX_AGE_S = 12 * 3600
STOP_GRACE_S = 15.0             # how long a belt may keep rolling after a stop request


class Session:
    def __init__(self, ts: float, base: dict):
        self.start = dt.datetime.fromtimestamp(ts).replace(microsecond=0)
        self.base = base                          # device counters already accounted for
        self.device: dict = {}                    # latest raw device counters
        self.values = {"elapsed_s": 0, "distance_m": 0, "kcal": None, "steps": None}
        self.own_moving_s = 0.0
        self.own_distance_m = 0.0
        self.max_speed = 0.0
        self.incline_seconds: Counter = Counter()
        self.last_moving_ts = ts
        self._prev_ts: float | None = None
        self._prev_speed = 0.0

    def add(self, ts: float, speed: float, device: dict, incline: float | None) -> None:
        if self._prev_ts is not None:
            gap = ts - self._prev_ts
            if gap <= 0 or gap > MAX_GAP_S:
                gap = 1.0
            if self._prev_speed > 0:
                self.own_moving_s += gap
                self.own_distance_m += self._prev_speed / 3.6 * gap
        self._prev_ts, self._prev_speed = ts, speed
        if speed > 0:
            self.last_moving_ts = ts
            self.max_speed = max(self.max_speed, speed)
            if incline is not None:
                self.incline_seconds[round(incline, 1)] += 1
        self.device = {key: device.get(key) for key in COUNTERS}

        def relative(key):
            value = device.get(key)
            if value is None:
                return None
            return max(0, value - (self.base.get(key) or 0))

        elapsed, distance = relative("elapsed_s"), relative("distance_m")
        self.values = {
            "elapsed_s": elapsed if elapsed is not None else round(self.own_moving_s),
            "distance_m": distance if distance is not None else round(self.own_distance_m),
            "kcal": relative("kcal"),
            "steps": relative("steps"),
        }

    def dominant_incline(self) -> float | None:
        """The incline walked at for the longest time."""
        if not self.incline_seconds:
            return None
        return max(self.incline_seconds.items(), key=lambda item: (item[1], item[0]))[0]

    def record(self) -> dict:
        elapsed, distance = self.values["elapsed_s"], self.values["distance_m"]
        end = dt.datetime.fromtimestamp(self.last_moving_ts).replace(microsecond=0)
        return {
            "start": self.start.isoformat(timespec="seconds"),
            "end": max(end, self.start).isoformat(timespec="seconds"),
            "duration_s": elapsed,
            "distance_m": distance,
            "kcal": self.values["kcal"],
            "steps": self.values["steps"],
            "avg_kmh": round(distance / elapsed * 3.6, 2) if elapsed else 0,
            "max_kmh": self.max_speed,
            "incline": self.dominant_incline(),
            "source": "treadmill",
        }


class Tracker:
    """Feed it samples; it calls the sink when a session starts, grows and ends.

    The sink needs three methods: ``on_start(session)``,
    ``on_sample(session, ts, sample)`` and ``on_end(session, record, keep, reason)``.
    """

    def __init__(self, sink, idle_end_s: int = 300, min_distance_m: int = 20, last_end: dict | None = None):
        self.sink = sink
        self.idle_end_s = idle_end_s
        self.min_distance_m = min_distance_m
        self.session: Session | None = None
        self.last_end = last_end        # {"ts", "elapsed_s", "distance_m", ...} of the previous session
        self._idle_since: float | None = None
        self._stop_pending = False
        self._stop_ts = 0.0
        self._last_ts = 0.0

    # -- events from the machine --

    def feed(self, ts: float, sample: dict) -> None:
        self._last_ts = ts
        speed = sample.get("speed") or 0.0
        device = {key: sample.get(key) for key in COUNTERS}

        if self.session and self._counters_went_back(device):
            self._end("reset")                   # the machine zeroed its counters: that walk is over

        if not self.session and speed > 0:
            self._start(ts, device)

        if not self.session:
            return
        self.session.add(ts, speed, device, sample.get("incline"))
        self.sink.on_sample(self.session, ts, sample)

        if speed > 0:
            self._idle_since = None
            # A stop request stays pending while the belt slows down; a belt that is
            # still moving well after it means the walk was resumed.
            if self._stop_pending and ts - self._stop_ts > STOP_GRACE_S:
                self._stop_pending = False
            return
        self._idle_since = self._idle_since or ts
        if self._stop_pending:
            self._end("stopped")
        elif ts - self._idle_since > self.idle_end_s:
            self._end("idle")

    def machine_event(self, event: str) -> None:
        """A Fitness Machine Status event: 'stopped', 'safety_stop', 'reset', ..."""
        if not self.session:
            return
        if event == "reset":
            self._end("reset")
        elif event in ("stopped", "safety_stop"):
            self._stop_pending = True            # close as soon as the belt reports zero speed
            self._stop_ts = self._last_ts
        elif event == "started":
            self._stop_pending = False

    def close(self) -> None:
        """Connection lost or daemon shutting down."""
        if self.session:
            self._end("disconnect")

    # -- internals --

    def _counters_went_back(self, device: dict) -> bool:
        previous = self.session.device
        for key in ("elapsed_s", "distance_m"):
            if device.get(key) is not None and previous.get(key) is not None and device[key] < previous[key]:
                return True
        return False

    def _continues_previous(self, ts: float, device: dict) -> bool:
        """True when the machine's counters carry on from the session we already saved."""
        last = self.last_end
        if not last or ts - last.get("ts", 0) > CONTINUATION_MAX_AGE_S:
            return False
        compared = False
        for key in ("elapsed_s", "distance_m"):
            if device.get(key) is None or last.get(key) is None:
                continue
            if device[key] < last[key]:
                return False
            compared = True
        return compared

    def _start(self, ts: float, device: dict) -> None:
        base = {key: 0 for key in COUNTERS}
        if self._continues_previous(ts, device):
            base = {key: self.last_end.get(key) or 0 for key in COUNTERS}
        self.session = Session(ts, base)
        self._idle_since = None
        self._stop_pending = False
        self.sink.on_start(self.session)

    def _end(self, reason: str) -> None:
        session, self.session = self.session, None
        self._idle_since = None
        self._stop_pending = False
        record = session.record()
        self.last_end = {"ts": session.last_moving_ts, **session.device}
        keep = record["distance_m"] >= self.min_distance_m
        self.sink.on_end(session, record, keep, reason)
