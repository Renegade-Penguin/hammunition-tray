# The device helper's contract (version 1)

`hammunition-devctl` is the one program in the Hammunition suite that
changes a device, a service or a radio on a person's behalf. The Plasma
applet, the Qt tray, the engine's CLI and its generated menu entries all go
through it, so there is one privileged path to review rather than four.

This file is the interface. A front end is written against it, and the
helper's tests pin it. **If a shape here changes, `CONTRACT` in
`devctl/hammunition_devctl/__init__.py` and this file change in the same
commit**, and a front end's floor moves with it.

## Where it lives

- Installed path, fixed: `/usr/local/libexec/hammunition-devctl` (a small
  `/bin/sh` wrapper). The polkit action annotates exactly this path, so a
  caller never looks for it anywhere else and never discovers another.
- General polkit action: `com.chiefgyk3d.hammunition.devctl`
  (`/usr/share/polkit-1/actions/com.chiefgyk3d.hammunition.devctl.policy`),
  `allow_active` = `auth_self_keep`, `allow_any` and `allow_inactive` =
  `auth_admin`.
- Modem recovery uses `/usr/bin/pkexec /usr/local/libexec/hammunition-devctl-modem`, with no arguments. Its separate `com.chiefgyk3d.hammunition.devctl.modem` action uses `auth_self` for each active-session request. The general wrapper refuses `modem reset`.
- Privileged calls are `/usr/bin/pkexec /usr/local/libexec/hammunition-devctl
  VERB ...`, by absolute path. Unprivileged calls run the wrapper directly.

## Version and floor

```
$ hammunition-devctl --version
hammunition-devctl contract 1
```

One line, the word `contract` and an integer. The integer is the contract
number of this file (`1` here); it rises only when a shape or a verb's
meaning changes incompatibly, and a verb or a field *added* to version 1
does not raise it. A front end records the lowest contract it needs in one
place and compares it with this number.

A helper that predates `--version` (the engine's own copy, before this
repository carried the helper) exits 2 with an argparse error on it. A front
end treats that as contract 0: `state`, `park`, `wake`, `linger`, `time mode`
and `time state` work; `services`, `radio` and `--version` do not. A helper
that has `--version` but lacks a verb a front end asks for answers it with
exit 2 and an argparse "invalid choice" on stderr and nothing on stdout.

## Exit codes (every verb)

| code | meaning |
|---|---|
| 0 | done, and for a change the effect was read back and matches |
| 1 | the change was attempted and failed or could not be verified; the reason is on stderr, lines starting `unverified:` or `error:` |
| 2 | refused before anything happened: unknown or ambiguous name, a name not in an allow-list, wrong scope, the engine not installed, a verb that needs root (`park`, `wake`, `linger`, `time mode`, a system-scope `services` change) run without it; the reason is on stderr, `error: ...` |
| 126, 127 | not the helper: pkexec's own (dismissed or refused prompt, no authentication agent). Front ends already treat both as "nothing was written" |

stdout is empty on exit 1 and 2 except where a verb's section says
otherwise. Reading verbs always print exactly one JSON document and
nothing else on stdout; diagnostics go to stderr as `note: ...` lines and do
not change the exit code.

## Which verbs need pkexec

| verb | pkexec |
|---|---|
| `--version` | no |
| `state`, `state --with-source` | no |
| `time state` | no |
| `services state` | no |
| `services start\|stop\|enable\|disable NAME`, a **user**-scope name | no (`systemctl --user`, as the caller) |
| `services start\|stop\|enable\|disable NAME`, a **system**-scope name | **yes** |
| `radio state` | no |
| `radio on\|off wwan\|wifi\|bluetooth` | no |
| `uplink state` | no |
| `modem state` | no |
| `modem reset` | **yes** |
| `gps state` | no |
| `gps recover` | **yes** |
| `uplink auto`, `uplink cell-first [--for DURATION]` | no (the manager runs as the caller; never pkexec or sudo) |
| `park NAME[@ADDR] [--until-reboot]`, `wake NAME[@ADDR]` | **yes** |
| `linger on\|off` | **yes** |
| `time mode MODE` | **yes** |

Which scope a service has is in its row from `services state` (`scope`,
and `root` which is `true` exactly for the system scope). A system-scope
verb run without root exits 2; a user-scope verb run as root exits 2: a
user's services are never driven from a root process.

