# SPDX-FileCopyrightText: Copyright (C) 2026 Renegade Penguin LLC
# SPDX-License-Identifier: GPL-3.0-or-later

"""Tests for read-only ``gps state`` and privileged ``gps recover``."""

from __future__ import annotations

import json
import math
import os
import socket
import stat
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from hammunition_devctl import gps, power
from hammunition_devctl.model import PowerMethod
from hammunition_devctl.power import Parkable, PowerError
from hammunition_devctl.run import Result, set_runner

_GPS_KEYS = (
    "status",
    "fix_mode",
    "satellites_used",
    "satellites_visible",
    "hdop",
    "pdop",
    "epx_m",
    "epy_m",
    "pps",
    "device",
    "grid4",
    "grid6",
    "utc",
    "age_seconds",
    "stale",
    "gpsd_running",
)

# Synthetic ARRL HQ (Newington, CT) coordinates -> FN31pr.
_SYNTH_LAT = 41.7292
_SYNTH_LON = -72.7083


def _parkable(
    name: str = "gps-receiver",
    sysfs_path: str = "/sys/bus/usb/devices/1-4",
    *,
    parked: bool = False,
    method: PowerMethod = "usb_deauthorize",
) -> Parkable:
    return Parkable(
        name=name,
        summary="USB GNSS receiver",
        method=method,
        quiet=(),
        sysfs_path=sysfs_path,
        identifier="1546:01a8",
        parked=parked,
    )


def _unix_sock(path: Path) -> socket.socket:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind(str(path))
    return sock


def _serve_once(payloads: list[bytes]) -> tuple[int, threading.Thread]:
    """Spin up a single-shot loopback TCP server mimicking local gpsd."""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = int(server.getsockname()[1])

    def _handle() -> None:
        try:
            server.settimeout(2.0)
            conn, _ = server.accept()
            with conn:
                conn.settimeout(1.0)
                try:
                    conn.recv(4096)
                except OSError:
                    pass
                for chunk in payloads:
                    conn.sendall(chunk)
        except OSError:
            pass
        finally:
            server.close()

    thread = threading.Thread(target=_handle, daemon=True)
    thread.start()
    return port, thread


# --- Maidenhead conversion ----------------------------------------------------


def test_maidenhead_known_vectors() -> None:
    assert gps.maidenhead(_SYNTH_LAT, _SYNTH_LON) == ("FN31", "FN31pr")
    assert gps.maidenhead(0.0, 0.0) == ("JJ00", "JJ00aa")
    assert gps.maidenhead(-90.0, -180.0) == ("AA00", "AA00aa")


def test_maidenhead_clamps_poles_and_antimeridian() -> None:
    assert gps.maidenhead(90.0, 180.0) == ("RR99", "RR99xx")
    assert gps.maidenhead(90.0, -180.0) == ("AR09", "AR09ax")
    assert gps.maidenhead(-90.0, 180.0) == ("RA90", "RA90xa")


@pytest.mark.parametrize(
    ("lat", "lon"),
    [
        (math.nan, 0.0),
        (0.0, math.nan),
        (math.inf, 0.0),
        (0.0, -math.inf),
        (-90.0001, 0.0),
        (90.0001, 0.0),
        (0.0, -180.0001),
        (0.0, 180.0001),
        (True, 0.0),
        (0.0, False),
    ],
)
def test_maidenhead_rejects_invalid_and_bool_coordinates(lat: Any, lon: Any) -> None:
    assert gps.maidenhead(lat, lon) is None


# --- read_gps (read-only gps state) -------------------------------------------


