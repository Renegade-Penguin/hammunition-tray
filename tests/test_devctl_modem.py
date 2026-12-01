"""``modem``: the state read and the one fixed ``reset``, with the recovery tool faked.

The fake tool is a ``Result`` keyed by argv, so nothing here starts a process,
touches the real modem, or reads the real ``/sys`` or ``/run``.
"""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path

import pytest
from helper_fakes import FakeRunner

from hammunition_devctl import modem
from hammunition_devctl.devctl import main
from hammunition_devctl.run import Result, set_runner

MMCLI = ("mmcli", "-L")
LISTED = "\t/org/freedesktop/ModemManager1/Modem/0 [Quectel] RM520N\n"
NONE_LISTED = "No modems were found\n"


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """A tool, a lock directory and a USB tree under tmp, owned by the test user."""
    libexec = tmp_path / "usr" / "local" / "libexec"
    libexec.mkdir(parents=True)
    for d in (libexec, libexec.parent, libexec.parent.parent):
        d.chmod(0o755)
    tool = libexec / "quectel-usbnet"
    tool.write_text("#!/bin/sh\n")
    tool.chmod(0o755)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    run_dir.chmod(0o755)
    usb = tmp_path / "usb"
    usb.mkdir()
    monkeypatch.setattr(modem, "TOOL", str(tool))
    monkeypatch.setattr(modem, "LOCK", str(run_dir / "lock"))
    monkeypatch.setattr(modem, "USB_SYSFS", usb)
    # "root" is whoever runs the suite, so the accepting path is testable
    monkeypatch.setattr(modem, "ROOT_UID", os.getuid())
    # the real chain ends at "/"; under tmp it ends at the test's own root
    monkeypatch.setattr(modem, "ANCHOR", str(tmp_path))
    # the fake runner never starts a unit; the fail-closed path has its own tests
    monkeypatch.setattr(modem, "_containment_problem", lambda: None)
    return {"tool": tool, "libexec": libexec, "run": run_dir, "usb": usb}


def _usb(world: dict[str, Path], name: str, vendor: str) -> None:
    d = world["usb"] / name
    d.mkdir()
    (d / "idVendor").write_text(vendor + "\n")


def _argv(world: dict[str, Path]) -> tuple[str, ...]:
    return ("/usr/bin/timeout", "--kill-after=10", "300", str(world["tool"]), "recover", "--yes")


def _state(capsys: pytest.CaptureFixture[str]) -> dict[str, object]:
    assert main(["modem", "state"]) == 0
    return json.loads(capsys.readouterr().out)  # type: ignore[no-any-return]


# --- state ---------------------------------------------------------------------