## Unchanged verbs (they were the engine's; their argv and output are
byte-compatible with it)

### `state`

Argv `state`. stdout: one JSON array, always, empty as `[]`. One row per
parkable attached device, then one per kept-off device that is not attached:

```json
[{"name": "gnss-ublox", "summary": "u-blox GNSS receiver", "address": "1-4",
  "identifier": "1546:01a8", "method": "usb_deauthorize",
  "parked": false, "kept": false, "attached": true}]
```

`parked` is `null` for an unattached kept row. `name` matches
`[a-z0-9][a-z0-9-]*`; `address` is a USB bus address (`1-4`, `3-1.2.4`).
Where the device list came from (below) is **not** in this output, which
stays an array; ask for it with:

### `state --with-source` (new)

stdout: one JSON object.

```json
{"kind": "state", "version": 1, "source": "file", "devices": [ ...the rows above... ]}
```

`source` is `"file"` (`/etc/hammunition/devctl-devices.yaml`),
`"engine-import"` (the file is absent and the Hammunition engine's catalog
was read instead) or `"none"` (neither: `devices` is `[]`). When it is not
`"file"` the plain `state` also prints one `note:` line to stderr.

### `park NAME[@ADDR] [--until-reboot]`, `wake NAME[@ADDR]`

Argv exactly as before. `NAME` is the catalog name, `NAME@ADDRESS` when two
of a kind are attached. Nothing but a name crosses the boundary: the helper
re-reads the USB bus and the device list and derives every path itself.
`wake` of a device that is kept off and not attached is a forget (the entry
is removed, nothing is written to sysfs). stdout empty. Exit 0 / 1 / 2 as
above; a refusal (not parkable, ambiguous) is exit 2 with the attached
candidates named.

### `linger on|off`

Acts only on the calling account (`PKEXEC_UID`, never an argument). stdout:
one sentence saying what was done or why nothing was. It records whether
Hammunition turned linger on in `/etc/hammunition/linger.yaml`, and `off`
only undoes linger Hammunition turned on.

### `time mode MODE`, `time state`