def test_read_gps_ok_3d_opsec_never_emits_lat_or_lon(tmp_path: Path) -> None:
    sock_path = tmp_path / "gpsd.sock"
    sock = _unix_sock(sock_path)
    dev_dir = tmp_path / "dev"
    dev_dir.mkdir()
    (dev_dir / "pps0").write_text("")
    try:
        fixed_now = datetime(2026, 12, 21, 20, 0, 10, tzinfo=timezone.utc)
        snap = gps._GpsdSnapshot(
            connected=True,
            refused=False,
            error=False,
            active_devices=("/dev/ttyACM0",),
            poll_active=1,
            tpv={
                "class": "TPV",
                "device": "/dev/ttyACM0",
                "mode": 3,
                "time": "2026-12-21T20:00:08.000Z",
                "lat": _SYNTH_LAT,
                "lon": _SYNTH_LON,
                "epx": 2.1,
                "epy": 2.4,
            },
            sky={
                "class": "SKY",
                "device": "/dev/ttyACM0",
                "uSat": 9,
                "nSat": 12,
                "hdop": 0.9,
                "pdop": 1.4,
            },
        )
        doc = gps.read_gps(
            [_parkable()],
            gpsd_socket=sock_path,
            dev_dir=dev_dir,
            is_pps_char=stat.S_ISREG,
            query=lambda: snap,
            now=lambda: fixed_now,
        )
    finally:
        sock.close()

    assert tuple(doc) == _GPS_KEYS
    assert doc["status"] == "ok"
    assert doc["fix_mode"] == "3d"
    assert doc["satellites_used"] == 9
    assert doc["satellites_visible"] == 12
    assert doc["hdop"] == 0.9
    assert doc["pdop"] == 1.4
    assert doc["epx_m"] == 2.1
    assert doc["epy_m"] == 2.4
    assert doc["pps"] is True
    assert doc["device"] == "/dev/ttyACM0"
    assert doc["grid4"] == "FN31"
    assert doc["grid6"] == "FN31pr"
    assert doc["utc"] == "2026-12-21T20:00:08Z"
    assert doc["age_seconds"] == 2.0
    assert doc["stale"] is False
    assert doc["gpsd_running"] is True

    # OPSEC: raw lat/lon must never appear anywhere in serialized output.
    raw = json.dumps(doc)
    assert "lat" not in doc and "lon" not in doc
    assert "41.7292" not in raw and "-72.7083" not in raw


def test_read_gps_ok_2d_and_satellites_list_fallback(tmp_path: Path) -> None:
    sock_path = tmp_path / "gpsd.sock"
    sock = _unix_sock(sock_path)
    try:
        fixed_now = datetime(2026, 12, 21, 20, 0, 50, tzinfo=timezone.utc)
        snap = gps._GpsdSnapshot(
            connected=True,
            refused=False,
            error=False,
            active_devices=("/dev/gps0",),
            poll_active=1,
            tpv={
                "class": "TPV",
                "mode": 2,
                "time": "2026-12-21T20:00:00Z",
                "lat": _SYNTH_LAT,
                "lon": _SYNTH_LON,
            },
            sky={
                "class": "SKY",
                "satellites": [
                    {"PRN": 1, "used": True},
                    {"PRN": 2, "used": True},
                    {"PRN": 3, "used": False},
                    {"PRN": 4, "used": True},
                ],
            },
        )
        # Even when usb catalog has no gps-receiver, live gpsd device reports ok.
        doc = gps.read_gps(
            [],
            gpsd_socket=sock_path,
            dev_dir=tmp_path / "no-dev",
            query=lambda: snap,
            now=lambda: fixed_now,
        )
    finally:
        sock.close()

    assert doc["status"] == "ok"
    assert doc["fix_mode"] == "2d"
    assert doc["satellites_used"] == 3
    assert doc["satellites_visible"] == 4
    assert doc["device"] == "/dev/gps0"
    assert doc["grid6"] == "FN31pr"
    assert doc["age_seconds"] == 50.0
    assert doc["stale"] is True


def test_read_gps_no_fix_and_rejects_bool_fields(tmp_path: Path) -> None:
    sock_path = tmp_path / "gpsd.sock"
    sock = _unix_sock(sock_path)
    try:
        snap = gps._GpsdSnapshot(
            connected=True,
            refused=False,
            error=False,
            active_devices=("/dev/ttyACM0",),
            poll_active=1,
            tpv={
                "class": "TPV",
                "mode": 1,
                "lat": _SYNTH_LAT,
                "lon": _SYNTH_LON,
                "epx": True,
                "epy": -5.0,
            },
            sky={
                "class": "SKY",
                "uSat": True,
                "nSat": False,
                "hdop": True,
                "pdop": -1.0,
            },
        )
        doc = gps.read_gps([_parkable()], gpsd_socket=sock_path, query=lambda: snap)
    finally:
        sock.close()

    assert doc["status"] == "no-fix"
    assert doc["fix_mode"] == "no-fix"
    assert doc["satellites_used"] is None
    assert doc["satellites_visible"] is None
    assert doc["hdop"] is None
    assert doc["pdop"] is None
    assert doc["epx_m"] is None
    assert doc["epy_m"] is None
    assert doc["grid4"] is None
    assert doc["grid6"] is None


def test_read_gps_silent_when_gpsd_running_but_no_tpv_or_sky(tmp_path: Path) -> None:
    sock_path = tmp_path / "gpsd.sock"
    sock = _unix_sock(sock_path)
    try:
        snap = gps._GpsdSnapshot(
            connected=True,
            refused=False,
            error=False,
            active_devices=("/dev/ttyACM0",),
            poll_active=1,
            tpv=None,
            sky=None,
        )
        doc = gps.read_gps([_parkable()], gpsd_socket=sock_path, query=lambda: snap)
    finally:
        sock.close()

    assert doc["status"] == "silent"
    assert doc["fix_mode"] == "none"
    assert doc["stale"] is True
    assert doc["gpsd_running"] is True
    assert doc["device"] == "/dev/ttyACM0"


