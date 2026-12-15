# led-board

Self-hosted control for cheap **CoolLEDX** Bluetooth LED signs, built for an office-door
status sign ("Busy", "Out", "Please Knock") but usable for any CoolLEDX panel.

The phone app is limited, and anyone nearby who has it can change your sign. This project
replaces it with a small service on a computer near the sign. The service:

- **Holds the Bluetooth connection permanently.** The sign accepts only one connection, so
  phones can no longer take it over. It reconnects automatically if the link drops.
- **Runs a weekly schedule.** For example, "Mon/Wed 10:00–11:30 → In Class". Set a default
  message for when nothing is scheduled.
- **Gives one-click overrides with a duration**, such as "Out for 1 hour" or "Busy until end
  of day". When the override ends, the sign goes back to the schedule.
- **Shows any text.** Messages too long for the panel scroll automatically.
- **Has a choice of fonts:** Bold (the default), Light, Light (alt) and Small. They are
  bitmap fonts stored in the repo, so the sign looks the same whichever computer runs it.
- **Has animation effects:** rainbow, colour cycle, blink, a marquee border, typing
  (a cursor types the text out, scrolling along as the line grows) and terminal (typing
  after a `$` prompt), plus the
  sign's built-in motions (scroll, snow, laser).
- **Converts pictures and short videos** (PNG, JPEG, MP4, GIF…) into sign images or
  animations, with fit/fill/stretch, dithering, and background removal.
- **Serves a local web page** at `http://127.0.0.1:8765` with LED-style live previews of
  everything above.

## Hardware

Tested with a 96 × 16, 7-colour CoolLEDX sign ("CoolLEDX" in a Bluetooth scan;
"CoolLEDX-xxxx" in the app), powered from a USB wall adapter. The USB port only supplies
power; all control is over Bluetooth LE. Other CoolLEDX sizes probably work if you change
`WIDTH`/`HEIGHT` in `ledsign.py`. Other CoolLED families (M, U, UX…) use a different
protocol and are not supported.

The computer needs Bluetooth LE. Development and testing were on Linux (BlueZ). Scanning and
sending text also work on macOS. The Bluetooth library,
[bleak](https://github.com/hbldh/bleak), also supports Windows, but that is untested.

## Setup

There are two ways to set up the Python environment: with
[uv](https://docs.astral.sh/uv/) (the macOS instructions below), or with `pip` and a plain
virtual environment (the Linux instructions). Both read the same dependencies. uv uses
`pyproject.toml` and `uv.lock`; pip uses `requirements.txt`.

### macOS (uv)

Install [Homebrew](https://brew.sh) if you don't have it, then:

```sh
brew install uv ffmpeg
git clone <this repo> led-board
cd led-board
uv sync
```

`uv sync` creates `.venv/` and installs the exact versions in `uv.lock`, downloading a
suitable Python if needed. `ffmpeg` is only needed for video and animated pictures.

The first time a command uses Bluetooth, macOS asks whether your terminal app (Terminal,
iTerm, etc.) may use Bluetooth. Allow it. If you said no by mistake, turn it back on in
**System Settings → Privacy & Security → Bluetooth**.

In the rest of this README, replace `.venv/bin/python` with `uv run`. For example,
`uv run ledsign.py scan`.

### Linux (pip)

```sh
git clone <this repo> led-board && cd led-board
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

**Video support** needs `ffmpeg` and `ffprobe` on your PATH (`sudo apt install ffmpeg`).
Pictures and text don't need them.

### Find your sign

Close the phone app first. Signs stop advertising while something is connected to them.

```sh
.venv/bin/python ledsign.py scan     # macOS: uv run ledsign.py scan
```

If there's more than one sign nearby (identical models are common in offices), unplug
yours and scan again. **The address that disappears is yours.** Then save it:

```sh
mkdir -p data && echo '{"address": "FF:00:00:01:XX:XX"}' > data/config.json
# or: export LEDSIGN_ADDRESS=FF:00:00:01:XX:XX
```

On macOS the address looks different. macOS hides real Bluetooth hardware addresses and
gives each device its own ID, such as `F9B29D7D-228A-0872-1C97-DAD3B19E68F9`. Save that ID
the same way. It only works on the Mac that found it. Another computer sees the same sign
under a different address and has to scan for itself.

### Run

```sh
.venv/bin/python signd.py        # then open http://127.0.0.1:8765
uv run signd.py                  # the same, on macOS
```

The web page listens on localhost only. Stop the service with Ctrl-C.

To start the service automatically at login on **Linux** (systemd user service):

```sh
./install-service.sh
loginctl enable-linger $USER     # optional: keep running while logged out
journalctl --user -u led-sign -f # logs
```

`install-service.sh` uses systemd, so it doesn't work on macOS. On a Mac, run
`uv run signd.py` in a terminal window and leave it open. (Starting it automatically at
login with `launchd` is possible but not set up yet.)

## Command line

`ledsign.py` also works on its own for one-off commands. It can't connect while the
service is running, because the sign allows one connection at a time.

```sh
.venv/bin/python ledsign.py text "Please Knock" --color yellow --mode left
.venv/bin/python ledsign.py anim "Busy" --effect rainbow
.venv/bin/python ledsign.py text "Busy" --font bold    # light, light-alt, small, bold
.venv/bin/python ledsign.py gif clip.gif
.venv/bin/python ledsign.py brightness 128
.venv/bin/python ledsign.py off
.venv/bin/python ledsign.py services     # list the sign's Bluetooth services (read-only)
```

On macOS, use `uv run ledsign.py …` in place of `.venv/bin/python ledsign.py …`.

## Making art for the sign

The panel is **96 × 16 pixels (6:1)**. Each LED's red, green and blue are either fully on or
off, so there are 8 possible colours: black (off), red, green, blue, yellow, cyan, magenta
and white. Photos and video lose a lot. Art drawn for the grid looks best.

- Draw at exactly 96 × 16, or at an exact multiple such as 960 × 160, using only those 8
  pure colours on black.
- For a scrolling banner, make it 16 px tall and any width (up to 1024 px after scaling).
- Upload with **Framing: Stretch**, **Dither: off**.

`make_professor.py` is an example of hand-drawn sprite animation. It draws an original
16-pixel professor who dashes across and reveals "Back soon". The sprite poses are text
grids at the top of the file. Run it with the service up, and it is saved as a message.

## Files

| File | What it is |
|---|---|
| `ledsign.py` | Protocol driver, text and effect rendering, and the command line |
| `signd.py` | The service: connection keeper, scheduler and web API |
| `video.py` | Picture/video → sign frames (uses ffmpeg) |
| `static/index.html` | The web page (no build step, no dependencies) |
| `fonts/` | Bitmap fonts for the sign, their licences, and how to add more (`fonts/README.md`) |
| `make_professor.py` | Example: original hand-drawn sprite animation |
| `install-service.sh` | Installs the systemd user service (Linux only) |
| `pyproject.toml`, `uv.lock` | Dependencies for uv (macOS setup) |
| `requirements.txt` | Dependencies for pip (Linux setup) |
| `docs/PROTOCOL.md` | What we know about the CoolLEDX Bluetooth protocol |
| `BUGS.md` | Known issues and things still to verify |
| `data/` | Your config, messages, schedule and uploads (not committed) |

## Credits

The CoolLEDX protocol details come from the reverse-engineering work in
[UpDryTwist/coolledx-driver](https://github.com/UpDryTwist/coolledx-driver) (MIT). This
project is an independent implementation. Not affiliated with CoolLED.

## License

MIT. See [LICENSE](LICENSE).
