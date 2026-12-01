# SPDX-FileCopyrightText: Copyright (C) 2026 ChiefGyk3D
# SPDX-License-Identifier: GPL-3.0-or-later

"""The one place the helper starts a process, so a test can replace it.

``shell`` is never involved: an argv is a tuple of words, and the verbs that
build one (``services``, ``radio``) take every word from a fixed table or an
allow-list row, never from the caller's argv. A test installs a fake keyed by
the argv with :func:`set_runner`, so no test ever runs the real ``systemctl``,
``nmcli`` or ``bluetoothctl``.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

__all__ = ["Result", "Runner", "run", "set_runner"]

TIMEOUT_S = 20


@dataclass(frozen=True)
class Result:
    returncode: int
    stdout: str = ""
    stderr: str = ""

    @property
    def ok(self) -> bool:
        return self.returncode == 0


Runner = Callable[[Sequence[str]], Result]


LONG_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C", "LANG": "C"}
"""The whole environment of the client of a long, privileged run: three words."""

SYSTEMD_RUN = "/usr/bin/systemd-run"
SYSTEMCTL = "/usr/bin/systemctl"
SYSTEMD_BOOT_DIR = "/run/systemd/system"
MANAGER: tuple[str, ...] = ()
"""Which manager runs the unit: root's system manager (empty), or, for a test
with no privilege, ``("--user",)``. Nothing outside a test changes it."""
CLIENT_ENV_EXTRA: dict[str, str] = {}
"""What the test's user manager needs to be found. Empty in production."""
ROOT_UID = 0
EMPTY_WAIT_S = 30.0
"""How long a killed unit gets to disappear before the call keeps trying."""
BACKSTOP_WAIT_S = 90.0
"""Then how much longer it keeps killing and looking: past the moment the
unit's own ``RuntimeMaxSec`` (the deadline plus 60 s) must have stopped it.
Only after both is a unit called not empty, and the lock is let go."""
POLL_S = 0.25
RETRY_KILL_EVERY = 8
"""A new kill every this many polls while the unit is still active."""
RUNTIME_BACKSTOP_S = 60
UNIT_NOT_STARTED = 190
"""The unit never started (no systemd, a name already in use, a refused start).
Not a code any recovery tool returns; the command did not run."""
UNIT_NOT_EMPTY = 191
"""The command was killed, but its unit was not seen empty in time."""


def containment_problem() -> str | None:
    """Why a contained run cannot be made here, or ``None``. Fail closed: with
    no systemd as init, or no root-owned ``systemd-run`` and ``systemctl``,
    nothing is run in a boundary a descendant could leave, and nothing is run."""
    if not os.path.isdir(SYSTEMD_BOOT_DIR):
        return "systemd is not the running init, so the recovery cannot be contained"
    for tool in (SYSTEMD_RUN, SYSTEMCTL):
        try:
            info = os.stat(tool)
        except OSError:
            return f"{tool} is not available, so the recovery cannot be contained"
        if info.st_uid != ROOT_UID or info.st_mode & 0o022 or not info.st_mode & 0o100:
            return f"{tool} is not a root-owned program only root can write"
    return None


def _manager_env() -> dict[str, str]:
    return {**LONG_ENV, **CLIENT_ENV_EXTRA}


def _systemctl(*args: str) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            [SYSTEMCTL, *MANAGER, *args],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
            env=_manager_env(),
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _unit_empty(unit: str, wait: float = 0.0) -> bool:
    """True when ``unit`` is no longer active, polled for up to ``wait`` seconds.
    An unreadable answer is "not empty": never assume the boundary is clear."""
    deadline = time.monotonic() + wait
    while True:
        done = _systemctl("is-active", f"{unit}.service")
        if done is not None and done.stdout.strip() in ("inactive", "unknown", "failed"):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.25)