def test_read_gps_parked_skips_tcp_query(tmp_path: Path) -> None:
    sock_path = tmp_path / "gpsd.sock"
    sock = _unix_sock(sock_path)
    try:
        doc = gps.read_gps(
            [_parkable(parked=True)],
            gpsd_socket=sock_path,
            query=lambda: pytest.fail("should not query gpsd when parked"),
        )
    finally:
        sock.close()

    assert doc["status"] == "parked"
    assert doc["fix_mode"] == "none"
    assert doc["gpsd_running"] is True
    assert doc["stale"] is False


def test_read_gps_absent_when_no_usb_and_no_gpsd_devices(tmp_path: Path) -> None:
    # No socket, no USB receiver -> absent
    doc = gps.read_gps([], gpsd_socket=tmp_path / "missing.sock")
    assert doc["status"] == "absent"
    assert doc["gpsd_running"] is False

    # Socket exists, gpsd running, zero active devices -> absent
    sock_path = tmp_path / "gpsd.sock"
    sock = _unix_sock(sock_path)
    try:
        empty = gps._GpsdSnapshot(True, False, False, (), 0, None, None)
        doc2 = gps.read_gps([], gpsd_socket=sock_path, query=lambda: empty)
    finally:
        sock.close()
    assert doc2["status"] == "absent"
    assert doc2["gpsd_running"] is True


def test_read_gps_gpsd_down_when_socket_absent_or_symlink(tmp_path: Path) -> None:
    doc = gps.read_gps([_parkable()], gpsd_socket=tmp_path / "missing.sock")
    assert doc["status"] == "gpsd-down"
    assert doc["gpsd_running"] is False

    # Symlinked socket fails closed as not present -> gpsd-down
    real_sock = tmp_path / "real.sock"
    sock = _unix_sock(real_sock)
    link_sock = tmp_path / "link.sock"
    link_sock.symlink_to(real_sock)
    try:
        doc2 = gps.read_gps(
            [_parkable()],
            gpsd_socket=link_sock,
            query=lambda: pytest.fail("must not query when socket is a symlink"),
        )
    finally:
        sock.close()
    assert doc2["status"] == "gpsd-down"
    assert doc2["gpsd_running"] is False


def test_pps_detection_ignores_symlinks_and_non_char(tmp_path: Path) -> None:
    dev_dir = tmp_path / "dev"
    dev_dir.mkdir()
    real_file = tmp_path / "real"
    real_file.write_text("")
    (dev_dir / "pps0").symlink_to(real_file)

    # Symlink must be ignored even if target matches is_char seam.
    assert gps._has_pps(dev_dir, is_char=stat.S_ISREG) is False
    # Regular file must be ignored under default stat.S_ISCHR.
    (dev_dir / "pps1").write_text("")
    assert gps._has_pps(dev_dir) is False
    # Regular file passes when is_char seam accepts regular files.
    assert gps._has_pps(dev_dir, is_char=stat.S_ISREG) is True


def test_query_gpsd_loopback_poll_and_bounds() -> None:
    poll = (
        json.dumps(
            {
                "class": "POLL",
                "active": 1,
                "tpv": [{"class": "TPV", "mode": 3, "lat": _SYNTH_LAT, "lon": _SYNTH_LON}],
                "sky": [{"class": "SKY", "uSat": 7, "nSat": 10, "hdop": 1.1}],
            }
        ).encode()
        + b"\n"
    )
    port, thread = _serve_once(
        [
            b'{"class":"VERSION","release":"3.25"}\n',
            b'{"class":"DEVICES","devices":[{"path":"/dev/ttyACM0"}]}\n',
            poll,
        ]
    )
    snap = gps._query_gpsd(host="127.0.0.1", port=port, timeout_s=1.5)
    thread.join(timeout=2.0)

    assert snap.connected is True
    assert snap.error is False
    assert snap.active_devices == ("/dev/ttyACM0",)
    assert snap.poll_active == 1
    assert snap.tpv is not None and snap.tpv["mode"] == 3
    assert snap.sky is not None and snap.sky["uSat"] == 7


