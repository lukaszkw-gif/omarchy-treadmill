# Recorded treadmill data

Each `.jsonl` file is one walk: one line per notification, `t` in seconds
from the first packet and `raw` the Treadmill Data packet in hex. The tests
replay these through the same code the daemon runs.

| File | Treadmill | What happens in it |
|---|---|---|
| `urevo-urtm024-walk.jsonl` | UREVO URTM024 | About 12 minutes, 760 m, 1049 steps, incline raised from 6% to 8%, then stop. |
| `urevo-urtm024-short-walk.jsonl` | UREVO URTM024 | Byte-exact. 47 seconds, 20 m, 18 steps: start at 1 km/h, up to 2 km/h, incline to 1%, stop. |

`urevo-urtm024-walk.jsonl` was rebuilt from a per-second log written before
treadctl stored raw packets. Speed, distance, time, calories, incline and the
vendor's trailing bytes are the real values, framed the way the machine
frames them (flags `0x259c`, 26 bytes). Elevation gain was not logged and is
zero. Recordings made with `treadctl diagnose`, or taken from the `raw`
column of a detail file, are byte-exact.

To add a recording for your treadmill, see `CONTRIBUTING.md`.
