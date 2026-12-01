# SPDX-FileCopyrightText: Copyright (C) 2026 Renegade Penguin LLC
# SPDX-License-Identifier: GPL-3.0-or-later

"""The cellular modem: is it there, and one fixed reset.  docs/contract.md.

``state`` reads, unprivileged. ``reset`` runs as root through pkexec and does
exactly one thing: the root-owned recovery tool installed by
``quectel-usbnet install-resume-hook``, with an argv that is a constant. No
word of it comes from the caller, and no shell is involved.

Before it runs the tool, ``reset`` repeats the test the resume hook applies:
the tool must be a root-owned regular file that only root can write, in a
root-owned directory that only root can write. It then takes the same lock the
hook takes, so a resume recovery and a click cannot overlap, and a second
click while one runs is refused, not queued. ``timeout 300`` bounds the run.
"""

from __future__ import annotations

import fcntl
import os
import re
import stat
from pathlib import Path
from typing import Any

from hammunition_devctl import run as _run
from hammunition_devctl.run import Result, run

__all__ = ["OUTCOMES", "read_modem", "reset"]

TOOL = "/usr/local/libexec/quectel-usbnet"
TOOL_ARGV_TAIL = ("recover", "--yes")
"""``--yes`` because the person clicked: the last rung resets the modem, which
the tool otherwise asks about on a terminal, and there is none here."""
TIMEOUT_BIN = "/usr/bin/timeout"
TIMEOUT_S = 300
KILL_AFTER_S = 10
GRACE_S = 20
"""Seconds beyond ``timeout``'s own bound before the runner steps in."""
"""``timeout --kill-after``: a tool that ignores the TERM is killed this long
after it. The runner's own bound (:func:`reset`) is longer still and kills the
whole process group."""
UNIT = "hammunition-modem-reset"
"""The transient systemd service the recovery runs in. A fixed name, so a
second start while one lives is refused by systemd as well as by the lock."""
ANCHOR = "/"
"""The top of the directory chain that is checked (the tests move it)."""
LOCK = "/run/quectel-usbnet-recover.lock"
"""The resume hook's own lock file, so the two share one recovery at a time."""
USB_SYSFS = Path("/sys/bus/usb/devices")
VENDOR = "2c7c"
ROOT_UID = 0

_MM_LIST = ("mmcli", "-L")
_MM_PATH = "/org/freedesktop/ModemManager1/Modem/"
_RUNG = re.compile(r"^recovered at rung (1|2|3|4|4b|5):", re.MULTILINE)
_SIGKILLED = re.compile(r"code=killed\W+status=(?:9/)?KILL")
"""How systemd-run says the main process died of SIGKILL (the wording differs
between systemd versions); its exit status for that varies too, so the words
decide, not the number."""
_HEALTHY = re.compile(r"^already healthy:", re.MULTILINE)

OUTCOMES = {
    "recovered": 0,
    "still-down": 1,
    "power-cycle": 1,
    "timeout": 1,
    "tool-missing": 2,
    "unsafe": 2,
    "busy": 2,
    "no-containment": 2,
    "stuck": 1,
}
"""Each outcome the ``reset`` verb can print, and its exit code."""


def _quectel_on_bus() -> bool:
    """True when any USB device reports vendor 2c7c. By id, never by bus path."""
    try:
        entries = list(USB_SYSFS.iterdir())
    except OSError:
        return False
    for entry in entries:
        try:
            with open(entry / "idVendor", encoding="ascii") as fh:
                if fh.read(16).strip().lower() == VENDOR:
                    return True
        except (OSError, UnicodeDecodeError):
            continue
    return False


def _doc(state: str, detail: str) -> dict[str, Any]:
    return {"kind": "modem", "version": 1, "state": state, "detail": detail}


def read_modem() -> dict[str, Any]:
    """The ``modem`` document: detected, not-detected, absent or unknown."""
    listed = run(_MM_LIST)
    if listed.returncode == 127:
        return _doc("unknown", "mmcli is not installed")
    if not listed.ok:
        return _doc("unknown", "ModemManager could not be asked")
    if _MM_PATH in listed.stdout:
        return _doc("detected", "")
    if _quectel_on_bus():
        return _doc("not-detected", "a Quectel device is on the USB bus, but ModemManager lists no modem")
    return _doc("absent", "no Quectel device on the USB bus")


def _only_root_writes(info: os.stat_result, kind: int) -> bool:
    """The hook's ``safe``: the right type, owned by root, no group or other write."""
    return (
        stat.S_IFMT(info.st_mode) == kind
        and info.st_uid == ROOT_UID
        and not info.st_mode & 0o022
    )


_UNSAFE = (
    "refusing to run {tool}: it is not a root-owned regular file, with every "
    "directory above it root-owned and writable only by root"
)

Identity = tuple[tuple[int, int], ...]


def _chain() -> list[str]:
    """The tool's directories from :data:`ANCHOR` down to its own, then the tool."""
    anchor = Path(ANCHOR)
    parents = [p for p in Path(TOOL).parents if p == anchor or anchor in p.parents]
    return [str(p) for p in reversed(parents)] + [TOOL]