def test_query_gpsd_enforces_byte_cap_and_rejects_malformed_json() -> None:
    # Oversized stream exceeding max_bytes fails closed as error.
    big_chunk = b"x" * 2048
    port, thread = _serve_once([big_chunk])
    snap = gps._query_gpsd(host="127.0.0.1", port=port, timeout_s=1.0, max_bytes=1024, max_lines=8)
    thread.join(timeout=2.0)
    assert snap.error is True

    # Non-standard JSON NaN constant rejected.
    port2, thread2 = _serve_once([b'{"class":"TPV","mode":3,"lat":NaN,"lon":0.0}\n'])
    snap2 = gps._query_gpsd(host="127.0.0.1", port=port2, timeout_s=1.0)
    thread2.join(timeout=2.0)
    assert snap2.error is True

    # Deeply nested JSON does not escape as RecursionError.
    nested = (b"[" * 2000) + (b"]" * 2000) + b"\n"
    port3, thread3 = _serve_once([nested])
    snap3 = gps._query_gpsd(host="127.0.0.1", port=port3, timeout_s=1.0)
    thread3.join(timeout=2.0)
    assert snap3.error is True


def test_query_gpsd_enforces_line_cap() -> None:
    lines = [b'{"class":"VERSION"}\n' for _ in range(20)]
    port, thread = _serve_once(lines)
    snap = gps._query_gpsd(host="127.0.0.1", port=port, timeout_s=1.0, max_lines=5)
    thread.join(timeout=2.0)
    assert snap.error is True


def test_sanitize_device_rejects_traversal_and_control_chars() -> None:
    assert gps._sanitize_device("/dev/ttyACM0") == "/dev/ttyACM0"
    assert gps._sanitize_device("/dev/../etc/passwd") is None
    assert gps._sanitize_device("/dev/ttyACM0\n") is None
    assert gps._sanitize_device("/tmp/ttyACM0") is None


# --- recover_gps (privileged gps recover) -------------------------------------


def _make_usb_node(
    tmp_path: Path,
    address: str = "1-4",
    *,
    tty: str | None = "ttyACM0",
    pm: str | None = "auto",
) -> Path:
    node = tmp_path / address
    node.mkdir()
    (node / "authorized").write_text("1\n")
    if pm is not None:
        (node / "power").mkdir()
        (node / "power" / "control").write_text(f"{pm}\n")
    if tty is not None:
        (node / f"{address}:1.0" / "tty" / tty).mkdir(parents=True)
    return node


def test_recover_gps_refuses_parked_receiver() -> None:
    with pytest.raises(PowerError, match="parked; wake it first"):
        gps.recover_gps(_parkable(parked=True))


def test_recover_gps_absent_symlink_and_non_socket_refusals(tmp_path: Path) -> None:
    target = _parkable()

    # Absent socket
    probs = gps.recover_gps(target, gpsd_socket=tmp_path / "missing.sock")
    assert len(probs) == 1 and "is absent (is gpsd running?)" in probs[0]

    # Regular file (not a Unix socket)
    not_sock = tmp_path / "not.sock"
    not_sock.write_text("")
    probs2 = gps.recover_gps(target, gpsd_socket=not_sock)
    assert len(probs2) == 1 and "not a Unix socket" in probs2[0]

    # Symlink to a real Unix socket
    real_sock = tmp_path / "real.sock"
    sock = _unix_sock(real_sock)
    link_sock = tmp_path / "link.sock"
    link_sock.symlink_to(real_sock)
    try:
        probs3 = gps.recover_gps(target, gpsd_socket=link_sock)
    finally:
        sock.close()
    assert len(probs3) == 1 and "is a symlink" in probs3[0]


def test_recover_gps_as_root_refuses_untrusted_socket_and_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sock_path = tmp_path / "gpsd.sock"
    sock = _unix_sock(sock_path)
    try:
        monkeypatch.setattr(os, "geteuid", lambda: 0)
        if os.getuid() != 0:
            probs = gps.recover_gps(_parkable(), gpsd_socket=sock_path)
            assert len(probs) == 1 and "not owned by root" in probs[0]

        # Test pure trust helper directly for all root checks (uid, mode, parent).
        def _fake_stat(mode: int, uid: int) -> os.stat_result:
            return os.stat_result((mode, 0, 0, 1, uid, 0, 0, 0, 0, 0))

        good_sock = _fake_stat(stat.S_IFSOCK | 0o600, 0)
        good_dir = _fake_stat(stat.S_IFDIR | 0o755, 0)
        assert gps._socket_trust_problem(good_sock, good_dir, sock_path) is None
        assert "not owned by root" in (
            gps._socket_trust_problem(_fake_stat(stat.S_IFSOCK | 0o600, 1000), good_dir, sock_path)
            or ""
        )
        assert "writable by group or other" in (
            gps._socket_trust_problem(_fake_stat(stat.S_IFSOCK | 0o660, 0), good_dir, sock_path)
            or ""
        )
        assert "parent directory is not a real directory" in (
            gps._socket_trust_problem(good_sock, _fake_stat(stat.S_IFLNK | 0o777, 0), sock_path)
            or ""
        )
        assert "parent directory is not owned by root" in (
            gps._socket_trust_problem(good_sock, _fake_stat(stat.S_IFDIR | 0o755, 1000), sock_path)
            or ""
        )
        assert "parent directory is writable by group or other" in (
            gps._socket_trust_problem(good_sock, _fake_stat(stat.S_IFDIR | 0o775, 0), sock_path)
            or ""
        )
    finally:
        sock.close()


