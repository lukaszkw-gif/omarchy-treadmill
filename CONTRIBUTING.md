# Adding your treadmill, and other contributions

The author owns one treadmill. Every other model is supported by the people
who own it, so this page is written for someone who has a treadmill and no
wish to read the source.

## 1. Tell us it works

If your treadmill works out of the box, open an issue with the output of:

```bash
treadctl status
```

That is enough to add it to the supported list.

## 2. Record what your treadmill says

```bash
systemctl --user stop treadctl
```

```bash
treadctl diagnose --seconds 120
```

```bash
systemctl --user start treadctl
```

Walk during the recording, and change speed and incline once or twice. The
command prints a summary and writes `treadctl-diagnose-<date>.json`. The
Bluetooth address in it is masked, so the file is safe to attach to an issue.

The summary answers most questions directly: what the machine measures, which
ranges it reports, whether it accepts remote control, and whether it sends
extra bytes after the standard data.

## 3. Write a profile, if one is needed

A treadmill that follows the standard needs no profile. Write one when:

- the summary shows **extra bytes that change while you walk**. That is
  usually a step counter;
- the treadmill **reports wrong limits**, or none, for speed or incline.

A profile is a short TOML file named after the model, for example
`acme-walkpad-2.toml`:

```toml
name = "ACME WalkPad 2"
notes = "Anything worth knowing about this model."

[match]
# The Bluetooth name the treadmill advertises, as shown by `treadctl scan`.
# Shell wildcards, not case sensitive.
names = ["ACME-WP2*"]

[steps]
# Where the step count sits in the extra bytes.
offset = 0            # bytes to skip
length = 3            # 1 to 4 bytes
byteorder = "little"  # or "big"

[limits.speed]        # only if the treadmill reports them wrongly
min = 1.0
max = 8.0
step = 0.1

[limits.incline]
min = 0
max = 12
step = 1
```

Leave out every section you do not need.

**Finding the step counter.** Count your steps for a minute while recording,
then compare the first and last value of the extra bytes in the summary. For
example `000000 -> 780000` after 120 steps: `0x78` is 120, in the first byte,
lowest byte first, so `offset = 0` and `byteorder = "little"`.

Check the file, then try it on your own machine:

```bash
treadctl profiles --check acme-walkpad-2.toml
```

```bash
mkdir -p ~/.config/treadctl/profiles && cp acme-walkpad-2.toml ~/.config/treadctl/profiles/
```

```bash
systemctl --user restart treadctl
```

Files in `~/.config/treadctl/profiles` are yours. Updates never touch them,
and a file there replaces a shipped profile of the same name.

## 4. Share it

Open a pull request, or an issue with the files attached, containing:

1. the profile, in `treadctl/profiles/`;
2. a recording, so the profile can be tested by people who do not own the
   treadmill;
3. what the treadmill's own display showed at the end of that recording.

To turn a diagnose report, or one of your per-second detail files, into a
test recording:

```bash
python tests/make_fixture.py treadctl-diagnose-2026-01-01.json acme-walkpad-2-walk
```

Then describe the expected result next to it, in
`tests/fixtures/acme-walkpad-2-walk.expected.json`:

```json
{
  "bluetooth_name": "ACME-WP2-1234",
  "profile": "acme-walkpad-2",
  "sessions": [
    {"distance_m": 410, "duration_s": 300, "steps": 520}
  ]
}
```

List only the values your treadmill displayed. The tests replay every
recording and fail if the totals drift, which is what keeps your treadmill
working when the code changes later.

A recording holds speed, distance, time, steps and incline, with timestamps
counted from zero. It says nothing about when or where you walked.

## Running the tests

They need no Bluetooth and no dependencies:

```bash
python -m unittest discover -s tests -t .
```

## Translating the widget

Copy `i18n/en.json` to your Omarchy language code, for example `i18n/de.json`,
and translate the values. Keep the `%1` placeholders. Missing strings fall
back to English, so a partial translation is fine.

## Code changes

- `treadctl/ftms.py` is the protocol, as pure functions.
- `treadctl/session.py` decides when a walk starts and ends. It has no I/O
  and is where most treadmill differences show up.
- `treadctl/daemon.py` is the only part that touches Bluetooth.
  `tests/test_daemon.py` runs it against a simulated treadmill.

Please add a test with any change in behaviour. If the change is about a
treadmill you own, a recording is the best test there is.

Things that move the belt deserve extra care. Anything that would start it,
or speed it up, without the user asking for exactly that, will not be merged.