def _tool_check() -> tuple[str, str, Identity | None]:
    """``(outcome, reason, identity)``: ``outcome`` is ``""`` when the tool may
    be run. Every directory above the tool must be a real directory (never a
    symlink: lstat), root-owned and not group- or other-writable, and the tool
    a regular file likewise. ``identity`` is each component's device and inode,
    for :func:`_unchanged`."""
    chain = _chain()
    seen: list[tuple[int, int]] = []
    for path in chain:
        kind = stat.S_IFREG if path == TOOL else stat.S_IFDIR
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            if path == TOOL:
                return "tool-missing", f"{TOOL} is not installed; run quectel-usbnet install-resume-hook", None
            return "unsafe", _UNSAFE.format(tool=TOOL), None
        except OSError:
            return "unsafe", _UNSAFE.format(tool=TOOL), None
        if not _only_root_writes(info, kind):
            return "unsafe", _UNSAFE.format(tool=TOOL), None
        seen.append((info.st_dev, info.st_ino))
    return "", "", tuple(seen)


def _containment_problem() -> str | None:
    """A seam over :func:`hammunition_devctl.run.containment_problem`."""
    return _run.containment_problem()


def _between_check_and_exec() -> None:
    """A seam: a test swaps a directory here, in the window the recheck closes."""


def _unchanged(before: Identity) -> bool:
    """Check the whole chain again, now, and that it is the very same objects.

    The recovery tool is run by path (``timeout`` needs one, and the tool
    resolves its own), so the check cannot be bound to the file. What this
    leaves is the time between this call and the kernel's exec of the path: a
    window of microseconds that only someone who can already write a directory
    above the tool could use, and every such directory has just been shown to
    be root's alone."""
    outcome, _, now = _tool_check()
    return outcome == "" and now == before


def _open_lock() -> int | None:
    """The lock file's descriptor, or ``None`` when it is not a private root file."""
    lock_dir = os.path.dirname(LOCK)
    try:
        if not _only_root_writes(os.lstat(lock_dir), stat.S_IFDIR):
            return None
        fd = os.open(LOCK, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError:
        return None
    info = os.fstat(fd)
    if not (
        stat.S_ISREG(info.st_mode) and info.st_uid == ROOT_UID and not info.st_mode & 0o077
    ):
        os.close(fd)
        return None
    return fd


def _say(outcome: str, rung: str | None = None) -> None:
    print(f"outcome: {outcome}" + (f" rung={rung}" if rung is not None else ""))


def reset() -> tuple[int, list[str]]:
    """Run the recovery ladder once. Prints one ``outcome:`` line on stdout.

    Returns ``(exit_code, problems)``; ``problems`` are for stderr.
    """
    verdict, reason, identity = _tool_check()
    if verdict != "" or identity is None:
        _say(verdict or "unsafe")
        return OUTCOMES[verdict or "unsafe"], [reason]
    contained = _containment_problem()
    if contained is not None:
        _say("no-containment")
        return OUTCOMES["no-containment"], [contained]
    fd = _open_lock()
    if fd is None:
        _say("unsafe")
        return OUTCOMES["unsafe"], [f"{LOCK} is not a private root-owned file in a root-owned directory"]
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            _say("busy")
            return OUTCOMES["busy"], ["a recovery is already running; wait for it to finish"]
        _between_check_and_exec()
        if not _unchanged(identity):
            _say("unsafe")
            return OUTCOMES["unsafe"], [_UNSAFE.format(tool=TOOL)]
        done = run(
            (
                TIMEOUT_BIN,
                f"--kill-after={KILL_AFTER_S}",
                str(TIMEOUT_S),
                TOOL,
                *TOOL_ARGV_TAIL,
            ),
            timeout=TIMEOUT_S + KILL_AFTER_S + GRACE_S,
            unit=UNIT,
        )
        # The lock stays held through the state read below, so a second
        # recovery cannot start while this one is still being judged.
        outcome, rung = _judge(done)
    finally:
        os.close(fd)
    _say(outcome, rung)
    return OUTCOMES[outcome], []


def _failure() -> str:
    return "still-down" if _quectel_on_bus() else "power-cycle"


def _judge(done: Result) -> tuple[str, str | None]:
    """The honest outcome. Exit 0 is believed only with a valid rung line (or
    the tool's "already healthy" line) and a modem ModemManager now lists."""
    # 124: timeout(1) stopped the tool, or the runner's own deadline passed.
    # 137, -9, or systemd saying the main process was killed: the tool ignored the TERM and --kill-after killed it (the
    # KILL goes to timeout's whole group, itself included, hence -9).
    if done.returncode == _run.UNIT_NOT_STARTED:
        return "no-containment", None
    if done.returncode == _run.UNIT_NOT_EMPTY:
        return "stuck", None
    killed = _SIGKILLED.search(done.stderr) is not None
    if done.returncode in (124, 137, -9) or killed:
        return "timeout", None
    if not done.ok:
        return _failure(), None
    found = _RUNG.findall(done.stdout)
    healthy = _HEALTHY.search(done.stdout) is not None
    if not found and not healthy:
        return _failure(), None
    if read_modem()["state"] != "detected":
        return _failure(), None
    return "recovered", found[-1] if found else "none"