def test_recover_gps_writes_power_control_and_runs_gpsdctl_without_tcp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    node = _make_usb_node(tmp_path, "1-4", tty="ttyACM0", pm="auto")
    monkeypatch.setattr(power, "ALLOWED_ROOTS", (*power.ALLOWED_ROOTS, str(tmp_path)))

    dev_dir = tmp_path / "dev"
    dev_dir.mkdir()
    (dev_dir / "ttyACM0").write_text("")

    sock_path = tmp_path / "gpsd.sock"
    sock = _unix_sock(sock_path)

    # Confirm recover_gps NEVER touches TCP sockets!
    monkeypatch.setattr(
        socket,
        "create_connection",
        lambda *a, **k: pytest.fail("recover_gps must never open TCP connections"),
    )

    calls: list[tuple[str, ...]] = []

    def fake_run(argv: Any) -> Result:
        calls.append(tuple(argv))
        return Result(0)

    set_runner(fake_run)
    try:
        probs = gps.recover_gps(
            _parkable(sysfs_path=str(node)),
            gpsd_socket=sock_path,
            dev_dir=dev_dir,
            gpsdctl="/usr/sbin/gpsdctl",
            is_tty_node=stat.S_ISREG,
        )
    finally:
        sock.close()

    assert probs == []
    assert (node / "power" / "control").read_text().strip() == "on"
    assert calls == [
        ("/usr/sbin/gpsdctl", "remove", str(dev_dir / "ttyACM0")),
        ("/usr/sbin/gpsdctl", "add", str(dev_dir / "ttyACM0")),
    ]


def test_recover_gps_refuses_symlink_or_non_char_dev_tty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    node = _make_usb_node(tmp_path, "1-4", tty="ttyACM0", pm=None)
    monkeypatch.setattr(power, "ALLOWED_ROOTS", (*power.ALLOWED_ROOTS, str(tmp_path)))

    dev_dir = tmp_path / "dev"
    dev_dir.mkdir()
    real = tmp_path / "real"
    real.write_text("")
    (dev_dir / "ttyACM0").symlink_to(real)

    sock_path = tmp_path / "gpsd.sock"
    sock = _unix_sock(sock_path)
    calls: list[tuple[str, ...]] = []
    set_runner(lambda argv: calls.append(tuple(argv)) or Result(0))
    try:
        probs = gps.recover_gps(
            _parkable(sysfs_path=str(node)),
            gpsd_socket=sock_path,
            dev_dir=dev_dir,
            gpsdctl="/usr/sbin/gpsdctl",
            is_tty_node=stat.S_ISREG,
        )
        assert len(probs) == 1 and "is a symlink" in probs[0]
        assert calls == []

        # Replace symlink with regular file and check default S_ISCHR refuses it.
        (dev_dir / "ttyACM0").unlink()
        (dev_dir / "ttyACM0").write_text("")
        probs2 = gps.recover_gps(
            _parkable(sysfs_path=str(node)),
            gpsd_socket=sock_path,
            dev_dir=dev_dir,
            gpsdctl="/usr/sbin/gpsdctl",
        )
        assert len(probs2) == 1 and "not a character device" in probs2[0]
        assert calls == []
    finally:
        sock.close()


