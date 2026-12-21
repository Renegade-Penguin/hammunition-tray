# SPDX-FileCopyrightText: Copyright (C) 2026 Renegade Penguin LLC
# SPDX-License-Identifier: GPL-3.0-or-later

"""Parking and waking a catalogued device.  D-056.

Turning a ``power_control`` block into the exact sysfs writes it means, and
performing them with the effect verified afterwards rather than the exit
status trusted (D-031).

**What persists is intent, not state.** A parked device stays parked through
one udev rule per device in `KEPT_RULES`, applied by udev as the device
appears. Whether a device *is* parked is still read from sysfs by
:func:`parkable`; the file only says what the operator asked for, and `state`
reports both.

**Nothing here knows about polkit, argparse or the tray.** It is given matched
devices and returns writes. The privileged boundary is
:mod:`hammunition_devctl.devctl`; the surfaces are the engine's CLI, its menu
and the tray. All of them go through the same planner so all of them
disclose the same thing.
"""

from __future__ import annotations

import contextlib
import os
import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from hammunition_devctl import datafiles, run
from hammunition_devctl.model import DeviceEntry, Match, PowerMethod, QuietVerb
from hammunition_devctl.rootfiles import atomic_write, dir_lock

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Callable, Iterable, Mapping


__all__ = [
    "ALLOWED_ROOTS",
    "DEV_ROOT",
    "GPSD_SOCKET",
    "KEPT_RULES",
    "KeptEntry",
    "Parkable",
    "PowerError",
    "PowerPlan",
    "Write",
    "ensure_gps_attached",
    "execute",
    "guard",
    "kept_entry",
    "parkable",
    "parse_kept",
    "plan_forget",
    "plan_park",
    "plan_wake",
    "read_kept",
    "render_kept",
]

ALLOWED_ROOTS: tuple[str, ...] = ("/sys/bus/usb/devices", "/sys/bus/pci/devices")
"""The only directories a device node may sit directly beneath.

Two, not one, because ``pci_runtime`` is schema-valid now and its helper
support lands with the card that proves it. A root added here without a
method that uses it widens the guard for nothing.

Annotated as ``tuple[str, ...]`` rather than left to inference: a
``tuple[str, str]`` would make ``monkeypatch.setattr(power, "ALLOWED_ROOTS",
(*power.ALLOWED_ROOTS, str(tmp_path)))`` in the test fixture a type error the
moment anyone runs mypy over the tests, for a widening this module's own
tests need to do honestly.
"""

WRITABLE_LEAVES = ("authorized", "power/control")
"""The only files this module ever writes under a device node.

guard() pins the leaf as well as the root because a node's own contents are
not safe by virtue of being under it: every USB node carries kernel-made
symlinks -- driver/unbind, subsystem/drivers_probe, driver/module/parameters
-- that are root-writable and would otherwise pass a root-only check. Two
filenames is the whole legitimate surface, so naming them closes the class.
"""


KEPT_RULES = "/etc/udev/rules.d/66-hammunition-kept.rules"
"""The one file outside sysfs this module writes: devices kept parked across
reboots. udev applies it as a device appears, so nothing runs at boot. Named
66 to run after Hammunition's own 65-hammunition.rules."""

KEPT_HEADER = (
    "# Written by hammunition-devctl (D-056): devices kept parked across reboots.\n"
    "# Change it with `hammunition hardware park` and `wake`, not by hand.\n"
)

_ADDRESS = re.compile(r"\d+-\d+(\.\d+)*")
_HEX4 = re.compile(r"[0-9a-f]{4}")
_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
_RULE = re.compile(
    r'ACTION=="add", SUBSYSTEM=="usb", ENV\{DEVTYPE\}=="usb_device", '
    r'KERNEL=="(?P<address>[^"]*)", ATTR\{idVendor\}=="(?P<vendor>[^"]*)", '
    r'ATTR\{idProduct\}=="(?P<product>[^"]*)", ATTR\{authorized\}="0"'
)
_NAME_LINE = "# kept: "