`MODE` is one of `auto`, `prefer-gps`, `ntp-only`, `gps-only`. `time state`
prints one JSON object with the 13 keys `mode`, `mode_set`, `daemon`, `gps`,
`following`, `offset_ms`, `last_sync`, `last_source`, `holdover_seconds`,
`rtc`, `grants`, `dhcp_config`, `problems` (the engine's D-058 document).
**These two verbs are the engine's**: the helper delegates to
`hammunition.gpstime` when it can import it and otherwise exits 2 with
`error: the Hammunition engine is not installed ...`, with one read-only
fallback for `time state`: when `chrony.service` or `chronyd.service` is
active and `chronyc` is installed (and either the engine is not installed or
the engine reports `daemon: null` because `ntpsec` is not active), `time state`
returns the same 13-key JSON document with `daemon: "chrony"`, `mode: "auto"`,
`mode_set: false`, and network peer names normalized to `"network"` (never
leaking NTP server hostnames or IP addresses). `time mode` remains engine-only.
As root it imports the
engine only from a tree no account but its owner can write (the same D-056
rule for engine imports: refused when group- or other-writable,
a `warning:` when one non-root account owns it). The wrapper checks the
interpreter, entry and helper package paths and their unresolved and resolved
ancestors before Python starts: each must be root-owned and not group- or
other-writable. A refused engine import answers exit 2. A front end already
treats exit 2 from `time state` as "update or install Hammunition". Whether
the engine is importable depends on the interpreter the wrapper runs
(`install.sh --interpreter`).

## New verbs

### `services state`

Argv `services state`. No pkexec. stdout, one document:

```json
{"kind": "services", "version": 1,
 "services": [
   {"name": "gps-tether", "unit": "hammunition-gps-tether.service", "scope": "user",
    "description": "GPS position for QMapShack and the browser map on 127.0.0.1",
    "active": "active", "enabled": "enabled", "root": false},
   {"name": "gpsd", "unit": "gpsd.socket", "scope": "system", "description": "the GPS daemon (socket-activated)", "active": "active", "enabled": "enabled", "root": true},
   {"name": "time", "unit": "ntpsec.service", "scope": "system", "description": "the clock", "active": "active", "enabled": "enabled", "root": true},
   {"name": "gps-resume", "unit": "hammunition-gps-resume.service", "scope": "system", "description": "re-adds the receiver to gpsd after sleep", "active": "inactive", "enabled": "not-found", "root": true},
   {"name": "rig", "unit": "hammunition-rigctld.service", "scope": "user", "description": "rigctld for this operator", "active": "inactive", "enabled": "not-found", "root": false}
 ],
 "linger": {"state": "off", "ours": false}}
```

- Every key of a row is always present. `active` is one of `active`,
  `inactive`, `failed`, `activating`, `unknown`; `enabled` is one of
  `enabled`, `disabled`, `static`, `not-found`, `unknown`.
- **A unit that is not installed is listed, with `enabled: "not-found"`
  (and `active: "inactive"`), never omitted.** A front end shows it as "not
  installed".
- `static` stands for any unit with no `[Install]` of its own (systemd's
  `static`, `indirect`, `generated`, `transient`, `alias`); a runtime
  enable counts as `enabled`.
- `masked`, `masked-runtime`, `linked`, `linked-runtime` and `bad` unit-file
  states fold to `enabled: "unknown"`. `enable` is verified only by
  `enabled`; `disable` is verified by any other state, so `unknown` after
  `disable` counts as disabled.
- Rows are the system file's, in file order, then the user file's. The order
  carries no meaning; a front end sorts to taste. A name is unique across
  both files: a user row whose name a system row already has is dropped (and
  noted on stderr).
- `linger.state` is `on`, `off` or `unknown` (logind could not be asked, for
  one: the account is not logged in under logind); `ours` is `true` when
  `/etc/hammunition/linger.yaml` says Hammunition turned it on for this uid.
- Under root the user file is not read: only system rows are listed.

### `services start|stop|enable|disable NAME`

Argv `services VERB NAME`, `VERB` one of `start`, `stop`, `enable`,
`disable`. `NAME` is a row's `name`. For a user-scope name the helper runs
`/usr/bin/systemctl --user VERB UNIT` as the caller; for a system-scope name
it runs `/usr/bin/systemctl VERB UNIT` and must be running as root (through
pkexec). `systemctl` and `loginctl` are always started by absolute path:
nothing found through a `PATH` is run with root's authority.

- `NAME` that is in neither allow-list file: exit 2, `error: 'NAME' is not a
  service Hammunition controls`.
- The name is in a file but the unit is not installed (`LoadState` is
  `not-found`): exit 2, `error: ... is not installed`.
- The verb's effect is read back (`start`: `active` or `activating`; `stop`:
  neither `active` nor `activating` afterwards; `enable`: `enabled`;
  `disable`: not `enabled`). An `activating` unit, for example during an
  automatic restart, counts as not stopped. A mismatch or a failing
  `systemctl` is exit 1, `unverified:` or `error:` on stderr.
- stdout is empty on success.
- Nothing in the argv is ever a unit name or a command: the unit comes
  from the allow-list row, and the verb is one of four words.

### `radio state`

Argv `radio state`. No pkexec. stdout, one document:

```json
{"kind": "radios", "version": 1,
 "radios": [
   {"name": "wwan", "present": true, "enabled": true, "method": "nmcli", "detail": "cdc-wdm0"},
   {"name": "wifi", "present": true, "enabled": true, "method": "nmcli", "detail": "wlan0"},
   {"name": "bluetooth", "present": true, "enabled": true, "method": "bluetoothctl", "detail": ""}
 ]}
```

Always three rows, in that order. `present` is false, and `enabled` false,
when the tool that answers is not installed (`detail` is then `nmcli is not
installed` or `bluetoothctl is not installed`), when it fails
(`detail` says so), or when it reports no such radio (`wwan` and `wifi`: no
NetworkManager device of that type). `detail` is free text for a person: the
device names for `nmcli`, `blocked by rfkill` for a bluetooth controller
that is blocked, otherwise `""`. No address, serial or hostname is ever put
in it.

### `radio on|off wwan|wifi|bluetooth`

Argv `radio on|off NAME`. No pkexec; run as root it exits 2 (a radio switch
is the calling user's session, and polkit already lets an active local
session do it). Fixed argv per radio, nothing else is ever run:

| radio | command |
|---|---|
| `wwan` | `nmcli radio wwan on\|off` |
| `wifi` | `nmcli radio wifi on\|off` |
| `bluetooth` | `bluetoothctl power on\|off` |