def test_recover_gps_reports_missing_tty_missing_gpsdctl_and_add_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    node_no_tty = _make_usb_node(tmp_path, "1-5", tty=None, pm=None)
    node_ok = _make_usb_node(tmp_path, "1-4", tty="ttyUSB0", pm=None)
    monkeypatch.setattr(power, "ALLOWED_ROOTS", (*power.ALLOWED_ROOTS, str(tmp_path)))

    dev_dir = tmp_path / "dev"
    dev_dir.mkdir()
    (dev_dir / "ttyUSB0").write_text("")

    sock_path = tmp_path / "gpsd.sock"
    sock = _unix_sock(sock_path)
    try:
        probs_no_tty = gps.recover_gps(
            _parkable(sysfs_path=str(node_no_tty)),
            gpsd_socket=sock_path,
            dev_dir=dev_dir,
            gpsdctl="/usr/sbin/gpsdctl",
            is_tty_node=stat.S_ISREG,
        )
        assert len(probs_no_tty) == 1 and "no tty device found" in probs_no_tty[0]

        monkeypatch.setattr(gps, "GPSDCTL_PATHS", ())
        probs_no_bin = gps.recover_gps(
            _parkable(sysfs_path=str(node_ok)),
            gpsd_socket=sock_path,
            dev_dir=dev_dir,
            is_tty_node=stat.S_ISREG,
        )
        assert len(probs_no_bin) == 1 and "gpsdctl is not installed" in probs_no_bin[0]

        def fail_add(argv: Any) -> Result:
            if argv[1] == "remove":
                return Result(1, "", "not attached")
            return Result(1, "", "socket error\nsecond line")

        set_runner(fail_add)
        probs_add_fail = gps.recover_gps(
            _parkable(sysfs_path=str(node_ok)),
            gpsd_socket=sock_path,
            dev_dir=dev_dir,
            gpsdctl="/usr/sbin/gpsdctl",
            is_tty_node=stat.S_ISREG,
        )
        assert len(probs_add_fail) == 1 and "gpsdctl add" in probs_add_fail[0]
        assert "socket error" in probs_add_fail[0]
    finally:
        sock.close()


def test_recover_gps_refuses_symlink_power_dir_and_control_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    node = tmp_path / "1-6"
    (node / "1-6:1.0" / "tty" / "ttyACM0").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "control").write_text("auto\n")
    (node / "power").symlink_to(outside)
    monkeypatch.setattr(power, "ALLOWED_ROOTS", (*power.ALLOWED_ROOTS, str(tmp_path)))

    dev_dir = tmp_path / "dev"
    dev_dir.mkdir()
    (dev_dir / "ttyACM0").write_text("")

    sock_path = tmp_path / "gpsd.sock"
    sock = _unix_sock(sock_path)
    try:
        probs = gps.recover_gps(
            _parkable(sysfs_path=str(node)),
            gpsd_socket=sock_path,
            dev_dir=dev_dir,
            gpsdctl="/usr/sbin/gpsdctl",
            is_tty_node=stat.S_ISREG,
        )
        assert len(probs) == 1 and "unsafe power directory" in probs[0]
        assert (outside / "control").read_text().strip() == "auto"

        # Real power dir, symlinked control leaf -> refused via O_NOFOLLOW.
        node2 = tmp_path / "1-7"
        (node2 / "1-7:1.0" / "tty" / "ttyACM0").mkdir(parents=True)
        (node2 / "power").mkdir(parents=True)
        (node2 / "power" / "control").symlink_to(outside / "control")
        probs2 = gps.recover_gps(
            _parkable(sysfs_path=str(node2)),
            gpsd_socket=sock_path,
            dev_dir=dev_dir,
            gpsdctl="/usr/sbin/gpsdctl",
            is_tty_node=stat.S_ISREG,
        )
        assert len(probs2) == 1 and "could not write 'on'" in probs2[0]
        assert (outside / "control").read_text().strip() == "auto"
    finally:
        sock.close()


def test_recover_gps_does_not_mutate_power_control_when_prerequisites_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(power, "ALLOWED_ROOTS", (*power.ALLOWED_ROOTS, str(tmp_path)))
    sock_path = tmp_path / "gpsd.sock"
    sock = _unix_sock(sock_path)
    dev_dir = tmp_path / "dev"
    dev_dir.mkdir()
    try:
        # Case 1: gpsdctl missing -> power/control must remain "auto".
        node1 = _make_usb_node(tmp_path, "1-8", tty="ttyACM0", pm="auto")
        (dev_dir / "ttyACM0").write_text("")
        monkeypatch.setattr(gps, "GPSDCTL_PATHS", ())
        probs1 = gps.recover_gps(
            _parkable(sysfs_path=str(node1)),
            gpsd_socket=sock_path,
            dev_dir=dev_dir,
            is_tty_node=stat.S_ISREG,
        )
        assert len(probs1) == 1 and "gpsdctl is not installed" in probs1[0]
        assert (node1 / "power" / "control").read_text().strip() == "auto"

        # Case 2: no tty in sysfs -> power/control must remain "auto".
        node2 = _make_usb_node(tmp_path, "1-9", tty=None, pm="auto")
        probs2 = gps.recover_gps(
            _parkable(sysfs_path=str(node2)),
            gpsd_socket=sock_path,
            dev_dir=dev_dir,
            gpsdctl="/usr/sbin/gpsdctl",
            is_tty_node=stat.S_ISREG,
        )
        assert len(probs2) == 1 and "no tty device found" in probs2[0]
        assert (node2 / "power" / "control").read_text().strip() == "auto"

        # Case 3: tty exists in sysfs but /dev/<tty> is absent/unusable -> power/control stays "auto".
        node3 = _make_usb_node(tmp_path, "1-10", tty="ttyUSB9", pm="auto")
        probs3 = gps.recover_gps(
            _parkable(sysfs_path=str(node3)),
            gpsd_socket=sock_path,
            dev_dir=dev_dir,
            gpsdctl="/usr/sbin/gpsdctl",
            is_tty_node=stat.S_ISREG,
        )
        assert len(probs3) == 1 and "does not exist" in probs3[0]
        assert (node3 / "power" / "control").read_text().strip() == "auto"
    finally:
        sock.close()


