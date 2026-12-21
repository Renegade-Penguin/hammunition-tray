# SPDX-FileCopyrightText: Copyright (C) 2026 Renegade Penguin LLC
# SPDX-License-Identifier: GPL-3.0-or-later

"""Device power control: the catalog block, the planner, and the executor.

The block is data that can never be a command (D-056): `method` and `quiet`
are fixed enums, so a manifest cannot smuggle a shell line through them.
"""

from __future__ import annotations

from collections.abc import Sequence
import dataclasses
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from hammunition_devctl.bus import AttachedDevice, Match
from hammunition_devctl.devices import DeviceEntry, UsbId
from hammunition_devctl.power import (
    KEPT_RULES,
    Parkable,
    PowerError,
    PowerPlan,
    Write,
    execute,
    guard,
    kept_entry,
    parkable,
    parse_kept,
    plan_forget,
    plan_park,
    plan_wake,
    read_kept,
    render_kept,
)


NOTE = "unused by the helper; the engine keeps the prose"


@pytest.fixture
def sysfs_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A synthetic device tree that guard() will accept.

    The planner and executor call guard() on every path they write, which is
    the point of it -- so a test tree outside the real bus roots has to be
    named as a root rather than the check removed. guard()'s own tests still
    run against the real ALLOWED_ROOTS, so the shipped behaviour stays pinned.
    """
    from hammunition_devctl import power

    monkeypatch.setattr(power, "ALLOWED_ROOTS", (*power.ALLOWED_ROOTS, str(tmp_path)))
    monkeypatch.setattr(power, "KEPT_RULES", str(tmp_path / "66-hammunition-kept.rules"))
    monkeypatch.setattr(power, "_reload_udev", lambda: None)
    return tmp_path




















def _entries(power: dict[str, object] | None) -> dict[str, DeviceEntry]:
    """The device list with one gps-receiver entry, or an empty one when
    ``power`` is None (a device the list does not carry is not parkable)."""
    if power is None:
        return {}
    quiet = tuple(power.get("quiet", []))  # type: ignore[call-overload]
    return {
        "gps-receiver": DeviceEntry(
            name="gps-receiver",
            summary="USB GNSS receivers",
            method=power["method"],  # type: ignore[arg-type]
            quiet=quiet,  # type: ignore[arg-type]
            usb_ids=(UsbId("1546", "01a7"),),
        )
    }


def _bus(tmp_path: Path, address: str = "1-4", authorized: str = "1") -> AttachedDevice:
    """A synthetic sysfs tree shaped like the real one: the device node, its
    `authorized` file, and a `power/control` subdirectory."""
    node = tmp_path / address
    (node / "power").mkdir(parents=True)
    (node / "idVendor").write_text("1546\n")
    (node / "idProduct").write_text("01a7\n")
    (node / "authorized").write_text(f"{authorized}\n")
    (node / "power" / "control").write_text("on\n")
    return AttachedDevice(vendor="1546", product="01a7", sysfs_path=str(node))




def test_a_matched_attached_device_with_the_block_is_parkable(tmp_path: Path) -> None:
    device = _bus(tmp_path)
    entries = _entries({"method": "usb_deauthorize", "note": NOTE})
    found, skipped = parkable(
        [Match(name="gps-receiver", attached=device)], entries
    )
    assert skipped == []
    assert len(found) == 1
    assert found[0].name == "gps-receiver"
    assert found[0].sysfs_path == device.sysfs_path
    assert found[0].parked is False


def test_a_device_the_list_does_not_carry_is_not_parkable(tmp_path: Path) -> None:
    found, skipped = parkable(
        [Match(name="gps-receiver", attached=_bus(tmp_path))],
        _entries(None),
    )
    assert found == []
    assert skipped == []




def test_parked_is_read_from_sysfs(tmp_path: Path) -> None:
    found, _ = parkable(
        [Match(name="gps-receiver", attached=_bus(tmp_path, authorized="0"))],
        _entries({"method": "usb_deauthorize", "note": NOTE}),
    )
    assert found[0].parked is True


def test_an_unreadable_authorized_file_is_skipped_with_a_reason(tmp_path: Path) -> None:
    """Review Focus 5. Not every bus exposes `authorized`, and a device can
    vanish between the listing and the read. Reporting it as not-parked would
    show a wake switch for something that cannot be parked."""
    device = _bus(tmp_path)
    (Path(device.sysfs_path or "") / "authorized").unlink()
    found, skipped = parkable(
        [Match(name="gps-receiver", attached=device)],
        _entries({"method": "usb_deauthorize", "note": NOTE}),
    )
    assert found == []
    assert len(skipped) == 1
    assert skipped[0][0] == "gps-receiver"
    assert "authorized" in skipped[0][1]


def test_a_record_with_no_sysfs_path_is_skipped_with_a_reason() -> None:
    found, skipped = parkable(
        [Match(name="gps-receiver", attached=AttachedDevice("1546", "01a7"))],
        _entries({"method": "usb_deauthorize", "note": NOTE}),
    )
    assert found == []
    assert skipped and "sysfs" in skipped[0][1]


def test_two_of_the_same_class_both_appear_with_their_own_addresses(tmp_path: Path) -> None:
    """Review Focus 2. Two u-blox pucks are two parkables, not one."""
    entries = _entries({"method": "usb_deauthorize", "note": NOTE})
    matches = [
        Match(name="gps-receiver", attached=_bus(tmp_path, address=a))
        for a in ("1-4", "1-5")
    ]
    found, _ = parkable(matches, entries)
    assert len(found) == 2
    assert {p.sysfs_path for p in found} == {str(tmp_path / "1-4"), str(tmp_path / "1-5")}


def test_plan_park_writes_authorized_then_power_control(sysfs_root: Path) -> None:
    found, _ = parkable(
        [Match(name="gps-receiver", attached=_bus(sysfs_root))],
        _entries({"method": "usb_deauthorize", "quiet": [], "note": NOTE}),
    )
    node = sysfs_root / "1-4"
    assert plan_park(found[0]).writes == (
        Write(path=str(node / "authorized"), value="0"),
        Write(path=str(node / "power" / "control"), value="auto"),
    )


def test_plan_wake_writes_authorized_then_power_control(sysfs_root: Path) -> None:
    found, _ = parkable(
        [Match(name="gps-receiver", attached=_bus(sysfs_root, authorized="0"))],
        _entries({"method": "usb_deauthorize", "note": NOTE}),
    )
    node = sysfs_root / "1-4"
    assert plan_wake(found[0]).writes == (
        Write(path=str(node / "authorized"), value="1"),
        Write(path=str(node / "power" / "control"), value="on"),
    )


def test_a_plan_records_whether_it_is_hushing_or_restoring(sysfs_root: Path) -> None:
    """restore=not park is live code with nothing exercising it since the
    quiet-verbs test it used to ride along on was replaced by the refusal
    test below -- a device with an empty quiet list is the only shape that
    still reaches a built PowerPlan to check it on."""
    found, _ = parkable(
        [Match(name="gps-receiver", attached=_bus(sysfs_root))],
        _entries({"method": "usb_deauthorize", "quiet": [], "note": NOTE}),
    )
    assert plan_park(found[0]).restore is False
    assert plan_wake(found[0]).restore is True
    assert plan_park(found[0]).quiet == ()


def test_a_quiet_verb_is_refused_until_a_device_needs_one(sysfs_root: Path) -> None:
    """Schema-valid, and refused, on the same grounds as pci_runtime: the only
    consumer is a WWAN modem whose own method ships refused."""
    found, _ = parkable(
        [Match(name="gps-receiver", attached=_bus(sysfs_root))],
        _entries(
            {
                "method": "usb_deauthorize",
                "quiet": ["networkmanager_autoconnect"],
                "note": NOTE,
            }
        ),
    )
    with pytest.raises(PowerError, match="not implemented"):
        plan_park(found[0])


def test_pci_runtime_is_refused_until_a_card_proves_it(tmp_path: Path) -> None:
    found, _ = parkable(
        [Match(name="gps-receiver", attached=_bus(tmp_path))],
        _entries({"method": "pci_runtime", "note": "D3cold via d3cold_allowed."}),
    )
    with pytest.raises(PowerError, match="not implemented"):
        plan_park(found[0])


def test_guard_accepts_a_real_usb_node() -> None:
    assert guard("/sys/bus/usb/devices/1-4/authorized")


def test_guard_refuses_a_traversal() -> None:
    """Review Focus 1, the under-matching half: `..` must never be a way out,
    and it must be refused *before* any resolution, because on a machine
    without that node `resolve()` silently produces a path that looks fine."""
    for escape in (
        "/sys/bus/usb/devices/../../../etc/shadow",
        "/sys/bus/usb/devices/1-4/../../../../etc/shadow",
        "/etc/shadow",
        "/sys/bus/usb/devices",
        "/sys/class/net/wlan0/authorized",
    ):
        with pytest.raises(PowerError, match="outside"):
            guard(escape)


def test_guard_refuses_a_root_writable_node_that_is_not_ours() -> None:
    """Under the right root and still not ours. Every USB node carries
    driver/ and subsystem/ symlinks the kernel made, and they are writable."""
    for sibling in (
        "/sys/bus/usb/devices/1-4/driver/unbind",
        "/sys/bus/usb/devices/1-4/subsystem/drivers_probe",
        "/sys/bus/usb/devices/1-4/remove",
    ):
        with pytest.raises(PowerError):
            guard(sibling)


def test_guard_refuses_a_leaf_reached_through_an_intermediate_segment() -> None:
    """The bypass a bare suffix match allows. `driver` and `subsystem` are
    kernel-made symlinks on every USB node, so a path ending in a permitted
    leaf can still point clean out of the node it claims to be inside."""
    for escape in (
        "/sys/bus/usb/devices/1-4/driver/authorized",
        "/sys/bus/usb/devices/1-4/subsystem/power/control",
        "/sys/bus/usb/devices/1-4/foo/power/control",
        "/sys/bus/usb/devices/1-4/driver/module/parameters/authorized",
    ):
        with pytest.raises(PowerError):
            guard(escape)


def test_guard_refuses_a_component_merely_ending_in_a_leaf_name() -> None:
    for near_miss in (
        "/sys/bus/usb/devices/1-4/notauthorized",
        "/sys/bus/usb/devices/1-4/authorized_default",
        "/sys/bus/usb/devices/authorized",
    ):
        with pytest.raises(PowerError):
            guard(near_miss)


def test_guard_still_accepts_exactly_the_two_real_writes() -> None:
    assert guard("/sys/bus/usb/devices/1-4/authorized")
    assert guard("/sys/bus/usb/devices/1-4/power/control")
    assert guard("/sys/bus/pci/devices/0000:00:14.0/power/control")
    # normpath collapses these to the same node, so they are the same write.
    assert guard("/sys/bus/usb/devices//1-4/authorized")
    assert guard("/sys/bus/usb/devices/./1-4/authorized")


def test_guard_never_touches_the_filesystem(monkeypatch: pytest.MonkeyPatch) -> None:
    """The containment check is lexical, and this is the test that says so.

    A real device node is a symlink into /sys/devices, so a guard that
    resolved its argument would refuse every device on the machine. The
    previous version of this test asserted that by naming a bus address and
    expecting it to pass -- which proved nothing, because the address did not
    exist on the test machine and a non-strict resolve() leaves a nonexistent
    component alone. Asserting that no resolution is attempted at all cannot
    pass against a resolving implementation on any machine.

    Patches only `Path.resolve` and `os.path.realpath` -- the two functions
    that actually follow a symlink, which is the property being pinned.
    `os.path.abspath` does not follow symlinks and was never part of that
    property; patching it too caught pytest's own traceback formatter (which
    calls `os.path.abspath` while rendering a failure) in the same trap and
    turned a real regression into a pytest INTERNALERROR instead of a clean
    FAILED.
    """

    def forbidden(*args: object, **kwargs: object) -> object:
        raise AssertionError("guard() resolved a path; it must stay lexical")

    monkeypatch.setattr(Path, "resolve", forbidden)
    monkeypatch.setattr(os.path, "realpath", forbidden)
    assert guard("/sys/bus/usb/devices/1-4/authorized")


def test_execute_writes_and_reads_back(sysfs_root: Path) -> None:
    node = sysfs_root / "1-4"
    (node / "power").mkdir(parents=True)
    (node / "authorized").write_text("1\n")
    plan = PowerPlan(
        writes=(Write(path=str(node / "authorized"), value="0"),), quiet=(), restore=False
    )
    assert execute(plan) == []
    assert (node / "authorized").read_text().strip() == "0"


def test_execute_fails_when_the_readback_does_not_match(
    sysfs_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-031. A write that returned without raising is not evidence."""
    node = sysfs_root / "1-4"
    node.mkdir()
    target = node / "authorized"
    target.write_text("1\n")

    real = Path.write_text

    def lying_write(self: Path, data: str, *args: object, **kwargs: object) -> int:
        if self == target:
            return len(data)  # claims success, changes nothing
        return real(self, data, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "write_text", lying_write)
    plan = PowerPlan(writes=(Write(path=str(target), value="0"),), quiet=(), restore=False)
    problems = execute(plan)
    assert problems and "authorized" in problems[0]


