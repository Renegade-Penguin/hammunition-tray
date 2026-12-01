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

from hammunition_devctl.run import run

__all__ = ["OUTCOMES", "read_modem", "reset"]

TOOL = "/usr/local/libexec/quectel-usbnet"
TOOL_ARGV_TAIL = ("recover", "--yes")
"""``--yes`` because the person clicked: the last rung resets the modem, which
the tool otherwise asks about on a terminal, and there is none here."""
TIMEOUT_BIN = "/usr/bin/timeout"
TIMEOUT_S = 300
LOCK = "/run/quectel-usbnet-recover.lock"
"""The resume hook's own lock file, so the two share one recovery at a time."""
USB_SYSFS = Path("/sys/bus/usb/devices")
VENDOR = "2c7c"
ROOT_UID = 0

_MM_LIST = ("mmcli", "-L")
_MM_PATH = "/org/freedesktop/ModemManager1/Modem/"
_RUNG = re.compile(r"^recovered at rung (1|2|3|4|4b|5):", re.MULTILINE)

OUTCOMES = {
    "recovered": 0,
    "still-down": 1,
    "power-cycle": 1,
    "timeout": 1,
    "tool-missing": 2,
    "unsafe": 2,
    "busy": 2,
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


def _tool_problem() -> tuple[str, str] | None:
    """``(outcome, reason)`` when the tool must not be run, else ``None``."""
    try:
        info = os.lstat(TOOL)
    except FileNotFoundError:
        return "tool-missing", f"{TOOL} is not installed; run quectel-usbnet install-resume-hook"
    except OSError as exc:
        return "unsafe", f"{TOOL} could not be checked: {exc.strerror}"
    try:
        parent = os.lstat(os.path.dirname(TOOL))
    except OSError:
        return "unsafe", f"{os.path.dirname(TOOL)} could not be checked"
    if not _only_root_writes(info, stat.S_IFREG) or not _only_root_writes(parent, stat.S_IFDIR):
        return "unsafe", (
            f"refusing to run {TOOL}: it is not a root-owned regular file in a "
            "root-owned directory that only root can write"
        )
    return None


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
    problem = _tool_problem()
    if problem is not None:
        _say(problem[0])
        return OUTCOMES[problem[0]], [problem[1]]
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
        done = run(
            (TIMEOUT_BIN, str(TIMEOUT_S), TOOL, *TOOL_ARGV_TAIL), timeout=TIMEOUT_S + 30
        )
    finally:
        os.close(fd)
    if done.ok:
        found = _RUNG.findall(done.stdout)
        _say("recovered", found[-1] if found else "none")
        return 0, []
    if done.returncode == 124:
        outcome = "timeout"
    elif _quectel_on_bus():
        outcome = "still-down"
    else:
        outcome = "power-cycle"
    _say(outcome)
    return OUTCOMES[outcome], []
