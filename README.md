# Online Website Blocker

A small desktop app (Python + Tkinter). Paste a URL or domain, click **Block**,
and that site is blocked. No administrator password is required.

![tests](https://github.com/Kumrahul199/Online-website-blocker/actions/workflows/tests.yml/badge.svg)

## Features

**Block list GUI**
- Paste a full URL or type a domain (`https://www.youtube.com/watch?v=...` becomes `youtube.com`).
- Click **Paste** to fill the box from the clipboard, then **Block**.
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
| `blocker/proxy.py` | Local filter proxy on `127.0.0.1`. Blocked HTTP requests get a "Site blocked" page; blocked HTTPS connections are refused. Also serves the PAC file that tells the OS which hosts to send through the proxy. |
| `blocker/system_proxy.py` | Turns the operating system's auto-proxy setting on and off with no password, and restores the previous settings when the app exits. |
| `blocker/hosts.py` | Optional hosts-file backend (`--hosts`) for people who want that method and already have write access. |
| `blocker/config.py` | Settings model, domain validation, presets and JSON storage (atomic writes; a corrupt file is moved aside instead of crashing the app). |
| `blocker/scheduler.py` | Pure functions that decide which sites are blocked right now from the schedule, limits and allowances. |
| `blocker/controller.py` | Ties settings, the blocking backend, time limits and alerts together (no GUI code, so it is unit-tested). |
| `blocker/visit_monitor.py` | Detects attempts to open a blocked site when the hosts-file backend is used. |
| `blocker/notifier.py` | Desktop notifications with fallbacks and rate limiting. |
| `blocker/gui.py` | Tkinter interface. |

By default the app does **not** edit `/etc/hosts`. It starts a local proxy and
sets the system auto-proxy (PAC) URL so browsers send only blocked sites
through that proxy. Other sites stay DIRECT. Previous proxy settings are saved
and restored when you quit.

## Setup

Requires Python 3.9+ with Tkinter 8.6 or newer. Apple's system Python on
macOS ships Tk 8.5, which leaves the window blank except for buttons. On a
Mac, create the virtual environment with Homebrew Python after installing
Tk support:

```bash
brew install python@3.12 python-tk@3.12
```

On Debian/Ubuntu install `python3-tk`. The python.org installers already
include a working Tk.

```bash
git clone https://github.com/Kumrahul199/Online-website-blocker.git
cd website-blocker
python3.12 -m venv .venv          # macOS with Homebrew; otherwise python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

## Usage

```bash
python -m blocker
```

The window opens with no password prompt. Paste a URL or domain and click
**Block**. Keep the window open while you want the sites blocked. The block
list is saved in `~/.website_blocker/config.json` and applied again the next
time you start the app.

### Try it without changing system proxy settings

```bash
python -m blocker --demo
```

Demo mode still runs the Tkinter window and the local proxy, but it does not
change this computer's proxy settings. Settings are stored in
`./demo_data/config.json`.

### Optional hosts-file mode

```bash
python -m blocker --hosts ./demo_data/hosts
```

Editing the real system hosts file still needs administrator rights, which is
why the default mode uses the local proxy instead.

When you close the app, blocking stops and the previous proxy settings are
put back.

### Command-line options

```
--demo                      do not change system proxy settings
--hosts [PATH]              block by editing a hosts file instead of using the proxy
--config PATH               use a specific settings file
--no-monitor                don't listen for visits to blocked sites (hosts mode)
--no-desktop-notifications  only show alerts inside the app
```

## Limitations

- Blocking a domain also blocks its subdomains (`youtube.com` covers `www.youtube.com` and `m.youtube.com`).
- Safari and Chrome follow the system proxy settings. Firefox uses its own proxy settings unless it is set to use the system proxy.
- Keep the app open while you want sites blocked. Quitting restores the previous proxy settings.
- Anyone who can quit the app or change proxy settings can undo the block, so this is a focus tool, not a parental-control or security product.

## Running the tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

The tests use temporary files and a local proxy only. They never change the
real system proxy or the real hosts file, and they cover domain matching,
PAC generation, proxy blocking, settings storage, schedule and time-limit
rules, and visit detection.

## License

MIT - see [LICENSE](LICENSE).
