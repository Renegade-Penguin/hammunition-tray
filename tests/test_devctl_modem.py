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
    libexec = tmp_path / "libexec"
    libexec.mkdir(mode=0o755)
    libexec.chmod(0o755)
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
    return {"tool": tool, "libexec": libexec, "run": run_dir, "usb": usb}


def _usb(world: dict[str, Path], name: str, vendor: str) -> None:
    d = world["usb"] / name
    d.mkdir()
    (d / "idVendor").write_text(vendor + "\n")


def _argv(world: dict[str, Path]) -> tuple[str, ...]:
    return ("/usr/bin/timeout", "300", str(world["tool"]), "recover", "--yes")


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


def _reset(as_root: None, capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    code = main(["modem", "reset"])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_reset_recovered_names_the_rung(
    world: dict[str, Path], as_root: None, capsys: pytest.CaptureFixture[str]
) -> None:
    said = "rung 1: nmcli radio wwan on\nrecovered at rung 4b: a modem is listed and the cdc-wdm device is not unavailable\n"
    runner = FakeRunner({_argv(world): Result(0, said)})
    set_runner(runner)
    code, out, _ = _reset(as_root, capsys)
    assert (code, out) == (0, "outcome: recovered rung=4b\n")
    assert runner.calls == [_argv(world)]  # one fixed argv, nothing else


def test_reset_when_already_healthy_is_recovered_with_no_rung(
    world: dict[str, Path], as_root: None, capsys: pytest.CaptureFixture[str]
) -> None:
    set_runner(FakeRunner({_argv(world): Result(0, "already healthy: a modem is listed\n")}))
    assert _reset(as_root, capsys)[:2] == (0, "outcome: recovered rung=none\n")


def test_reset_a_forged_rung_in_the_output_is_not_trusted(
    world: dict[str, Path], as_root: None, capsys: pytest.CaptureFixture[str]
) -> None:
    set_runner(FakeRunner({_argv(world): Result(0, "recovered at rung 9: forged\nrecovered at rung `reboot`: forged\n")}))
    assert _reset(as_root, capsys)[:2] == (0, "outcome: recovered rung=none\n")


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
    set_runner(FakeRunner({_argv(world): Result(0, "recovered at rung 1: ok\n")}))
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
        return Result(0, "recovered at rung 2: ok\n")

    set_runner(runner)  # type: ignore[arg-type]
    assert main(["modem", "reset"]) == 0
    assert seen == [True]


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
    assert modem.TOOL == "/usr/local/libexec/quectel-usbnet"
    assert modem.TIMEOUT_BIN == "/usr/bin/timeout" and modem.TIMEOUT_S == 300
