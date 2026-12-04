# Treadmill for Omarchy

Control and log a Bluetooth treadmill or walking pad from your desktop,
without the vendor's phone app.

- **Bar widget for Omarchy.** A small walker that moves when you do, with
  today's distance, time and steps. Scroll on it to change speed. Click for
  start, pause, stop, speed and incline, the last seven days and recent walks.
- **`treadctl` daemon and command line.** Keeps the Bluetooth link, saves
  every walk to plain CSV files, and takes commands such as
  `treadctl speed 3.5`. Works on any Linux desktop; Omarchy is only needed
  for the widget.
- **Standard protocol.** It speaks FTMS, the Bluetooth Fitness Machine
  Service, so it is not tied to one brand. Model-specific extras, like a step
  counter, live in small profile files that anyone can add.

## Safety

This software starts and stops a moving belt and changes its speed remotely.

- Use the treadmill's own safety key or stop button as your real stop. Do not
  rely on a desktop widget in an emergency.
- Never start the belt unless you can see that nobody is on or near it.
- On some treadmills, including the UREVO URTM024, the belt stops when the
  Bluetooth link drops. Do not restart the service or the computer while
  someone is walking.
- It comes with no warranty. See the licence.

## What you need

- Linux with BlueZ and Python 3.11 or newer.
- A treadmill that exposes the Bluetooth Fitness Machine Service (FTMS).
  `treadctl scan` tells you whether yours does.
