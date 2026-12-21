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
from collections.abc import Callable, Mapping, Sequence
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
METADATA_S = 5.0
CLEANUP_S = 5.0
"""Time reserved after the unit-empty wait, inside the same deadline: one for
reading the unit's record, one for clearing it. The whole of a unit's wind-down
is ``EMPTY_WAIT_S + BACKSTOP_WAIT_S + METADATA_S + CLEANUP_S`` from one moment."""
CALL_CAP_S = 15.0
"""The most one systemctl call may take, and the time a single read of the unit's record may use."""
CLIENT_REAP_S = 10.0
"""How long the killed systemd-run client gets to be reaped and drained."""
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


def _systemctl(*args: str, deadline: float) -> subprocess.CompletedProcess[str] | None:
    """One systemctl call, capped by what is left of ``deadline`` (a
    ``time.monotonic()`` value) and at most 15 s. No time left, or any failure,
    is ``None``: the caller treats an unreadable answer as "not yet"."""
    left = deadline - time.monotonic()
    if left <= 0:
        return None
    try:
        return subprocess.run(
            [SYSTEMCTL, *MANAGER, *args],
            capture_output=True,
            text=True,
            check=False,
            timeout=min(CALL_CAP_S, left),
            env=_manager_env(),
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _unit_empty(unit: str, deadline: float) -> bool:
    """True when ``unit`` is no longer active. An unreadable answer is "not
    empty": never assume the boundary is clear."""
    done = _systemctl("is-active", f"{unit}.service", deadline=deadline)
    return done is not None and done.stdout.strip() in ("inactive", "unknown", "failed")


def _await_empty(unit: str, deadline: float) -> bool:
    """Look until ``unit`` is inactive, killing it again every few looks, until
    the one monotonic ``deadline``. Every call and every sleep inside is capped
    by what remains of it, so the wall-clock bound holds however slow the
    manager is. The caller holds the recovery lock the whole time."""
    looks = 0
    while True:
        if _unit_empty(unit, deadline):
            return True
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        looks += 1
        if looks % RETRY_KILL_EVERY == 0:
            _kill_unit(unit, deadline)
        time.sleep(min(POLL_S, max(0.0, deadline - time.monotonic())))


def _kill_unit(unit: str, deadline: float) -> None:
    _systemctl("kill", "--kill-whom=all", "--signal=SIGKILL", f"{unit}.service", deadline=deadline)


def _unit_identity(unit: str, deadline: float) -> tuple[str, str] | str | None:
    """Return absent, a loaded invocation identity, or None if unreadable."""
    done = _systemctl("show", "--property=LoadState", "--property=InvocationID",
                      "--property=ActiveEnterTimestampMonotonic", f"{unit}.service", deadline=deadline)
    if done is None or done.returncode != 0:
        return None
    lines = done.stdout.splitlines()
    props = dict(line.partition("=")[::2] for line in lines if "=" in line)
    if len(props) != len(lines):
        return None
    if props.get("LoadState") == "not-found":
        return "absent"
    invocation = props.get("InvocationID", "")
    entered = props.get("ActiveEnterTimestampMonotonic", "")
    if props.get("LoadState") == "loaded" and len(invocation) == 32 and all(c in "0123456789abcdef" for c in invocation) and entered.isascii() and entered.isdecimal():
        return (invocation, entered)
    return None


def _main_was_sigkilled(unit: str, deadline: float) -> bool:
    """Whether the unit's main process died of SIGKILL, from the manager's own
    record of the unit (``ExecMainCode`` 2 is "killed", ``ExecMainStatus`` the
    signal). Not from any output: nothing the recovery tool prints can say it.
    Read before :func:`_forget`, since the record goes with the failed unit."""
    done = _systemctl(
        "show", "--property=ExecMainCode", "--property=ExecMainStatus", f"{unit}.service", deadline=deadline
    )
    if done is None:
        return False
    props = dict(line.partition("=")[::2] for line in done.stdout.splitlines())
    return props.get("ExecMainCode") == "2" and props.get("ExecMainStatus") == "9"


def _forget(unit: str, deadline: float) -> None:
    """Clear a failed unit's record. The unit is not run with ``--collect``, so
    a failure stays readable above; this takes it away again, and before a run
    clears one an earlier, interrupted helper left, which would otherwise
    refuse the fixed name."""
    _systemctl("reset-failed", f"{unit}.service", deadline=deadline)


def _contained(argv: Sequence[str], timeout: int, unit: str) -> Result:
    """Run ``argv`` as a transient service ``unit``, its environment three
    words, its whole cgroup killed and seen empty before this returns.

    A process group or a session is a boundary a child can leave (``setsid``);
    a service's cgroup is not. ``systemd-run --wait`` returns after the unit
    has stopped, and ``KillMode=control-group`` takes everything in it with the
    main process. On the deadline the unit is killed from outside first. One
    monotonic deadline of ``EMPTY_WAIT_S + BACKSTOP_WAIT_S + METADATA_S +
    CLEANUP_S`` then bounds the whole wind-down: the unit-empty wait ends
    ``METADATA_S + CLEANUP_S`` before it, the manager-record read gets the
    ``METADATA_S`` slice and the cleanup the ``CLEANUP_S`` tail. A unit not
    seen stopped within its share is :data:`UNIT_NOT_EMPTY`, never a quiet
    success."""
    _forget(unit, time.monotonic() + CALL_CAP_S)
    before = _unit_identity(unit, time.monotonic() + CALL_CAP_S)
    if before is None:
        return Result(UNIT_NOT_EMPTY, "", f"{unit}: unit state unknown")
    if before != "absent":
        return Result(UNIT_NOT_STARTED, "", f"{SYSTEMD_RUN}: unit name already in use")
    full = [
        SYSTEMD_RUN,
        *MANAGER,
        "--wait",
        "--pipe",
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
    client_stuck = False
    out = err = ""
    window = EMPTY_WAIT_S + BACKSTOP_WAIT_S + METADATA_S + CLEANUP_S
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        end = time.monotonic() + window
        _kill_unit(unit, end - METADATA_S - CLEANUP_S)
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        try:
            proc.communicate(timeout=CLIENT_REAP_S)
        except subprocess.TimeoutExpired:
            try:
                proc.wait(timeout=max(0.0, min(CLIENT_REAP_S, end - METADATA_S - CLEANUP_S - time.monotonic())))
            except subprocess.TimeoutExpired:
                client_stuck = True  # the client cannot be reaped: report it, do not wait for it
    else:
        end = time.monotonic() + window
    wait_until = end - METADATA_S - CLEANUP_S
    # The client's diagnostics do not prove whether the manager started a unit.
    if not timed_out and proc.returncode != 0:
        after = _unit_identity(unit, wait_until)
        if after == "absent":
            return Result(UNIT_NOT_STARTED, "", f"{SYSTEMD_RUN}: the unit did not start")
        if after is None:
            return Result(UNIT_NOT_EMPTY, "", f"{unit}: unit state unknown")
    active = _systemctl("is-active", f"{unit}.service", deadline=wait_until)
    status = active.stdout.strip() if active is not None else ""
    if timed_out or status not in ("inactive", "failed"):
        _kill_unit(unit, wait_until)
    if client_stuck or not _await_empty(unit, wait_until):
        return Result(UNIT_NOT_EMPTY, "", f"{unit}: still running after being killed")
    now = time.monotonic()
    sigkilled = _main_was_sigkilled(unit, min(end - CLEANUP_S, now + METADATA_S))  # unreadable: not "killed"
    now = time.monotonic()
    _forget(unit, min(end, now + CLEANUP_S))  # best effort, inside what is left of the one deadline
    if timed_out or sigkilled:
        return Result(124, "", f"{argv[0]}: no answer in {timeout} s")
    return Result(proc.returncode, out, err)


def _real(argv: Sequence[str], *, env: Mapping[str, str] | None = None) -> Result:
    effective_env = (
        {**os.environ, "LC_ALL": "C", "LANG": "C"}
        if env is None
        else {"LC_ALL": "C", "LANG": "C", **env}
    )
    try:
        done = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            check=False,
            timeout=TIMEOUT_S,
            env=effective_env,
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


def run(
    argv: Sequence[str],
    *,
    timeout: int | None = None,
    unit: str | None = None,
    env: Mapping[str, str] | None = None,
) -> Result:
    """Run ``argv``. ``timeout`` (seconds) and ``unit`` go together and are only
    for the one verb that waits on a long recovery: the command runs contained
    (see :func:`_contained`). A timeout with no unit is a ``ValueError``, never
    a run in a weaker boundary. Passing ``env`` replaces the child's inherited
    environment with an explicit allow-list (plus ``LC_ALL=C`` and ``LANG=C``)
    and cannot be combined with ``unit``. A test's fake sees the argv alone."""
    if (timeout is None) != (unit is None):
        raise ValueError("timeout and unit go together")
    if unit is not None and env is not None:
        raise ValueError("env cannot be combined with unit")
    if unit is not None and timeout is not None and _runner is _real:
        return _contained(tuple(argv), timeout, unit)
    if _runner is _real:
        return _real(tuple(argv), env=env)
    return _runner(tuple(argv))
