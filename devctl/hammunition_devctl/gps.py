# SPDX-FileCopyrightText: Copyright (C) 2026 Renegade Penguin LLC
# SPDX-License-Identifier: GPL-3.0-or-later

"""GPS receiver state (read-only) and gpsd recovery (privileged).

``read_gps`` is strictly unprivileged, read-only display telemetry for
``hammunition-devctl gps state``. It queries local ``gpsd`` on
``127.0.0.1:2947`` with strict byte, line and deadline bounds, converts finite
latitude/longitude into Maidenhead ``grid4`` and ``grid6`` in memory, and
never emits raw coordinates anywhere.

``recover_gps`` is the privileged path for ``hammunition-devctl gps recover``.
It never reads TCP 2947, never auto-wakes a parked receiver, validates
``/run/gpsd.sock`` and ``/dev/<tty>`` with ``os.lstat`` (no symlink follow),
and invokes ``gpsdctl`` by fixed absolute path.
"""

from __future__ import annotations

import json
import math
import os
import re
import socket
import stat
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from hammunition_devctl import power, run

__all__ = [
    "DEV_DIR",
    "GPSDCTL_PATHS",
    "GPSD_HOST",
    "GPSD_MAX_BYTES",
    "GPSD_MAX_LINES",
    "GPSD_PORT",
    "GPSD_SOCKET",
    "GPSD_TIMEOUT_S",
    "STALE_AFTER_S",
    "maidenhead",
    "read_gps",
    "recover_gps",
]

GPSD_SOCKET: Path = Path("/run/gpsd.sock")
DEV_DIR: Path = Path("/dev")
GPSD_HOST: str = "127.0.0.1"
GPSD_PORT: int = 2947
GPSD_TIMEOUT_S: float = 1.5
GPSD_MAX_BYTES: int = 65536
GPSD_MAX_LINES: int = 64
STALE_AFTER_S: float = 30.0
GPSDCTL_PATHS: tuple[str, ...] = ("/usr/sbin/gpsdctl", "/sbin/gpsdctl")

_TTY_NAME = re.compile(r"tty[A-Za-z0-9_-]{1,32}")
_PPS_NAME = re.compile(r"pps[0-9]{1,4}")
_DEV_DISPLAY = re.compile(r"/dev/[A-Za-z0-9_./-]{1,120}")
_ISO_UTC = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(\.[0-9]{1,9})?(Z|[+-][0-9]{2}:[0-9]{2})"
)
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_MAX_SATELLITES = 256
_MAX_FUTURE_SKEW_S = 5.0

_WATCH_AND_POLL = b'?WATCH={"enable":true,"json":true};\n?POLL;\n'

_FIX_MODE_MAP: dict[int, str] = {
    0: "unknown",
    1: "no-fix",
    2: "2d",
    3: "3d",
}


