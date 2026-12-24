# Changelog

## [Unreleased]

- Fix Plasma applet Uplink and Time radio buttons sharing one exclusive group (#77): wrap each `Repeater` in its own `ColumnLayout` hidden when unavailable and set `autoExclusive: false` on both `PlasmaComponents.RadioButton` delegates so state-driven `checked` bindings remain independent and intact on cancel or dismiss.
- Fix GPS wakeup reliability (#68): remove kept-parked udev rules and reload udev under the rules-directory lock before re-authorizing on wake (rolling back the kept rules file and failing closed if reload fails), restore `power/control=on` on USB wake so runtime PM does not autosuspend a GNSS receiver before `gpsd` opens it, verify tty re-enumeration and invoke `gpsdctl add` directly when a trusted `/run/gpsd.sock` is present, harden root kept-rules reads and absolute-path `udevadm` reloads, and ask for confirmation in both the Plasma applet and Qt tray before parking `gps-receiver` while `ntpsec` relies on GPS time or time state is not yet known.
- Fix tray, USB bus, and installer bugs (#69): keep identical serial-less USB devices at distinct sysfs paths addressable in `read_usb_bus()`, render only one Network Repair confirmation prompt at a time in the Plasma popup, track `modemResetting`/`modem_resetting` separately from `acting`, report missing polkit authentication agents on Plasma modem resets, refresh Plasma state on popup open with a reactive `nowEpoch` for midnight expiry rollovers, disclose and atomically install the modem wrapper in `install.sh` (honoring `--force-helper`) and preview it in `uninstall.sh`, and replace em dashes in Qt tray menu strings.
- Re-pin all `git-your-ship-together` (GYST) callers to v1.43.0 (adding `pull-requests: read` to `ci` and `shell` in `ci.yml` as required by v1.43.0) and update `tests/test_release.py` to enforce strict commit-SHA pinning and one shared pin across all workflows instead of hardcoding a single GYST version (#45).

- Qt tray: the Modem group (#55), as in the Plasma applet: the state, a **Reset modem** item that runs `pkexec HELPER modem reset` (the one fixed command, no argument), and the outcome. The wording is shared with the applet and a parity test holds the two equal.

- Contain the modem reset child (#56).
- Harden modem reset (#53).
- **Reset modem** (#53): the Plasma applet shows *Modem not detected* when ModemManager lists no modem but a Quectel device (USB vendor `2c7c`) is on the bus, and offers **Reset modem** there and next to a detected modem. It runs the new `modem reset` helper verb through pkexec, which runs the root-owned `quectel-usbnet recover --yes` with a fixed argv under `timeout 300`, refuses a tool root does not own, and allows one run at a time. The popup says whether it recovered (and at which step), is still down, needs a power cycle, timed out, or could not run. New verbs (contract 1, additive): `modem state`, `modem reset`.

- **Network Repair** (#51): one click, first in the Qt tray's menu and in the Plasma popup (and in the applet icon's right-click menu), makes cellular the main connection and takes Wi-Fi and Ethernet out of the default route until you turn it off or it expires (2 hours by default). While it is on the icon changes (a dark disc, an amber ring, four cellular bars) and the tooltip says "Network Repair: cellular first, until HH:MM" or "no expiry". Turning it on asks first (the VPN will reconnect over cellular; cellular data is metered); turning it off never asks. It is the CLI's `cell-first` mode under the name the owner sees: the helper's verbs and JSON are unchanged. `HAMMUNITION_UPLINK_CLI` names the manager's CLI by absolute path (default search unchanged), for a machine where the `quectel-usbnet` on `PATH` is an older one without `uplink`.
- **Uplink control** (#51): an emergency switch next to the radio switches, in the Plasma applet, the Qt tray and `hammunition-devctl`. The new Controls group has **Auto** (Ethernet, then Wi-Fi, then cellular) and **Network Repair**, a duration for Network Repair (30 minutes, 1, 2, 4 or 8 hours, or no expiry; 2 hours by default), and an indicator that says where the routes are and when Network Repair ends, in local time. Network Repair asks first because it uses mobile data; Auto never does. When the CLI is missing or fails the group says so plainly and changes nothing. New helper verbs (contract 1, additive): `uplink state`, `uplink auto`, `uplink cell-first [--for DURATION]`, calling `quectel-usbnet uplink ...` with fixed argv, as the user, never through pkexec or sudo, and reading the result back. Tested against a fake of the CLI contract; the parity test now also runs the applet's and the tray's wording in three time zones.

- Fix: a deeply nested flow mapping in the linger record or a devices/services data file no longer escapes the helper as `RecursionError`; the reader says the file is nested too deeply and treats it as unusable. Found by the weekly fuzz run of `fuzz_linger_record.py` (run 38209891448); `load_yaml` had the same hole.

- README: the helper's prerequisite now says when `hardware apply` writes the helper (only where no contract-1 helper answers), that the catalog units install it, and which device classes the engine catalog marks parkable (#12).
- Keep the suite board current: a `project-sync` caller for GYST v1.12.0 (Hammunition #362) adds this repository's issues and pull requests to the Renegade-Penguin board, sets status and done date, and reconciles weekly.
- The project moved from the `ChiefGyk3D` user to the `Renegade-Penguin` organization (Hammunition #359, epic #357): every suite repository URL, badge and link now points at the organization.
- GYST callers to v1.12.0 (every input they pass exists in v1.12.0; v1.11.0 to v1.12.0 changed only `project-sync.yml`).
- Code scanning, second pass: `devices.py` casts with the real `list[QuietVerb]` rather than a string, so the `QuietVerb` import is a visible use.
- The GYST callers move from v1.9.0 to v1.10.0 (a no-op for the called workflows: their inputs are identical).
- Fuzzing: Atheris targets under `fuzz/` for the root helper's parsers (the devices and services allow-lists, the lexical sysfs path guard, the kept-off udev rules reader, the linger record and polkit wrapper), run by GYST's `python-fuzz.yml` (v1.10.0) from `ci.yml` on pull requests and weekly; `tests/test_fuzz_targets.py` keeps them honest.
- Security and quality sweep of the CodeQL and Scorecard findings: the helper's modules no longer import each other in a ring (`model.py` holds the shared records, `engine.py` the engine-import gate, a test imports every module first in a fresh interpreter and asserts the import graph is acyclic); `atomic_write` refuses any group- or other-writable mode and the world-readable `0644` of the kept-off rules and the linger record is documented as a decision; the tests drop their mixed import forms; `SECURITY.md` and `.github/dependabot.yml` are added; the GYST callers move to v1.9.0.
- Move CI, the security scans and the release onto git-your-ship-together's reusable workflows (v1.9.0): `ci / CI green` and `shell / CI green` replace the applet, helper and shellcheck jobs, the Qt tray job stays local, the release gains cosign signatures and build provenance, and the Parrot install check moves to `scripts/parrot-install-check.sh` with its mirror retry unchanged.
- Retry the Parrot release install check across mirrors and report exhausted mirror failures without blocking publication.
- Clarify service status folding and start/stop/enable/disable read-back.
- Keep the Plasma applet's device, service and radio row models stable when a poll returns unchanged data.
- Correct README details on catalog installs, helper handover, lists and apply.

## [0.5.0] - 2026-10-02

Two changes: the device helper moves into this repository, and both front
ends gain a Controls panel (Devices, Services, Radios).

### The device helper moves here

- **The device helper moves here.** `hammunition-devctl`, the one root helper
  every front end calls, comes from the Hammunition engine (its D-056) into
  this repository as the package `devctl/hammunition_devctl`, with its tests.
  `docs/contract.md` is its interface, versioned: `--version` prints
  `hammunition-devctl contract 1`. The engine's verbs (`state`, `park`,
  `wake`, `linger`, `time mode`, `time state`) keep their argv, exit codes
  and JSON byte for byte, and a test pins that against the Qt tray's own argv.
- **New verbs, contract 1.** `services state` and `services start|stop|enable|disable NAME`
  (user scope as you, system scope through pkexec and the same polkit
  action; a name outside the allow-list files is refused by name);
  `radio state` and `radio on|off wwan|wifi|bluetooth` (`nmcli` and
  `bluetoothctl`, no root, read back after the change); `state --with-source`
  (says whether the device list came from `/etc/hammunition/devctl-devices.yaml`
  or the engine's catalog).
- The `time` verbs delegate to the engine's `hammunition.gpstime` when the
  wrapper's interpreter can import it, and otherwise exit 2 saying the engine
  is not installed (the tray already shows that as "update Hammunition").
- Installing the helper: `install.sh` and `uninstall.sh` place and remove it
  (a root-owned copy under `/usr/local/lib`, the wrapper polkit authorises
  and the polkit action, with `sudo` asked once and only after the files are
  listed; `--interpreter`, `--no-helper`, `--helper-only`, `--force-helper`),
  and a third package, `hammunition-devctl`, joins the two `.deb`s. Both
  front-end packages recommend it. A wrapper written by the engine's
  `hardware apply` is never replaced or removed without `--force-helper`.
- CI: the whole test directory runs under pytest; a new job tests the helper
  on Python 3.11 and 3.13 from a real `pip install ./devctl`, with
  `mypy --strict`; the release checks the third package on Parrot.
### The Controls panel

- **One "Controls" panel, three groups**, worded identically in the Plasma
  applet and the Qt tray: **Devices** (today's rows, unchanged),
  **Services** and **Radios**.
- **Services**, from `hammunition-devctl services state`: per row a running
  switch and a "Start at login" checkbox; "not installed" and no switch for
  a unit that is not installed (the helper lists it as `not-found`, never
  omits it). A user-scope service runs the helper directly with no prompt; a
  system-scope service goes through `/usr/bin/pkexec` and the same polkit
  action as park and wake.
- **Radios**, from `hammunition-devctl radio state`: one switch each for
  WWAN, Wi-Fi and Bluetooth, run directly. A radio whose tool is absent
  shows the helper's reason and is disabled.
- **The 5 s poll asks for all four documents** (`state`, `time state`,
  `services state`, `radio state`), each with its own error and guard so no
  poll clears another's. A helper that lacks a verb shows one line,
  "update hammunition-tray", for that group, never an error.
- **A switch moves at once**; the next poll confirms or contradicts it; a
  failed verb puts it back and shows the helper's one-line error, and a
  dismissed password prompt puts it back silently.
- A poll that was already running when a verb began cannot undo the
  switch: each poll records which verbs had finished when it started, and
  only one that started after the last verb ended may drop the request. A
  failed poll after a verb drops it too, so an intent nothing can confirm
  is not shown for ever.
- A user service named like a poll (`state`, `radio`, `pkexec-...`) cannot
  be mistaken for one: the applet tells finished commands apart by their
  shape, not by what they contain.
- **Helper contract version 1** is the floor, recorded once
  (`CONTRACT_FLOOR`, in `controls.py` and `controlslogic.js`, held equal by
  test) and compared with each document's `version`.
- Nothing odd can reach a command: only the four service verbs and the three
  radio names, and a service name only in the helper's own shape (the
  Plasma applet builds a shell string from it).
- The Plasma popup is now a scroll view, and its heading reads "Controls".
- New: `qt/hammunition_tray_qt/controls.py` and
  `plasmoid/package/contents/ui/controlslogic.js` (both packaged), and a
  parity test over every new fixture, string, argv and dispatch case.

## [0.4.0] - 2026-10-01

- A **Time** section in both the Plasma applet and the Qt tray, for
  Hammunition's GPS time (D-058, Hammunition 0.18.0 or later): what the
  clock follows now (the network, the GPS, or holdover since a time in UTC),
  and the engine's four modes to choose from: automatic, prefer the GPS,
  network only, GPS only. Reading polls `hammunition-devctl time state`
  with no password; choosing a mode is one polkit prompt for
  `pkexec hammunition-devctl time mode MODE`, and no string but those four
  reaches it.
- Greyed, with the reason, when the GPS cannot feed the clock: ntpsec is
  not the time daemon (the modes are disabled then, since the engine would
  refuse them), or the receiver is parked while the mode would use it.
- An engine older than 0.18.0 is said once, as the section's one line
  ("Update Hammunition to 0.18.0 or later…"), never as an error on every
  poll; the poll keeps asking, so updating the engine brings the section in
  without logging out.
- The tooltip notes a machine with no hardware clock (RTC).
- Missing ntpd grants are noted without telling anyone to run
  `hammunition hardware apply`: on a machine without gpsd, apply declines
  them, so they stay missing however often it runs.
- The two front ends' wording and rules are one module each,
  `timelogic.js` and `timelogic.py`, and a test runs both over the same
  helper outputs and fails on any difference. CI now requires node for it.

## [0.3.0] - 2026-09-28

- **`hammunition-tray-qt`**, a second package from the same build: the
  applet's switch as a Qt tray icon for Xfce, LXQt, LXDE, MATE and Cinnamon.
  Same helper, same prompts, same texts; one menu item per parkable device,
  Forget for an unplugged kept one, one kept-off notice per login. Starts at
  login everywhere except Plasma (`NotShowIn=KDE;`), and exits 0 with one
  line on stderr where there is no system tray. Depends on `python3 (>= 3.11)`,
  `python3-pyqt6` and `pkexec | policykit-1`.
- **The applet's park and wake errors are shown again.** Every action is
  followed at once by a re-read of the device state, which cleared the one
  error line the two shared, so a failed action's error vanished as it
  appeared. An action's error now stays until the next action.
- Both front ends run `/usr/bin/pkexec` by its absolute path, and both say
  so when no polkit authentication agent is running, naming the package
  that provides one; any other dismissed or refused prompt stays silent.
- When pkexec finds no polkit authentication agent, the applet and the
  tray say so in one line and name an agent package, instead of every click
  silently doing nothing. Other dismissed or refused prompts stay silent.
- The release builds, checksums, installs and removes both packages.

## [0.2.0] - 2026-09-28

- A device the engine kept off across a reboot now reads "kept off" in the
  list, and a device that is kept but no longer plugged in reads "kept off,
  not attached" with no switch, since there is nothing to park or wake.
- **Forget** on an absent kept device clears its kept flag, dropping it off
  the list.
- One desktop notice per login naming any device that came back kept off.
- Depends on `qml6-module-org-kde-notifications`.

## [0.1.0] - 2026-09-27

- A switch per parkable device, through Hammunition's polkit-gated helper.
- The penguin icon on Hammunition Hill's disc, grey when anything is parked.
- A Debian package, so Hammunition can install the applet.