def test_read_gps_fails_closed_on_connection_reset_after_valid_tpv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    valid_tpv = (
        json.dumps(
            {
                "class": "TPV",
                "mode": 3,
                "time": "2026-12-21T20:00:08Z",
                "lat": _SYNTH_LAT,
                "lon": _SYNTH_LON,
            }
        ).encode()
        + b"\n"
    )

    class _ResetAfterTpvSocket:
        def __init__(self) -> None:
            self._reads = 0

        def __enter__(self) -> _ResetAfterTpvSocket:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def settimeout(self, timeout: float) -> None:
            return None

        def sendall(self, data: bytes) -> None:
            return None

        def recv(self, size: int) -> bytes:
            self._reads += 1
            if self._reads == 1:
                return valid_tpv
            raise ConnectionResetError("connection reset by peer")

    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: _ResetAfterTpvSocket())
    sock_path = tmp_path / "gpsd.sock"
    sock = _unix_sock(sock_path)
    try:
        doc = gps.read_gps([_parkable()], gpsd_socket=sock_path)
    finally:
        sock.close()

    assert doc["status"] == "error"
    assert doc["fix_mode"] == "none"
    assert doc["grid4"] is None and doc["grid6"] is None


def test_recover_gps_refuses_out_of_root_sysfs_path(tmp_path: Path) -> None:
    sock_path = tmp_path / "gpsd.sock"
    sock = _unix_sock(sock_path)
    try:
        with pytest.raises(PowerError, match="outside the device roots"):
            gps.recover_gps(_parkable(sysfs_path="/etc/passwd", method="pci_runtime"), gpsd_socket=sock_path)
    finally:
        sock.close()


def test_read_gps_handles_huge_400_digit_integers_without_overflow(tmp_path: Path) -> None:
    huge = 10**400
    assert gps.maidenhead(huge, 0.0) is None
    assert gps.maidenhead(0.0, -huge) is None

    sock_path = tmp_path / "gpsd.sock"
    sock = _unix_sock(sock_path)
    try:
        fixed_now = datetime(2026, 12, 21, 20, 0, 10, tzinfo=timezone.utc)
        snap = gps._GpsdSnapshot(
            connected=True,
            refused=False,
            error=False,
            active_devices=("/dev/ttyACM0",),
            poll_active=1,
            tpv={
                "class": "TPV",
                "mode": 3,
                "time": "2026-12-21T20:00:08Z",
                "lat": huge,
                "lon": -huge,
                "epx": huge,
                "epy": huge,
            },
            sky={
                "class": "SKY",
                "uSat": 6,
                "nSat": 9,
                "hdop": huge,
                "pdop": huge,
            },
        )
        doc = gps.read_gps(
            [_parkable()],
            gpsd_socket=sock_path,
            query=lambda: snap,
            now=lambda: fixed_now,
        )
    finally:
        sock.close()

    assert doc["status"] == "ok"
    assert doc["grid4"] is None and doc["grid6"] is None
    assert doc["epx_m"] is None and doc["epy_m"] is None
    assert doc["hdop"] is None and doc["pdop"] is None
    # Result must serialize cleanly to JSON.
    json.dumps(doc)