@dataclass(frozen=True)
class KeptEntry:
    """One device kept parked: the port it sits in and what it is."""

    name: str
    address: str
    vendor: str
    product: str

    def rule(self) -> str:
        return (
            f'ACTION=="add", SUBSYSTEM=="usb", ENV{{DEVTYPE}}=="usb_device", '
            f'KERNEL=="{self.address}", ATTR{{idVendor}}=="{self.vendor}", '
            f'ATTR{{idProduct}}=="{self.product}", ATTR{{authorized}}="0"'
        )

    def same_device(self, other: KeptEntry) -> bool:
        """Port and model together. The name is a label, not identity."""
        return (self.address, self.vendor, self.product) == (
            other.address,
            other.vendor,
            other.product,
        )


def _validated(entry: KeptEntry) -> KeptEntry:
    for field, value, pattern in (
        ("name", entry.name, _NAME),
        ("address", entry.address, _ADDRESS),
        ("vendor", entry.vendor, _HEX4),
        ("product", entry.product, _HEX4),
    ):
        if not pattern.fullmatch(value):
            raise PowerError(
                f"refusing to keep {entry.name!r} parked: its {field} {value!r} is not "
                f"the shape a USB {field} has, and nothing else may reach a udev rule "
                f"that root applies"
            )
    return entry


def kept_entry(p: Parkable) -> KeptEntry:
    """The entry that keeps ``p`` parked, from values read off the device."""
    vendor, _, product = p.identifier.lower().partition(":")
    return _validated(KeptEntry(p.name, p.address, vendor, product))


def render_kept(entries: Iterable[KeptEntry]) -> str:
    body = "".join(
        f"{_NAME_LINE}{e.name}\n{e.rule()}\n"
        for e in sorted(set(entries), key=lambda e: (e.address, e.vendor, e.product, e.name))
    )
    return KEPT_HEADER + body


def parse_kept(text: str) -> list[KeptEntry]:
    """Read the file back. A line this module did not write is a refusal, never
    skipped: rewriting a file that holds somebody else's rule would delete it."""
    header = set(KEPT_HEADER.splitlines())
    entries: list[KeptEntry] = []
    pending: str | None = None
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip() or line in header:
            continue
        if line.startswith(_NAME_LINE) and pending is None:
            pending = line[len(_NAME_LINE) :]
            continue
        match = _RULE.fullmatch(line)
        if pending is None or match is None:
            raise PowerError(
                f"{KEPT_RULES} line {number} was not written by Hammunition: {line!r}. "
                f"Refusing to rewrite a file holding a rule it does not own; move that "
                f"line to a file of its own and try again."
            )
        entries.append(
            _validated(KeptEntry(pending, match["address"], match["vendor"], match["product"]))
        )
        pending = None
    if pending is not None:
        raise PowerError(f"{KEPT_RULES} ends with '# kept: {pending}' and no rule after it")
    return entries


class PowerError(Exception):
    """A park or wake could not be planned or performed."""


@dataclass(frozen=True)
class Write:
    """One sysfs file and the value to put in it."""

    path: str
    value: str


@dataclass(frozen=True)
class PowerPlan:
    """The ordered writes a park or wake means, and the consumers to hush."""

    writes: tuple[Write, ...]
    quiet: tuple[QuietVerb, ...]
    restore: bool
    """False on a park (hush the consumer), True on a wake (restore it)."""
    keep: KeptEntry | None = None
    """On a park: the entry to add so the device stays parked. None with --until-reboot."""
    forget: KeptEntry | None = None
    """On a wake, a forget or a park --until-reboot: the entry to remove, if it is there."""


