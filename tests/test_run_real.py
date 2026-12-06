"""The contained long run, with the real runner and a harmless stub.

``run(argv, timeout=..., unit=...)`` is the path ``modem reset`` takes as root:
the command runs in a transient systemd service whose cgroup nothing inside can
leave, is killed and observed empty before the call returns, and starts from
three words of environment. Every other test fakes the runner, so these are the
only ones that notice that branch being removed.

They need a systemd manager. Root's is the system one; here, with no privilege,
the user manager stands in (``MANAGER`` and ``CLIENT_ENV_EXTRA`` point the
module at it). They skip, with the reason, where there is none.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path

import pytest

from hammunition_devctl import run as run_mod
from hammunition_devctl.run import run, set_runner


def _user_manager_env() -> dict[str, str] | None:
    runtime = f"/run/user/{os.getuid()}"
    if shutil.which("systemd-run") is None or not os.path.exists(f"{runtime}/systemd"):
        return None
    env = {"XDG_RUNTIME_DIR": runtime}
    bus = f"{runtime}/bus"
    if os.path.exists(bus):
        env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={bus}"
    probe = subprocess.run(
        ["systemctl", "--user", "show", "-p", "Version", "--value"],
        env={**env, "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    return env if probe.returncode == 0 else None


USER_ENV = _user_manager_env()
pytestmark = pytest.mark.skipif(USER_ENV is None, reason="no systemd user manager to stand in for root's")


@pytest.fixture(autouse=True)
def _real_runner(monkeypatch: pytest.MonkeyPatch) -> str:
    set_runner(None)
    monkeypatch.setattr(run_mod, "MANAGER", ("--user",))
    monkeypatch.setattr(run_mod, "CLIENT_ENV_EXTRA", dict(USER_ENV or {}))
    monkeypatch.setattr(run_mod, "ROOT_UID", os.getuid())
    return f"hammunition-test-{uuid.uuid4().hex[:8]}"


@pytest.fixture
def unit() -> str:
    return f"hammunition-test-{uuid.uuid4().hex[:8]}"


def _script(tmp_path: Path, body: str) -> tuple[str, ...]:
    path = tmp_path / "stub.sh"
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return ("/bin/sh", str(path))


def _gone(pid: int) -> bool:
    for _ in range(80):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.1)
    return False


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


ESCAPE = (
    "import os,sys,time\n"
    "os.setsid()\n"
    "open(sys.argv[1],'w').write(str(os.getpid()))\n"
    "signal_ok = __import__('signal').signal(__import__('signal').SIGTERM, __import__('signal').SIG_IGN)\n"
    "time.sleep(60)\n"
)


def test_a_child_that_leaves_the_process_group_is_still_killed_and_the_call_waits_for_it(
    tmp_path: Path, unit: str
) -> None:
    pidfile = tmp_path / "pid"
    script = tmp_path / "escape.py"
    script.write_text(ESCAPE)
    argv = _script(
        tmp_path,
        f"trap '' TERM\n/usr/bin/python3 {script} {pidfile} &\nwhile :; do sleep 1; done\n",
    )
    started = time.monotonic()
    result = run(argv, timeout=2, unit=unit)
    elapsed = time.monotonic() - started
    assert result.returncode == 124
    assert elapsed < 30
    pid = int(pidfile.read_text())
    # the call may not return while the escaped descendant still runs
    assert not _alive(pid), "the call returned with the escaped child still alive"


def test_the_unit_is_gone_when_the_call_returns(tmp_path: Path, unit: str) -> None:
    result = run(_script(tmp_path, "echo done\n"), timeout=20, unit=unit)
    assert (result.ok, result.stdout.strip()) == (True, "done")
    assert run_mod._unit_empty(unit, time.monotonic() + 15)


def test_the_exit_status_is_the_commands(tmp_path: Path, unit: str) -> None:
    assert run(_script(tmp_path, "exit 3\n"), timeout=20, unit=unit).returncode == 3


def test_the_child_gets_none_of_the_callers_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unit: str
) -> None:
    monkeypatch.setenv("SECRET_TOKEN", "hunter2")
    monkeypatch.setenv("LD_PRELOAD", "/nonexistent.so")
    result = run(_script(tmp_path, 'echo "$SECRET_TOKEN|$LD_PRELOAD|$LC_ALL|$LANG"\n'), timeout=20, unit=unit)
    assert result.ok
    assert result.stdout.strip() == "||C|C"


def test_the_ordinary_run_keeps_the_inherited_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SOME_VAR", "kept")
    assert run(_script(tmp_path, 'echo "$SOME_VAR"\n')).stdout.strip() == "kept"


def test_a_unit_that_cannot_be_started_is_its_own_code_never_a_plain_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unit: str
) -> None:
    monkeypatch.setattr(run_mod, "SYSTEMD_RUN", "/nonexistent/systemd-run")
    assert run(_script(tmp_path, "echo hi\n"), timeout=5, unit=unit).returncode == run_mod.UNIT_NOT_STARTED


def test_a_unit_name_already_in_use_is_refused_and_not_started(tmp_path: Path, unit: str) -> None:
    env = {**run_mod.LONG_ENV, **run_mod.CLIENT_ENV_EXTRA}
    first = subprocess.run(
        ["systemd-run", "--user", f"--unit={unit}", "--collect", "/bin/sleep", "60"],
        env=env,
        capture_output=True,
        timeout=20,
        check=False,
    )
    assert first.returncode == 0
    try:
        second = run(_script(tmp_path, "echo hi\n"), timeout=20, unit=unit)
        assert second.returncode == run_mod.UNIT_NOT_STARTED
        assert "hi" not in second.stdout
        assert subprocess.run(["systemctl", "--user", "is-active", "--quiet", f"{unit}.service"], env=env, check=False, timeout=20).returncode == 0
    finally:
        subprocess.run(["systemctl", "--user", "kill", "--signal=SIGKILL", f"{unit}.service"], env=env, check=False, timeout=20)


def test_unknown_unit_state_never_kills(monkeypatch: pytest.MonkeyPatch, unit: str) -> None:
    calls: list[tuple[str, ...]] = []
    def unknown(*args: str, deadline: float) -> None:
        calls.append(args)
        return None
    monkeypatch.setattr(run_mod, "_systemctl", unknown)
    assert run(("/bin/true",), timeout=5, unit=unit).returncode == run_mod.UNIT_NOT_EMPTY
    assert not any(call[0] == "kill" for call in calls)


def test_a_timeout_without_a_unit_is_refused_not_run_uncontained(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        run(_script(tmp_path, "echo hi\n"), timeout=5)


def test_a_unit_that_does_not_empty_is_reported_not_swallowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unit: str
) -> None:
    monkeypatch.setattr(run_mod, "_unit_empty", lambda name, deadline: False)
    monkeypatch.setattr(run_mod, "EMPTY_WAIT_S", 0.2)
    monkeypatch.setattr(run_mod, "BACKSTOP_WAIT_S", 0.2)
    result = run(_script(tmp_path, "echo hi\n"), timeout=20, unit=unit)
    assert result.returncode == run_mod.UNIT_NOT_EMPTY


def test_a_main_process_that_kills_itself_is_a_timeout_by_the_managers_record(
    tmp_path: Path, unit: str
) -> None:
    result = run(_script(tmp_path, "kill -KILL $$\n"), timeout=20, unit=unit)
    assert result.returncode == 124
    assert run_mod._unit_empty(unit, time.monotonic() + 15)


def test_a_child_that_prints_the_killed_wording_and_exits_255_is_not_a_timeout(
    tmp_path: Path, unit: str
) -> None:
    result = run(
        _script(tmp_path, 'echo "code=killed, status=9/KILL" >&2; exit 255\n'), timeout=20, unit=unit
    )
    assert result.returncode == 255


def test_a_client_that_cannot_be_reaped_is_reported_stuck_without_an_unbounded_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unit: str
) -> None:
    class Stuck:
        pid = 2**22 + 7
        returncode = None

        def communicate(self, timeout: float | None = None) -> tuple[str, str]:
            raise subprocess.TimeoutExpired("x", timeout or 0)

        def wait(self, timeout: float | None = None) -> int:
            assert timeout is not None, "an unbounded wait"
            raise subprocess.TimeoutExpired("x", timeout)

        def kill(self) -> None:
            pass

    monkeypatch.setattr(run_mod.subprocess, "Popen", lambda *a, **k: Stuck())
    monkeypatch.setattr(run_mod.os, "killpg", lambda *a: None)
    monkeypatch.setattr(run_mod, "_systemctl", lambda *a, deadline: None)
    monkeypatch.setattr(run_mod, "CLIENT_REAP_S", 0.2)
    monkeypatch.setattr(run_mod, "EMPTY_WAIT_S", 0.2)
    monkeypatch.setattr(run_mod, "BACKSTOP_WAIT_S", 0.2)
    started = time.monotonic()
    assert run(("/bin/true",), timeout=1, unit=unit).returncode == run_mod.UNIT_NOT_EMPTY
    assert time.monotonic() - started < 6