- For the bar widget: [Omarchy](https://omarchy.org/).

## Supported treadmills

| Treadmill | Speed, distance, time | Incline | Steps | Remote control | Status |
|---|---|---|---|---|---|
| UREVO SpaceWalk 3S (Bluetooth name URTM024) | yes | yes | yes | yes | Tested on real hardware |
| Any other FTMS treadmill | yes | if the machine has it | needs a profile | if the machine allows it | Should work, untested |

Treadmills with a proprietary protocol and no FTMS are out of scope. For a
KingSmith WalkingPad on Omarchy, use
[msegoviadev/omarchy-walkingpad](https://github.com/msegoviadev/omarchy-walkingpad)
or
[shllg/omarchy-walkingpad-control](https://github.com/shllg/omarchy-walkingpad-control).
For everything else, look at
[qdomyos-zwift](https://github.com/cagnulein/qdomyos-zwift).

Own a SpaceWalk 3S and want heart rate from a chest strap, Apple Health sync
or a KDE Plasma widget? [ncr/omarchy-spacewalk](https://github.com/ncr/omarchy-spacewalk)
is built for exactly that treadmill.

If your treadmill works, or almost works, please say so. See
[CONTRIBUTING.md](CONTRIBUTING.md).

## Install

### Omarchy

```bash
omarchy plugin add https://github.com/lukaszkw-gif/omarchy-treadmill.git --enable
```

```bash
~/.config/omarchy/plugins/lukaszkw.treadmill/install.sh
```

The first command adds the bar widget. The second sets up the daemon: a
private Python environment, the `treadctl` command in `~/.local/bin`, and a
user service that starts with your session.

### Any other desktop

```bash
git clone https://github.com/lukaszkw-gif/omarchy-treadmill.git ~/.local/share/treadctl/src
```

```bash
~/.local/share/treadctl/src/install.sh
```

For Waybar, add a custom module:

```json
"custom/treadmill": {
  "exec": "treadctl waybar",
  "return-type": "json",
  "interval": 2,
  "on-click": "treadctl toggle",
  "on-scroll-up": "treadctl speed +",
  "on-scroll-down": "treadctl speed -"
}
```

## First run

1. Switch the treadmill on.
2. Close the vendor's app on your phone. A treadmill accepts one Bluetooth
   connection at a time.
3. Run `treadctl status`.

With one FTMS treadmill in range, treadctl finds it by itself. With several,
run `treadctl setup` once and pick yours.

## Commands

| Command | What it does |
|---|---|
| `treadctl start`, `stop`, `pause`, `toggle` | Belt control |
| `treadctl speed 3.5` | Set speed in km/h |
| `treadctl speed +`, `treadctl speed -` | One step faster or slower |
| `treadctl incline 4`, `incline +`, `incline -` | Set or nudge incline in percent |
| `treadctl status` | What the treadmill is doing now, and today's totals |
| `treadctl today [YYYY-MM-DD]` | Totals for a day |
| `treadctl add --km 2.5 --minutes 50 --steps 3700` | Log a walk recorded elsewhere |
| `treadctl scan` | List treadmills in range |
| `treadctl setup` | Choose and remember your treadmill |
| `treadctl profiles` | List treadmill profiles |
| `treadctl diagnose` | Record what your treadmill reports, for bug reports and new profiles |
| `treadctl config` | Show where settings and data live |

Requested values are snapped to what the treadmill supports. Ask for
9 km/h on a 6 km/h walking pad and it gets 6.

### How it deals with a real treadmill

Treadmills are slow and a little stubborn. treadctl works around that rather
than pretending otherwise:

- **A start takes seconds.** The machine counts down before the belt moves.
  The panel shows `STARTING · 4 S` meanwhile, so the button does not look dead.
- **Speed sent too early is lost.** Some treadmills silently drop a speed or
  incline sent while the belt spins up. treadctl keeps sending the value until
  the machine's own reading shows it, speed first, then incline.
- **A standing belt takes no settings.** A speed or incline you choose while
  the belt stands is not sent. It is kept, shown on the sliders, and applied
  right after the next start. A speed command is never what sets a belt moving.
- **Stepping off pauses the belt.** Many pads pause when nobody is on them and
  resume at their minimum speed. With `restore_after_start` on, treadctl puts
  your speed and incline back when you step on again.

## Your data

Walks are plain CSV, yours to read with anything.

- `sessions.csv` has one line per walk: start, end, duration, distance,
  calories, steps, average and top speed, the incline you spent the most time
  at, and whether the treadmill or you logged it.
- `details/` has one file per walk with a line per second, including the raw
  Bluetooth packet, so a walk can be decoded again if a profile improves.

By default they live in `~/.local/share/treadctl/data`. Walks shorter than
20 metres are treated as accidental starts and dropped. A walk ends when you
stop the belt, or after five minutes of standing still.

### Analyse it your own way

Nothing is locked inside an app or an account. The files stay on your
computer, in a format every tool reads, so what you do with them is up to you:

- open `sessions.csv` in LibreOffice Calc or any spreadsheet and chart your
  weeks and months;
- load it into Python, R or a notebook and ask your own questions, such as
  how your pace changes with incline;
- feed it to your own dashboard, habit tracker or health log. The
  `session_end` hook below runs a command of yours after every walk, with the
  walk's numbers in `TREADCTL_*` environment variables;
- keep the per-second files to see exactly how a single walk went.

For example, kilometres per month from the command line:

```bash
awk -F, 'NR>1 {km[substr($1,1,7)] += $4/1000} END {for (m in km) printf "%s  %.1f km\n", m, km[m]}' ~/.local/share/treadctl/data/sessions.csv | sort
```

## Settings

Everything is optional. `treadctl config --init` writes a commented example
to `~/.config/treadctl/config.toml`. The settings people change most:

```toml
[data]
dir = "~/treadmill"            # where walks are saved

[control]
speed_step = 0.5               # step of the scroll wheel and `treadctl speed +`
restore_after_start = true     # after start, return to the last speed and incline

[hooks]
session_end = "/home/me/bin/after-walk"   # run after each saved walk

[ui]
language = "pl"                # pin the widget to one language
```

`restore_after_start` makes a start, and a resume after a pause, return to
the speed and incline you last walked at. Without it, only values you pick
while the belt stands are applied, and only to the next start.

In the panel, the − and + buttons move speed by the treadmill's finest step,
usually 0.1 km/h. The scroll wheel on the bar uses the larger `speed_step`.

### What the bar shows

By default the bar shows speed and incline while you walk, then today's
distance, time and steps. Click the cog at the top of the panel and untick
the ones you do not want. The same from the command line:

```bash
omarchy bar set lukaszkw.treadmill showSpeed false --json
```

The keys are `showSpeed`, `showIncline`, `showDistance`, `showTime` and
`showSteps`. Leave one on for a quiet bar, such as steps only. With all five
off only the walker remains. The panel always shows everything.

The widget follows the Omarchy language. It ships in English and Polish;
other languages fall back to English until someone adds a catalog in `i18n/`.

## Updating

```bash
omarchy plugin update lukaszkw.treadmill
```

```bash
systemctl --user restart treadctl
```

Restart the service only when nobody is walking. If the widget still shows
the old version, run `omarchy restart shell`. Your settings, your own
profiles and your walks are never touched by an update.

## Troubleshooting

- **Treadmill not found.** Check that it is on and that no phone is
  connected to it. `treadctl scan` shows what is in range.
- **Connected, but the buttons do nothing.** Some treadmills only report data
  and refuse remote control. The widget says so, and walks are still logged.
- **Steps missing.** Step counts are not part of the FTMS treadmill data.
  Vendors that send them use their own extra bytes, which need a profile.
  `treadctl diagnose` shows those bytes.
- **Something else.** `journalctl --user -u treadctl -f` shows what the
  daemon is doing.

## Removing

```bash
~/.config/omarchy/plugins/lukaszkw.treadmill/uninstall.sh
```

```bash
omarchy plugin remove lukaszkw.treadmill
```

Settings and recorded walks are kept.

## About

I'm a regular guy who always wanted to program and never managed to get the
hang of it. Now, with Claude, you can make your own life easier and walk away
from the weak, locked-down apps that hardware vendors ship with their
products. This project is that idea in practice: I described what I wanted
for my own treadmill, and it was written with
[Claude Code](https://claude.com/claude-code).

If you can program, improvements are welcome. If you can't, you can still add
your own treadmill: see [CONTRIBUTING.md](CONTRIBUTING.md).

## Thanks

To Jacek Becela, whose [omarchy-spacewalk](https://github.com/ncr/omarchy-spacewalk)
drives the same treadmill and documents how it really behaves: commands lost
during spin-up, a standing belt that takes no settings, the pause when you
step off. treadctl's handling of all three follows his notes. He was also the
first to test this project.

## Licence

MIT. See [LICENSE](LICENSE).
