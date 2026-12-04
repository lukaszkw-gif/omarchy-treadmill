#!/usr/bin/env python3
"""Turn a recording into a test fixture.

    python tests/make_fixture.py treadctl-diagnose-2026-01-01.json acme-pad-walk
    python tests/make_fixture.py ~/treadmill/details/2026-01-01_180000.csv acme-pad-walk

Reads a `treadctl diagnose` report or a per-second detail file and writes
tests/fixtures/<name>.jsonl. Timestamps become seconds from the first packet,
so the fixture says nothing about when you walked.
"""
import csv
import datetime as dt
import json
import sys
from pathlib import Path


def packets(source: Path):
    if source.suffix == ".json":
        for packet in json.loads(source.read_text())["packets"]:
            yield packet["t"], packet["raw"]
        return
    with open(source, newline="") as fh:
        first = None
        for row in csv.DictReader(fh):
            if not row.get("raw"):
                continue
            stamp = dt.datetime.fromisoformat(row["time"])
            first = first or stamp
            yield int((stamp - first).total_seconds()), row["raw"]


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    source, name = Path(sys.argv[1]).expanduser(), sys.argv[2]
    target = Path(__file__).parent / "fixtures" / f"{name}.jsonl"
    lines = [json.dumps({"t": t, "raw": raw}, separators=(",", ":")) for t, raw in packets(source)]
    if not lines:
        print("no raw packets found in", source)
        return 1
    target.write_text("\n".join(lines) + "\n")
    print(f"wrote {len(lines)} packets to {target}")
    print(f"now describe what the treadmill showed in {target.with_suffix('').name}.expected.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