rfkill is never written. The result is read back with the same reads as
`radio state`; a mismatch is exit 1 `unverified:`. A radio whose tool is
absent is exit 2. stdout is empty on success.

### `modem state`

Argv `modem state`. No pkexec. stdout, one document:

```json
{"kind": "modem", "version": 1, "state": "not-detected", "detail": "..."}
```

`state` is `detected` (`mmcli -L` lists a modem), `not-detected` (it lists
none while a USB device with vendor id `2c7c` is present in sysfs, matched by
id and never by bus path), `absent` (neither), or `unknown` (`mmcli` is
missing or fails: nothing is offered). `detail` is a fixed sentence.

### `modem reset`

The dedicated wrapper accepts no arguments and invokes `modem reset`. pkexec; without root it exits 2. Runs
one fixed command, run as a transient systemd service named `hammunition-modem-reset` (its cgroup is killed and seen empty before the verb returns, so a child cannot outlive it by leaving the process group, except for the `stuck` outcome below: when the unit is not seen stopped within the bounded wait the verb returns anyway (the whole verb returns within about eight minutes: at most 15 s before the run, 330 s of run, 130 s of wind-down shared by the stopped-check, the record read and the cleanup, and a few seconds reaping the client), and systemd's refusal to start a second unit of the same fixed name is then what prevents an overlap), `/usr/bin/timeout --kill-after=10 300 /usr/local/libexec/quectel-usbnet
recover --yes`, under the lock the resume hook uses, and only when that file
is a regular file owned by root that only root can write and every directory
above it, up to `/`, is a real directory owned by root that only root can write
(checked again just before the run). `recovered` also needs a modem listed by
`mmcli -L` after the tool exits 0 and a "recovered at rung" or "already healthy"
line; otherwise `still-down` or `power-cycle`. Always exactly one stdout line, `outcome: NAME` (`recovered`
adds ` rung=1|2|3|4|4b|5|none`), and:

| outcome | exit | meaning |
|---|---|---|
| `recovered` | 0 | the tool says so and a modem is now listed |
| `still-down` | 1 | not recovered, the device is still on the USB bus |
| `power-cycle` | 1 | not recovered, no Quectel device is on the bus: only a full power cycle is left |
| `timeout` | 1 | stopped after 300 seconds |
| `tool-missing` | 2 | the recovery tool is not installed |
| `unsafe` | 2 | the tool or the lock file failed the ownership test |
| `busy` | 2 | a recovery is already running |
| `no-containment` | 2 | this system cannot run the recovery in its own systemd unit (systemd is not init, or the unit would not start); nothing was run |
| `stuck` | 1 | the unit was killed repeatedly but was not seen stopped within 120 seconds of the run's end; the lock is let go, and systemd's refusal to start a second unit of the same name is what stops an overlap |

The tool's own output is never passed on. Exit 2 also puts `error: ...` on
stderr. This is the one verb whose stdout is not empty on exit 1 and 2.

### `gps state`

Argv `gps state`. No pkexec. stdout, one JSON document with 16 fixed keys:

```json
{"status": "ok", "fix_mode": "3d", "satellites_used": 9,
 "satellites_visible": 12, "hdop": 0.9, "pdop": 1.4, "epx_m": 2.1,
 "epy_m": 2.4, "pps": true, "device": "/dev/ttyACM0", "grid4": "FN31",
 "grid6": "FN31pr", "utc": "2026-12-21T20:00:00Z", "age_seconds": 1.2,
 "stale": false, "gpsd_running": true}
```

- `status` is one of `ok`, `no-fix`, `silent`, `parked`, `absent`, `gpsd-down`,
  `error`. `fix_mode` is one of `none`, `no-fix`, `2d`, `3d`, `unknown`.
- **OPSEC**: `grid4` and `grid6` are computed in memory from finite TPV
  coordinates; raw `lat` and `lon` are never emitted on stdout, stderr, or in
  logs.
- `pps` is `true` only when `/dev/pps*` contains a non-symlink character
  device.
- Local `gpsd` is queried read-only on `127.0.0.1:2947` with bounded timeout
  (1.5 s), byte cap (65536 bytes), and line cap (64 lines) only when
  `/run/gpsd.sock` exists as a non-symlink Unix socket. Read-only telemetry
  never drives any privileged action.
- `stale` is `true` when `age_seconds > 30.0`, when a 2D/3D fix has no valid
  bounded timestamp (`age_seconds` is `null`), or when `status == "silent"`.

### `gps recover`

Argv `gps recover`. pkexec (general wrapper, never the modem wrapper); without
root it exits 2. Resolves the catalogued `gps-receiver` from the USB bus:

- Refuses with exit 2 (`error: gps-receiver is parked; wake it first`) if the
  receiver is parked; it never auto-wakes a parked receiver.
- Never reads TCP 2947.
- Validates `/run/gpsd.sock` via `lstat` (must exist, not be a symlink, be a
  Unix socket, and as root be root-owned and not group/other-writable inside a
  root-owned non-group/other-writable parent directory), resolves absolute
  `gpsdctl`, discovers tty devices strictly under the receiver's sysfs node,
  and validates `/dev/<tty>` via `lstat` (non-symlink character device) before
  mutating any power state.
- If `method == "usb_deauthorize"` and `<sysfs_path>/power/control` exists,
  writes `"on"` via `power.guard` and verifies read-back only after all
  read-only prerequisites succeed.
- Runs `/usr/sbin/gpsdctl remove /dev/<tty>` (best-effort) followed by
  `/usr/sbin/gpsdctl add /dev/<tty>` with a minimal allow-list environment
  pinning `PATH` and `GPSD_SOCKET` to the validated socket path. Problems exit
  1 with `unverified:` lines.

### `uplink state`

Argv `uplink state`. No pkexec. stdout, one document:

```json
{"kind": "uplink", "version": 1, "present": true, "mode": "cell-first",
 "owner": "cell", "until": "2026-11-24T14:30:00Z", "since": "2026-11-24T12:30:00Z",
 "detail": ""}
```

Always these eight keys. The helper reads `quectel-usbnet uplink status --json`
(the link-priority manager, ChiefGyk3D/quectel-usbnet issue 25) and passes on
only what it recognizes; the CLI's per-link table is not passed on.

- `mode` is `auto` (Ethernet, then Wi-Fi, then cellular) or `cell-first`
  (cellular holds the default routes until `until`); `""` when `present` is
  false.
- `owner` is the link holding the default routes: `ethernet`, `wifi`, `cell`
  or `none` (a name this helper does not know reads as `none`); `""` when
  `present` is false.
- `until` and `since` are an ISO 8601 stamp with an offset
  (`YYYY-MM-DDTHH:MM:SS[.ffffff]Z` or `+HH:MM`), or `null`. `until` is `null`
  for `auto` and for a `cell-first` with no expiry.
- `present` is false, with `mode` and `owner` `""`, `until` and `since` null
  and a one-line `detail`, when `quectel-usbnet` is not installed (`detail`
  is `quectel-usbnet is not installed`), exits non-zero (its first stderr
  line is in `detail`), or prints a status this helper does not recognize.
  The exit code is still 0: a front end shows `detail` as "not available"
  and offers nothing to press. It is the same shape as an absent radio tool.
- The CLI is found on `PATH`, then in `~/.local/bin`, and run by the absolute
  path it was found at. `HAMMUNITION_UPLINK_CLI`, when set and not empty,
  names it instead, by absolute path (for a machine where the `quectel-usbnet`
  on `PATH` is an older one without `uplink`): that file, which must be
  executable, or "not available", never a fallback to another. The same
  argv (`uplink status --json`, `uplink auto`, `uplink cell-first --for D`)
  is run against it.
- **Network Repair** is the name front ends show for `mode` `cell-first`
  ("Network Repair: cellular first, until HH:MM" or "no expiry"). It is a
  label only: the mode, the verbs and every key stay as written here.

### `uplink auto`, `uplink cell-first [--for DURATION]`

Argv `uplink auto` or `uplink cell-first [--for DURATION]`. No pkexec: run as
root it exits 2 (the manager is the calling user's own). `DURATION` is `0`
(no expiry) or a whole number of minutes or hours, `30m` or `2h`, at most four
digits; anything else is exit 2 with `error:` and nothing is run. With no
`--for` the helper sends `--for 2h` itself, so its default does not depend on
the manager's. The words run are fixed:

| mode | command |
|---|---|
| `auto` | `quectel-usbnet uplink auto` |
| `cell-first` | `quectel-usbnet uplink cell-first --for DURATION` |

The status is read first: a CLI that is absent or cannot say its state is exit
2 (`error: ... not available: ...`) and no switch is run. The result is read
back with the same read as `uplink state`: a `mode` that does not match, or a
`cell-first` whose `until` is null exactly when a duration other than `0` was
asked for, is exit 1 `unverified:`. A CLI that exits non-zero is exit 1 with
its first stderr line. stdout is empty on success.

## The three data files

The helper never takes an allow-list, a unit name, a device or a path as an
argument. It reads these, and a name that is not in them is refused by
name. All three are YAML; each carries `version: 1`. A file that is absent
is not an error (an empty list, and `state --with-source` says where the
devices came from); a file that cannot be parsed is reported on stderr as a
`note:` and treated as empty, never half-read.

**Root-read files must be trusted.** When the helper runs as root it reads
the two `/etc/hammunition/` files (and `/etc/hammunition/linger.yaml`) only
after checking, on the open file, that each is a regular file owned by root
and not writable by group or other, in a directory that is the same; a
symlink is never followed. One that fails is refused with a `note:` and
treated as empty. The user file is never read by a root process.

### `/etc/hammunition/devctl-services.yaml` (system scope)

Written by the Hammunition engine's `hardware apply`; 0644 root.

```yaml
version: 1
services:
  - name: gpsd
    unit: gpsd.socket
    scope: system
    description: the GPS daemon (socket-activated)
```

### `~/.config/hammunition/devctl-services.yaml` (user scope)

(`$XDG_CONFIG_HOME/hammunition/` when set.) Written by the engine when it
installs a catalog unit that has a `user_services` block; 0600, the
caller's.

```yaml
version: 1
services:
  - name: gps-tether
    unit: hammunition-gps-tether.service
    scope: user
    description: GPS position for QMapShack and the browser map on 127.0.0.1
```

Row rules, checked on read; a row that breaks one is dropped with a
`note:` naming it and the rest are kept:

- `name` matches `[a-z0-9][a-z0-9-]{0,63}`.
- `unit` matches `[A-Za-z0-9][A-Za-z0-9:_.@-]{0,127}\.(service|socket|timer|path)`:
  it cannot begin with `-`, so it can never be read as an option.
- `scope` is `system` or `user`, and agrees with the file it is in.
- `description` is a string of at most 200 characters, free of control
  characters.

### `/etc/hammunition/devctl-devices.yaml` (parkable devices)

Written by the engine's `hardware apply` from every catalogued device or
class that has a `power_control` block; 0644 root.

```yaml
version: 1
devices:
  - name: gps-receiver
    summary: u-blox GNSS receiver
    method: usb_deauthorize
    quiet: []
    usb_ids:
      - {vendor: "1546", product: "01a8"}
      - {vendor: "0403", product: "6001", product_string: "FT232R USB UART"}
```

- `method` is `usb_deauthorize` or `pci_runtime`; the latter, and any
  non-empty `quiet`, are accepted into the file and **refused when a verb
  would act on the device** (D-056), exactly as the engine does.
- `usb_ids` lists only confirmed identifiers, four lowercase hex digits each.
  `product_string` is present only for an identifier the catalog records as
  shared between products; a device the bus reports with a different
  product string than that is not a match, and when the bus reports none the
  identifier alone matches. An entry with `vendor` alone (`product` absent)
  matches any product of that vendor.
- A device matched by two entries is listed once per entry, as the engine
  always did; `NAME@ADDRESS` is how two of a kind are told apart.

When this file is absent the helper falls back to importing the engine
(`hammunition.cli.main.find_catalog`, `hammunition.manifest.load`) and
building the same list from the catalog, reports `source: "engine-import"`,
and finds nothing (`source: "none"`) when the engine is not importable
either.

## What the helper will never do

- Run a command whose words come from input. Every verb has fixed argv; the
  only variable parts are a unit name taken from an allow-list row, a
  username taken from the account database, and a sysfs path built from a
  bus address the helper read itself.
- Write anywhere but the two sysfs files `authorized` and `power/control`
  directly under a USB or PCI device node, the kept-off udev rules file
  `/etc/udev/rules.d/66-hammunition-kept.rules`, `/etc/hammunition/linger.yaml`,
  and (by delegating to the engine) the GPS time files.
- Read a station value. Parking a GPS has nothing to do with a callsign.