@dataclass(frozen=True)
class Parkable:
    """A catalogued device, attached now, that can be parked."""

    name: str
    summary: str
    method: PowerMethod
    quiet: tuple[QuietVerb, ...]
    sysfs_path: str
    identifier: str
    """``vendor:product`` as the bus reported it, so a caller can confirm the
    node still holds the same device before writing to it."""

    parked: bool

    @property
    def address(self) -> str:
        """The bus address alone (``1-4``), which is what distinguishes two
        devices of the same class and so what the operator types."""
        return Path(self.sysfs_path).name


def guard(path: str) -> str:
    """Refuse any path that is not one of ``WRITABLE_LEAVES`` inside a device
    node under an allowed root.

    **The trap this exists for is that a real device node is itself a
    symlink.** ``/sys/bus/usb/devices/1-4`` points into
    ``/sys/devices/pci0000:00/…``, so the obvious containment check --
    ``Path(p).resolve().is_relative_to(root)`` -- refuses every device on the
    machine. Written the other obvious way, without resolving, it accepts
    ``…/devices/../../../etc/shadow``.

    So neither: the *lexical* path is normalised without touching the
    filesystem (``os.path.normpath`` collapses ``..`` textually), and the
    result must sit strictly below one of the roots. What the node is a
    symlink to is then irrelevant, because we never followed it.

    **Sitting under a root is not enough on its own.** Every USB node carries
    kernel-made symlinks -- ``driver``, ``subsystem``, ``remove`` -- and
    writing to what is reachable through them (``driver/unbind``,
    ``subsystem/drivers_probe``) is root-writable and has nothing to do with
    parking a device. A *suffix* test on ``WRITABLE_LEAVES`` is not enough
    either: ``driver`` and ``subsystem`` are themselves symlinks, so
    ``<address>/driver/authorized`` ends in a permitted leaf while pointing
    clean out of the node it claims to be inside. The check below is
    structural instead -- the path under the root must be *exactly* one
    address component followed by one of ``WRITABLE_LEAVES``, nothing more
    and nothing fewer, so no intermediate segment gets to ride a permitted
    leaf name out of the node.
    """
    normalised = os.path.normpath(path)
    for root in ALLOWED_ROOTS:
        prefix = root.rstrip("/") + "/"
        if not normalised.startswith(prefix):
            continue
        rest = normalised[len(prefix) :].split("/")
        # `rest` must be the node's address (one non-empty component -- a PCI
        # address like `0000:00:14.0` is one component too, `:` and `.` are
        # not separators) followed by exactly one of the two writable
        # leaves. Anything shorter, longer, or with an empty component from
        # a stray slash is not a shape this module ever writes to.
        if len(rest) >= 2 and rest[0] and "" not in rest:
            leaf = "/".join(rest[1:])
            if leaf in WRITABLE_LEAVES:
                return normalised
        raise PowerError(
            f"{path!r} is not one of the files this module writes "
            f"({', '.join(WRITABLE_LEAVES)}). A device node carries kernel-made "
            f"symlinks -- driver/unbind, subsystem/drivers_probe -- that sit "
            f"under the same root and are not ours to write to."
        )
    raise PowerError(
        f"{path!r} is outside the device roots this may write to "
        f"({', '.join(ALLOWED_ROOTS)}). A power-control write goes to a device "
        f"node and nowhere else; refusing before any write, not after."
    )


def _guard_kept(path: str) -> str:
    """The rules file and nothing else: an exact match against `KEPT_RULES`.

    Deliberately not a branch of :func:`guard`. guard() is also the check
    :func:`execute` runs on every sysfs write, so admitting the rules file
    there would let a plan carrying ``Write(KEPT_RULES, 'RUN+=...')`` put a
    rule of its choosing where root's udev applies it. This check is called by
    :func:`_write_kept` alone, whose content is only ever :func:`render_kept`.
    """
    if path != KEPT_RULES:
        raise PowerError(
            f"{path!r} is not {KEPT_RULES}, the one file outside sysfs this module writes"
        )
    return path


