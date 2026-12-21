# SPDX-FileCopyrightText: Copyright (C) 2026 Renegade Penguin LLC
# SPDX-License-Identifier: GPL-3.0-or-later

"""Read-only chrony time-source status for ``hammunition-devctl time state``.

Used only as a read-only fallback when ``chrony`` (``chrony.service`` or
``chronyd.service``) is the active time daemon and ``ntpsec`` is not. Never
writes any configuration or restarts any service. Network peer hostnames and
IP addresses are never emitted in ``last_source`` (mapped to ``"network"``).
"""

from __future__ import annotations

import csv
import math
import os
import re
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path

from hammunition_devctl import power
from hammunition_devctl.run import SYSTEMCTL, run

__all__ = [
    "CHRONYC_PATHS",
    "CHRONY_UNITS",
    "DEV_DIR",
    "read_chrony_time",
]

CHRONY_UNITS: tuple[str, ...] = ("chrony.service", "chronyd.service")
CHRONYC_PATHS: tuple[str, ...] = ("/usr/bin/chronyc", "/sbin/chronyc", "/usr/sbin/chronyc")
DEV_DIR: Path = Path("/dev")

_GPS_REFCLOCK = re.compile(r"^(GPS|PPS|NMEA|SHM|PHC|GNSS)[A-Za-z0-9_-]{0,12}$", re.IGNORECASE)
_REFCLOCK_SAFE = re.compile(r"[A-Za-z0-9_-]{1,16}")
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_MAX_SOURCE_LINES = 256
_MAX_LINE_LEN = 512
_MAX_EPOCH_S = 4_102_444_800.0  # 2100-01-01T00:00:00Z


def _clean_text(text: str, limit: int = 120) -> str:
    for line in text.splitlines():
        cleaned = _CONTROL_CHARS.sub(" ", line).strip()
        if cleaned:
            return cleaned[:limit]
    return ""


def _chronyc_path() -> str | None:
    for candidate in CHRONYC_PATHS:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def _chrony_service_active() -> bool:
    for unit in CHRONY_UNITS:
        res = run((SYSTEMCTL, "is-active", unit))
        if res.ok and res.stdout.strip() == "active":
            return True
    return False


def _gps_from(found: Sequence[power.Parkable]) -> str:
    """Match ``hammunition.gpstime.state.gps_from``: awake, parked, or absent."""
    gps_devices = [p for p in found if p.name == "gps-receiver"]
    if not gps_devices:
        return "absent"
    if any(not p.parked for p in gps_devices):
        return "awake"
    return "parked"


def _parse_finite_float(raw: str) -> float | None:
    try:
        val = float(raw.strip())
    except ValueError:
        return None
    return val if math.isfinite(val) else None


def _is_gps_refclock(name: str) -> bool:
    return _GPS_REFCLOCK.fullmatch(name.strip()) is not None


def _sanitize_refclock(name: str) -> str | None:
    cleaned = name.strip()
    if _REFCLOCK_SAFE.fullmatch(cleaned):
        return cleaned
    return None


def _parse_sources(stdout: str) -> tuple[bool, tuple[str, str] | None]:
    """Return ``(has_gps_refclock, selected_source)`` from ``chronyc -c sources``."""
    grants = False
    selected: tuple[str, str] | None = None
    lines = stdout.splitlines()[:_MAX_SOURCE_LINES]
    for raw_line in lines:
        if not raw_line.strip() or len(raw_line) > _MAX_LINE_LEN:
            continue
        try:
            row = next(csv.reader([raw_line]))
        except csv.Error:
            continue
        if len(row) < 3:
            continue
        mode = row[0].strip()
        state = row[1].strip()
        name = row[2].strip()
        if mode == "#" and _is_gps_refclock(name):
            grants = True
        if state == "*" and selected is None:
            selected = (mode, name)
    return grants, selected


_SYNCED_LEAP = frozenset({"normal", "insert second", "delete second", "insert leap", "delete leap"})
_UNSYNCED_LEAP = frozenset({"not synchronised", "not synchronized", "unsynchronised", "unsynchronized"})