def maidenhead(lat: float, lon: float) -> tuple[str, str] | None:
    """Convert finite WGS84 coordinates to ``(grid4, grid6)`` Maidenhead strings.

    Rejects booleans, non-numeric inputs, NaN/Inf, and out-of-range latitudes
    or longitudes. Clamps exact upper boundaries (``lat == 90``, ``lon == 180``)
    so field/square/subsquare indices stay strictly within ``A-R``, ``0-9``,
    and ``a-x``.
    """
    if isinstance(lat, bool) or isinstance(lon, bool):
        return None
    if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
        return None
    try:
        lat_f = float(lat)
        lon_f = float(lon)
    except (TypeError, ValueError, OverflowError):
        return None
    if not (math.isfinite(lat_f) and math.isfinite(lon_f)):
        return None
    if lat_f < -90.0 or lat_f > 90.0 or lon_f < -180.0 or lon_f > 180.0:
        return None

    adj_lon = lon_f + 180.0
    adj_lat = lat_f + 90.0
    if adj_lon >= 360.0:
        adj_lon = math.nextafter(360.0, 0.0)
    if adj_lat >= 180.0:
        adj_lat = math.nextafter(180.0, 0.0)

    lon_field = min(17, max(0, int(adj_lon // 20.0)))
    lat_field = min(17, max(0, int(adj_lat // 10.0)))
    lon_rem = adj_lon - lon_field * 20.0
    lat_rem = adj_lat - lat_field * 10.0

    lon_sq = min(9, max(0, int(lon_rem // 2.0)))
    lat_sq = min(9, max(0, int(lat_rem // 1.0)))
    lon_rem2 = lon_rem - lon_sq * 2.0
    lat_rem2 = lat_rem - lat_sq * 1.0

    lon_sub = min(23, max(0, int(lon_rem2 * 12.0)))
    lat_sub = min(23, max(0, int(lat_rem2 * 24.0)))

    grid4 = f"{chr(ord('A') + lon_field)}{chr(ord('A') + lat_field)}{lon_sq}{lat_sq}"
    grid6 = f"{grid4}{chr(ord('a') + lon_sub)}{chr(ord('a') + lat_sub)}"
    return grid4, grid6


def _clean_text(text: str, limit: int = 160) -> str:
    cleaned = _CONTROL_CHARS.sub(" ", text).strip()
    return cleaned[:limit]


def _reject_constant(name: str) -> object:
    raise ValueError(f"non-standard JSON constant {name!r}")


def _strict_int(value: object, *, min_value: int = 0, max_value: int | None = None) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < min_value:
        return None
    if max_value is not None and value > max_value:
        return None
    return value


def _strict_float(value: object, *, min_value: float | None = None) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(num):
        return None
    if min_value is not None and num < min_value:
        return None
    return num


def _sanitize_device(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    if _CONTROL_CHARS.search(value) or not _DEV_DISPLAY.fullmatch(value):
        return None
    if ".." in Path(value).parts:
        return None
    return value


def _parse_utc(value: object) -> datetime | None:
    if not isinstance(value, str) or len(value) > 40 or not _ISO_UTC.fullmatch(value):
        return None
    # Normalize fractional seconds to at most 6 digits for Python 3.11 compatibility.
    normalized = value
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dot = normalized.find(".")
    if dot != -1:
        tz_pos = max(normalized.find("+", dot), normalized.find("-", dot))
        if tz_pos != -1:
            frac = normalized[dot + 1 : tz_pos][:6]
            normalized = f"{normalized[: dot + 1]}{frac}{normalized[tz_pos:]}"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _has_pps(
    dev_dir: Path,
    *,
    is_char: Callable[[int], bool] = stat.S_ISCHR,
) -> bool:
    """Return True when ``dev_dir`` holds a non-symlink character device ``pps*``."""
    try:
        candidates = list(dev_dir.glob("pps*"))
    except OSError:
        return False
    for path in candidates:
        if not _PPS_NAME.fullmatch(path.name):
            continue
        try:
            st = os.lstat(path)
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode):
            continue
        if is_char(st.st_mode):
            return True
    return False


def _gpsd_socket_present(sock_path: Path) -> bool:
    """Read-only check: ``sock_path`` exists, is not a symlink, and is a socket."""
    try:
        st = os.lstat(sock_path)
    except OSError:
        return False
    return not stat.S_ISLNK(st.st_mode) and stat.S_ISSOCK(st.st_mode)


def _socket_trust_problem(
    st: os.stat_result,
    parent_st: os.stat_result,
    sock_path: Path,
) -> str | None:
    """Pure ownership/mode check for privileged access to ``sock_path``."""
    if st.st_uid != 0:
        return f"refusing gpsd control socket {sock_path}: not owned by root"
    if st.st_mode & 0o022:
        return f"refusing gpsd control socket {sock_path}: writable by group or other"
    if not stat.S_ISDIR(parent_st.st_mode):
        return f"refusing gpsd control socket {sock_path}: parent directory is not a real directory"
    if parent_st.st_uid != 0:
        return f"refusing gpsd control socket {sock_path}: parent directory is not owned by root"
    if parent_st.st_mode & 0o022:
        return (
            f"refusing gpsd control socket {sock_path}: parent directory is writable by group or other"
        )
    return None


def _check_gpsd_socket_privileged(sock_path: Path) -> str | None:
    """Validate ``sock_path`` for privileged ``gpsdctl`` use; returns problem or None."""
    try:
        st = os.lstat(sock_path)
    except FileNotFoundError:
        return f"gpsd control socket {sock_path} is absent (is gpsd running?)"
    except OSError as exc:
        return f"could not inspect gpsd control socket {sock_path}: {_clean_text(str(exc))}"
    if stat.S_ISLNK(st.st_mode):
        return f"refusing gpsd control socket {sock_path}: it is a symlink"
    if not stat.S_ISSOCK(st.st_mode):
        return f"refusing gpsd control socket {sock_path}: it is not a Unix socket"
    if os.geteuid() == 0:
        try:
            parent_st = os.lstat(sock_path.parent)
        except OSError as exc:
            return (
                f"could not inspect parent of gpsd control socket {sock_path}: "
                f"{_clean_text(str(exc))}"
            )
        return _socket_trust_problem(st, parent_st, sock_path)
    return None


@dataclass(frozen=True)
class _GpsdSnapshot:
    connected: bool
    refused: bool
    error: bool
    active_devices: tuple[str, ...]
    poll_active: int
    tpv: dict[str, Any] | None
    sky: dict[str, Any] | None


def _parse_gpsd_lines(
    lines: Sequence[bytes],
    *,
    truncated: bool,
) -> _GpsdSnapshot:
    """Parse bounded JSON lines from read-only local gpsd telemetry."""
    active_devices: list[str] = []
    poll_active = 0
    tpv: dict[str, Any] | None = None
    sky: dict[str, Any] | None = None
    valid_objects = 0
    invalid_lines = 0

    for raw_line in lines:
        if not raw_line.strip():
            continue
        try:
            text = raw_line.decode("utf-8")
            obj = json.loads(text, parse_constant=_reject_constant)
        except (UnicodeDecodeError, ValueError, RecursionError):
            invalid_lines += 1
            continue
        if not isinstance(obj, dict):
            invalid_lines += 1
            continue
        cls = obj.get("class")
        if not isinstance(cls, str):
            invalid_lines += 1
            continue
        valid_objects += 1

        if cls == "DEVICES":
            devices = obj.get("devices")
            if isinstance(devices, list):
                for item in devices[:32]:
                    if isinstance(item, dict):
                        dev = _sanitize_device(item.get("path"))
                        if dev is not None and dev not in active_devices:
                            active_devices.append(dev)
        elif cls == "TPV":
            tpv = obj
        elif cls == "SKY":
            sky = obj
        elif cls == "POLL":
            active = _strict_int(obj.get("active"), min_value=0, max_value=64)
            if active is not None:
                poll_active = max(poll_active, active)
            tpv_list = obj.get("tpv")
            if isinstance(tpv_list, list):
                for item in tpv_list[:16]:
                    if isinstance(item, dict):
                        tpv = item
            sky_list = obj.get("sky")
            if isinstance(sky_list, list):
                for item in sky_list[:16]:
                    if isinstance(item, dict):
                        sky = item

    # Fail closed if the stream overflowed byte or line bounds, even if an
    # earlier TPV/SKY object was seen before truncation.
    if truncated:
        return _GpsdSnapshot(
            connected=True,
            refused=False,
            error=True,
            active_devices=(),
            poll_active=0,
            tpv=None,
            sky=None,
        )
    if valid_objects == 0 and invalid_lines > 0:
        return _GpsdSnapshot(
            connected=True,
            refused=False,
            error=True,
            active_devices=(),
            poll_active=0,
            tpv=None,
            sky=None,
        )
    return _GpsdSnapshot(
        connected=True,
        refused=False,
        error=False,
        active_devices=tuple(active_devices),
        poll_active=poll_active,
        tpv=tpv,
        sky=sky,
    )


def _query_gpsd(
    *,
    host: str = GPSD_HOST,
    port: int = GPSD_PORT,
    timeout_s: float = GPSD_TIMEOUT_S,
    max_bytes: int = GPSD_MAX_BYTES,
    max_lines: int = GPSD_MAX_LINES,
    monotonic: Callable[[], float] = time.monotonic,
) -> _GpsdSnapshot:
    """Read-only display telemetry query to local ``gpsd`` on TCP 2947.

    Unprivileged display telemetry ONLY: never drives any privileged action.
    ``recover_gps()`` never calls this function or connects to TCP 2947.
    """
    deadline = monotonic() + max(0.05, timeout_s)
    try:
        sock = socket.create_connection((host, port), timeout=max(0.05, deadline - monotonic()))
    except ConnectionRefusedError:
        return _GpsdSnapshot(
            connected=False,
            refused=True,
            error=False,
            active_devices=(),
            poll_active=0,
            tpv=None,
            sky=None,
        )
    except OSError:
        return _GpsdSnapshot(
            connected=False,
            refused=False,
            error=True,
            active_devices=(),
            poll_active=0,
            tpv=None,
            sky=None,
        )

    lines: list[bytes] = []
    truncated = False
    buf = bytearray()
    total_bytes = 0
    seen_poll = False
    seen_tpv = False
    seen_sky = False

    with sock:
        try:
            left = deadline - monotonic()
            if left <= 0:
                return _GpsdSnapshot(True, False, False, (), 0, None, None)
            sock.settimeout(left)
            sock.sendall(_WATCH_AND_POLL)

            while len(lines) < max_lines:
                left = deadline - monotonic()
                if left <= 0:
                    break
                sock.settimeout(left)
                remaining_bytes = (max_bytes + 1) - total_bytes
                if remaining_bytes <= 0:
                    truncated = True
                    break
                try:
                    chunk = sock.recv(min(4096, remaining_bytes))
                except TimeoutError:
                    break
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > max_bytes:
                    truncated = True
                    break
                buf.extend(chunk)
                while b"\n" in buf:
                    nl = buf.index(b"\n")
                    line = bytes(buf[:nl])
                    del buf[: nl + 1]
                    lines.append(line)
                    if b'"class":"POLL"' in line or b'"class": "POLL"' in line:
                        seen_poll = True
                    elif b'"class":"TPV"' in line or b'"class": "TPV"' in line:
                        seen_tpv = True
                    elif b'"class":"SKY"' in line or b'"class": "SKY"' in line:
                        seen_sky = True
                    if seen_poll or (seen_tpv and seen_sky):
                        break
                    if len(lines) >= max_lines:
                        truncated = True
                        break
                if seen_poll or (seen_tpv and seen_sky):
                    break
        except OSError:
            # TimeoutError during recv is handled by breaking cleanly above;
            # any other transport error (e.g. ConnectionResetError) fails
            # closed rather than reporting partial telemetry.
            return _GpsdSnapshot(True, False, True, (), 0, None, None)

    if buf and not truncated and len(lines) < max_lines:
        lines.append(bytes(buf))
    return _parse_gpsd_lines(lines, truncated=truncated)


def _base_doc(
    *,
    status: str,
    fix_mode: str = "none",
    pps: bool = False,
    device: str | None = None,
    stale: bool = False,
    gpsd_running: bool = False,
) -> dict[str, object]:
    return {
        "status": status,
        "fix_mode": fix_mode,
        "satellites_used": None,
        "satellites_visible": None,
        "hdop": None,
        "pdop": None,
        "epx_m": None,
        "epy_m": None,
        "pps": pps,
        "device": device,
        "grid4": None,
        "grid6": None,
        "utc": None,
        "age_seconds": None,
        "stale": stale,
        "gpsd_running": gpsd_running,
    }


def _extract_sat_counts(sky: dict[str, Any] | None) -> tuple[int | None, int | None]:
    if sky is None:
        return None, None
    used = _strict_int(sky.get("uSat"), min_value=0, max_value=_MAX_SATELLITES)
    visible = _strict_int(sky.get("nSat"), min_value=0, max_value=_MAX_SATELLITES)
    sats = sky.get("satellites")
    if isinstance(sats, list):
        bounded = [s for s in sats[:_MAX_SATELLITES] if isinstance(s, dict)]
        if visible is None:
            visible = len(bounded)
        if used is None:
            used = sum(1 for s in bounded if s.get("used") is True)
    return used, visible


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def read_gps(
    found: Sequence[power.Parkable],
    *,
    gpsd_socket: Path | None = None,
    dev_dir: Path | None = None,
    is_pps_char: Callable[[int], bool] = stat.S_ISCHR,
    query: Callable[[], _GpsdSnapshot] | None = None,
    now: Callable[[], datetime] | None = None,
) -> dict[str, object]:
    """Read-only GPS telemetry document for ``hammunition-devctl gps state``.

    OPSEC: latitude and longitude are converted to ``grid4`` and ``grid6`` in
    memory and never included in the returned dictionary, stderr, or logs.
    """
    sock_path = GPSD_SOCKET if gpsd_socket is None else gpsd_socket
    dev_root = DEV_DIR if dev_dir is None else dev_dir
    now_fn: Callable[[], datetime] = _utc_now if now is None else now

    gps_devices = [p for p in found if p.name == "gps-receiver"]
    any_attached = bool(gps_devices)
    all_parked = any_attached and all(p.parked for p in gps_devices)

    pps = _has_pps(dev_root, is_char=is_pps_char)
    sock_present = _gpsd_socket_present(sock_path)

    if all_parked:
        return _base_doc(
            status="parked",
            fix_mode="none",
            pps=pps,
            gpsd_running=sock_present,
        )

    if not sock_present:
        if not any_attached:
            return _base_doc(
                status="absent",
                fix_mode="none",
                pps=pps,
                gpsd_running=False,
            )
        return _base_doc(
            status="gpsd-down",
            fix_mode="none",
            pps=pps,
            gpsd_running=False,
        )

    snapshot = _query_gpsd() if query is None else query()
    if snapshot.refused:
        return _base_doc(
            status="absent" if not any_attached else "gpsd-down",
            fix_mode="none",
            pps=pps,
            gpsd_running=False,
        )
    if snapshot.error:
        return _base_doc(
            status="error",
            fix_mode="none",
            pps=pps,
            gpsd_running=True,
        )

    tpv = snapshot.tpv
    sky = snapshot.sky
    device = (
        (_sanitize_device(tpv.get("device")) if tpv is not None else None)
        or (_sanitize_device(sky.get("device")) if sky is not None else None)
        or (snapshot.active_devices[0] if snapshot.active_devices else None)
    )
    has_live_device = (
        any_attached
        or bool(snapshot.active_devices)
        or snapshot.poll_active > 0
        or tpv is not None
        or sky is not None
    )
    if not has_live_device:
        return _base_doc(
            status="absent",
            fix_mode="none",
            pps=pps,
            gpsd_running=True,
        )

    if tpv is None and sky is None:
        return _base_doc(
            status="silent",
            fix_mode="none",
            pps=pps,
            device=device,
            stale=True,
            gpsd_running=True,
        )

    raw_mode = _strict_int(tpv.get("mode"), min_value=0, max_value=10) if tpv is not None else None
    if tpv is None:
        fix_mode = "none"
    elif raw_mode is None:
        fix_mode = "unknown"
    else:
        fix_mode = _FIX_MODE_MAP.get(raw_mode, "unknown")

    status = "ok" if fix_mode in ("2d", "3d") else "no-fix"

    sat_used, sat_visible = _extract_sat_counts(sky)
    hdop = _strict_float(sky.get("hdop"), min_value=0.0) if sky is not None else None
    pdop = _strict_float(sky.get("pdop"), min_value=0.0) if sky is not None else None
    epx_m = _strict_float(tpv.get("epx"), min_value=0.0) if tpv is not None else None
    epy_m = _strict_float(tpv.get("epy"), min_value=0.0) if tpv is not None else None

    grid4: str | None = None
    grid6: str | None = None
    if tpv is not None and fix_mode in ("2d", "3d"):
        lat = _strict_float(tpv.get("lat"))
        lon = _strict_float(tpv.get("lon"))
        if lat is not None and lon is not None:
            grid = maidenhead(lat, lon)
            if grid is not None:
                grid4, grid6 = grid

    utc_str: str | None = None
    age_seconds: float | None = None
    if tpv is not None:
        parsed_utc = _parse_utc(tpv.get("time"))
        if parsed_utc is not None:
            utc_str = parsed_utc.isoformat().replace("+00:00", "Z")
            delta = (now_fn().astimezone(timezone.utc) - parsed_utc).total_seconds()
            if math.isfinite(delta) and delta >= -_MAX_FUTURE_SKEW_S:
                age_seconds = round(max(0.0, delta), 1)

    # Fail closed on freshness: a 2D/3D fix whose timestamp is missing,
    # invalid, or outside skew bounds has unknown age and is treated as stale.
    if fix_mode in ("2d", "3d"):
        stale = age_seconds is None or age_seconds > STALE_AFTER_S
    else:
        stale = age_seconds is not None and age_seconds > STALE_AFTER_S

    return {
        "status": status,
        "fix_mode": fix_mode,
        "satellites_used": sat_used,
        "satellites_visible": sat_visible,
        "hdop": hdop,
        "pdop": pdop,
        "epx_m": epx_m,
        "epy_m": epy_m,
        "pps": pps,
        "device": device,
        "grid4": grid4,
        "grid6": grid6,
        "utc": utc_str,
        "age_seconds": age_seconds,
        "stale": stale,
        "gpsd_running": True,
    }


def _find_ttys(sysfs_path: str) -> list[str]:
    """Find validated ``tty*`` basenames strictly beneath ``sysfs_path``."""
    node = Path(sysfs_path)
    found: set[str] = set()
    for matches in (node.glob("*/tty/tty*"), node.glob("*/*/tty/tty*")):
        for entry in matches:
            if _TTY_NAME.fullmatch(entry.name):
                found.add(entry.name)
    if not found and node.name:
        for matches in (
            node.parent.glob(f"{node.name}:*/tty/tty*"),
            node.parent.glob(f"{node.name}:*/*/tty/tty*"),
        ):
            for entry in matches:
                if _TTY_NAME.fullmatch(entry.name):
                    found.add(entry.name)
    return sorted(found)


def _check_dev_tty(
    dev_dir: Path,
    tty_name: str,
    *,
    is_tty_node: Callable[[int], bool] = stat.S_ISCHR,
) -> tuple[str | None, str | None]:
    """Verify ``dev_dir / tty_name`` exists, is not a symlink, and is a char device."""
    if not _TTY_NAME.fullmatch(tty_name):
        return None, f"refusing invalid tty name {tty_name!r}"
    dev_path = dev_dir / tty_name
    try:
        st = os.lstat(dev_path)
    except FileNotFoundError:
        return None, f"{dev_path} does not exist"
    except OSError as exc:
        return None, f"could not inspect {dev_path}: {_clean_text(str(exc))}"
    if stat.S_ISLNK(st.st_mode):
        return None, f"refusing to pass {dev_path} to gpsdctl: it is a symlink"
    if not is_tty_node(st.st_mode):
        return None, f"refusing to pass {dev_path} to gpsdctl: it is not a character device"
    return str(dev_path), None


def _gpsdctl_path() -> str | None:
    for candidate in GPSDCTL_PATHS:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def _write_power_control_on(sysfs_path: str) -> str | None:
    """Write ``on`` to ``<sysfs_path>/power/control`` if the attribute exists.

    Guarded by :func:`power.guard`, opens ``power`` with ``O_DIRECTORY`` +
    ``O_NOFOLLOW`` and opens ``control`` relative to that directory fd with
    ``O_NOFOLLOW`` + ``O_NONBLOCK``, verifying ``S_ISREG`` on each fd before
    writing and reading back.
    """
    guarded = power.guard(str(Path(sysfs_path) / "power" / "control"))
    power_dir = Path(guarded).parent
    dir_fd = -1
    try:
        try:
            dir_fd = os.open(
                power_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
            )
        except FileNotFoundError:
            return None
        except OSError as exc:
            return f"{guarded}: refusing unsafe power directory ({_clean_text(str(exc))})"

        wfd = -1
        try:
            try:
                wfd = os.open(
                    "control",
                    os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                    dir_fd=dir_fd,
                )
            except FileNotFoundError:
                return None
            if not stat.S_ISREG(os.fstat(wfd).st_mode):
                return f"{guarded}: refusing non-regular power/control file"
            with os.fdopen(wfd, "w", encoding="ascii") as handle:
                wfd = -1
                handle.write("on")
        except OSError as exc:
            return f"{guarded}: could not write 'on' ({_clean_text(str(exc))})"
        finally:
            if wfd >= 0:
                os.close(wfd)

        rfd = -1
        try:
            rfd = os.open(
                "control",
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                dir_fd=dir_fd,
            )
            if not stat.S_ISREG(os.fstat(rfd).st_mode):
                return f"{guarded}: refusing non-regular power/control file on read-back"
            with os.fdopen(rfd, "r", encoding="ascii") as handle:
                rfd = -1
                seen = handle.read(32).strip()
        except (OSError, UnicodeDecodeError) as exc:
            return f"{guarded}: could not read back power/control ({_clean_text(str(exc))})"
        finally:
            if rfd >= 0:
                os.close(rfd)

        if seen != "on":
            return f"{guarded}: wrote 'on' and read back {seen!r}"
        return None
    finally:
        if dir_fd >= 0:
            os.close(dir_fd)


def recover_gps(
    target: power.Parkable,
    *,
    gpsd_socket: Path | None = None,
    dev_dir: Path | None = None,
    gpsdctl: str | None = None,
    find_ttys: Callable[[str], list[str]] | None = None,
    is_tty_node: Callable[[int], bool] = stat.S_ISCHR,
) -> list[str]:
    """Re-attach an awake GPS receiver's tty(s) to local ``gpsd``.

    Privileged path: never reads TCP 2947, never auto-wakes a parked receiver.
    Raises :class:`power.PowerError` if ``target`` is parked. Returns a list of
    problem strings (empty list on success).
    """
    if target.parked:
        raise power.PowerError("gps-receiver is parked; wake it first")

    # Confine target.sysfs_path to power.ALLOWED_ROOTS regardless of method.
    power.guard(str(Path(target.sysfs_path) / "authorized"))

    sock_path = GPSD_SOCKET if gpsd_socket is None else gpsd_socket
    sock_problem = _check_gpsd_socket_privileged(sock_path)
    if sock_problem is not None:
        return [sock_problem]

    gpsdctl_bin = _gpsdctl_path() if gpsdctl is None else gpsdctl
    if not gpsdctl_bin:
        return ["gpsdctl is not installed (/usr/sbin/gpsdctl or /sbin/gpsdctl)"]

    lookup = _find_ttys if find_ttys is None else find_ttys
    ttys = lookup(target.sysfs_path)
    if not ttys:
        return [f"no tty device found under {target.sysfs_path}"]

    dev_root = DEV_DIR if dev_dir is None else dev_dir
    valid_dev_paths: list[str] = []
    problems: list[str] = []
    for tty_name in ttys:
        dev_path, dev_problem = _check_dev_tty(dev_root, tty_name, is_tty_node=is_tty_node)
        if dev_problem is not None or dev_path is None:
            problems.append(dev_problem or f"invalid tty {tty_name!r}")
            continue
        valid_dev_paths.append(dev_path)

    # Fail closed before mutating power/control if no usable /dev/<tty> exists.
    if not valid_dev_paths:
        return problems

    if target.method == "usb_deauthorize":
        pm_problem = _write_power_control_on(target.sysfs_path)
        if pm_problem is not None:
            problems.append(pm_problem)
            return problems

    # Pin a minimal allow-list environment including GPSD_SOCKET so an
    # inherited GPSD_SOCKET cannot redirect gpsdctl away from the checked path.
    gpsdctl_env = {
        "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
        "LC_ALL": "C",
        "LANG": "C",
        "GPSD_SOCKET": str(sock_path),
    }
    for dev_path in valid_dev_paths:
        # Best-effort remove before add so stale gpsd state is cleared cleanly.
        run.run((gpsdctl_bin, "remove", dev_path), env=gpsdctl_env)
        added = run.run((gpsdctl_bin, "add", dev_path), env=gpsdctl_env)
        if not added.ok:
            detail = _clean_text(added.stderr) or f"exit {added.returncode}"
            problems.append(f"gpsdctl add {dev_path} failed: {detail}")
    return problems
