# Online Website Blocker

A small desktop app (Python + Tkinter) that blocks distracting websites by
editing the system **hosts** file. You manage a block list in a GUI, set
schedules or daily time limits per site, use presets, and get alerts when you
try to open a blocked site or run out of time.

![tests](https://github.com/Kumrahul199/website-blocker/actions/workflows/tests.yml/badge.svg)

_Screenshot to be added. To see the app, run it in demo mode (no admin rights needed): `python -m blocker --demo`._

## Features

**Block list GUI**
- Add a site by typing a domain or pasting a full URL (`https://www.youtube.com/watch?v=...` becomes `youtube.com`).
- Remove, enable or disable sites from a list view that shows each site's rules and current status.

**Customizable controls**
- Global *Blocking enabled* switch.
- Per-site **schedule**: block only between set hours on chosen days (overnight windows such as 22:00-06:00 work).
- Per-site **daily time limit**: the site stays blocked until you press *Start allowance*; the minutes you spend count against the limit, and when they run out the site is blocked again. Limits reset each day.
- **Presets**: Social media, Video & streaming, News, Gaming and Work focus, plus your own presets ("Save as preset...").
- **Import / export** the block list as JSON, so the same list can be shared across a team or machines.
- Settings are saved to a JSON file.

**Notifications and alerts**
- A desktop notification when you try to open a blocked site.
- A desktop notification when a daily time limit is about to run out and when it is exceeded.
- Uses `plyer` where it works, the OS's built-in notifier otherwise (`osascript` on macOS, `notify-send` on Linux, a PowerShell balloon on Windows), and always logs alerts inside the app. If no desktop notification can be shown, the app pops up its own alert.

## How it works

| Module | Job |
| --- | --- |
| `blocker/hosts.py` | Writes blocked domains (and their `www.` variant, IPv4 and IPv6) to `127.0.0.1` / `::1` inside a clearly marked section of the hosts file. Only that section is ever changed, so unblocking removes exactly what the app added. The original file is backed up once (`hosts.website-blocker.bak`) before the first change. |
| `blocker/config.py` | Settings model, domain validation, presets and JSON storage (atomic writes; a corrupt file is moved aside instead of crashing the app). |
| `blocker/scheduler.py` | Pure functions that decide which sites are blocked right now from the schedule, limits and allowances. |
| `blocker/controller.py` | Ties settings, hosts file, time limits and alerts together (no GUI code, so it is unit-tested). |
| `blocker/visit_monitor.py` | Detects attempts to open a blocked site (see below). |
| `blocker/notifier.py` | Desktop notifications with fallbacks and rate limiting. |
| `blocker/gui.py` | Tkinter interface. |

**Detecting visits to blocked sites.** A blocked domain resolves to this
computer, so the browser connects to `127.0.0.1`. The app listens on the
loopback interface only and reads just the start of each connection: the
`Host` header for HTTP (it replies with a small "Site blocked" page) or the
server name (SNI) in the TLS ClientHello for HTTPS. For HTTPS no certificate
is offered, so the browser shows its own connection error, but the app still
knows which site you tried and notifies you.

## Setup

Requires Python 3.9+ with Tkinter (included with the python.org installers;
on Debian/Ubuntu install `python3-tk`).

```bash
git clone https://github.com/Kumrahul199/website-blocker.git
cd website-blocker
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

## Usage

### Try it without admin rights (demo mode)

```bash
python -m blocker --demo
```

Demo mode writes to `./demo_data/hosts` instead of the system hosts file, and
stores settings in `./demo_data/config.json`. The visit monitor listens on
ports 18080 (HTTP) and 18443 (HTTPS), so you can simulate a visit to a blocked
site from another terminal:

```bash
curl -H "Host: facebook.com" http://127.0.0.1:18080/
```

### Real blocking (needs admin rights)

Editing the hosts file and listening on ports 80/443 need administrator rights.

```bash
# macOS / Linux
sudo .venv/bin/python -m blocker

# Windows: open PowerShell with "Run as administrator", then
.venv\Scripts\python -m blocker
```

If the app is started without the needed rights it says so and offers to
start in demo mode instead of crashing. In live mode settings are stored in
`~/.website_blocker/config.json`.

When you close the app it asks whether to keep the blocks (sites stay
blocked after the app exits) or remove them all.

### Command-line options

```
--demo                      use ./demo_data/hosts (no admin rights needed)
--hosts PATH                manage a specific hosts file
--config PATH               use a specific settings file
--no-monitor                don't listen for visits to blocked sites
--no-desktop-notifications  only show alerts inside the app
```

## Limitations

- Hosts-file blocking works per hostname. `facebook.com` and `www.facebook.com` are blocked; other subdomains (for example `m.facebook.com`) need to be added separately.
- Browsers that use their own DNS-over-HTTPS resolver can skip the hosts file. Turn off "secure DNS" in the browser if a blocked site still loads.
- Browsers cache DNS for a short time, so a newly blocked site may load until the browser is restarted. The app flushes the OS DNS cache after each change.
- Schedules and time limits are applied while the app is running. Blocks already written to the hosts file stay in place when the app is closed.
- Anyone with admin rights can edit the hosts file, so this is a focus tool, not a parental-control or security product.

## Running the tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

The tests use temporary files only (they never touch the real hosts file) and
cover the hosts-file editing, settings storage and validation, schedule and
time-limit rules, and visit detection (with a real TLS ClientHello generated
by Python's `ssl` module). They run on Linux, macOS and Windows in GitHub
Actions.

## License

MIT - see [LICENSE](LICENSE).
