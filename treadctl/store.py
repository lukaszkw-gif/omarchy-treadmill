"""Session log on disk: sessions.csv plus one per-second detail file per session."""
from __future__ import annotations

import csv
import datetime as dt
import os
from pathlib import Path

SESSION_FIELDS = ["start", "end", "duration_s", "distance_m", "kcal", "steps",
                  "avg_kmh", "max_kmh", "incline", "source"]
DETAIL_FIELDS = ["time", "speed_kmh", "distance_m", "elapsed_s", "kcal", "heart_rate",
                 "steps", "incline", "raw"]
SUMMED = ("duration_s", "distance_m", "kcal", "steps")


def _number(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _cell(value):
    return "" if value is None else value


class DetailWriter:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(path, "w", newline="", encoding="utf-8")
        self._writer = csv.writer(self._fh)
        self._writer.writerow(DETAIL_FIELDS)

    def write(self, ts: float, values: dict, sample: dict) -> None:
        raw = sample.get("raw", b"")
        self._writer.writerow([
            dt.datetime.fromtimestamp(ts).isoformat(timespec="seconds"),
            sample.get("speed") or 0, values["distance_m"], values["elapsed_s"],
            _cell(values["kcal"]), _cell(sample.get("heart_rate")), _cell(values["steps"]),
            _cell(sample.get("incline")), raw.hex() if isinstance(raw, (bytes, bytearray)) else raw,
        ])
        self._fh.flush()

    def close(self, keep: bool) -> None:
        self._fh.close()
        if not keep:
            self.path.unlink(missing_ok=True)


class Store:
    def __init__(self, sessions_csv: Path, details_dir: Path):
        self.sessions_csv = sessions_csv
        self.details_dir = details_dir
        self._cache = {"mtime": None, "rows": []}

    # -- writing --

    def detail_writer(self, start: dt.datetime) -> DetailWriter:
        return DetailWriter(self.details_dir / (start.strftime("%Y-%m-%d_%H%M%S") + ".csv"))

    def append(self, record: dict) -> None:
        self.sessions_csv.parent.mkdir(parents=True, exist_ok=True)
        self._upgrade_header()
        new = not self.sessions_csv.exists()
        with open(self.sessions_csv, "a", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=SESSION_FIELDS, extrasaction="ignore")
            if new:
                writer.writeheader()
            writer.writerow({key: _cell(record.get(key)) for key in SESSION_FIELDS})

    def add_manual(self, day: dt.date, distance_m: int, duration_s: int = 0,
                   steps: int | None = None, kcal: int | None = None) -> dict:
        """A walk that treadctl did not record itself, e.g. done with the vendor app."""
        stamp = dt.datetime.combine(day, dt.time()).isoformat(timespec="seconds")
        record = {"start": stamp, "end": stamp, "duration_s": duration_s, "distance_m": distance_m,
                  "kcal": kcal, "steps": steps, "source": "manual",
                  "avg_kmh": round(distance_m / duration_s * 3.6, 2) if duration_s else None}
        self.append(record)
        return record

    def _upgrade_header(self) -> None:
        """Rewrite a file written by an older version that had fewer columns."""
        if not self.sessions_csv.exists():
            return
        with open(self.sessions_csv, newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            if reader.fieldnames == SESSION_FIELDS:
                return
            rows = list(reader)
        tmp = self.sessions_csv.with_suffix(".tmp")
        with open(tmp, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=SESSION_FIELDS, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow({key: row.get(key) or "" for key in SESSION_FIELDS})
        os.replace(tmp, self.sessions_csv)

    # -- reading --

    def sessions(self) -> list[dict]:
        if not self.sessions_csv.exists():
            return []
        mtime = self.sessions_csv.stat().st_mtime_ns
        if mtime != self._cache["mtime"]:
            with open(self.sessions_csv, newline="", encoding="utf-8") as fh:
                rows = [row for row in csv.DictReader(fh) if row.get("start")]
            self._cache = {"mtime": mtime, "rows": rows}
        return self._cache["rows"]

    def day_summary(self, day: str, current: dict | None = None) -> dict:
        """Totals for one day (YYYY-MM-DD), optionally including the session in progress."""
        total = {"elapsed_s": 0, "distance_m": 0, "kcal": 0, "steps": 0, "sessions": 0}
        for row in self.sessions():
            if row["start"].startswith(day):
                total["sessions"] += 1
                total["elapsed_s"] += int(_number(row.get("duration_s")))
                for key in ("distance_m", "kcal", "steps"):
                    total[key] += int(_number(row.get(key)))
        if current:
            total["sessions"] += 1
            for key in ("elapsed_s", "distance_m", "kcal", "steps"):
                total[key] += int(current.get(key) or 0)
        return total

    def week(self, today: dt.date, current: dict | None = None) -> list[dict]:
        """The last seven days, oldest first, today last."""
        days = {(today - dt.timedelta(days=offset)).isoformat():
                {"distance_m": 0, "kcal": 0, "steps": 0, "elapsed_s": 0} for offset in range(6, -1, -1)}
        for row in self.sessions():
            bucket = days.get(row["start"][:10])
            if bucket is not None:
                bucket["elapsed_s"] += int(_number(row.get("duration_s")))
                for key in ("distance_m", "kcal", "steps"):
                    bucket[key] += int(_number(row.get(key)))
        if current:
            bucket = days[today.isoformat()]
            for key in bucket:
                bucket[key] += int(current.get(key) or 0)
        return [{"day": day, **values} for day, values in days.items()]

    def recent(self, count: int = 6) -> list[dict]:
        """The latest sessions, newest first."""
        out = []
        for row in self.sessions()[-count:][::-1]:
            out.append({"start": row["start"][:19], "distance_m": int(_number(row.get("distance_m"))),
                        "elapsed_s": int(_number(row.get("duration_s"))), "kcal": int(_number(row.get("kcal"))),
                        "steps": int(_number(row.get("steps"))),
                        "source": "manual" if row.get("source") == "manual" else "treadmill"})
        return out