@pytest.mark.parametrize("bad_time", [None, "not-a-timestamp", "2099-01-01T00:00:00Z"])
def test_read_gps_missing_or_invalid_time_on_fix_marks_stale(
    tmp_path: Path, bad_time: str | None
) -> None:
    sock_path = tmp_path / "gpsd.sock"
    sock = _unix_sock(sock_path)
    try:
        fixed_now = datetime(2026, 12, 21, 20, 0, 10, tzinfo=timezone.utc)
        tpv: dict[str, Any] = {
            "class": "TPV",
            "mode": 3,
            "lat": _SYNTH_LAT,
            "lon": _SYNTH_LON,
        }
        if bad_time is not None:
            tpv["time"] = bad_time
        snap = gps._GpsdSnapshot(
            connected=True,
            refused=False,
            error=False,
            active_devices=("/dev/ttyACM0",),
            poll_active=1,
            tpv=tpv,
            sky=None,
        )
        doc = gps.read_gps(
            [_parkable()],
            gpsd_socket=sock_path,
            query=lambda: snap,
            now=lambda: fixed_now,
        )
    finally:
        sock.close()

    assert doc["fix_mode"] == "3d"
    assert doc["age_seconds"] is None
    assert doc["stale"] is True


def test_read_gps_truncated_stream_after_valid_tpv_fails_closed(tmp_path: Path) -> None:
    valid_tpv = (
        json.dumps(
            {
                "class": "TPV",
                "mode": 3,
                "time": "2026-12-21T20:00:08Z",
                "lat": _SYNTH_LAT,
                "lon": _SYNTH_LON,
            }
        ).encode()
        + b"\n"
    )
    sock_path = tmp_path / "gpsd.sock"
    sock = _unix_sock(sock_path)
    try:
        # Case 1: valid TPV followed by byte-cap overflow.
        port1, t1 = _serve_once([valid_tpv, b"x" * 2048])
        doc1 = gps.read_gps(
            [_parkable()],
            gpsd_socket=sock_path,
            query=lambda: gps._query_gpsd(
                host="127.0.0.1", port=port1, timeout_s=1.0, max_bytes=1024, max_lines=16
            ),
        )
        t1.join(timeout=2.0)
        assert doc1["status"] == "error"
        assert doc1["grid4"] is None and doc1["grid6"] is None

        # Case 2: valid TPV followed by line-cap overflow without SKY/POLL.
        port2, t2 = _serve_once([valid_tpv] + [b'{"class":"VERSION"}\n' for _ in range(10)])
        doc2 = gps.read_gps(
            [_parkable()],
            gpsd_socket=sock_path,
            query=lambda: gps._query_gpsd(
                host="127.0.0.1", port=port2, timeout_s=1.0, max_bytes=65536, max_lines=5
            ),
        )
        t2.join(timeout=2.0)
        assert doc2["status"] == "error"
        assert doc2["grid4"] is None and doc2["grid6"] is None
    finally:
        sock.close()


def test_recover_gps_pins_clean_env_and_gpsd_socket_against_inherited_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hammunition_devctl import run as run_mod

    node = _make_usb_node(tmp_path, "1-4", tty="ttyACM0", pm="auto")
    monkeypatch.setattr(power, "ALLOWED_ROOTS", (*power.ALLOWED_ROOTS, str(tmp_path)))

    dev_dir = tmp_path / "dev"
    dev_dir.mkdir()
    (dev_dir / "ttyACM0").write_text("")

    sock_path = tmp_path / "gpsd.sock"
    sock = _unix_sock(sock_path)

    log_file = tmp_path / "gpsdctl.log"
    fake_gpsdctl = tmp_path / "gpsdctl"
    fake_gpsdctl.write_text(
        "#!/bin/sh\n"
        f'printf "%s|%s|%s|%s|%s|%s\\n" "$1" "$2" "$GPSD_SOCKET" "$PATH" "$LC_ALL" "$UNTRUSTED_ENV" >> "{log_file}"\n'
        "exit 0\n"
    )
    fake_gpsdctl.chmod(0o755)

    monkeypatch.setenv("GPSD_SOCKET", "/tmp/evil.sock")
    monkeypatch.setenv("UNTRUSTED_ENV", "leaked")
    set_runner(None)
    try:
        probs = gps.recover_gps(
            _parkable(sysfs_path=str(node)),
            gpsd_socket=sock_path,
            dev_dir=dev_dir,
            gpsdctl=str(fake_gpsdctl),
            is_tty_node=stat.S_ISREG,
        )
    finally:
        sock.close()

    assert probs == []
    recorded = log_file.read_text().splitlines()
    assert recorded == [
        f"remove|{dev_dir / 'ttyACM0'}|{sock_path}|/usr/sbin:/usr/bin:/sbin:/bin|C|",
        f"add|{dev_dir / 'ttyACM0'}|{sock_path}|/usr/sbin:/usr/bin:/sbin:/bin|C|",
    ]
    # Combining env with unit fails closed with ValueError.
    with pytest.raises(ValueError, match="env cannot be combined with unit"):
        run_mod.run(("/bin/true",), timeout=5, unit="test-unit", env={"PATH": "/bin"})