def _await_empty(unit: str) -> bool:
    """Look until ``unit`` is inactive, killing it again every few looks, for
    at most ``EMPTY_WAIT_S + BACKSTOP_WAIT_S`` (an iteration cap, not a clock
    alone). The caller holds the recovery lock the whole time."""
    looks = int((EMPTY_WAIT_S + BACKSTOP_WAIT_S) / POLL_S) + 1
    for look in range(looks):
        if _unit_empty(unit):
            return True
        if look % RETRY_KILL_EVERY == RETRY_KILL_EVERY - 1:
            _kill_unit(unit)
        time.sleep(POLL_S)
    return _unit_empty(unit)


def _kill_unit(unit: str) -> None:
    _systemctl("kill", "--kill-whom=all", "--signal=SIGKILL", f"{unit}.service")


def _contained(argv: Sequence[str], timeout: int, unit: str) -> Result:
    """Run ``argv`` as a transient service ``unit``, its environment three
    words, its whole cgroup killed and seen empty before this returns.

    A process group or a session is a boundary a child can leave (``setsid``);
    a service's cgroup is not. ``systemd-run --wait --collect`` returns after
    the unit has stopped, and ``KillMode=control-group`` takes everything in it
    with the main process. On the deadline the unit is killed from outside
    first. If it is not seen inactive within :data:`EMPTY_WAIT_S` the result is
    :data:`UNIT_NOT_EMPTY`, never a quiet success."""
    full = [
        SYSTEMD_RUN,
        *MANAGER,
        "--wait",
        "--pipe",
        "--collect",
        f"--unit={unit}",
        "--property=KillMode=control-group",
        "--property=SendSIGKILL=yes",
        "--property=TimeoutStopSec=10",
        f"--property=RuntimeMaxSec={timeout + RUNTIME_BACKSTOP_S}",  # a backstop if this process dies; the kill below comes first
        "--setenv=LC_ALL=C",
        "--setenv=LANG=C",
        "--",
        *argv,
    ]
    try:
        proc = subprocess.Popen(
            full,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            text=True,
            env=_manager_env(),
            start_new_session=True,
        )
    except OSError:
        return Result(UNIT_NOT_STARTED, "", f"{SYSTEMD_RUN}: could not be started")
    timed_out = False
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_unit(unit)
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        try:
            out, err = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            proc.wait()
            out, err = "", ""
    if timed_out:
        _kill_unit(unit)
    elif proc.returncode != 0 and "Running as unit:" not in err:
        # systemd-run never started it: there is no unit to wait for
        return Result(UNIT_NOT_STARTED, "", f"{SYSTEMD_RUN}: the unit did not start")
    if not _await_empty(unit):
        return Result(UNIT_NOT_EMPTY, "", f"{unit}: still running after being killed")
    if timed_out:
        return Result(124, "", f"{argv[0]}: no answer in {timeout} s")
    return Result(proc.returncode, out, err)


def _real(argv: Sequence[str]) -> Result:
    env = {**os.environ, "LC_ALL": "C", "LANG": "C"}
    try:
        done = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            check=False,
            timeout=TIMEOUT_S,
            env=env,
            stdin=subprocess.DEVNULL,
        )
    except FileNotFoundError:
        return Result(127, "", f"{argv[0]}: command not found")
    except subprocess.TimeoutExpired:
        return Result(124, "", f"{argv[0]}: no answer in {TIMEOUT_S} s")
    except OSError as exc:
        return Result(126, "", f"{argv[0]}: {exc}")
    return Result(done.returncode, done.stdout, done.stderr)


_runner: Runner = _real


def set_runner(runner: Runner | None) -> None:
    """Install a replacement (a test's fake), or ``None`` for the real one."""
    global _runner
    _runner = runner or _real


def run(argv: Sequence[str], *, timeout: int | None = None, unit: str | None = None) -> Result:
    """Run ``argv``. ``timeout`` (seconds) and ``unit`` go together and are only
    for the one verb that waits on a long recovery: the command runs contained
    (see :func:`_contained`). A timeout with no unit is a ``ValueError``, never
    a run in a weaker boundary. A test's fake sees the argv alone."""
    if (timeout is None) != (unit is None):
        raise ValueError("timeout and unit go together")
    if unit is not None and timeout is not None and _runner is _real:
        return _contained(tuple(argv), timeout, unit)
    return _runner(tuple(argv))