def _read(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except (OSError, UnicodeDecodeError):
        return None


def parkable(
    matches: list[Match],
    entries: Mapping[str, DeviceEntry],
) -> tuple[list[Parkable], list[tuple[str, str]]]:
    """Which matched, attached devices can be parked - and which cannot, with why.

    An **ambiguous** match (D-028) is parkable. D-028 governs giving a device a
    persistent name, where being wrong is silent and permanent; parking is a
    reversible unplug of a device the operator has named, and being wrong is
    immediately visible and undone by ``wake``.

    A device the catalog does not mark parkable is not skipped-with-a-reason;
    it simply is not one, and returning it as a refusal would fill the report
    with every device on the bus.
    """
    found: list[Parkable] = []
    skipped: list[tuple[str, str]] = []
    for match in matches:
        entry = entries.get(match.name)
        if entry is None:
            continue
        if not match.attached.sysfs_path:
            skipped.append(
                (match.name, "no sysfs node recorded for it, so there is nothing to write to")
            )
            continue
        node = Path(match.attached.sysfs_path)
        state = _read(node / "authorized")
        if state is None:
            skipped.append(
                (
                    match.name,
                    f"{node / 'authorized'} could not be read, so whether it is parked "
                    f"is unknown; not every bus exposes it and the device may have "
                    f"been unplugged",
                )
            )
            continue
        found.append(
            Parkable(
                name=match.name,
                summary=entry.summary,
                method=entry.method,
                quiet=tuple(entry.quiet),
                sysfs_path=str(node),
                identifier=match.attached.identifier,
                parked=state == "0",
            )
        )
    return found, skipped


def _usb_writes(p: Parkable, *, park: bool) -> tuple[Write, ...]:
    node = Path(p.sysfs_path)
    if park:
        return (
            Write(path=guard(str(node / "authorized")), value="0"),
            Write(path=guard(str(node / "power" / "control")), value="auto"),
        )
    # Parking set power/control to "auto" so the port could suspend. Restore it
    # to "on" after re-authorizing so USB runtime PM does not autosuspend a
    # CDC-ACM GNSS receiver before gpsd opens it. PCIe modems use pci_runtime
    # and never reach _usb_writes.
    return (
        Write(path=guard(str(node / "authorized")), value="1"),
        Write(path=guard(str(node / "power" / "control")), value="on"),
    )


def _plan(p: Parkable, *, park: bool) -> PowerPlan:
    if p.method == "pci_runtime":
        raise PowerError(
            f"{p.name!r} declares method 'pci_runtime', which is not implemented. "
            f"It is schema-valid so a wwan-modem class can carry it, and it ships "
            f"refused until a card has proved it here: nothing is shipped that has "
            f"not been run."
        )
    if p.quiet:
        raise PowerError(
            f"{p.name!r} declares quiet verbs {list(p.quiet)}, which are not "
            f"implemented. The verb vocabulary is schema-valid so a manifest can "
            f"carry it, and it ships refused for the same reason 'pci_runtime' "
            f"does: the only device that needs hushing a consumer is a WWAN "
            f"modem, whose method is itself refused until a card proves it here. "
            f"Nothing is shipped that has not been run."
        )
    return PowerPlan(writes=_usb_writes(p, park=park), quiet=p.quiet, restore=not park)


def plan_park(p: Parkable, *, keep: bool = True) -> PowerPlan:
    """The writes that detach ``p`` and let its port suspend, and, unless
    ``keep`` is false, the entry that keeps it parked across reboots.

    With ``keep`` false (``--until-reboot``) any entry already kept for ``p``
    is removed: the promise is that a reboot wakes it, and an entry left from
    an earlier keeping park would re-park it at boot instead."""
    base = _plan(p, park=True)
    entry = kept_entry(p)
    if keep:
        return PowerPlan(base.writes, base.quiet, base.restore, keep=entry)
    return PowerPlan(base.writes, base.quiet, base.restore, forget=entry)


def plan_wake(p: Parkable) -> PowerPlan:
    """The writes that bring ``p`` back, and removal of its kept entry."""
    base = _plan(p, park=False)
    return PowerPlan(base.writes, base.quiet, base.restore, forget=kept_entry(p))


def plan_forget(entry: KeptEntry) -> PowerPlan:
    """Remove a kept entry for a device that is not attached. No sysfs writes:
    there is no node to write to, and the entry is all that is left of it."""
    return PowerPlan(writes=(), quiet=(), restore=True, forget=entry)


UDEVADM_PATHS: tuple[str, ...] = ("/usr/bin/udevadm", "/sbin/udevadm")
DEV_ROOT = Path("/dev")
GPSD_SOCKET = Path("/run/gpsd.sock")
GPS_WAKE_WAIT_S = 5.0
GPS_WAKE_POLL_S = 0.25
GPSDCTL_PATHS: tuple[str, ...] = ("/usr/sbin/gpsdctl", "/sbin/gpsdctl")
_TTY_NAME = re.compile(r"tty[A-Za-z0-9_-]{1,32}")


def read_kept() -> list[KeptEntry]:
    path = Path(KEPT_RULES)
    if os.geteuid() == 0:
        notes: list[str] = []
        text = datafiles.read_text_as_root(path, notes)
        if text is None:
            if notes:
                raise PowerError("; ".join(notes))
            return []
        return parse_kept(text)
    if not path.exists():
        return []
    return parse_kept(path.read_text())


def _udevadm_path() -> str | None:
    for candidate in UDEVADM_PATHS:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def _reload_udev() -> str | None:
    udevadm = _udevadm_path()
    if udevadm is None:
        return "udevadm is not installed"
    result = run.run((udevadm, "control", "--reload"))
    return None if result.ok else (result.stderr.strip() or f"exit {result.returncode}")


def _gpsdctl_path() -> str | None:
    for candidate in GPSDCTL_PATHS:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def _check_gpsd_socket(sock_path: Path) -> tuple[bool, str | None]:
    """Inspect ``sock_path`` with ``lstat`` without following symlinks.

    Returns ``(present_and_trusted, problem)``:
    - ``(False, None)`` when absent (gpsd is not running -> no-op).
    - ``(False, problem)`` when symlinked, not a Unix socket, unreadable, or
      (as root) not root-owned or writable by group/other.
    - ``(True, None)`` when safe to hand off to ``gpsdctl``.
    """
    try:
        st = os.lstat(sock_path)
    except FileNotFoundError:
        return False, None
    except OSError as exc:
        return False, f"could not inspect {sock_path} ({exc})"
    if stat.S_ISLNK(st.st_mode):
        return False, f"refusing to use {sock_path}: it is a symlink"
    if not stat.S_ISSOCK(st.st_mode):
        return False, f"refusing to use {sock_path}: it is not a Unix socket"
    if os.geteuid() == 0:
        if st.st_uid != 0:
            return False, f"refusing to use {sock_path}: it is not owned by root"
        if st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            return False, f"refusing to use {sock_path}: it is writable by group or other"
        try:
            parent_st = os.lstat(sock_path.parent)
        except OSError as exc:
            return False, f"could not inspect {sock_path.parent} ({exc})"
        if stat.S_ISLNK(parent_st.st_mode) or not stat.S_ISDIR(parent_st.st_mode):
            return False, f"refusing to use {sock_path}: parent directory is not a real directory"
        if parent_st.st_uid != 0:
            return False, f"refusing to use {sock_path}: parent directory is not owned by root"
        if parent_st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            return (
                False,
                f"refusing to use {sock_path}: parent directory is writable by group or other",
            )
    return True, None


def _find_ttys(sysfs_path: str) -> list[str]:
    """Sorted tty device basenames (such as ``ttyACM0``) under ``sysfs_path``.

    Checks CDC-ACM (``<node>/*/tty/tty*``), USB-serial (``<node>/*/*/tty/tty*``),
    and sibling interface symlinks under the bus directory
    (``<parent>/<address>:*/tty/tty*``).
    """
    node = Path(sysfs_path)
    found: set[str] = set()
    for matches in (node.glob("*/tty/tty*"), node.glob("*/*/tty/tty*")):
        for entry in matches:
            if _TTY_NAME.fullmatch(entry.name):
                found.add(entry.name)
    if not found and node.name:
        for matches in (
            node.parent.glob(f"{node.name}:*/tty/tty*"),
            node.parent.glob(f"{node.name}:*/*/tty/tty*"),
        ):
            for entry in matches:
                if _TTY_NAME.fullmatch(entry.name):
                    found.add(entry.name)
    return sorted(found)


def _check_dev_tty(
    dev_root: Path,
    tty_name: str,
    *,
    is_tty_node: Callable[[int], bool] = stat.S_ISCHR,
) -> tuple[str | None, str | None]:
    """Verify ``dev_root / tty_name`` exists, is not a symlink, and matches ``is_tty_node``."""
    if not _TTY_NAME.fullmatch(tty_name):
        return None, f"refusing invalid tty name {tty_name!r}"
    dev_path = dev_root / tty_name
    try:
        st = os.lstat(dev_path)
    except FileNotFoundError:
        return None, None
    except OSError as exc:
        return None, f"could not inspect {dev_path} ({exc})"
    if stat.S_ISLNK(st.st_mode):
        return None, f"refusing to pass {dev_path} to gpsdctl: it is a symlink"
    if not is_tty_node(st.st_mode):
        return None, f"refusing to pass {dev_path} to gpsdctl: it is not a character device"
    return str(dev_path), None


def ensure_gps_attached(
    sysfs_path: str,
    *,
    wait_s: float = GPS_WAKE_WAIT_S,
    poll_s: float = GPS_WAKE_POLL_S,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    find_ttys: Callable[[str], list[str]] | None = None,
    gpsd_socket: Path | None = None,
    gpsdctl: str | None = None,
    dev_root: Path | None = None,
    is_tty_node: Callable[[int], bool] = stat.S_ISCHR,
) -> list[str]:
    """Wait briefly for a woken GNSS receiver's tty and run ``gpsdctl add``.

    No-op when ``GPSD_SOCKET`` does not exist (gpsd is not running or not
    installed). Fails closed if the socket is symlinked, not a Unix socket, or
    (as root) untrusted. Otherwise waits up to ``wait_s`` for a tty under
    ``sysfs_path`` and its character device under ``/dev``, then invokes
    ``gpsdctl add /dev/<tty>`` directly (idempotent in ``gpsd`` when already
    attached). Returns any problems encountered (empty list on success/no-op).
    """
    sock_path = GPSD_SOCKET if gpsd_socket is None else gpsd_socket
    trusted, sock_problem = _check_gpsd_socket(sock_path)
    if sock_problem is not None:
        return [sock_problem]
    if not trusted:
        return []

    lookup = _find_ttys if find_ttys is None else find_ttys
    target_dev_root = DEV_ROOT if dev_root is None else dev_root
    deadline = monotonic() + max(0.0, wait_s)

    def _ready_devs() -> tuple[list[str], list[str], list[str]]:
        ttys = lookup(sysfs_path)
        devs: list[str] = []
        dev_problems: list[str] = []
        for tty in ttys:
            dev_path, err = _check_dev_tty(target_dev_root, tty, is_tty_node=is_tty_node)
            if err is not None:
                dev_problems.append(err)
            elif dev_path is not None:
                devs.append(dev_path)
        return ttys, devs, dev_problems

    ttys, dev_paths, dev_problems = _ready_devs()
    while not dev_paths and not dev_problems:
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        sleep(min(poll_s, remaining))
        ttys, dev_paths, dev_problems = _ready_devs()

    if dev_problems:
        return dev_problems
    if not ttys:
        return [
            f"gps-receiver woke at {sysfs_path}, but no tty appeared within "
            f"{wait_s:g} s for gpsd to attach"
        ]
    if not dev_paths:
        joined = ", ".join(str(target_dev_root / tty) for tty in ttys)
        return [
            f"gps-receiver woke at {sysfs_path}, but {joined} did not appear "
            f"within {wait_s:g} s for gpsd to attach"
        ]

    gpsdctl_bin = _gpsdctl_path() if gpsdctl is None else (gpsdctl or None)
    if gpsdctl_bin is None:
        joined = ", ".join(dev_paths)
        return [
            f"gps-receiver woke ({joined}), but gpsdctl is not installed "
            f"so it could not be re-added to gpsd"
        ]

    problems: list[str] = []
    for dev_path in dev_paths:
        result = run.run((gpsdctl_bin, "add", dev_path))
        if not result.ok:
            detail = result.stderr.strip() or f"exit {result.returncode}"
            problems.append(
                f"gps-receiver woke ({dev_path}), but gpsdctl add failed ({detail})"
            )
    return problems


def _write_kept(entries: list[KeptEntry]) -> None:
    path = Path(_guard_kept(KEPT_RULES))
    if not entries:
        path.unlink(missing_ok=True)
        return
    # rootfiles: a unique hidden temp beside the file, never `*.rules`, so udev
    # never reads it, fsynced and renamed into place, unlinked on any failure.
    atomic_write(path, render_kept(entries))


def _kept_lock() -> contextlib.AbstractContextManager[None]:
    """Hold an exclusive flock on the rules directory for one read-modify-write,
    so a second helper run reads the first run's result instead of losing it.
    The directory itself is locked, so no lock file is left in rules.d."""
    return dir_lock(Path(_guard_kept(KEPT_RULES)).parent)


def _apply_kept(plan: PowerPlan, *, locked: bool = False) -> list[str]:
    who = plan.keep or plan.forget
    assert who is not None
    try:
        with contextlib.nullcontext() if locked else _kept_lock():
            try:
                current = read_kept()
                wanted = [e for e in current if not (plan.forget and e.same_device(plan.forget))]
                if plan.keep and not any(e.same_device(plan.keep) for e in wanted):
                    wanted.append(plan.keep)
                changed = wanted != current
                if changed:
                    _write_kept(wanted)
                    after = read_kept()
                else:
                    after = current
            except (OSError, PowerError) as exc:
                if plan.keep:
                    return [f"{who.name} is parked now but will not stay parked: {exc}"]
                return [f"{who.name}'s kept entry could not be removed: {exc}"]
            if changed:
                if plan.keep and not any(e.same_device(plan.keep) for e in after):
                    return [
                        f"{who.name} is parked now but will not stay parked: the entry did not read back"
                    ]
                if plan.forget and any(e.same_device(plan.forget) for e in after):
                    return [f"{who.name}'s kept entry is still in {KEPT_RULES} after removing it"]
            elif not (plan.restore and plan.forget is not None):
                return []
            reason = _reload_udev()
            if reason is not None:
                if plan.keep:
                    return [
                        f"udev did not reload its rules ({reason}); the entry applies from the next boot"
                    ]
                if plan.restore:
                    if not changed:
                        return [
                            f"udev did not reload its rules ({reason}); any previously removed "
                            f"entry may still apply to a replug until udev reloads or the machine reboots"
                        ]
                    try:
                        _write_kept(current)
                    except (OSError, PowerError) as rb_exc:
                        return [
                            f"udev did not reload its rules ({reason}); the removed entry still "
                            f"applies to a replug until udev reloads or the machine reboots; "
                            f"failed to restore {KEPT_RULES} ({rb_exc})"
                        ]
                    return [
                        f"udev did not reload its rules ({reason}); restored {KEPT_RULES} so "
                        f"retrying wake will re-attempt removal and reload"
                    ]
                return [
                    f"udev did not reload its rules ({reason}); the removed entry still applies "
                    f"to a replug until udev reloads or the machine reboots"
                ]
            return []
    except (OSError, PowerError) as exc:
        if plan.keep:
            return [f"{who.name} is parked now but will not stay parked: {exc}"]
        return [f"{who.name}'s kept entry could not be removed: {exc}"]


def execute(plan: PowerPlan) -> list[str]:
    """Perform the plan's hardware writes. Returns the problems; an empty list is success.

    **This covers the hardware writes only.** There is no quiet-verb step:
    ``PowerPlan.quiet`` is refused non-empty at plan time (see :func:`_plan`),
    so by the time a plan reaches here it is always empty, and what this
    function returns means one thing -- whether the sysfs writes took, not
    also whether some other command's human-readable stdout happened to
    contain a recognised word.

    Every write is read back and compared. D-031: ``write_text`` returning a
    byte count is not evidence that a byte reached the device.

    **Every path is re-checked by** :func:`guard` **here, at the write, not
    only at whoever assembled the plan.** This is the function that runs as
    root behind a polkit action, so it is the last place containment can be
    enforced before a byte reaches a device node -- a plan built safely today
    is not a guarantee about how a plan is built tomorrow, and a check that
    fires only where the plan happened to be assembled is a check with an
    escape hatch built in.

    **A failed write stops the plan; it does not move on to the next one.**
    ``plan_park`` orders its writes ``authorized`` then ``power/control``;
    if the ``authorized`` write raised or did not read back and the loop
    carried on to write ``power/control`` anyway, the device would be left
    with runtime PM enabled while still authorized and live. Stopping at the
    first problem leaves every write after it untouched instead.

    **On wake, the kept-parked udev rule is removed and udev reloaded before
    writing ``authorized=1``, failing closed if either fails.** A USB GNSS
    receiver that resets or re-enumerates during wake would otherwise match
    the stale kept rule and be immediately re-parked by udev. Whenever a plan
    carries a ``keep`` or ``forget`` entry, the rules-directory ``flock`` is
    held across both the kept-rule/udev step and the sysfs writes so a
    concurrent ``park`` and ``wake`` cannot interleave and leave a live
    device with a kept-parked rule.
    """
    guarded = [(write, Path(guard(write.path))) for write in plan.writes]
    needs_kept = plan.keep is not None or plan.forget is not None
    kept_before = plan.restore and plan.forget is not None

    def _run_plan(*, locked: bool) -> list[str]:
        problems: list[str] = []
        if kept_before:
            kept_problems = _apply_kept(plan, locked=locked)
            if kept_problems:
                return kept_problems
        write_failed = False
        for write, target in guarded:
            try:
                target.write_text(write.value)
            except OSError as exc:
                problems.append(f"{write.path}: could not write {write.value!r} ({exc})")
                write_failed = True
                break
            seen = _read(target)
            if seen != write.value:
                problems.append(
                    f"{write.path}: wrote {write.value!r} and read back {seen!r} - "
                    f"the write reported success and did not take"
                )
                write_failed = True
                break
        if kept_before or write_failed or not needs_kept:
            return problems
        problems.extend(_apply_kept(plan, locked=locked))
        return problems

    if not needs_kept:
        return _run_plan(locked=False)
    try:
        with _kept_lock():
            return _run_plan(locked=True)
    except (OSError, PowerError) as exc:
        who = plan.keep or plan.forget
        assert who is not None
        if plan.keep:
            return [f"{who.name} could not lock kept rules directory: {exc}"]
        return [f"{who.name}'s kept entry could not be removed: {exc}"]
