"""Command line: `treadctl <command>`."""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import sys
import time
from pathlib import Path

from . import __version__, config, profiles
from .store import Store

BELT_COMMANDS = ("start", "stop", "pause", "toggle")


def _status() -> dict | None:
    try:
        return json.loads(config.status_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _daemon_alive(status: dict | None) -> bool:
    return bool(status) and time.time() - status.get("updated", 0) < 20


def _send(words: list[str]) -> int:
    status = _status()
    if not _daemon_alive(status):
        print("treadctl daemon is not running. Start it with: systemctl --user start treadctl", file=sys.stderr)
        return 1
    if not status.get("connected"):
        print("Treadmill is not connected. Switch it on and wait a few seconds.", file=sys.stderr)
        return 1
    path = config.commands_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(" ".join(words) + "\n")
    return 0


def _duration(seconds: int) -> str:
    hours, minutes = seconds // 3600, seconds % 3600 // 60
    return f"{hours} h {minutes} min" if hours else f"{minutes} min"


def _line(summary: dict) -> str:
    parts = [f"{summary['distance_m'] / 1000:.2f} km", _duration(summary["elapsed_s"])]
    if summary.get("steps"):
        parts.append(f"{summary['steps']} steps")
    if summary.get("kcal"):
        parts.append(f"{summary['kcal']} kcal")
    return ", ".join(parts)


# ---------- commands ----------

def cmd_daemon(args, cfg) -> int:
    from . import daemon
    daemon.run(cfg)
    return 0


def cmd_belt(args, cfg) -> int:
    return _send([args.command])


def cmd_speed(args, cfg) -> int:
    return _send(["speed", args.value])


def cmd_incline(args, cfg) -> int:
    return _send(["incline", args.value])


def cmd_status(args, cfg) -> int:
    status = _status()
    if args.json:
        print(json.dumps(status or {}, indent=1))
        return 0
    if not _daemon_alive(status):
        print("daemon: not running")
        return 1
    if not status.get("connected"):
        print("treadmill: not connected")
    else:
        device = status.get("device") or {}
        state = f"moving at {status['speed']:.1f} km/h" if status.get("moving") else "standing"
        if status.get("incline"):
            state += f", incline {status['incline']:.0f}%"
        print(f"treadmill: {device.get('name') or 'connected'} ({device.get('profile', 'generic')}), {state}")
        if status.get("session"):
            print("session:  " + _line(status["session"]))
    print(f"today:    {_line(status['today'])} in {status['today']['sessions']} session(s)")
    return 0


def cmd_today(args, cfg) -> int:
    day = args.date or dt.date.today().isoformat()
    dt.date.fromisoformat(day)
    summary = Store(cfg.sessions_csv, cfg.details_dir).day_summary(day)
    print(f"{day}: {_line(summary)} in {summary['sessions']} session(s)")
    return 0


def cmd_add(args, cfg) -> int:
    day = dt.date.fromisoformat(args.date) if args.date else dt.date.today()
    record = Store(cfg.sessions_csv, cfg.details_dir).add_manual(
        day, round(args.km * 1000), round((args.minutes or 0) * 60), args.steps, args.kcal)
    print(f"added manual session on {day}: {record['distance_m']} m")
    return 0


def cmd_scan(args, cfg) -> int:
    from . import daemon
    print(f"Scanning for {args.seconds:.0f} s. The treadmill must be on and not connected to a phone...")
    found = asyncio.run(daemon.discover(args.seconds))
    if not found:
        print("No treadmill found. If the daemon is running it may already hold the connection:\n"
              "  systemctl --user stop treadctl")
        return 1
    for item in found:
        ftms_mark = "FTMS" if item["ftms"] else "name match only"
        print(f"  {item['address']}  {item['name'] or '(no name)':<20} {item['rssi']} dBm  {ftms_mark}  profile: {item['profile']}")
    return 0


def cmd_setup(args, cfg) -> int:
    from . import daemon
    if args.address:
        path = config.save_device(args.address, args.name or "")
        print(f"Saved {args.address} to {path}")
        return 0
    print("Looking for treadmills (10 s). Switch yours on and close the vendor app...")
    found = asyncio.run(daemon.discover(10))
    if not found:
        print("No treadmill found. Is the daemon holding the connection? systemctl --user stop treadctl")
        return 1
    choice = found[0]
    if len(found) > 1:
        for number, item in enumerate(found, 1):
            print(f"  {number}. {item['name'] or '(no name)'}  {item['address']}  {item['rssi']} dBm")
        if not sys.stdin.isatty():
            print("Several treadmills found. Run again with --address <one of the above>.")
            return 1
        answer = input("Which one? [1] ").strip() or "1"
        choice = found[int(answer) - 1]
    path = config.save_device(choice["address"], choice["name"])
    print(f"Saved {choice['name'] or choice['address']} (profile: {choice['profile']}) to {path}")
    print("Restart the daemon to use it: systemctl --user restart treadctl")
    return 0


def cmd_profiles(args, cfg) -> int:
    if args.check:
        try:
            profile = profiles.load_file(Path(args.check), "user")
        except (profiles.ProfileError, OSError) as exc:
            print(f"invalid: {exc}", file=sys.stderr)
            return 1
        extras = []
        if profile.steps:
            extras.append("step counter")
        if profile.speed:
            extras.append(f"speed {profile.speed['min']:g}-{profile.speed['max']:g} km/h")
        if profile.incline:
            extras.append(f"incline {profile.incline['min']:g}-{profile.incline['max']:g}%")
        print(f"ok: {profile.name} - matches {', '.join(profile.names)}" + (f" - {', '.join(extras)}" if extras else ""))
        return 0
    loaded, errors = profiles.load_all()
    for profile in loaded:
        print(f"  {profile.id:<24} {profile.name:<28} {profile.source:<8} {', '.join(profile.names)}")
    print(f"  {'generic':<24} {'any other FTMS treadmill':<28} builtin")
    for error in errors:
        print(f"  ! {error}", file=sys.stderr)
    print(f"\nYour own profiles go in {config.config_dir() / 'profiles'}")
    return 1 if errors else 0


def cmd_diagnose(args, cfg) -> int:
    from bleak import BleakScanner

    from . import daemon, diagnose
    status = _status()
    if _daemon_alive(status) and status.get("connected"):
        print("The daemon is connected to the treadmill, and it accepts one connection at a time.\n"
              "Stop it first:  systemctl --user stop treadctl\n"
              "and start it again afterwards.", file=sys.stderr)
        return 1

    async def go():
        address = args.address or cfg.address
        if address:
            device = await BleakScanner.find_device_by_address(address, timeout=15)
            name = device.name if device else None
        else:
            found = await daemon.discover(10)
            device, name = (found[0]["device"], found[0]["name"]) if found else (None, None)
        if device is None:
            return None
        print(f"Connected to {name or device.address}. Recording for {args.seconds:.0f} s - "
              "walk on the treadmill now if you can, it makes the recording far more useful.")
        return await diagnose.collect(device, name, args.seconds)

    report = asyncio.run(go())
    if report is None:
        print("Treadmill not found. Switch it on and close the vendor app.", file=sys.stderr)
        return 1
    output = Path(args.output) if args.output else Path.cwd() / f"treadctl-diagnose-{dt.date.today()}.json"
    diagnose.write(report, output)
    print(diagnose.summary(report))
    print(f"\nFull report: {output}\nThe Bluetooth address in it is masked; the file is safe to attach to an issue.")
    return 0


def cmd_waybar(args, cfg) -> int:
    """One JSON line for a Waybar custom module."""
    status = _status()
    if not _daemon_alive(status):
        print(json.dumps({"text": "", "class": "offline"}))
        return 0
    today = status["today"]
    text = f"{today['distance_m'] / 1000:.2f} km" if today["distance_m"] else ""
    if status.get("moving"):
        text = f"{status['speed']:.1f} km/h  {text}"
    tooltip = f"Today: {_line(today)}"
    print(json.dumps({"text": text, "tooltip": tooltip,
                      "class": "moving" if status.get("moving") else "idle" if status.get("connected") else "offline"}))
    return 0


def cmd_config(args, cfg) -> int:
    path = config.config_path()
    if args.init:
        if path.exists():
            print(f"{path} already exists; not overwriting")
            return 1
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(config.EXAMPLE, encoding="utf-8")
        print(f"wrote {path}")
        return 0
    print(f"config:   {path}{'' if path.exists() else '  (not created yet; treadctl config --init)'}")
    print(f"profiles: {config.config_dir() / 'profiles'}")
    print(f"data:     {cfg.data_dir}")
    print(f"state:    {config.state_dir()}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="treadctl",
                                     description="Control and log a Bluetooth FTMS treadmill without the vendor app.")
    parser.add_argument("--version", action="version", version=f"treadctl {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    sub.add_parser("daemon", help="run the background service").set_defaults(func=cmd_daemon)
    for name, text in (("start", "start or resume the belt"), ("stop", "stop the belt"),
                       ("pause", "pause the belt"), ("toggle", "stop if moving, start otherwise")):
        sub.add_parser(name, help=text).set_defaults(func=cmd_belt)

    p = sub.add_parser("speed", help="set speed in km/h, or + / - for one step")
    p.add_argument("value")
    p.set_defaults(func=cmd_speed)
    p = sub.add_parser("incline", help="set incline in percent, or + / - for one step")
    p.add_argument("value")
    p.set_defaults(func=cmd_incline)

    p = sub.add_parser("status", help="what the treadmill is doing right now")
    p.add_argument("--json", action="store_true", help="print the raw status the bar widget reads")
    p.set_defaults(func=cmd_status)
    p = sub.add_parser("today", help="totals for today, or for a given date")
    p.add_argument("date", nargs="?", help="YYYY-MM-DD")
    p.set_defaults(func=cmd_today)

    p = sub.add_parser("add", help="log a walk recorded elsewhere, e.g. with the vendor app")
    p.add_argument("--km", type=float, required=True)
    p.add_argument("--minutes", type=float)
    p.add_argument("--steps", type=int)
    p.add_argument("--kcal", type=int)
    p.add_argument("--date", help="YYYY-MM-DD, default today")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("scan", help="list treadmills in Bluetooth range")
    p.add_argument("--seconds", type=float, default=10)
    p.set_defaults(func=cmd_scan)
    p = sub.add_parser("setup", help="find your treadmill and remember it")
    p.add_argument("--address", help="skip the scan and store this Bluetooth address")
    p.add_argument("--name", help="name to store with --address")
    p.set_defaults(func=cmd_setup)

    p = sub.add_parser("profiles", help="list treadmill profiles, or validate one")
    p.add_argument("--check", metavar="FILE", help="validate a profile file")
    p.set_defaults(func=cmd_profiles)
    p = sub.add_parser("diagnose", help="record what your treadmill reports, for bug reports and new profiles")
    p.add_argument("--seconds", type=float, default=30)
    p.add_argument("--address")
    p.add_argument("--output", metavar="FILE")
    p.set_defaults(func=cmd_diagnose)

    sub.add_parser("waybar", help="status as one JSON line for a Waybar custom module").set_defaults(func=cmd_waybar)
    p = sub.add_parser("config", help="show where settings and data live")
    p.add_argument("--init", action="store_true", help="write a commented example config")
    p.set_defaults(func=cmd_config)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0
    try:
        cfg = config.load()
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    try:
        return args.func(args, cfg)
    except KeyboardInterrupt:
        return 130
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