def _parse_tracking(stdout: str) -> tuple[str, float | None, float | None, bool] | None:
    """Parse ``chronyc -c tracking`` into ``(ref_name, ref_time_s, offset_s, unsynced)``."""
    for raw_line in stdout.splitlines()[:8]:
        if not raw_line.strip() or len(raw_line) > _MAX_LINE_LEN:
            continue
        try:
            row = next(csv.reader([raw_line]))
        except csv.Error:
            return None
        if len(row) < 14:
            return None
        ref_name = row[1].strip()
        ref_time_s = _parse_finite_float(row[3])
        offset_s = _parse_finite_float(row[4])
        leap = row[13].strip().lower()
        if leap in _UNSYNCED_LEAP:
            unsynced = True
        elif leap in _SYNCED_LEAP:
            unsynced = False
        else:
            return None
        return ref_name, ref_time_s, offset_s, unsynced
    return None


def _has_rtc(dev_dir: Path) -> bool:
    return (dev_dir / "rtc0").exists() or (dev_dir / "rtc").exists()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def read_chrony_time(
    found: Sequence[power.Parkable],
    *,
    dev_dir: Path | None = None,
    chronyc: str | None = None,
    now: Callable[[], datetime] | None = None,
) -> dict[str, object] | None:
    """Read-only ``TimeState`` JSON document when ``chrony`` is active, else ``None``.

    Matches the exact 13-key contract consumed by ``timelogic.py`` and
    ``timelogic.js``. Returns ``None`` if ``chronyc`` is missing or neither
    ``chrony.service`` nor ``chronyd.service`` is active.
    """
    chronyc_bin = _chronyc_path() if chronyc is None else chronyc
    if not chronyc_bin:
        return None
    if not _chrony_service_active():
        return None

    dev_root = DEV_DIR if dev_dir is None else dev_dir
    now_fn: Callable[[], datetime] = _utc_now if now is None else now
    problems: list[str] = []

    tracking_res = run((chronyc_bin, "-c", "tracking"))
    sources_res = run((chronyc_bin, "-c", "sources"))

    if not tracking_res.ok:
        detail = _clean_text(tracking_res.stderr) or f"exit {tracking_res.returncode}"
        problems.append(f"chronyc tracking failed: {detail}")
    if not sources_res.ok:
        detail = _clean_text(sources_res.stderr) or f"exit {sources_res.returncode}"
        problems.append(f"chronyc sources failed: {detail}")

    grants = False
    selected: tuple[str, str] | None = None
    if sources_res.ok:
        grants, selected = _parse_sources(sources_res.stdout)

    parsed_tracking = _parse_tracking(tracking_res.stdout) if tracking_res.ok else None
    if tracking_res.ok and parsed_tracking is None:
        problems.append("chronyc tracking output could not be parsed")

    following = "unknown"
    offset_ms: float | None = None
    last_sync: str | None = None
    last_source: str | None = None
    holdover_seconds: int | None = None

    if parsed_tracking is not None:
        ref_name, ref_time_s, offset_s, unsynced = parsed_tracking
        if ref_time_s is not None and 0.0 < ref_time_s <= _MAX_EPOCH_S:
            last_sync = datetime.fromtimestamp(ref_time_s, tz=timezone.utc).isoformat()
        if unsynced or (sources_res.ok and selected is None):
            following = "none"
            if ref_time_s is not None and 0.0 < ref_time_s <= _MAX_EPOCH_S:
                delta = now_fn().astimezone(timezone.utc).timestamp() - ref_time_s
                if math.isfinite(delta) and delta >= 0.0:
                    holdover_seconds = int(delta)
        else:
            if selected is not None:
                sel_mode, sel_name = selected
                if sel_mode == "#" and _is_gps_refclock(sel_name):
                    following = "gps"
                    last_source = _sanitize_refclock(sel_name)
                elif sel_mode in ("^", "="):
                    following = "network"
                    last_source = "network"
                else:
                    following = "unknown"
            elif _is_gps_refclock(ref_name):
                following = "gps"
                last_source = _sanitize_refclock(ref_name)
            elif ref_name and ref_name != "0.0.0.0":
                following = "network"
                last_source = "network"
            if following in ("gps", "network") and offset_s is not None:
                offset_ms = round(offset_s * 1000.0, 3)

    return {
        "mode": "auto",
        "mode_set": False,
        "daemon": "chrony",
        "gps": _gps_from(found),
        "following": following,
        "offset_ms": offset_ms,
        "last_sync": last_sync,
        "last_source": last_source,
        "holdover_seconds": holdover_seconds,
        "rtc": _has_rtc(dev_root),
        "grants": grants,
        "dhcp_config": False,
        "problems": problems,
    }