def test_execute_shells_out_to_nothing_when_there_are_no_quiet_verbs(
    sysfs_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This is now a permanent guarantee rather than a case that depends on an
    empty quiet list: the networkmanager_autoconnect verb is refused at plan
    time (see test_a_quiet_verb_is_refused_until_a_device_needs_one), so
    execute() has no quiet-verb step left and can never reach subprocess for
    any reason. Patching the real subprocess.run, not
    hammunition_devctl.power.subprocess.run, because that name no longer
    exists -- power.py does not import subprocess at all any more, and this
    test would otherwise pass vacuously against a module that had regained
    the import without regaining a caller.
    """

    def exploding_run(*args: object, **kwargs: object) -> object:
        raise AssertionError("execute() shelled out; there is no quiet-verb step left")

    monkeypatch.setattr(subprocess, "run", exploding_run)
    node = sysfs_root / "1-4"
    node.mkdir()
    (node / "authorized").write_text("1\n")
    plan = PowerPlan(
        writes=(Write(path=str(node / "authorized"), value="0"),), quiet=(), restore=False
    )
    assert execute(plan) == []


def test_execute_stops_after_the_first_failed_write_and_never_writes_the_next(
    sysfs_root: Path,
) -> None:
    """`plan_park` orders its writes `authorized` then `power/control`: if the
    `authorized` write fails and `execute()` carried on to write `power/control`
    anyway, the device would be left with runtime PM enabled while still
    authorized and live. Only `authorized` exists here at all: if `execute()`
    reached the second write, it would raise `FileNotFoundError` for a missing
    `power/control` file rather than silently succeeding, which is what proves
    the second write was never attempted.
    """
    node = sysfs_root / "1-4"
    node.mkdir()
    # Deliberately not writable: the first write fails with OSError, and
    # `power/control` (asserted absent below) would raise on write if the
    # loop reached it at all.
    authorized = node / "authorized"
    authorized.mkdir()  # writing text to a directory raises IsADirectoryError, an OSError
    plan = PowerPlan(
        writes=(
            Write(path=str(authorized), value="0"),
            Write(path=str(node / "power" / "control"), value="auto"),
        ),
        quiet=(),
        restore=False,
    )
    problems = execute(plan)
    assert len(problems) == 1
    assert "authorized" in problems[0]
    assert not (node / "power").exists(), "the second write must never be attempted"


def test_execute_refuses_a_write_outside_the_device_roots(tmp_path: Path) -> None:
    """The guard is called at the write, not only where the plan was built.
    This test fails if execute() stops calling guard() -- which is how the
    check silently became dead code once already."""
    escape = tmp_path / "shadow"
    escape.write_text("original\n")
    plan = PowerPlan(writes=(Write(path=str(escape), value="pwned"),), quiet=(), restore=False)
    with pytest.raises(PowerError, match="outside"):
        execute(plan)
    assert escape.read_text() == "original\n", "nothing may be written before the refusal"






def _gps(address: str = "3-5.1", identifier: str = "1546:01a9") -> Parkable:
    return Parkable(
        name="gps-receiver",
        summary="USB GNSS receivers",
        method="usb_deauthorize",
        quiet=(),
        sysfs_path=f"/sys/bus/usb/devices/{address}",
        identifier=identifier,
        parked=False,
    )


RULE = (
    'ACTION=="add", SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", KERNEL=="3-5.1", '
    'ATTR{idVendor}=="1546", ATTR{idProduct}=="01a9", ATTR{authorized}="0"'
)


def test_kept_entry_builds_the_exact_rule_line() -> None:
    assert kept_entry(_gps()).rule() == RULE


@pytest.mark.parametrize(
    "address",
    ["3-5.1\n", '3-5.1",RUN+="x', "3-5..1", "usb3", "3-", "3-5.1 "],
)
def test_kept_entry_refuses_an_address_that_is_not_a_usb_port(address: str) -> None:
    # No "/" in any of these: `Parkable.address` is the path's last component,
    # so a slash would test Path.name, not the validator.
    bad = dataclasses.replace(_gps(), sysfs_path=f"/sys/bus/usb/devices/{address}")
    assert bad.address == address
    with pytest.raises(PowerError):
        kept_entry(bad)


@pytest.mark.parametrize("identifier", ["1546:01A9x", "1546", "15a:01a9", '1546:01a9"'])
def test_kept_entry_refuses_an_identifier_that_is_not_two_hex_quads(identifier: str) -> None:
    with pytest.raises(PowerError):
        kept_entry(_gps(identifier=identifier))


def test_kept_entry_lowercases_the_identifier() -> None:
    assert kept_entry(_gps(identifier="1546:01A9")).product == "01a9"


def test_two_ports_are_two_entries() -> None:
    a, b = kept_entry(_gps("3-5.1")), kept_entry(_gps("3-6"))
    assert not a.same_device(b)
    assert parse_kept(render_kept([a, b])) == [a, b]


def test_render_then_parse_round_trips() -> None:
    entry = kept_entry(_gps())
    text = render_kept([entry])
    assert f"# kept: gps-receiver\n{RULE}\n" in text
    assert parse_kept(text) == [entry]


def test_parse_refuses_a_line_hammunition_did_not_write() -> None:
    text = render_kept([kept_entry(_gps())]) + 'ACTION=="add", RUN+="/bin/sh -c evil"\n'
    with pytest.raises(PowerError, match="line 5"):
        parse_kept(text)


def test_parse_refuses_a_rule_without_its_name_line() -> None:
    with pytest.raises(PowerError):
        parse_kept(RULE + "\n")


def test_parse_of_an_empty_file_is_no_entries() -> None:
    assert parse_kept("") == []


def test_guard_stays_sysfs_only_and_refuses_the_kept_rules_file() -> None:
    """Final review finding 2: guard() is the containment check execute() runs
    on every sysfs write, so it may not admit the rules file -- a plan carrying
    Write(KEPT_RULES, 'RUN+=...') would otherwise be written by root. The
    rules file has its own exact-path check, _guard_kept()."""
    for other in (
        KEPT_RULES,
        "/etc/udev/rules.d/65-hammunition.rules",
        "/etc/udev/rules.d/66-hammunition-kept.rules.d/x",
        "/etc/udev/rules.d/../../shadow",
        "/etc/udev/rules.d/66-hammunition-kept.rules/../../../shadow",
    ):
        with pytest.raises(PowerError):
            guard(other)


def test_guard_kept_admits_exactly_the_rules_file() -> None:
    from hammunition_devctl.power import _guard_kept

    assert _guard_kept(KEPT_RULES) == KEPT_RULES
    for other in (
        "/etc/udev/rules.d/65-hammunition.rules",
        "/etc/udev/rules.d/66-hammunition-kept.rules/../66-hammunition-kept.rules",
        "/etc/udev/rules.d//66-hammunition-kept.rules",
        "/sys/bus/usb/devices/1-4/authorized",
    ):
        with pytest.raises(PowerError):
            _guard_kept(other)


def test_execute_refuses_a_sysfs_write_aimed_at_the_kept_rules_file(sysfs_root: Path) -> None:
    rules = _kept_path()
    plan = PowerPlan(
        writes=(Write(path=str(rules), value='ACTION=="add", RUN+="/bin/sh"'),),
        quiet=(),
        restore=False,
    )
    with pytest.raises(PowerError):
        execute(plan)
    assert not rules.exists(), "nothing may be written before the refusal"


def _node(root: Path, address: str = "3-5.1") -> Parkable:
    node = root / address
    (node / "power").mkdir(parents=True)
    (node / "authorized").write_text("1\n")
    (node / "power" / "control").write_text("on\n")
    return Parkable(
        name="gps-receiver",
        summary="USB GNSS receivers",
        method="usb_deauthorize",
        quiet=(),
        sysfs_path=str(node),
        identifier="1546:01a9",
        parked=False,
    )


def _kept_path() -> Path:
    from hammunition_devctl import power

    return Path(power.KEPT_RULES)


def test_park_keeps_by_default_and_writes_the_rule(sysfs_root: Path) -> None:
    p = _node(sysfs_root)
    assert execute(plan_park(p)) == []
    assert (Path(p.sysfs_path) / "authorized").read_text().strip() == "0"
    assert read_kept() == [kept_entry(p)]
    assert oct(_kept_path().stat().st_mode & 0o777) == "0o644"


def test_park_until_reboot_writes_no_rule(sysfs_root: Path) -> None:
    p = _node(sysfs_root)
    assert plan_park(p, keep=False).keep is None
    assert execute(plan_park(p, keep=False)) == []
    assert not _kept_path().exists()


def test_wake_removes_only_that_devices_entry(sysfs_root: Path) -> None:
    a, b = _node(sysfs_root, "3-5.1"), _node(sysfs_root, "3-6")
    assert execute(plan_park(a)) == [] and execute(plan_park(b)) == []
    assert execute(plan_wake(a)) == []
    assert read_kept() == [kept_entry(b)]


def test_waking_the_last_kept_device_deletes_the_file(sysfs_root: Path) -> None:
    p = _node(sysfs_root)
    execute(plan_park(p))
    assert execute(plan_wake(p)) == []
    assert not _kept_path().exists()


def test_parking_twice_keeps_one_entry(sysfs_root: Path) -> None:
    p = _node(sysfs_root)
    execute(plan_park(p))
    (Path(p.sysfs_path) / "authorized").write_text("1\n")
    execute(plan_park(p))
    assert read_kept() == [kept_entry(p)]


def test_forget_clears_an_absent_device_without_touching_sysfs(sysfs_root: Path) -> None:
    p = _node(sysfs_root)
    execute(plan_park(p))
    plan = plan_forget(kept_entry(p))
    assert plan.writes == ()
    assert execute(plan) == []
    assert read_kept() == []


def test_a_foreign_line_leaves_the_file_alone_and_says_the_park_will_not_stay(
    sysfs_root: Path,
) -> None:
    p = _node(sysfs_root)
    foreign = 'ACTION=="add", RUN+="/usr/bin/true"\n'
    _kept_path().write_text(foreign)
    problems = execute(plan_park(p))
    assert (Path(p.sysfs_path) / "authorized").read_text().strip() == "0"
    assert _kept_path().read_text() == foreign
    assert len(problems) == 1
    assert "parked now but will not stay parked" in problems[0]
    assert "line 1" in problems[0]


def test_a_failed_reload_is_reported_and_the_rule_is_still_written(
    sysfs_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hammunition_devctl import power

    monkeypatch.setattr(power, "_reload_udev", lambda: "udevadm: not found")
    p = _node(sysfs_root)
    problems = execute(plan_park(p))
    assert read_kept() == [kept_entry(p)]
    assert problems == [
        "udev did not reload its rules (udevadm: not found); the entry applies from the next boot"
    ]


def test_no_kept_change_when_the_sysfs_write_failed(sysfs_root: Path) -> None:
    p = _node(sysfs_root)
    (Path(p.sysfs_path) / "authorized").unlink()
    (Path(p.sysfs_path) / "authorized").mkdir()  # write_text now raises
    assert execute(plan_park(p)) != []
    assert not _kept_path().exists()


def test_the_kept_temp_file_is_unique_never_the_fixed_name(
    sysfs_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Final review finding 3: a fixed temp name lets two interleaved helper
    runs splice one file that parse_kept then refuses forever."""

    seen: list[str] = []
    real_replace = os.replace

    def recording(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        seen.append(os.fspath(src))
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", recording)
    assert execute(plan_park(_node(sysfs_root))) == []
    [tmp] = seen
    name = Path(tmp).name
    assert name != "66-hammunition-kept.rules.tmp"
    assert name.startswith(".66-hammunition-kept.") and name.endswith(".tmp")
    assert Path(tmp).parent == sysfs_root


def test_a_failed_kept_write_leaves_no_temp_file_behind(
    sysfs_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    def refusing(src: object, dst: object) -> None:
        raise OSError("read-only file system")

    monkeypatch.setattr(os, "replace", refusing)
    problems = execute(plan_park(_node(sysfs_root)))
    assert problems and "will not stay parked" in problems[0]
    assert not _kept_path().exists()
    assert [p.name for p in sysfs_root.iterdir() if p.name.endswith(".tmp")] == []


def test_the_kept_read_modify_write_waits_for_the_directory_lock(sysfs_root: Path) -> None:
    """Two helper runs each reading the file, then each writing its own view,
    lose one entry. The read-modify-write holds an flock on the rules
    directory, so a second run waits for the first."""
    import fcntl
    import threading
    import time

    p = _node(sysfs_root)
    fd = os.open(sysfs_root, os.O_RDONLY | os.O_DIRECTORY)
    fcntl.flock(fd, fcntl.LOCK_EX)
    problems: list[list[str]] = []
    worker = threading.Thread(target=lambda: problems.append(execute(plan_park(p))))
    try:
        worker.start()
        time.sleep(0.3)
        assert not _kept_path().exists(), "the kept file was written while the lock was held"
    finally:
        os.close(fd)
    worker.join(timeout=5)
    assert problems == [[]]
    assert read_kept() == [kept_entry(p)]


def test_park_until_reboot_of_a_kept_device_removes_its_entry(sysfs_root: Path) -> None:
    """Final review finding 4: --until-reboot means a reboot wakes it. An entry
    left from an earlier keeping park would re-park it at boot instead."""
    p = _node(sysfs_root)
    assert execute(plan_park(p)) == []
    assert read_kept() == [kept_entry(p)]
    (Path(p.sysfs_path) / "authorized").write_text("1\n")
    plan = plan_park(p, keep=False)
    assert plan.keep is None and plan.forget == kept_entry(p)
    assert execute(plan) == []
    assert (Path(p.sysfs_path) / "authorized").read_text().strip() == "0"
    assert not _kept_path().exists()


def test_a_failed_reload_after_a_removal_says_the_old_rule_still_applies(
    sysfs_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Final review finding 8: after a removal udev still holds the old rule,
    so "applies from the next boot" is the wrong way round."""
    from hammunition_devctl import power

    p = _node(sysfs_root)
    assert execute(plan_park(p)) == []
    monkeypatch.setattr(power, "_reload_udev", lambda: "udevadm: not found")
    problems = execute(plan_wake(p))
    assert read_kept() == []
    assert problems == [
        "udev did not reload its rules (udevadm: not found); the removed entry "
        "still applies to a replug until udev reloads or the machine reboots"
    ]


def test_wake_removes_kept_rule_and_reloads_udev_before_writing_authorized(
    sysfs_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Issue #68: removing the kept rule and reloading udev must finish BEFORE
    `authorized=1` is written so a resetting USB GNSS receiver cannot be
    immediately re-parked by udev."""
    from hammunition_devctl import power

    p = _node(sysfs_root)
    assert execute(plan_park(p)) == []
    assert (Path(p.sysfs_path) / "authorized").read_text().strip() == "0"
    assert (Path(p.sysfs_path) / "power" / "control").read_text().strip() == "auto"

    events: list[str] = []
    auth_path = Path(p.sysfs_path) / "authorized"
    power_path = Path(p.sysfs_path) / "power" / "control"
    real_write_text = Path.write_text

    def tracking_reload() -> str | None:
        assert not _kept_path().exists(), "kept rule must be deleted before udev reloads"
        assert auth_path.read_text().strip() == "0", "authorized must still be 0 during reload"
        events.append("reload_udev")
        return None

    def tracking_write(self: Path, data: str, *args: Any, **kwargs: Any) -> int:
        if self == auth_path:
            events.append(f"write:authorized={data}")
        elif self == power_path:
            events.append(f"write:power/control={data}")
        return real_write_text(self, data, *args, **kwargs)

    monkeypatch.setattr(power, "_reload_udev", tracking_reload)
    monkeypatch.setattr(Path, "write_text", tracking_write)

    assert execute(plan_wake(p)) == []
    assert events == ["reload_udev", "write:authorized=1", "write:power/control=on"]
    assert auth_path.read_text().strip() == "1"
    assert power_path.read_text().strip() == "on"


def test_wake_restores_power_control_to_on(sysfs_root: Path) -> None:
    p = _node(sysfs_root)
    assert execute(plan_park(p)) == []
    assert (Path(p.sysfs_path) / "power" / "control").read_text().strip() == "auto"
    assert execute(plan_wake(p)) == []
    assert (Path(p.sysfs_path) / "authorized").read_text().strip() == "1"
    assert (Path(p.sysfs_path) / "power" / "control").read_text().strip() == "on"


def test_read_kept_as_root_refuses_symlink_and_untrusted_file(
    sysfs_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = sysfs_root / "other.rules"
    target.write_text(render_kept([kept_entry(_gps())]))
    link = _kept_path()
    link.symlink_to(target)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    with pytest.raises(PowerError, match="not reading it as root"):
        read_kept()

    link.unlink()
    link.write_text(render_kept([kept_entry(_gps())]))
    link.chmod(0o666)
    with pytest.raises(
        PowerError,
        match=r"(not owned by root|writable by group or other); not reading it as root",
    ):
        read_kept()


def test_read_kept_as_root_returns_empty_when_absent(
    sysfs_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    assert read_kept() == []


def test_reload_udev_uses_absolute_path_via_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    from hammunition_devctl import power, run

    seen: list[tuple[str, ...]] = []

    def fake_run(argv: Sequence[str]) -> run.Result:
        seen.append(tuple(argv))
        return run.Result(0)

    monkeypatch.setattr(power, "_udevadm_path", lambda: "/usr/bin/udevadm")
    run.set_runner(fake_run)
    assert power._reload_udev() is None
    assert seen == [("/usr/bin/udevadm", "control", "--reload")]

    run.set_runner(lambda argv: run.Result(1, "", "udev busy\n"))
    assert power._reload_udev() == "udev busy"

    monkeypatch.setattr(power, "_udevadm_path", lambda: None)
    assert power._reload_udev() == "udevadm is not installed"


def test_ensure_gps_attached_is_noop_when_gpsd_socket_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hammunition_devctl import power

    monkeypatch.setattr(power, "GPSD_SOCKET", tmp_path / "missing.sock")
    called = False

    def fail_find(_: str) -> list[str]:
        nonlocal called
        called = True
        return []

    assert power.ensure_gps_attached(str(tmp_path / "1-4"), find_ttys=fail_find) == []
    assert not called


def test_ensure_gps_attached_skips_gpsdctl_when_gpsd_already_lists_tty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hammunition_devctl import power

    sock = tmp_path / "gpsd.sock"
    sock.write_text("")
    monkeypatch.setattr(power, "GPSD_SOCKET", sock)
    node = tmp_path / "1-4"
    (node / "1-4:1.0" / "tty" / "ttyACM0").mkdir(parents=True)

    # Direct match on /dev/ttyACM0
    assert (
        power.ensure_gps_attached(
            str(node),
            wait_s=0.0,
            query_gpsd=lambda: {"/dev/ttyACM0"},
            resolve_dev=lambda p: p,
        )
        == []
    )

    # Symlink match: /dev/gps0 -> /dev/ttyACM0
    assert (
        power.ensure_gps_attached(
            str(node),
            wait_s=0.0,
            query_gpsd=lambda: {"/dev/gps0"},
            resolve_dev=lambda p: "/dev/ttyACM0" if p == "/dev/gps0" else p,
        )
        == []
    )


def test_ensure_gps_attached_runs_gpsdctl_add_when_missing_from_gpsd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hammunition_devctl import power, run

    sock = tmp_path / "gpsd.sock"
    sock.write_text("")
    monkeypatch.setattr(power, "GPSD_SOCKET", sock)
    monkeypatch.setattr(power, "_gpsdctl_path", lambda: "/usr/sbin/gpsdctl")

    calls: list[tuple[str, ...]] = []
    run.set_runner(lambda argv: (calls.append(tuple(argv)), run.Result(0))[1])

    # Simulate tty appearing on the second poll (USB-serial layout)
    node = tmp_path / "1-4"
    polls = 0
    now = [0.0]

    def fake_sleep(seconds: float) -> None:
        now[0] += seconds

    def fake_find(_: str) -> list[str]:
        nonlocal polls
        polls += 1
        if polls >= 2:
            (node / "1-4:1.0" / "ttyUSB0" / "tty" / "ttyUSB0").mkdir(parents=True, exist_ok=True)
        return power._find_ttys(str(node))

    problems = power.ensure_gps_attached(
        str(node),
        wait_s=1.0,
        poll_s=0.1,
        sleep=fake_sleep,
        monotonic=lambda: now[0],
        find_ttys=fake_find,
        query_gpsd=lambda: set(),
        resolve_dev=lambda p: p,
    )
    assert problems == []
    assert calls == [("/usr/sbin/gpsdctl", "add", "/dev/ttyUSB0")]


def test_ensure_gps_attached_supports_sibling_interface_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hammunition_devctl import power, run

    sock = tmp_path / "gpsd.sock"
    sock.write_text("")
    monkeypatch.setattr(power, "GPSD_SOCKET", sock)
    monkeypatch.setattr(power, "_gpsdctl_path", lambda: "/usr/sbin/gpsdctl")
    node = tmp_path / "1-4"
    node.mkdir()
    (tmp_path / "1-4:1.0" / "tty" / "ttyACM0").mkdir(parents=True)

    calls: list[tuple[str, ...]] = []
    run.set_runner(lambda argv: (calls.append(tuple(argv)), run.Result(0))[1])

    problems = power.ensure_gps_attached(
        str(node),
        wait_s=0.0,
        query_gpsd=lambda: None,
        resolve_dev=lambda p: p,
    )
    assert problems == []
    assert calls == [("/usr/sbin/gpsdctl", "add", "/dev/ttyACM0")]


def test_ensure_gps_attached_reports_missing_or_failing_gpsdctl_and_missing_tty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hammunition_devctl import power, run

    sock = tmp_path / "gpsd.sock"
    sock.write_text("")
    monkeypatch.setattr(power, "GPSD_SOCKET", sock)
    node = tmp_path / "1-4"
    node.mkdir()

    # No tty appears within bounded wait
    now = [0.0]
    problems = power.ensure_gps_attached(
        str(node),
        wait_s=0.5,
        poll_s=0.25,
        sleep=lambda s: now.__setitem__(0, now[0] + s),
        monotonic=lambda: now[0],
        query_gpsd=lambda: set(),
    )
    assert len(problems) == 1 and "no tty appeared" in problems[0]

    # tty appears, gpsdctl missing
    (node / "1-4:1.0" / "tty" / "ttyACM0").mkdir(parents=True)
    monkeypatch.setattr(power, "_gpsdctl_path", lambda: None)
    problems = power.ensure_gps_attached(
        str(node),
        wait_s=0.0,
        query_gpsd=lambda: set(),
        resolve_dev=lambda p: p,
    )
    assert len(problems) == 1 and "gpsdctl is not installed" in problems[0]

    # tty appears, gpsdctl fails
    monkeypatch.setattr(power, "_gpsdctl_path", lambda: "/usr/sbin/gpsdctl")
    run.set_runner(lambda argv: run.Result(1, "", "socket refused\n"))
    problems = power.ensure_gps_attached(
        str(node),
        wait_s=0.0,
        query_gpsd=lambda: set(),
        resolve_dev=lambda p: p,
    )
    assert len(problems) == 1 and "gpsdctl add failed (socket refused)" in problems[0]


def test_query_gpsd_devices_parses_devices_response_and_handles_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import socket

    from hammunition_devctl import power

    class _FakeSock:
        def __init__(self, chunks: list[bytes]) -> None:
            self._chunks = list(chunks)
            self.sent: list[bytes] = []

        def __enter__(self) -> _FakeSock:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def settimeout(self, timeout: float) -> None:
            pass

        def sendall(self, data: bytes) -> None:
            self.sent.append(data)

        def recv(self, size: int) -> bytes:
            return self._chunks.pop(0) if self._chunks else b""

    fake = _FakeSock(
        [
            b'{"class":"VERSION","release":"3.25"}\r\n',
            b'{"class":"DEVICES","devices":[{"path":"/dev/ttyACM0"},{"path":"/dev/gps0"}]}\r\n',
        ]
    )
    monkeypatch.setattr(socket, "create_connection", lambda addr, timeout=None: fake)
    assert power._query_gpsd_devices() == {"/dev/ttyACM0", "/dev/gps0"}
    assert fake.sent == [b"?DEVICES;\n"]

    def _refuse(addr: object, timeout: object = None) -> object:
        raise OSError("connection refused")

    monkeypatch.setattr(socket, "create_connection", _refuse)
    assert power._query_gpsd_devices() is None