def test_state_is_one_fixed_argv_and_one_document(
    world: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    runner = FakeRunner({MMCLI: Result(0, LISTED)})
    set_runner(runner)
    doc = _state(capsys)
    assert doc["kind"] == "modem" and doc["version"] == 1
    assert tuple(doc) == ("kind", "version", "state", "detail")
    assert runner.calls == [MMCLI]


def test_a_listed_modem_is_detected(world: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    set_runner(FakeRunner({MMCLI: Result(0, LISTED)}))
    assert _state(capsys)["state"] == "detected"


def test_no_listed_modem_but_a_quectel_on_the_bus_is_not_detected(
    world: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    _usb(world, "whatever-3", "2c7c")
    set_runner(FakeRunner({MMCLI: Result(0, NONE_LISTED)}))
    assert _state(capsys)["state"] == "not-detected"


def test_the_vendor_id_is_matched_not_the_bus_path(
    world: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    _usb(world, "9-9.9.9", "2C7C")  # an odd path, an upper-case id
    set_runner(FakeRunner({MMCLI: Result(0, NONE_LISTED)}))
    assert _state(capsys)["state"] == "not-detected"


def test_another_vendor_on_the_bus_is_absent_not_a_modem(
    world: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    _usb(world, "1-1", "1d6b")
    set_runner(FakeRunner({MMCLI: Result(0, NONE_LISTED)}))
    assert _state(capsys)["state"] == "absent"


def test_modemmanager_unreadable_is_unknown_never_not_detected(
    world: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    _usb(world, "1-1", "2c7c")
    set_runner(FakeRunner({MMCLI: Result(127, "", "mmcli: command not found")}))
    doc = _state(capsys)
    assert doc["state"] == "unknown" and "mmcli" in str(doc["detail"])
    set_runner(FakeRunner({MMCLI: Result(1, "", "error: couldn't connect")}))
    assert _state(capsys)["state"] == "unknown"


# --- reset ---------------------------------------------------------------------


def _healthy(world: dict[str, Path], result: Result) -> FakeRunner:
    return FakeRunner({_argv(world): result, MMCLI: Result(0, LISTED)})


def _reset(as_root: None, capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    code = main(["modem", "reset"])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_reset_recovered_names_the_rung(
    world: dict[str, Path], as_root: None, capsys: pytest.CaptureFixture[str]
) -> None:
    said = "rung 1: nmcli radio wwan on\nrecovered at rung 4b: a modem is listed and the cdc-wdm device is not unavailable\n"
    runner = _healthy(world, Result(0, said))
    set_runner(runner)
    code, out, _ = _reset(as_root, capsys)
    assert (code, out) == (0, "outcome: recovered rung=4b\n")
    assert runner.calls == [_argv(world), MMCLI]  # the one fixed argv, then the state read


def test_reset_when_already_healthy_is_recovered_with_no_rung(
    world: dict[str, Path], as_root: None, capsys: pytest.CaptureFixture[str]
) -> None:
    set_runner(_healthy(world, Result(0, "already healthy: a modem is listed\n")))
    assert _reset(as_root, capsys)[:2] == (0, "outcome: recovered rung=none\n")


@pytest.mark.parametrize(
    "said",
    [
        "",
        "recovered at rung 9: forged\n",
        "recovered at rung `reboot`: forged\n",
        "all fine, honest\n",
    ],
)
def test_exit_zero_without_a_valid_rung_line_is_never_recovered(
    world: dict[str, Path], as_root: None, capsys: pytest.CaptureFixture[str], said: str
) -> None:
    _usb(world, "1-4", "2c7c")
    set_runner(_healthy(world, Result(0, said)))
    assert _reset(as_root, capsys)[:2] == (1, "outcome: still-down\n")


def test_exit_zero_with_a_rung_line_but_no_modem_listed_is_not_recovered(
    world: dict[str, Path], as_root: None, capsys: pytest.CaptureFixture[str]
) -> None:
    _usb(world, "1-4", "2c7c")
    for mm in (Result(0, NONE_LISTED), Result(1, "", "boom"), Result(127, "", "")):
        set_runner(FakeRunner({_argv(world): Result(0, "recovered at rung 2: ok\n"), MMCLI: mm}))
        assert _reset(as_root, capsys)[:2] == (1, "outcome: still-down\n")


def test_exit_zero_with_nothing_on_the_bus_after_is_a_power_cycle(
    world: dict[str, Path], as_root: None, capsys: pytest.CaptureFixture[str]
) -> None:
    set_runner(FakeRunner({_argv(world): Result(0, "recovered at rung 2: ok\n"), MMCLI: Result(0, NONE_LISTED)}))
    assert _reset(as_root, capsys)[:2] == (1, "outcome: power-cycle\n")


def test_reset_still_down_when_the_device_is_still_on_the_bus(
    world: dict[str, Path], as_root: None, capsys: pytest.CaptureFixture[str]
) -> None:
    _usb(world, "1-4", "2c7c")
    set_runner(FakeRunner({_argv(world): Result(1, "not recovered\n")}))
    assert _reset(as_root, capsys)[:2] == (1, "outcome: still-down\n")


def test_reset_needs_a_power_cycle_when_the_device_left_the_bus(
    world: dict[str, Path], as_root: None, capsys: pytest.CaptureFixture[str]
) -> None:
    set_runner(FakeRunner({_argv(world): Result(1, "not recovered\n")}))
    assert _reset(as_root, capsys)[:2] == (1, "outcome: power-cycle\n")


def test_reset_that_runs_out_of_time_says_so(
    world: dict[str, Path], as_root: None, capsys: pytest.CaptureFixture[str]
) -> None:
    _usb(world, "1-4", "2c7c")
    set_runner(FakeRunner({_argv(world): Result(124, "", "")}))
    assert _reset(as_root, capsys)[:2] == (1, "outcome: timeout\n")


def test_reset_with_no_tool_is_exit_2_tool_missing(
    world: dict[str, Path], as_root: None, capsys: pytest.CaptureFixture[str]
) -> None:
    world["tool"].unlink()
    runner = FakeRunner()
    set_runner(runner)
    code, out, err = _reset(as_root, capsys)
    assert (code, out) == (2, "outcome: tool-missing\n")
    assert "quectel-usbnet" in err and runner.calls == []


def test_reset_refuses_a_tool_that_root_does_not_own(
    world: dict[str, Path],
    as_root: None,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(modem, "ROOT_UID", os.getuid() + 1)  # the file is "someone else's"
    runner = FakeRunner()
    set_runner(runner)
    code, out, err = _reset(as_root, capsys)
    assert (code, out) == (2, "outcome: unsafe\n")
    assert str(world["tool"]) in err and "root-owned" in err and runner.calls == []


@pytest.mark.parametrize("mode", [0o775, 0o757, 0o777])
def test_reset_refuses_a_tool_others_can_write(
    world: dict[str, Path], as_root: None, capsys: pytest.CaptureFixture[str], mode: int
) -> None:
    world["tool"].chmod(mode)
    runner = FakeRunner()
    set_runner(runner)
    assert _reset(as_root, capsys)[:2] == (2, "outcome: unsafe\n")
    assert runner.calls == []


def test_reset_refuses_a_tool_in_a_directory_others_can_write(
    world: dict[str, Path], as_root: None, capsys: pytest.CaptureFixture[str]
) -> None:
    world["libexec"].chmod(0o777)
    runner = FakeRunner()
    set_runner(runner)
    assert _reset(as_root, capsys)[:2] == (2, "outcome: unsafe\n")
    assert runner.calls == []


def test_reset_refuses_a_symlink_in_place_of_the_tool(
    world: dict[str, Path], as_root: None, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    real = tmp_path / "elsewhere"
    real.write_text("#!/bin/sh\n")
    real.chmod(0o755)
    world["tool"].unlink()
    world["tool"].symlink_to(real)
    runner = FakeRunner()
    set_runner(runner)
    assert _reset(as_root, capsys)[:2] == (2, "outcome: unsafe\n")
    assert runner.calls == []


def test_reset_refuses_a_lock_file_that_is_a_symlink_or_loose(
    world: dict[str, Path], as_root: None, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    lock = Path(modem.LOCK)
    lock.symlink_to(tmp_path / "target")
    runner = FakeRunner()
    set_runner(runner)
    assert _reset(as_root, capsys)[:2] == (2, "outcome: unsafe\n")
    lock.unlink()
    lock.write_text("")
    lock.chmod(0o666)
    assert _reset(as_root, capsys)[:2] == (2, "outcome: unsafe\n")
    assert runner.calls == []


def test_a_second_reset_while_one_runs_is_busy_and_runs_nothing(
    world: dict[str, Path], as_root: None, capsys: pytest.CaptureFixture[str]
) -> None:
    lock = Path(modem.LOCK)
    fd = os.open(lock, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)  # the first click's reset holds it
        runner = FakeRunner()
        set_runner(runner)
        code, out, _ = _reset(as_root, capsys)
        assert (code, out) == (2, "outcome: busy\n")
        assert runner.calls == []
    finally:
        os.close(fd)
    # and once the first is done, the next one runs
    set_runner(_healthy(world, Result(0, "recovered at rung 1: ok\n")))
    assert _reset(as_root, capsys)[:2] == (0, "outcome: recovered rung=1\n")


def test_the_lock_is_held_while_the_tool_runs(world: dict[str, Path], as_root: None) -> None:
    seen: list[bool] = []

    def runner(argv: object) -> Result:
        fd = os.open(modem.LOCK, os.O_WRONLY)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                seen.append(False)
            except BlockingIOError:
                seen.append(True)
        finally:
            os.close(fd)
        if argv == MMCLI:
            return Result(0, LISTED)
        return Result(0, "recovered at rung 2: ok\n")

    set_runner(runner)  # type: ignore[arg-type]
    assert main(["modem", "reset"]) == 0
    assert seen == [True, True]  # held for the tool and for the state read after it


def test_reset_without_root_is_exit_2_and_runs_nothing(
    world: dict[str, Path], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    runner = FakeRunner()
    set_runner(runner)
    code, out, err = _reset(None, capsys)
    assert code == 2 and out == "" and "pkexec" in err
    assert runner.calls == []


@pytest.mark.parametrize("extra", [["--yes"], ["x"], ["; reboot"], ["--from", "5"]])
def test_reset_takes_no_arguments(extra: list[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        main(["modem", "reset", *extra])
    assert caught.value.code == 2


def test_the_command_is_one_constant_argv() -> None:
    assert modem.TOOL_ARGV_TAIL == ("recover", "--yes")
    assert modem.KILL_AFTER_S == 10 and modem.UNIT == "hammunition-modem-reset"
    assert modem.TOOL == "/usr/local/libexec/quectel-usbnet"
    assert modem.TIMEOUT_BIN == "/usr/bin/timeout" and modem.TIMEOUT_S == 300


# --- the chain of directories above the tool ------------------------------------


@pytest.mark.parametrize("level", ["libexec", "local", "usr"])
def test_reset_refuses_when_any_ancestor_directory_is_writable_by_others(
    world: dict[str, Path], as_root: None, capsys: pytest.CaptureFixture[str], level: str
) -> None:
    target = {
        "libexec": world["libexec"],
        "local": world["libexec"].parent,
        "usr": world["libexec"].parent.parent,
    }[level]
    target.chmod(0o775)  # group-writable is enough
    runner = FakeRunner()
    set_runner(runner)
    assert _reset(as_root, capsys)[:2] == (2, "outcome: unsafe\n")
    assert runner.calls == []


def test_reset_refuses_an_ancestor_that_root_does_not_own(
    world: dict[str, Path],
    as_root: None,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = os.lstat
    me = os.getuid()

    def lstat(path: str, **kw: object) -> os.stat_result:
        info = real(path, **kw)  # type: ignore[arg-type]
        if str(path) == str(world["libexec"].parent):
            fields = list(info)
            fields[4] = me + 1
            return os.stat_result(fields)
        return info

    monkeypatch.setattr(os, "lstat", lstat)
    runner = FakeRunner()
    set_runner(runner)
    assert _reset(as_root, capsys)[:2] == (2, "outcome: unsafe\n")
    assert runner.calls == []


def test_reset_refuses_an_ancestor_that_is_a_symlink(
    world: dict[str, Path], as_root: None, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    local = world["libexec"].parent
    moved = tmp_path / "usr" / "local.real"
    local.rename(moved)
    local.symlink_to(moved)
    runner = FakeRunner()
    set_runner(runner)
    assert _reset(as_root, capsys)[:2] == (2, "outcome: unsafe\n")
    assert runner.calls == []


def test_a_directory_swapped_between_the_check_and_the_run_is_refused(
    world: dict[str, Path],
    as_root: None,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def swap() -> None:  # a clean-looking replacement, a different directory
        old = world["libexec"].with_name("libexec.old")
        world["libexec"].rename(old)
        world["libexec"].mkdir(mode=0o755)
        world["libexec"].chmod(0o755)
        (world["libexec"] / "quectel-usbnet").write_text("#!/bin/sh\n")
        (world["libexec"] / "quectel-usbnet").chmod(0o755)

    monkeypatch.setattr(modem, "_between_check_and_exec", swap)
    runner = _healthy(world, Result(0, "recovered at rung 1: ok\n"))
    set_runner(runner)
    assert _reset(as_root, capsys)[:2] == (2, "outcome: unsafe\n")
    assert runner.calls == []


def test_an_unswapped_tree_passes_the_recheck(
    world: dict[str, Path],
    as_root: None,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(modem, "_between_check_and_exec", lambda: None)
    set_runner(_healthy(world, Result(0, "recovered at rung 1: ok\n")))
    assert _reset(as_root, capsys)[:2] == (0, "outcome: recovered rung=1\n")


# --- the real runner, with a stub for the tool -----------------------------------


def _stub(world: dict[str, Path], body: str) -> None:
    world["tool"].write_text("#!/bin/sh\n" + body)
    world["tool"].chmod(0o755)


def _gone(pid: int) -> bool:
    import time

    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.1)
    return False


def test_reset_without_containment_fails_closed_and_runs_nothing(
    world: dict[str, Path],
    as_root: None,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(modem, "_containment_problem", lambda: "systemd is not the running init")
    runner = FakeRunner()
    set_runner(runner)
    code, out, err = _reset(as_root, capsys)
    assert (code, out) == (2, "outcome: no-containment\n")
    assert "systemd" in err and runner.calls == []
    assert not Path(modem.LOCK).exists(), "nothing is locked for a run that never starts"


def test_a_unit_that_would_not_start_is_no_containment_and_a_stuck_one_is_stuck(
    world: dict[str, Path], as_root: None, capsys: pytest.CaptureFixture[str]
) -> None:
    from hammunition_devctl import run as run_mod

    set_runner(FakeRunner({_argv(world): Result(run_mod.UNIT_NOT_STARTED, "", "no")}))
    assert _reset(as_root, capsys)[:2] == (2, "outcome: no-containment\n")
    set_runner(FakeRunner({_argv(world): Result(run_mod.UNIT_NOT_EMPTY, "", "")}))
    assert _reset(as_root, capsys)[:2] == (1, "outcome: stuck\n")


def test_reset_runs_the_command_in_the_fixed_unit(
    world: dict[str, Path],
    as_root: None,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}

    def runner(argv: object, **kw: object) -> Result:  # pragma: no cover - replaced below
        raise AssertionError

    from hammunition_devctl import run as run_mod

    def fake_run(argv: object, *, timeout: int | None = None, unit: str | None = None) -> Result:
        seen.update(argv=tuple(argv), timeout=timeout, unit=unit)  # type: ignore[arg-type]
        return Result(1, "", "")

    monkeypatch.setattr(modem, "run", fake_run)
    _reset(as_root, capsys)
    assert seen["unit"] == modem.UNIT == "hammunition-modem-reset"
    assert seen["argv"] == _argv(world)
    assert seen["timeout"] == modem.TIMEOUT_S + modem.KILL_AFTER_S + 20
    assert run_mod.UNIT_NOT_STARTED != run_mod.UNIT_NOT_EMPTY


def test_a_descendant_that_leaves_the_process_group_is_dead_before_the_lock_is_released(
    world: dict[str, Path],
    as_root: None,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import test_run_real as real  # the user manager stands in for root's

    if real.USER_ENV is None:
        pytest.skip("no systemd user manager to stand in for root's")
    from hammunition_devctl import run as run_mod

    pidfile = tmp_path / "pid"
    escape = tmp_path / "escape.py"
    escape.write_text(real.ESCAPE)
    _stub(
        world,
        f"trap '' TERM\n/usr/bin/python3 {escape} {pidfile} &\nwhile :; do sleep 1; done\n",
    )
    monkeypatch.setattr(modem, "TIMEOUT_S", 1)
    monkeypatch.setattr(modem, "KILL_AFTER_S", 1)
    monkeypatch.setattr(modem, "UNIT", f"hammunition-test-{os.getpid()}")
    monkeypatch.setattr(run_mod, "MANAGER", ("--user",))
    monkeypatch.setattr(run_mod, "CLIENT_ENV_EXTRA", dict(real.USER_ENV))
    monkeypatch.setattr(run_mod, "ROOT_UID", os.getuid())
    _usb(world, "1-4", "2c7c")
    set_runner(None)
    code, out, _ = _reset(as_root, capsys)
    assert (code, out) == (1, "outcome: timeout\n")
    # reset() has returned, so the lock is closed: the escaped child must already be gone
    assert not real._alive(int(pidfile.read_text()))
    fd = os.open(modem.LOCK, os.O_WRONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(fd)
