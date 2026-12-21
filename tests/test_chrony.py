# SPDX-FileCopyrightText: Copyright (C) 2026 Renegade Penguin LLC
# SPDX-License-Identifier: GPL-3.0-or-later

"""Tests for read-only chrony fallback in ``hammunition-devctl time state``."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from hammunition_devctl import chrony, devctl
from hammunition_devctl.devctl import main
from hammunition_devctl.power import Parkable
from hammunition_devctl.run import SYSTEMCTL, Result, set_runner

_TIME_KEYS = (
    "mode",
    "mode_set",
    "daemon",
    "gps",
    "following",
    "offset_ms",
    "last_sync",
    "last_source",
    "holdover_seconds",
    "rtc",
    "grants",
    "dhcp_config",
    "problems",
)


def _parkable(parked: bool = False) -> Parkable:
    return Parkable(
        name="gps-receiver",
        summary="USB GNSS receiver",
        method="usb_deauthorize",
        quiet=(),
        sysfs_path="/sys/bus/usb/devices/1-4",
        identifier="1546:01a8",
        parked=parked,
    )


def _fake_chronyc(tmp_path: Path) -> str:
    bin_path = tmp_path / "chronyc"
    bin_path.write_text("#!/bin/sh\nexit 0\n")
    bin_path.chmod(0o755)
    return str(bin_path)


def test_read_chrony_time_following_gps_refclock(tmp_path: Path) -> None:
    chronyc_bin = _fake_chronyc(tmp_path)
    dev_dir = tmp_path / "dev"
    dev_dir.mkdir()
    (dev_dir / "rtc0").write_text("")

    tracking_csv = (
        "47505300,GPS,0,1766347200.500000000,0.001250000,0.000500000,"
        "0.000300000,1.2,0.01,0.2,0.000001,0.000050,16.0,Normal\n"
    )
    sources_csv = (
        "#,*,GPS,0,4,377,8,0.001,0.001,0.002\n"
        "^,+,192.0.2.10,2,6,377,20,0.003,0.003,0.010\n"
    )

    def fake_run(argv: Any) -> Result:
        cmd = tuple(argv)
        if cmd == (SYSTEMCTL, "is-active", "chrony.service"):
            return Result(0, "active\n")
        if cmd == (chronyc_bin, "-c", "tracking"):
            return Result(0, tracking_csv)
        if cmd == (chronyc_bin, "-c", "sources"):
            return Result(0, sources_csv)
        raise AssertionError(f"unexpected command: {cmd!r}")

    set_runner(fake_run)
    doc = chrony.read_chrony_time([_parkable()], dev_dir=dev_dir, chronyc=chronyc_bin)
    assert doc is not None
    assert tuple(doc) == _TIME_KEYS
    assert doc["mode"] == "auto"
    assert doc["mode_set"] is False
    assert doc["daemon"] == "chrony"
    assert doc["gps"] == "awake"
    assert doc["following"] == "gps"
    assert doc["offset_ms"] == 1.25
    assert doc["last_source"] == "GPS"
    assert doc["last_sync"] == "2025-12-21T20:00:00.500000+00:00"
    assert doc["holdover_seconds"] is None
    assert doc["rtc"] is True
    assert doc["grants"] is True
    assert doc["dhcp_config"] is False
    assert doc["problems"] == []


def test_read_chrony_time_following_pps_refclock_via_chronyd_unit(tmp_path: Path) -> None:
    chronyc_bin = _fake_chronyc(tmp_path)
    tracking_csv = (
        "50505300,PPS,0,1766347200.0,-0.000250,0.0,0.0,0.0,0.0,0.0,0.0,0.0,16.0,Normal\n"
    )
    sources_csv = (
        "#,+,NMEA,0,4,377,10,0.002,0.002,0.005\n"
        "#,*,PPS,0,4,377,5,-0.00025,-0.00025,0.0001\n"
    )

    def fake_run(argv: Any) -> Result:
        cmd = tuple(argv)
        if cmd == (SYSTEMCTL, "is-active", "chrony.service"):
            return Result(3, "inactive\n")
        if cmd == (SYSTEMCTL, "is-active", "chronyd.service"):
            return Result(0, "active\n")
        if cmd == (chronyc_bin, "-c", "tracking"):
            return Result(0, tracking_csv)
        if cmd == (chronyc_bin, "-c", "sources"):
            return Result(0, sources_csv)
        raise AssertionError(f"unexpected command: {cmd!r}")

    set_runner(fake_run)
    doc = chrony.read_chrony_time([_parkable(parked=True)], dev_dir=tmp_path / "no-dev", chronyc=chronyc_bin)
    assert doc is not None
    assert doc["gps"] == "parked"
    assert doc["following"] == "gps"
    assert doc["last_source"] == "PPS"
    assert doc["offset_ms"] == -0.25
    assert doc["rtc"] is False
    assert doc["grants"] is True


def test_read_chrony_time_following_network_never_leaks_peer_ip_or_hostname(tmp_path: Path) -> None:
    chronyc_bin = _fake_chronyc(tmp_path)
    tracking_csv = (
        "C0000201,192.0.2.1,2,1766347200.0,0.002500,0.0,0.0,0.0,0.0,0.0,0.01,0.02,64.0,Normal\n"
    )
    sources_csv = (
        "^,*,ntp-internal.example.invalid,2,6,377,15,0.002,0.002,0.010\n"
        "=,+,192.0.2.2,2,6,377,20,0.003,0.003,0.015\n"
    )

    def fake_run(argv: Any) -> Result:
        cmd = tuple(argv)
        if cmd == (SYSTEMCTL, "is-active", "chrony.service"):
            return Result(0, "active\n")
        if cmd == (chronyc_bin, "-c", "tracking"):
            return Result(0, tracking_csv)
        if cmd == (chronyc_bin, "-c", "sources"):
            return Result(0, sources_csv)
        raise AssertionError(f"unexpected command: {cmd!r}")

    set_runner(fake_run)
    doc = chrony.read_chrony_time([], dev_dir=tmp_path / "no-dev", chronyc=chronyc_bin)
    assert doc is not None
    assert doc["gps"] == "absent"
    assert doc["following"] == "network"
    assert doc["last_source"] == "network"
    assert doc["offset_ms"] == 2.5
    assert doc["grants"] is False
    raw = json.dumps(doc)
    assert "192.0.2.1" not in raw
    assert "ntp-internal.example.invalid" not in raw


def test_read_chrony_time_ntp_server_named_gps_is_network_not_refclock(tmp_path: Path) -> None:
    chronyc_bin = _fake_chronyc(tmp_path)
    tracking_csv = (
        "C0000201,GPS,2,1766347200.0,0.001000,0.0,0.0,0.0,0.0,0.0,0.01,0.02,64.0,Normal\n"
    )
    sources_csv = "^,*,GPS,2,6,377,15,0.001,0.001,0.010\n"

    def fake_run(argv: Any) -> Result:
        cmd = tuple(argv)
        if cmd == (SYSTEMCTL, "is-active", "chrony.service"):
            return Result(0, "active\n")
        if cmd == (chronyc_bin, "-c", "tracking"):
            return Result(0, tracking_csv)
        if cmd == (chronyc_bin, "-c", "sources"):
            return Result(0, sources_csv)
        raise AssertionError(f"unexpected command: {cmd!r}")

    set_runner(fake_run)
    doc = chrony.read_chrony_time([], dev_dir=tmp_path / "no-dev", chronyc=chronyc_bin)
    assert doc is not None
    assert doc["following"] == "network"
    assert doc["last_source"] == "network"
    assert doc["grants"] is False


def test_read_chrony_time_unsynced_and_holdover(tmp_path: Path) -> None:
    chronyc_bin = _fake_chronyc(tmp_path)
    ref_ts = 1766347200.0
    now_dt = datetime.fromtimestamp(ref_ts + 600.0, tz=timezone.utc)
    tracking_csv = (
        f"00000000,,0,{ref_ts},0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,0.0,Not synchronised\n"
    )
    sources_csv = "^,?,192.0.2.1,0,6,0,10y,0.0,0.0,0.0\n"

    def fake_run(argv: Any) -> Result:
        cmd = tuple(argv)
        if cmd == (SYSTEMCTL, "is-active", "chrony.service"):
            return Result(0, "active\n")
        if cmd == (chronyc_bin, "-c", "tracking"):
            return Result(0, tracking_csv)
        if cmd == (chronyc_bin, "-c", "sources"):
            return Result(0, sources_csv)
        raise AssertionError(f"unexpected command: {cmd!r}")

    set_runner(fake_run)
    doc = chrony.read_chrony_time([], dev_dir=tmp_path / "no-dev", chronyc=chronyc_bin, now=lambda: now_dt)
    assert doc is not None
    assert doc["following"] == "none"
    assert doc["offset_ms"] is None
    assert doc["last_source"] is None
    assert doc["holdover_seconds"] == 600


def test_read_chrony_time_returns_none_when_inactive_or_missing(tmp_path: Path) -> None:
    chronyc_bin = _fake_chronyc(tmp_path)
    set_runner(lambda argv: Result(3, "inactive\n"))
    assert chrony.read_chrony_time([], chronyc=chronyc_bin) is None
    assert chrony.read_chrony_time([], chronyc="") is None


def test_read_chrony_time_fails_closed_when_sources_fails_even_if_tracking_says_gps(
    tmp_path: Path,
) -> None:
    chronyc_bin = _fake_chronyc(tmp_path)
    tracking_csv = (
        "47505300,GPS,2,1766347200.0,0.001000,0.0,0.0,0.0,0.0,0.0,0.01,0.02,64.0,Normal\n"
    )

    def fake_run(argv: Any) -> Result:
        cmd = tuple(argv)
        if cmd == (SYSTEMCTL, "is-active", "chrony.service"):
            return Result(0, "active\n")
        if cmd == (chronyc_bin, "-c", "tracking"):
            return Result(0, tracking_csv)
        if cmd == (chronyc_bin, "-c", "sources"):
            return Result(1, "", "506 Cannot talk to daemon\n")
        raise AssertionError(f"unexpected command: {cmd!r}")

    set_runner(fake_run)
    doc = chrony.read_chrony_time([], dev_dir=tmp_path / "no-dev", chronyc=chronyc_bin)
    assert doc is not None
    assert doc["following"] == "unknown"
    assert doc["last_source"] is None
    assert doc["offset_ms"] is None
    assert doc["grants"] is False
    problems = doc["problems"]
    assert isinstance(problems, list)
    assert any("chronyc sources failed" in p for p in problems)


def test_read_chrony_time_overflowing_offset_stays_none(tmp_path: Path) -> None:
    chronyc_bin = _fake_chronyc(tmp_path)
    tracking_csv = (
        "47505300,GPS,0,1766347200.0,1e308,0.0,0.0,0.0,0.0,0.0,0.0,0.0,16.0,Normal\n"
    )
    sources_csv = "#,*,GPS,0,4,377,8,0.0,0.0,0.0\n"

    def fake_run(argv: Any) -> Result:
        cmd = tuple(argv)
        if cmd == (SYSTEMCTL, "is-active", "chrony.service"):
            return Result(0, "active\n")
        if cmd == (chronyc_bin, "-c", "tracking"):
            return Result(0, tracking_csv)
        if cmd == (chronyc_bin, "-c", "sources"):
            return Result(0, sources_csv)
        raise AssertionError(f"unexpected command: {cmd!r}")

    set_runner(fake_run)
    doc = chrony.read_chrony_time([], dev_dir=tmp_path / "no-dev", chronyc=chronyc_bin)
    assert doc is not None
    assert doc["following"] == "gps"
    assert doc["offset_ms"] is None
    json.dumps(doc)


def test_read_chrony_time_handles_malformed_csv_and_chronyc_errors(tmp_path: Path) -> None:
    chronyc_bin = _fake_chronyc(tmp_path)

    def fake_run(argv: Any) -> Result:
        cmd = tuple(argv)
        if cmd == (SYSTEMCTL, "is-active", "chrony.service"):
            return Result(0, "active\n")
        if cmd == (chronyc_bin, "-c", "tracking"):
            return Result(0, "short,line\n")
        if cmd == (chronyc_bin, "-c", "sources"):
            return Result(1, "", "506 Cannot talk to daemon\n")
        raise AssertionError(f"unexpected command: {cmd!r}")

    set_runner(fake_run)
    doc = chrony.read_chrony_time([], dev_dir=tmp_path / "no-dev", chronyc=chronyc_bin)
    assert doc is not None
    assert doc["daemon"] == "chrony"
    assert doc["following"] == "unknown"
    assert doc["offset_ms"] is None
    problems = doc["problems"]
    assert isinstance(problems, list)
    assert any("chronyc sources failed" in p for p in problems)
    assert any("could not be parsed" in p for p in problems)


def test_time_state_falls_back_to_chrony_when_engine_absent_or_daemon_none(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    chrony_doc: dict[str, object] = {
        "mode": "auto",
        "mode_set": False,
        "daemon": "chrony",
        "gps": "awake",
        "following": "gps",
        "offset_ms": 0.4,
        "last_sync": None,
        "last_source": "GPS",
        "holdover_seconds": None,
        "rtc": True,
        "grants": True,
        "dhcp_config": False,
        "problems": [],
    }
    monkeypatch.setattr(devctl, "_survey", lambda: ([_parkable()], []))
    monkeypatch.setattr(chrony, "read_chrony_time", lambda found: chrony_doc)

    # Case 1: engine is not installed -> chrony fallback succeeds with exit 0.
    monkeypatch.setattr(devctl, "_gpstime", lambda: None)
    assert main(["time", "state"]) == 0
    assert json.loads(capsys.readouterr().out)["daemon"] == "chrony"

    # Case 2: engine is installed and reports daemon=None -> chrony fallback wins.
    class _EngineNone:
        def as_json(self) -> dict[str, object]:
            return {**chrony_doc, "daemon": None}

    monkeypatch.setattr(
        devctl,
        "_gpstime",
        lambda: (
            SimpleNamespace(),
            SimpleNamespace(),
            SimpleNamespace(gather=lambda *, gps: _EngineNone(), gps_from=lambda found: "awake"),
        ),
    )
    assert main(["time", "state"]) == 0
    assert json.loads(capsys.readouterr().out)["daemon"] == "chrony"

    # Case 3: engine reports daemon="ntpsec" -> ntpsec precedence is preserved!
    class _EngineNtpsec:
        def as_json(self) -> dict[str, object]:
            return {**chrony_doc, "daemon": "ntpsec"}

    monkeypatch.setattr(
        devctl,
        "_gpstime",
        lambda: (
            SimpleNamespace(),
            SimpleNamespace(),
            SimpleNamespace(gather=lambda *, gps: _EngineNtpsec(), gps_from=lambda found: "awake"),
        ),
    )
    monkeypatch.setattr(
        chrony,
        "read_chrony_time",
        lambda found: pytest.fail("chrony must not override active ntpsec"),
    )
    assert main(["time", "state"]) == 0
    assert json.loads(capsys.readouterr().out)["daemon"] == "ntpsec"
