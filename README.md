<p align="center">
  <img src="https://raw.githubusercontent.com/Renegade-Penguin/Hammunition/main/docs/images/logo.png"
       alt="Hammunition" width="300">
</p>

# Hammunition Devices

A Plasma 6 system-tray applet for parking and waking the radio devices
[Hammunition](https://github.com/Renegade-Penguin/Hammunition) has catalogued,
and the same switch as a tray icon for Xfce, LXQt, LXDE, MATE and Cinnamon
([below](#xfce-lxqt-lxde-mate-cinnamon-the-qt-tray)).

Parking a device writes `0` to its sysfs `authorized`, so the kernel drops
its interfaces and the USB port can suspend; waking writes `1`. On a laptop
that is the difference between a GNSS receiver drawing power all day and
drawing none, without unplugging anything.

**A Controls panel** also switches the GPS services and the machine's radios,
beside the device switches, and has an **Uplink** control that puts cellular
ahead of Ethernet and Wi-Fi for an emergency: [below](#the-controls-panel).

**A Time section** shows what the clock follows and sets the mode of
Hammunition's GPS time (its D-058) — [below](#the-time-section).

**A parked device can now be kept off across a reboot**, by Hammunition's
engine rather than this applet: the switch calls the same helper either way,
and a device the engine is keeping off shows "kept off" here. That
reboot-persistence has not yet been measured on real hardware by this
applet — see Status below.

## What this is, and what it is not

This applet is a **client** of Hammunition's engine, not part of it. It runs
one command to read state and one to change it, and it is packaged
separately so it can be installed — or not — independently of the engine,
and so somebody who does not use Hammunition can still be pointed at it.

It never touches sysfs and it never runs as root. Reading which devices are
parked needs no privilege, so the poll asks for no password. Parking or
waking one does, and goes through polkit exactly once per action.

## Requirements

- Plasma 6.
- The device helper, `/usr/local/libexec/hammunition-devctl`, and the polkit
  action authorising it ([below](#the-device-helper-hammunition-devctl)).
  This repository installs both, and so do Hammunition's two tray units
  (from this release's archive). `hammunition hardware apply` writes the
  wrapper only where no helper answering `--version` with
  `hammunition-devctl contract 1` is already there (and an existing polkit
  action is not rewritten), and writes the device and system-service lists
  either way. Until a helper is there the applet
  says so rather than showing switches that cannot work.
- At least one catalogued device marked parkable and plugged in. The engine's
  catalog marks four USB classes parkable (`usb_deauthorize`): GNSS receivers,
  Bluetooth controllers, cameras and WWAN modems. A PCI device, the field
  laptop's `dell-dw5930e`, is catalogued with `pci_runtime`, which the helper
  refuses.
- **For the Time section, Hammunition 0.18.0 or later.** An older engine's
  helper does not know `time state`; the switches still work, and the
  section says "Update Hammunition to 0.18.0 or later…" once instead of
  failing on every poll.

## Install

Any of the three. Each needs the device helper, which this repository's
installers place too (the `.deb` as its own package, `hammunition-devctl`).

**Through Hammunition** (both tray units are in its catalog at 0.5.0):

```sh
hammunition install hammunition-tray
```

The unit installs the helper too. `hammunition hardware apply` is then needed
only for the device list (`/etc/hammunition/devctl-devices.yaml`) and the
system-service list (`/etc/hammunition/devctl-services.yaml`) the helper reads.

**The Debian package**, from the [releases page](https://github.com/Renegade-Penguin/hammunition-tray/releases),
for every account on the machine. Check it against the release's
`SHA256SUMS` first:

```sh
sha256sum -c SHA256SUMS --ignore-missing
sudo apt install ./hammunition-tray_0.5.0_all.deb
```

It depends on Plasma 6 and the QML modules the applet imports, including two
that ship separately from Plasma (`qml6-module-org-kde-plasma-plasma5support`
and `qml6-module-org-kde-notifications`); apt pulls them in.

**A per-user copy**, from a checkout:

```sh
./install.sh
```

Runs as **you**, not as root: `kpackagetool6` installs into
`~/.local/share/plasma/plasmoids`, and the helper step lists the root-owned
files it needs and asks for `sudo` once, after you confirm (`--no-helper`
skips it, `--yes` answers the question). `./uninstall.sh` removes the
applet; `./uninstall.sh --helper` also removes the helper this repository
installed. A per-user copy **shadows** the package, so if you move to the
`.deb`, run `./uninstall.sh` once.

After any install or upgrade, Plasma keeps the old version loaded until you
run `systemctl --user restart plasma-plasmashell` or log in again. Then add
*Hammunition Devices* to your panel or system tray.

Removing the applet does not remove the helper unless you say `--helper`.
When `hammunition hardware unapply` finds a helper that answers
`hammunition-devctl contract 1`, it leaves the helper and its polkit action
alone, reports that the helper is now `hammunition-tray`'s, and leaves their
removal to this repository's uninstall.

## The device helper, `hammunition-devctl`

This repository is the device project of the Hammunition suite, so the
program that actually changes a device lives here: the one root helper that
the applet, the Qt tray, Hammunition's CLI and its generated menu entries
all call. It used to be part of the engine (its D-056); it moved here with
its tests. Everything it accepts and prints is in
**[`docs/contract.md`](docs/contract.md)**, which is the interface and is
versioned (`hammunition-devctl --version` prints `hammunition-devctl contract 1`).

What it does:

- `park`/`wake` a catalogued USB device, `linger on|off`, `time mode|state`
  (the engine's GPS time): the engine's verbs, argv and JSON unchanged.
- `services state` and `services start|stop|enable|disable NAME`: the
  services Hammunition manages (the GPS tether, gpsd, the clock, the rig).
  A user service is `systemctl --user` as you; a system one needs pkexec and
  the same polkit action.
- `radio state` and `radio on|off wwan|wifi|bluetooth`: your own session's
  switches, through `nmcli` and `bluetoothctl`, no root.
- `uplink state`, `uplink auto` and `uplink cell-first [--for DURATION]`:
  which link owns the default routes, through the `quectel-usbnet uplink`
  CLI (the link-priority manager, which runs as you), no root, no pkexec.

What it never does: run a command whose words come from its arguments. Every
verb has a fixed argv; a service is found by name in an allow-list file the
helper reads (`/etc/hammunition/devctl-services.yaml`, and
`~/.config/hammunition/devctl-services.yaml` for user services, never read
by a root process); a device by name in `/etc/hammunition/devctl-devices.yaml`.
The Hammunition engine writes those files; until it writes the devices file
the helper falls back to importing the engine's catalog and says so
(`state --with-source`).

**Layout: a sibling package, `devctl/hammunition_devctl`, not a submodule of
`hammunition_tray_qt`.** The helper is the one thing here that runs as
root, so it must not share an import path, a test target or a dependency
with PyQt6, and it must install without a desktop (a headless station has
no use for a tray and every use for `services` and `radio`). The Plasma
applet is not Python at all and calls the same helper. The package has its
own `devctl/pyproject.toml`, so `pip install ./devctl` gives the console
script `hammunition-devctl`; the system install uses a copy under
`/usr/local/lib` (checkout install) or `/usr/share` (the `.deb`) behind the
wrapper polkit authorises, because root must never run code from a tree
somebody else can write.

**Install**, any one of:

```sh
sudo apt install ./hammunition-devctl_*_all.deb     # its postinst writes the wrapper
./install.sh --helper-only                          # from a checkout; asks for sudo once
hammunition install hammunition-tray                # the engine's catalog unit
```

The wrapper runs `/usr/bin/python3` by default. The `time` verbs belong to
the engine (`hammunition.gpstime`), so they answer "the Hammunition engine is
not installed" unless the wrapper's interpreter can import it: install with
`./install.sh --helper-only --interpreter /path/to/engine/venv/bin/python`
(the engine's installer does this) and they work.

**How the engine calls it**: by path, `/usr/local/libexec/hammunition-devctl`,
as the tray does: `state`, `services state` and `radio state` directly; `park`,
`wake`, `linger`, `time mode` and system-scope `services` verbs through
`/usr/bin/pkexec`. It never imports this package, and never runs
`systemctl` itself.

Tests: `python -m pytest tests` (the helper's tests need PyYAML and pytest);
CI also runs them on Python 3.11 and 3.13 from a real `pip install ./devctl`
with `mypy --strict`. No test starts a real `systemctl`, `nmcli` or
`bluetoothctl`: a fake runner keyed by argv answers, and any command nobody
faked fails the test.

**Not yet measured:** the new verbs have been exercised against fakes only.
`services` and `radio` have not been run against a real `systemctl`,
NetworkManager or BlueZ, and a WWAN modem that ModemManager has disabled may
or may not still be listed by `nmcli device status`, which is what `present`
reads for it.

## What you will see

- **A switch per parkable attached device**, labelled with the catalog's own
  summary and its bus address. The address is shown because two receivers of
  one class share a catalog name and differ only by address.
- **"Kept off"** on a device's second line when the engine is keeping it off
  across reboots; **"kept off, not attached"** and no switch when that same
  device is unplugged, since there is nothing left to park or wake.
- **A Forget button** in place of the switch for an unplugged kept device.
  It clears the kept flag and drops the device off the list — for a device
  you are not going to plug back in.
- **One desktop notice, at most once per login**, naming any device that came
  back kept off.
- **The tray icon changes** when anything is parked.
- **A dismissed password prompt leaves the switch where it was.** Nothing was
  written, so nothing moves — the switch shows the device's real state, not
  what you asked for.

## The Controls panel

One panel, four groups, worded identically in the Plasma applet and in the
Qt tray (a test holds them to it). The Plasma applet scrolls when the panel
is taller than the popup; the Qt tray's menu has a section heading per group.

- **Devices**: exactly what is described above. Nothing about it changed.
- **Services**: one row per service the helper controls, from
  `hammunition-devctl services state`: a **switch** for *running* and a
  **"Start at login"** checkbox. The rows come from the helper's allow-lists
  (`/etc/hammunition/devctl-services.yaml`, written by
  `hammunition hardware apply`, for system services;
  `~/.config/hammunition/devctl-services.yaml`, updated when a catalog unit
  with a `user_services` block is installed, for your own), and the same list
  is available as `hammunition services`: the GPS daemon, the clock,
  `gps-resume`, the GPS tether and `rigctld`. A service whose unit is not
  installed is still listed, says *not installed*, and cannot be switched.
  *Start at login* is
  disabled for a unit that has nothing to enable (`static`).
- **Radios**: one switch each for mobile broadband (WWAN), Wi-Fi and
  Bluetooth, from `hammunition-devctl radio state`. A radio whose tool the
  helper could not use (NetworkManager's `nmcli`, `bluetoothctl`) shows the
  helper's reason and is disabled.
- **Network Repair**: one click, at the top of the Qt tray's menu and of the
  Plasma popup (and in the applet icon's right-click menu), for when the
  network is down and cellular is up. It makes cellular the main connection
  and takes Wi-Fi and Ethernet out of the default route until you turn it off
  or it expires (**2 hours** by default; change it under *Network Repair
  for*). While it is on the tray icon changes (a dark disc with an amber ring
  and four cellular bars) and its tooltip says *Network Repair: cellular
  first, until 14:30* (or *no expiry*). Turning it on asks first, because the
  VPN will reconnect over cellular and cellular data is metered (a question
  with *Cancel* as the default in the Qt tray, an inline question in the
  Plasma popup); turning it off never asks. It is the CLI's `cell-first`
  mode under the name the owner sees; the verbs and the JSON keep the CLI's
  name.
- **Uplink**: which link carries your traffic. The order is always Ethernet,
  then Wi-Fi, then cellular (**Auto**). **Network Repair** puts cellular on
  top on demand, for an emergency or a diagnosis (the LAN firewall is down,
  cellular is up, and the VPN must stay reachable), and **Auto** puts it back.
  It lasts **2 hours** unless you pick another (30 minutes, 1, 4 or 8
  hours, or **No expiry**), and the group says where the routes are now
  (*Auto: using Wi-Fi*) and, in Network Repair, when it ends (*Network Repair:
  cellular first, until 14:30*, in your local time, with the date when that
  is not today). Network Repair **uses mobile data, so it asks first**;
  going back to Auto never asks. When `quectel-usbnet` is not installed, or fails,
  the group says so plainly (*not available: quectel-usbnet is not
  installed*), offers nothing to press and changes nothing. It needs the
  link-priority manager from [quectel-usbnet](https://github.com/ChiefGyk3D/quectel-usbnet)
  (its issue 25); until that lands the group just says it is not available.

**Which switch asks for a password.** Reading is never privileged: every
tick (5 s by default) runs `state`, `time state`, `services state`,
`radio state` and `uplink state` directly, with no prompt. Changing:

| switch | runs | prompt |
|---|---|---|
| a device (park, wake, forget) | `/usr/bin/pkexec HELPER park\|wake NAME@ADDRESS` | one |
| a clock mode | `/usr/bin/pkexec HELPER time mode MODE` | one |
| a **system** service (running or login) | `/usr/bin/pkexec HELPER services start\|stop\|enable\|disable NAME` | one, the same polkit action |
| a **user** service (running or login) | `HELPER services start\|stop\|enable\|disable NAME` | none: `systemctl --user` as you |
| a radio | `HELPER radio on\|off wwan\|wifi\|bluetooth` | none: polkit already lets an active session do it |
| **Reset modem** | `/usr/bin/pkexec HELPER modem reset` | one, the same polkit action: an active local session asks for its own password; an inactive or remote one needs an administrator |
| the uplink | `HELPER uplink auto` or `HELPER uplink cell-first --for DURATION` | none: the manager runs as you; never pkexec or sudo |

**Reset modem.** The Plasma applet shows a *Modem* group when ModemManager
lists a modem, and *Modem not detected* when it lists none while a Quectel
device (USB vendor `2c7c`, found by id, never by bus path) is on the USB bus.
Both offer **Reset modem**, which runs `HELPER modem reset` through pkexec and
shows what came of it: recovered (and at which step), still down, a full power
cycle needed, timed out, the recovery tool not installed, refused, or already
running. The verb takes no arguments and runs one fixed command, the root-owned
`/usr/local/libexec/quectel-usbnet recover --yes` that `quectel-usbnet
install-resume-hook` installs, under `timeout --kill-after=10 300`, as a transient systemd
service (`hammunition-modem-reset`). Whatever is still running at the end is
killed with the service's whole cgroup, which nothing inside can leave, and the
lock is held until the service is seen stopped: after the kill the tray keeps
killing and looking for up to two minutes, past the service's own run-time
limit, which stops it regardless. If it is still not seen stopped after that
(the outcome says *stuck*), the lock is let go, because the helper has to exit;
what then keeps a second reset from overlapping is that systemd refuses to
start a second service of the same fixed name while the first exists, and that
refusal is reported as the reset not starting. Without systemd as init the
reset does not run and says so.

**What decides "timed out".** Only the manager's own record of the service (whether its main process died of SIGKILL) and the helper's own deadline; nothing the recovery tool prints can say it. A failed service's record is read and then cleared with `reset-failed`, before and after every run. After the run, every look at the service, every kill, the read of its record and the cleanup share one wall-clock deadline of 130 seconds (120 for the service to be seen stopped, 5 to read its record, 5 to clear it), and each systemd call is cut to what remains. If the record cannot be read in time, the outcome is the honest one from the exit status, never a guessed timeout. The most a reset can hold the lock is therefore about eight minutes: up to 15 seconds clearing an old record before the run, up to 330 seconds of run, 130 seconds of wind-down, and a few seconds reaping the systemd client.

**The service's environment.** The recovery tool does not inherit anything from
the person, the tray or the pkexec session: the service is started by the
system manager, so it gets the manager's own environment (its
`DefaultEnvironment`, anything set with `systemctl set-environment`, and the
variables systemd adds to every service), plus `LC_ALL=C` and `LANG=C`. That
set is whatever the administrator has configured for systemd; this tray does
not clear it. The tests prove that the client is started with an environment of
three words and that exactly those two variables are passed on, and, where a
systemd user manager exists, that none of the caller's variables reach the
service. They cannot prove what a given system manager adds itself. It refuses to run that file unless it is a regular
file owned by root that only root can write, and every directory above it, up
to `/`, is a real directory owned by root that only root can write. The check
is made, then made again just before the run, and the run is refused if any
directory changed in between. It cannot be tied to the file itself, because the
tool is started by its path, so a window of a few microseconds remains between
that last check and the kernel starting the tool; only an account that can
already write one of those root-owned directories could use it. It takes the
resume hook's lock, so two clicks, or a click during a resume recovery, never
run two. Exit 0 from the tool is believed only if it printed its own
"recovered at rung" or "already healthy" line and ModemManager then lists a
modem; otherwise the outcome is *still down* (or *power cycle*). The Qt tray has the same group in its menu (*Modem detected* or *Modem not detected*, a **Reset modem** item, and the outcome line), with the same states, the same closed list of messages and the same one fixed command; a test holds its wording equal to the applet's.

`HELPER` is `/usr/local/libexec/hammunition-devctl`. A service's scope comes
from its row, and a name must have the shape the helper accepts
(`[a-z0-9][a-z0-9-]{0,63}`) or it never reaches a command; the Plasma applet
builds a shell string, so that check is the one that matters there. Only the
four verbs, and only the three radios, can be sent; for the uplink, only the
two modes and the six durations the tray offers.

**What a switch does when you use it.** It moves at once, to what you asked
for. The next poll replaces that with what the helper really reports, so a
verb that "worked" but left the service somewhere else shows where it is. If
the verb fails, the switch goes back and the helper's one line is shown
(`error: ...` or `unverified: ...`); a dismissed or refused password prompt
goes back silently, since nothing was written. While a verb runs, every
switch is disabled.
A poll that was already running when you used a switch is a picture from
before it, so it never takes your request off the screen; the poll that
confirms is the next one that starts after the verb has finished, which the
tray asks for at once rather than at the next tick.

**A helper without these verbs.** The group says one line, *update
hammunition-tray*, instead of an error; the poll keeps asking, so updating
brings it in without logging out. That is the helper answering exit 2 with
argparse's "invalid choice", and nothing else: the helper's own refusals,
also exit 2, are shown as errors.

**The helper contract.** The helper's interface is `docs/contract.md` in its
repository; this tray speaks **contract version 1**. The floor is one
number, `CONTRACT_FLOOR` in `qt/hammunition_tray_qt/controls.py` and
`controlslogic.js`, compared with the `version` of each document the helper
prints; a document that says less, or nothing, is *update hammunition-tray*.
A document that says more is read as far as this tray understands it. A
state or a radio this tray does not know is shown and never offered a
switch.

## The Time section

Below the switches, both front ends show Hammunition's GPS time (engine
**D-058**, Hammunition 0.18.0 or later; the engine's own guide is its
`docs/guides/gps-time.md`):

- **What the clock follows now**: the GPS or the network, with the offset
  ntpd reports, or *Holdover since HH:MM UTC* and for how long when nothing
  is setting it.
- **The four modes**, the current one checked: *Automatic (the default)*,
  *Prefer the GPS*, *Network only*, *GPS only*. Choosing one runs
  `/usr/bin/pkexec /usr/local/libexec/hammunition-devctl time mode MODE`:
  one polkit prompt, the same action as park and wake. Only those four
  names can reach the helper. A dismissed prompt leaves the old mode
  checked. Exit 1 (written, but not verified) and exit 2 (refused) show the
  helper's own reason.
- **Greyed, with the reason**, when the GPS cannot feed the clock: ntpsec is
  not the time daemon (Debian, Ubuntu and Kali default to
  systemd-timesyncd, and an `apt remove`d ntpsec counts as none), where
  the modes are disabled because the engine would refuse them; or the
  receiver is parked while the mode would use it, where the modes stay
  usable, to switch to *Network only* say.
- **Notes**, small, under the sentence: the receiver is parked; *GPS only*
  with no receiver attached; ntpd cannot read the GPS's time yet (pointing
  at `hammunition time`, deliberately not at `hardware apply`, which
  declines the grants on a machine without gpsd); ntpd started on a
  DHCP-supplied configuration; anything the engine itself lists as a
  problem.
- **No hardware clock** is a line in the tooltip.

Reading it is `hammunition-devctl time state` with no pkexec, polled with
the devices (and, since 0.5.0, the services and radios). The Qt tray shows the same as a *Time* section in its menu,
with the modes as checkable items; a menu has no opacity, so there the
reason is the note.

## Xfce, LXQt, LXDE, MATE, Cinnamon: the Qt tray

The Plasma applet only runs in Plasma. Every other desktop with a system
tray gets **`hammunition-tray-qt`**, a second package from the same release
and version: a tray icon whose menu does exactly what the applet does. It
is a second client of the same helper, so nothing about privilege differs —
the poll asks for no password, and each park or wake is one polkit prompt
for `pkexec /usr/local/libexec/hammunition-devctl park|wake NAME@ADDRESS`.

```sh
sha256sum -c SHA256SUMS --ignore-missing
sudo apt install ./hammunition-tray-qt_*_all.deb
```

It depends on `python3 (>= 3.11)`, `python3-pyqt6` and `pkexec` (or the
older `policykit-1`); apt pulls them in. Measured with `apt-cache policy`
on 2026-09-28: Debian 13 (as Parrot 7) offers `python3-pyqt6` 6.9.0 and
`pkexec` 126, and has no `policykit-1` at all; Ubuntu 24.04 offers
`python3-pyqt6` 6.6.1 and both names. The catalog units install the helper;
`hammunition hardware apply` writes the device and system-service lists it
reads.

**It starts at login on every desktop except Plasma**, from
`/etc/xdg/autostart/hammunition-tray-qt.desktop`, which carries
`NotShowIn=KDE;` so a machine with both Plasma and Xfce never shows two
trays in Plasma. To start it by hand, *Hammunition Devices* is in the
application menu, or run `hammunition-tray-qt`. At login it waits up to a
minute for the panel to appear; a second copy in the same session exits.

**What you will see:** the icon's menu (right click; left click is meant
to open it too, but that has not yet been tried on a real panel). Each
parkable attached device is a checkable item, *summary (address) — awake*,
*parked* or *kept off*; clicking it parks or wakes. *Kept off* is shown
whenever the engine is keeping the device off, even if something has woken
it since; the checkmark always shows whether it is awake now, as the
applet's switch does. An unplugged kept device shows *Forget*, which clears
its kept flag. The rest is the applet's: the icon goes grey when anything
is parked, the tooltip says how many, one *Kept off* notification at most
per login, a dismissed or refused password prompt changes nothing and says
nothing, and a missing helper is a sentence naming the command that
installs it.

**Two rules the tray brought, which the applet now follows too:**

- **No polkit agent is said, not swallowed.** A dismissed or refused
  password prompt stays silent, since nothing was written. But when pkexec
  reports *No authentication agent found*, every click would otherwise do
  nothing and say nothing, so both say so in one line and name an agent
  package. Plasma normally runs its own agent (`polkit-kde-agent-1`); a
  minimal Xfce or LXQt session may run none. The tray names the desktop's
  usual one: `lxqt-policykit` on LXQt, `policykit-1-gnome` (Ubuntu) or
  `mate-polkit` on Xfce, `lxpolkit` on LXDE, `mate-polkit` on MATE. Those
  are the ones `apt-cache policy` found on Debian 13 or Ubuntu 24.04 on
  2026-09-28; `xfce-polkit` is in neither. Install one and log in again.
  It grants nothing — it only says why nothing happened — and neither
  package pulls an agent in.
- **An action's error stays until the next action.** Every park or wake is
  followed at once by a re-read of the device state. Both used to share
  one error line, which that re-read cleared, so a failed park or wake
  showed its error for a moment at most. The two are kept apart now.
- **pkexec by its absolute path.** Both run `/usr/bin/pkexec`, never one
  looked up through `PATH`.

**GNOME has no system tray** unless the AppIndicator extension is enabled
(`gnome-shell-extension-appindicator` on Debian and Ubuntu). Without it the
tray prints one line to stderr and exits 0 — it never crash-loops. With it,
the icon appears in the top bar like any other.

**To stop it starting at login** for one account only, copy the autostart
file to `~/.config/autostart/` and add `Hidden=true` to the copy. `apt
remove` leaves the system autostart file in place (it is a conffile) but
it no longer starts anything, because the program it names has gone;
`apt purge` removes it.

**Measured so far:** the tray has run in a Plasma 6 Wayland session
against the real helper without an error, and headless — no tray, one line,
exit 0 — installed from the package in a Parrot container. It has not yet
been run in an Xfce, LXQt, LXDE, MATE or Cinnamon session; those panels
are expected to host it through StatusNotifierItem or XEmbed, which Qt
chooses between, but that is an expectation, not a measurement.

## CI and release

CI, the security scans and the release are the reusable workflows of
[git-your-ship-together](https://github.com/ChiefGyk3D/git-your-ship-together)
(GYST), pinned by commit at v1.6.3. `.github/workflows/ci.yml` calls its
Python CI (ruff, `mypy --strict` over the helper on 3.11 and 3.13 typeshed, and
every test on Python 3.11 and 3.13) and its shell CI (shellcheck over every
tracked script); `security.yml` calls its gitleaks, CodeQL and Scorecard jobs
(no secrets, so no Doppler); `release.yml` calls its artifact release, which
builds the three `.deb` files, checks each on Parrot, and on a `v*` tag
writes `SHA256SUMS`, signs every file with cosign, records build provenance
and creates the GitHub release.

One job stays here: `qt`, the Qt tray against the archive's own PyQt6 and the
system python3. GYST runs distro tests in a fresh virtual environment, which
cannot see the archive's PyQt6.

### Fuzzing

The helper runs as root, so what it parses is fuzzed. `fuzz/fuzz_*.py` are
[Atheris](https://github.com/google/atheris) targets: the two allow-list
readers (`devctl-devices.yaml`, `devctl-services.yaml`), the lexical sysfs
path guard (an accepted path must still sit under an allowed root once
normalised), the kept-off udev rules reader, and the linger record with the
polkit wrapper script. The `fuzz` job of `ci.yml` calls GYST's `python-fuzz.yml`
(30 seconds per target on a pull request, 10 minutes on the Monday schedule).
Run one yourself in a CPython 3.12 to 3.14 environment on x86_64:

```sh
pip install ./devctl atheris==3.1.0
python fuzz/fuzz_sysfs_guard.py -max_total_time=60 -max_len=4096
```

A crash prints the exception and writes a `crash-<sha>` file (in CI it is
the `fuzz-findings` artifact). Do not just patch around it: turn the bytes in
that file into an ordinary pytest test, watch it fail, fix the helper at the
root cause, and keep the test. `tests/test_fuzz_targets.py` feeds every target
a few seeds on each normal test run so a target cannot rot unnoticed. The
`fuzz` job is not one of the required checks below; a crash on `main` shows
up there.

Required checks for `main`:

- `ci / CI green` (Python: lint, type check, tests on 3.11 and 3.13)
- `shell / CI green` (shellcheck)
- `Qt tray (system python3, archive PyQt6)`

The security and release workflows are not merge gates. The release builds and
verifies on a pull request that touches the packaging and never publishes
there; the Parrot mirror's availability is not a merge gate.

## Status

Unreleased. **The Uplink control** is tested against a fake of the
`quectel-usbnet uplink` CLI contract (a stateful stand-in under
`tests/fakes/`, plus argv-keyed fakes), with the applet's `controlslogic.js`
and the tray's `controls.py` required to agree word for word in three time
zones, and the Qt tray's menu driven end to end by a fake runner. Neither
front end has been opened on a real panel for it, the Plasma popup's new
group has been parsed, not rendered, and it has not been run against the
real manager: live verification (Network Repair and back to Auto on the real
machine, the expiry shown, the question on both front ends) is the owner's
step.

0.5.0. **The Controls panel and the helper's move here** is tested against fake helper
documents for every state of a service and a radio, with the applet's
`controlslogic.js` and the tray's `controls.py` required to agree word for
word, and the Qt tray's menu is driven end to end by a fake runner. Neither
front end has been opened on a real panel, and no service or radio has been
switched from either against the real helper: the Plasma panel in
particular (its new scroll view and the check boxes) has been parsed, not
rendered. The helper's `services` and `radio` verbs are from the helper
repository's contract, version 1, and are not yet installed on any machine
this was run on.

0.4.0. **The Time section** is tested against fake helper outputs for every
state the engine's `time state` can report, with the applet's
`timelogic.js` and the tray's `timelogic.py` required to agree word for
word. On 2026-10-01 the real helper's `time state` on the Latitude 5430
was read (no prompt, no change) and both modules read it the same way. No
mode has been changed from either front end yet, and neither has been
opened with the section on a real panel.

The switches: The engine half is Hammunition's **D-056**. Park and wake were run
from this applet against a u-blox GPS receiver on a Dell Latitude 5430
Rugged running Parrot 7.3 on 2026-09-27: gpsd let go of the receiver within
a second of parking and took it back within a second of waking, and the fix
returned by 74 s (Hammunition's bench record, session 10). No other device
has been parked yet. The engine can now keep a device off across a reboot,
but this applet has not yet had that measured against real hardware across
an actual reboot — the "kept off" label and the Forget action are built and
tested against the helper's JSON shape, not against a machine that has been
rebooted with a device kept off.

## Licence

GPL-3.0-or-later. Copyright (C) 2026 ChiefGyk3D.
