# Hammunition Devices - tray for desktops other than Plasma
# Copyright (C) 2026 ChiefGyk3D
# SPDX-License-Identifier: GPL-3.0-or-later
"""Everything the tray decides, with no Qt in it.

This is the Plasma applet's main.qml restated as pure functions over an
immutable state, so it can be tested without a display. The tray is a second
client of the same helper; nothing about consent, privilege or what counts
as an error may differ between the two, and where a rule here looks odd the
matching comment in main.qml says why.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, replace

from . import controls, timelogic
from .controls import ModemRow, RadioRow, ServiceRow, ServicesDoc, UplinkRow
from .timelogic import TimeState

# The wrapper `hammunition hardware apply` installs. The polkit action
# authorises this exact path, so it is a constant rather than something
# discovered: a path we went looking for would be a second value crossing
# the privilege boundary.
HELPER = "/usr/local/libexec/hammunition-devctl"
# By absolute path, like the helper: a pkexec found through PATH (say
# ~/.local/bin/pkexec) could fake the password dialog. Debian 13 and
# Ubuntu 24.04 both install it here.
PKEXEC = "/usr/bin/pkexec"
POLL_MS = 5000

ICON_AWAKE = "hammunition-tray-qt-awake"
ICON_PARKED = "hammunition-tray-qt-parked"
# Network Repair is on: cellular holds the default routes.
ICON_REPAIR = "hammunition-tray-qt-repair"
ICON_MISSING = "dialog-warning"

TITLE = "Hammunition Devices"
FOOTER = "Off stays off across reboots until you turn it back on."

# The helper's own shapes (hammunition/hardware/power.py): a catalog name,
# and a USB bus address such as 1-4 or 3-1.2.4. Anything else is refused
# before it reaches pkexec, bounded in length so a pathological string never
# gets as far as an argv. A PCI address is not accepted here because the
# helper refuses every method but usb_deauthorize today; widen both together.
_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_ADDRESS = re.compile(r"[0-9]{1,3}-[0-9]{1,3}(\.[0-9]{1,3}){0,7}")
_VERBS = ("park", "wake")


class StateError(ValueError):
    """The helper's output is not the JSON array it always prints."""


@dataclass(frozen=True)
class Device:
    name: str
    address: str
    summary: str
    parked: bool
    kept: bool
    attached: bool

    @property
    def label(self) -> str:
        return self.summary or self.name


@dataclass(frozen=True)
class ProcResult:
    """What a finished process told us. ``started`` is false when the
    program could not be run at all, which QProcess reports instead of an
    exit code."""

    started: bool
    crashed: bool = False
    code: int = 0
    stdout: str = ""
    stderr: str = ""


@dataclass(frozen=True)
class TrayState:
    # None until the first poll returns, so "no devices" and "not polled yet"
    # are distinguishable.
    devices: tuple[Device, ...] | None = None
    helper_missing: bool = False
    # The poll's own error, replaced by every poll.
    last_error: str = ""
    # The last park or wake's error. Kept apart because every action is
    # followed at once by a poll, and a good poll clears last_error: when
    # one field served both (main.qml's lastError did, until its
    # actionError), an action's error vanished as it appeared. Cleared when
    # the next action starts. main.qml's actionError is the same rule.
    action_error: str = ""
    acting: bool = False
    kept_notice_sent: bool = False
    # The Time section (Hammunition D-058): the helper's `time state`, or
    # None until it answers. `time_unsupported` is an engine older than
    # 0.18.0; `time_error` is the time poll's own error, kept apart from
    # the device poll's so neither poll clears the other's.
    time_state: TimeState | None = None
    time_unsupported: bool = False
    time_error: str = ""
    # The Controls panel's Services and Radios groups (helper contract v1,
    # see controls.py). Each has the same three fields as the Time section
    # and for the same reason: its own error, so no poll clears another's,
    # and "unsupported" for a helper without the verb.
    services: ServicesDoc | None = None
    services_unsupported: bool = False
    services_error: str = ""
    radios: tuple[RadioRow, ...] | None = None
    radios_unsupported: bool = False
    radios_error: str = ""
    # The Uplink control (`uplink state`): same three fields, same reasons.
    # `uplink_duration` is how long the next Network Repair lasts; it is the
    # operator's choice, "2h" until they change it, and is not the helper's.
    uplink: UplinkRow | None = None
    uplink_unsupported: bool = False
    uplink_error: str = ""
    uplink_duration: str = controls.UPLINK_DEFAULT_DURATION
    # The Modem group (`modem state`): the row (None until the first answer, and
    # again for a helper without the verb), its own error, and what the last
    # Reset modem said (`modem_message_is_error` says how to show it).
    modem: ModemRow | None = None
    modem_error: str = ""
    modem_message: str = ""
    modem_message_is_error: bool = False
    modem_resetting: bool = False
    # What the operator just asked for and no poll has confirmed: shown at
    # once, replaced by the next poll, dropped if the verb fails.
    # (key, value) pairs; see controls.service_pending.
    pending: controls.Pending = ()
    # The keys the action in flight added, so a failure can take back
    # exactly those.
    inflight: tuple[str, ...] = ()
    # Counts verb boundaries: one when a service or radio verb begins and one
    # when it ends. A poll records it when it starts, and only one that
    # started after the last verb ended may drop the pending requests
    # (controls.pending_fresh); an earlier one is a picture from before it.
    epoch: int = 0


@dataclass(frozen=True)
class MenuEntry:
    # info | toggle | forget | heading | time | note | mode | error | footer
    # | separator | quit | service-run | service-login | radio | uplink-mode
    # | uplink-duration | repair (the one-click Network Repair action)
    # | modem-reset (the Modem group's one button)
    kind: str
    text: str = ""
    enabled: bool = False
    checked: bool | None = None
    verb: str | None = None
    device: Device | None = None
    # For kind "mode": the engine's name for the mode this item sets.
    mode: str | None = None
    # For "service-run" and "service-login", the row; for "radio", the radio.
    # The verb is start|stop|enable|disable or on|off.
    service: ServiceRow | None = None
    radio: RadioRow | None = None
    # For "uplink-mode" and "repair", `verb` is auto|cell-first and `duration`
    # the one a Network Repair would use; for "uplink-duration", the duration
    # it sets. A "repair" entry's verb is what one click asks for.
    duration: str | None = None


def parse_state(stdout: str) -> tuple[Device, ...]:
    try:
        rows = json.loads(stdout)
    except ValueError as exc:
        raise StateError(str(exc)) from exc
    if not isinstance(rows, list):
        raise StateError("not a JSON array")
    out = []
    for row in rows:
        if not isinstance(row, dict):
            raise StateError("a row is not an object")
        name, address = row.get("name"), row.get("address")
        if not isinstance(name, str) or not isinstance(address, str):
            raise StateError("a row has no name or address")
        summary = row.get("summary")
        out.append(
            Device(
                name=name,
                address=address,
                summary=summary if isinstance(summary, str) else "",
                parked=bool(row.get("parked")),
                kept=bool(row.get("kept")),
                # main.qml tests `attached !== false`.
                attached=row.get("attached") is not False,
            )
        )
    return tuple(out)


def target(device: Device) -> str:
    """NAME@ADDRESS, always. Two receivers of one class share a catalog name
    and differ only by address, and the helper refuses a bare name then."""
    if not _NAME.fullmatch(device.name):
        raise ValueError(f"refusing device name {device.name!r}: not a catalog name")
    if not _ADDRESS.fullmatch(device.address):
        raise ValueError(f"refusing address {device.address!r}: not a USB bus address")
    return f"{device.name}@{device.address}"


def action_argv(verb: str, device: Device) -> tuple[str, list[str]]:
    if verb not in _VERBS:
        raise ValueError(f"refusing verb {verb!r}")
    return PKEXEC, [HELPER, verb, target(device)]


def poll_argv() -> tuple[str, list[str]]:
    # No pkexec: reading sysfs needs no privilege, only writing does.
    return HELPER, ["state"]


def time_poll_argv() -> tuple[str, list[str]]:
    return timelogic.time_poll_argv(HELPER)


def time_mode_argv(mode: str) -> tuple[str, list[str]]:
    """pkexec, the helper, ``time mode`` and one of the engine's four modes;
    any other string is refused before it reaches pkexec."""
    return timelogic.time_mode_argv(PKEXEC, HELPER, mode)


def services_poll_argv() -> tuple[str, list[str]]:
    return controls.services_poll_argv(HELPER)


def radios_poll_argv() -> tuple[str, list[str]]:
    return controls.radios_poll_argv(HELPER)


def uplink_poll_argv() -> tuple[str, list[str]]:
    return controls.uplink_poll_argv(HELPER)


def modem_poll_argv() -> tuple[str, list[str]]:
    return controls.modem_poll_argv(HELPER)


def modem_reset_argv() -> tuple[str, list[str]]:
    """pkexec, the helper, ``modem reset``: three fixed words, no argument."""
    return controls.modem_reset_argv(PKEXEC, HELPER)


def set_uplink_duration(state: TrayState, duration: str) -> TrayState:
    """The operator chose how long the next Network Repair lasts. Nothing runs."""
    if duration not in dict(controls.UPLINK_DURATIONS):
        raise ValueError(f"refusing uplink duration {duration!r}")
    return replace(state, uplink_duration=duration)


# The entries that run `uplink auto|cell-first`: the group's two modes and the
# one-click Network Repair action at the top of the menu.
_UPLINK_RUNS = ("uplink-mode", "repair")


def control_argv(entry: "MenuEntry") -> tuple[str, list[str]]:
    """The argv for a service, radio or uplink entry: the helper directly for
    a user-scope service, a radio and the uplink, pkexec for a system-scope
    service."""
    if entry.kind in _UPLINK_RUNS and entry.verb is not None and entry.duration is not None:
        return controls.uplink_argv(HELPER, entry.verb, entry.duration)
    if entry.service is not None and entry.verb is not None:
        return controls.service_argv(PKEXEC, HELPER, entry.service, entry.verb)
    if entry.radio is not None and entry.verb in ("on", "off"):
        return controls.radio_argv(HELPER, entry.radio, entry.verb == "on")
    raise ValueError("this entry has nothing to run")


def _drop(pending: controls.Pending, prefix: str) -> controls.Pending:
    return tuple(p for p in pending if not p[0].startswith(prefix))


def apply_services_poll(
    state: TrayState, result: ProcResult, epoch: int | None = None
) -> TrayState:
    """``epoch`` is ``state.epoch`` as it was when this poll started."""
    out = controls.poll_outcome(
        "services", result.started, result.crashed, result.code, result.stdout, result.stderr
    )
    return _apply_group(state, out, "service:", epoch)


def apply_radios_poll(
    state: TrayState, result: ProcResult, epoch: int | None = None
) -> TrayState:
    out = controls.poll_outcome(
        "radios", result.started, result.crashed, result.code, result.stdout, result.stderr
    )
    return _apply_group(state, out, "radio:", epoch)


def apply_uplink_poll(
    state: TrayState, result: ProcResult, epoch: int | None = None
) -> TrayState:
    out = controls.poll_outcome(
        "uplink", result.started, result.crashed, result.code, result.stdout, result.stderr
    )
    return _apply_group(state, out, "uplink:", epoch)


def _apply_group(
    state: TrayState, out: controls.GroupOutcome, prefix: str, epoch: int | None
) -> TrayState:
    kind = {"service:": "services", "radio:": "radios", "uplink:": "uplink"}[prefix]
    err = f"{kind}_error"
    unsupported = f"{kind}_unsupported"
    # A poll that was running before a verb began, or lands while one runs,
    # must not take the operator's request back off the screen; any poll
    # that started after the last verb ended is the truth, a failed one
    # included (the last rows the helper gave, not an intent nothing can
    # confirm).
    fresh = controls.pending_fresh(epoch, state.epoch, state.acting)
    pending = _drop(state.pending, prefix) if fresh else state.pending
    if out.keep:
        return replace(state, pending=pending, **{err: out.error})
    if out.doc is None and not out.unsupported:
        # No helper: the device poll says so, this group changes nothing.
        return replace(state, pending=pending, **{err: ""})
    return replace(
        state,
        pending=pending,
        **{kind: out.doc, unsupported: out.unsupported, err: out.error},
    )


def apply_modem_poll(state: TrayState, result: ProcResult) -> TrayState:
    """A modem poll. No pending requests and no epoch: the Modem group has no
    switch that shows an intent before the helper confirms it."""
    out = controls.poll_outcome(
        "modem", result.started, result.crashed, result.code, result.stdout, result.stderr
    )
    if out.keep:
        return replace(state, modem_error=out.error)
    # No helper, or one without the verb: the group is not shown.
    row = out.doc if isinstance(out.doc, ModemRow) else None
    return replace(state, modem=row, modem_error=out.error)


def begin_modem_reset(state: TrayState) -> TrayState:
    return replace(
        state,
        acting=True,
        modem_resetting=True,
        last_error="",
        action_error="",
        modem_message="",
        modem_message_is_error=False,
    )


def apply_modem_reset(state: TrayState, result: ProcResult, desktop: str = "") -> TrayState:
    """``pkexec HELPER modem reset`` finished. The outcome line is read by the
    shared rules (controls.modem_reset_message); a pkexec that did not start,
    crashed, or found no authentication agent is said like any other action."""
    state = replace(state, acting=False, modem_resetting=False)
    if not result.started:
        return replace(state, action_error="Could not run pkexec; is it installed?")
    if result.crashed:
        return replace(state, action_error="Action failed (pkexec stopped unexpectedly)")
    if result.code == 127 and "no authentication agent" in result.stderr.lower():
        return replace(state, action_error=no_agent_message(desktop))
    message, is_error = controls.modem_reset_message(result.code, result.stdout, result.stderr)
    return replace(state, modem_message=message, modem_message_is_error=is_error)


def begin_control(state: TrayState, entry: "MenuEntry") -> TrayState:
    """A service or radio switch was used: show what it asks for at once."""
    if entry.service is not None and entry.verb is not None:
        key, value = controls.service_pending(entry.verb, entry.service.name)
    elif entry.kind in _UPLINK_RUNS and entry.verb is not None:
        key, value = controls.uplink_pending(entry.verb)
    elif entry.radio is not None and entry.verb in ("on", "off"):
        key, value = controls.radio_pending(entry.radio.name, entry.verb == "on")
    else:
        raise ValueError("this entry has nothing to run")
    pending = tuple(p for p in state.pending if p[0] != key) + ((key, value),)
    return replace(
        state,
        acting=True,
        last_error="",
        action_error="",
        pending=pending,
        inflight=(key,),
        epoch=state.epoch + 1,
    )


def apply_control(
    state: TrayState, entry: "MenuEntry", result: ProcResult, desktop: str = ""
) -> TrayState:
    """A service or radio verb finished. Success keeps the intent on screen
    until the next poll confirms or contradicts it. Anything else takes it
    back: a dismissed pkexec prompt silently (nothing was written), a refusal
    with the helper's one line."""
    through_pkexec = entry.service is not None and controls.uses_pkexec(entry.service)
    if through_pkexec:
        new = apply_action(state, result, desktop)
    else:
        error = controls.direct_error(result.started, result.crashed, result.code, result.stderr)
        new = replace(state, acting=False, action_error=error or state.action_error)
    if not result.started or result.crashed or result.code != 0:
        new = replace(new, pending=tuple(p for p in new.pending if p[0] not in state.inflight))
    return replace(new, inflight=(), epoch=state.epoch + 1)


def apply_time_poll(state: TrayState, result: ProcResult) -> TrayState:
    out = timelogic.poll_outcome(
        result.started, result.crashed, result.code, result.stdout, result.stderr
    )
    if out.keep:
        return replace(state, time_error=out.error)
    return replace(
        state, time_state=out.state, time_unsupported=out.unsupported, time_error=out.error
    )


def _attached_parked(state: TrayState) -> int:
    return sum(1 for d in state.devices or () if d.attached and d.parked)


def apply_poll(state: TrayState, result: ProcResult) -> tuple[TrayState, str | None]:
    """The new state after a poll, and the kept-off notice text if this is
    the one poll per run that sends it."""
    # 127 from a direct run is "the binary is not there" (or the wrapper's
    # exec target is not). Unambiguous because the poll never goes through
    # pkexec, which overloads 127.
    if not result.started or (not result.crashed and result.code == 127):
        return replace(state, helper_missing=True, devices=None), None
    state = replace(state, helper_missing=False)
    if result.crashed or result.code != 0:
        err = result.stderr.strip() or "Could not read device state"
        return replace(state, last_error=err), None
    try:
        devices = parse_state(result.stdout.strip())
    except StateError:
        return replace(state, last_error="Could not parse the device list"), None
    state = replace(state, devices=devices, last_error="")
    # Checked once, on the first good poll after start (login), not on every
    # tick: a device kept later was switched off by an operator who watched.
    if state.kept_notice_sent:
        return state, None
    state = replace(state, kept_notice_sent=True)
    names = [d.label for d in devices if d.attached and d.parked and d.kept]
    return state, (", ".join(names) if names else None)


# The authentication agent each desktop usually runs, named only where
# `apt-cache policy` found the package (2026-09-28, Debian 13 and Ubuntu
# 24.04). xfce-polkit exists in neither; policykit-1-gnome only in Ubuntu
# 24.04, so Xfce is also offered mate-polkit, which both carry.
_AGENTS = {
    "LXQT": "lxqt-policykit",
    "XFCE": "policykit-1-gnome (Ubuntu) or mate-polkit",
    "LXDE": "lxpolkit",
    "MATE": "mate-polkit",
}
_ANY_AGENT = "lxpolkit or mate-polkit"


def no_agent_message(desktop: str) -> str:
    """One line for pkexec's "No authentication agent found". ``desktop``
    is XDG_CURRENT_DESKTOP, a colon-separated list."""
    package = _ANY_AGENT
    for name in desktop.split(":"):
        if name.strip().upper() in _AGENTS:
            package = _AGENTS[name.strip().upper()]
            break
    return (
        "No polkit authentication agent is running, so no password prompt "
        f"could appear. Install one ({package}) and log in again."
    )


def begin_action(state: TrayState) -> TrayState:
    return replace(state, acting=True, last_error="", action_error="")


def apply_action(state: TrayState, result: ProcResult, desktop: str = "") -> TrayState:
    """A park or wake finished. pkexec exits 126 when the prompt is dismissed
    and 127 when authorisation is refused; nothing was written in either
    case, so neither is an error.

    One 127 is reported: stderr saying no authentication agent was found,
    naming the desktop's usual agent. Plasma normally runs one, which is why
    the applet first treated every 127 as silent; a minimal Xfce or LXQt
    session may not, and there every click would do nothing and say
    nothing. It grants no privilege, it only says why nothing happened.
    main.qml now follows the same rule.

    Two smaller differences, both a consequence of running without a
    shell: a pkexec that cannot be started is an error here (the applet's
    shell exit 127 was silent), and a helper that exists but is not
    executable reads as not installed in the poll (the applet showed the
    shell's 126 stderr)."""
    state = replace(state, acting=False)
    if not result.started:
        return replace(state, action_error="Could not run pkexec; is it installed?")
    if result.crashed:
        return replace(state, action_error="Action failed (pkexec stopped unexpectedly)")
    if result.code == 127 and "no authentication agent" in result.stderr.lower():
        return replace(state, action_error=no_agent_message(desktop))
    if result.code not in (0, 126, 127):
        err = result.stderr.strip() or f"Action failed (exit {result.code})"
        return replace(state, action_error=err)
    return state


def _repair_row(state: TrayState) -> UplinkRow | None:
    """The uplink as drawn (a request just made counts at once), or None."""
    if state.uplink is None:
        return None
    return controls.effective_uplink(state.uplink, state.pending)


def icon_name(state: TrayState) -> str:
    if state.helper_missing:
        return ICON_MISSING
    row = _repair_row(state)
    if row is not None and controls.repair_active(row):
        return ICON_REPAIR
    return ICON_PARKED if _attached_parked(state) > 0 else ICON_AWAKE


def tooltip(state: TrayState, now: float | None = None) -> str:
    """``now`` is epoch seconds, for the Network Repair expiry; the wall clock
    if None."""
    if state.helper_missing:
        sub = "Hammunition's device helper is not installed"
    elif state.devices is None:
        sub = "Reading device state…"
    elif not state.devices:
        sub = "No parkable device is attached"
    else:
        n = _attached_parked(state)
        sub = f"{n} device parked" if n == 1 else f"{n} devices parked"
    rtc = "" if state.helper_missing else timelogic.rtc_note(state.time_state)
    row = None if state.helper_missing else _repair_row(state)
    repair = controls.repair_tooltip(row, time.time() if now is None else now) if row is not None else ""
    return f"{TITLE}\n{sub}" + (f"\n{rtc}" if rtc else "") + (f"\n{repair}" if repair else "")


def _device_entry(d: Device, acting: bool) -> MenuEntry:
    where = f"{d.label} ({d.address})"
    if not d.attached:
        # "wake" on an absent device clears its kept flag, which is what
        # drops it off the list.
        return MenuEntry(
            kind="forget",
            text=f"Forget {where} - kept off, not attached",
            enabled=not acting,
            verb="wake",
            device=d,
        )
    # The text follows `kept` first, as FullRepresentation.qml does; the
    # checkmark alone follows `parked`. A kept device that something woke
    # outside the helper is awake now and will be parked again at the next
    # plug-in or boot: D-056 shows intent and reality, never reconciles them.
    status = "kept off" if d.kept else ("parked" if d.parked else "awake")
    return MenuEntry(
        kind="toggle",
        text=f"{where} - {status}",
        enabled=not acting,
        # Checked means awake, like the applet's switch, and it is always
        # the state the helper reported: a dismissed prompt moves nothing.
        checked=not d.parked,
        verb="wake" if d.parked else "park",
        device=d,
    )


def _time_entries(state: TrayState) -> list[MenuEntry]:
    """The Time section: a heading, what the clock follows, any notes, and
    the engine's four modes. The menu has no opacity to grey with, so where
    the applet greys the section the reason is the note under it, and the
    modes are disabled only where `time mode` would refuse them."""
    t = state.time_state
    entries = [
        MenuEntry("separator"),
        MenuEntry("heading", "Time"),
        MenuEntry("time", timelogic.headline(t, state.time_unsupported)),
    ]
    entries += [MenuEntry("note", n) for n in timelogic.notes(t)]
    if state.time_unsupported or t is None:
        return entries
    choosable = timelogic.can_choose(t, state.time_unsupported) and not state.acting
    for mode in timelogic.MODES:
        entries.append(
            MenuEntry(
                kind="mode",
                text=timelogic.mode_label(mode),
                enabled=choosable,
                checked=t.mode == mode,
                verb="time-mode",
                mode=mode,
            )
        )
    return entries


def _group_line(text: str, kind: str = "info") -> MenuEntry:
    return MenuEntry(kind, text)


def _services_entries(state: TrayState) -> list[MenuEntry]:
    """The Services group: per service a running switch and a start-at-login
    switch, each showing what the operator last asked for until a poll
    confirms it."""
    entries = [MenuEntry("separator"), MenuEntry("heading", controls.GROUP_SERVICES)]
    if state.services_unsupported:
        return entries + [_group_line(controls.UPDATE)]
    if state.services is None:
        if not state.services_error:
            entries.append(_group_line(controls.READING_SERVICES))
    elif not state.services.rows:
        entries.append(_group_line(controls.NO_SERVICES))
    else:
        for row in controls.effective_services(state.services.rows, state.pending):
            detail = controls.service_detail(row)
            entries.append(
                MenuEntry(
                    kind="service-run",
                    text=f"{controls.service_label(row)} - {detail}" if detail else controls.service_label(row),
                    enabled=controls.run_enabled(row, state.acting),
                    checked=controls.run_checked(row),
                    verb=controls.run_verb(row),
                    service=row,
                )
            )
            entries.append(
                MenuEntry(
                    kind="service-login",
                    text=f"↳ {controls.LOGIN_LABEL}",
                    enabled=controls.login_enabled(row, state.acting),
                    checked=controls.login_checked(row),
                    verb=controls.login_verb(row),
                    service=row,
                )
            )
    if state.services_error:
        entries.append(MenuEntry("error", state.services_error))
    return entries


def _uplink_entries(state: TrayState, now: float) -> list[MenuEntry]:
    """The Uplink group: where the default routes are (and when Network Repair
    ends), the two modes, and how long the next Network Repair lasts."""
    entries = [MenuEntry("separator"), MenuEntry("heading", controls.GROUP_UPLINK)]
    if state.uplink_unsupported:
        return entries + [_group_line(controls.UPDATE)]
    if state.uplink is None:
        if not state.uplink_error:
            entries.append(_group_line(controls.READING_UPLINK))
    else:
        row = controls.effective_uplink(state.uplink, state.pending)
        entries.append(_group_line(controls.uplink_indicator(row, now)))
        if row.present:
            for mode in controls.UPLINK_MODES:
                entries.append(
                    MenuEntry(
                        kind="uplink-mode",
                        text=controls.uplink_mode_label(mode),
                        enabled=controls.uplink_enabled(row, state.acting),
                        checked=controls.uplink_checked(row, mode),
                        verb=mode,
                        duration=state.uplink_duration,
                    )
                )
            entries.append(MenuEntry("note", controls.UPLINK_DURATION_HEADING))
            for value, label in controls.UPLINK_DURATIONS:
                entries.append(
                    MenuEntry(
                        kind="uplink-duration",
                        text=label,
                        enabled=controls.uplink_duration_enabled(row, state.acting),
                        checked=state.uplink_duration == value,
                        duration=value,
                    )
                )
    if state.uplink_error:
        entries.append(MenuEntry("error", state.uplink_error))
    return entries


def _modem_entries(state: TrayState) -> list[MenuEntry]:
    """The Modem group: shown when the modem is there or should be, with its one
    button, and what the last reset said (which stays after the group goes)."""
    entries: list[MenuEntry] = []
    row = state.modem
    if controls.modem_visible(row) and row is not None:
        words = controls.MODEM_STRINGS
        entries += [
            MenuEntry("separator"),
            MenuEntry("heading", words["group_modem"]),
            _group_line(controls.modem_label(row)),
            MenuEntry(
                "modem-reset",
                words["modem_resetting"] if state.modem_resetting else words["modem_reset"],
                enabled=controls.modem_reset_enabled(row, state.acting),
            ),
        ]
    if state.modem_message:
        entries.append(
            MenuEntry("error" if state.modem_message_is_error else "info", state.modem_message)
        )
    if state.modem_error:
        entries.append(MenuEntry("error", state.modem_error))
    return entries


def _radios_entries(state: TrayState) -> list[MenuEntry]:
    entries = [MenuEntry("separator"), MenuEntry("heading", controls.GROUP_RADIOS)]
    if state.radios_unsupported:
        return entries + [_group_line(controls.UPDATE)]
    if state.radios is None:
        if not state.radios_error:
            entries.append(_group_line(controls.READING_RADIOS))
    elif not state.radios:
        entries.append(_group_line(controls.NO_RADIOS))
    else:
        for row in controls.effective_radios(state.radios, state.pending):
            detail = controls.radio_detail(row)
            label = controls.radio_label(row)
            entries.append(
                MenuEntry(
                    kind="radio",
                    text=f"{label} - {detail}" if detail else label,
                    enabled=controls.radio_enabled(row, state.acting),
                    checked=row.enabled,
                    verb=controls.radio_verb(row),
                    radio=row,
                )
            )
    if state.radios_error:
        entries.append(MenuEntry("error", state.radios_error))
    return entries


def _repair_entry(state: TrayState) -> MenuEntry:
    """Network Repair, the one-click action: a checkable item that is checked
    while it is on. Its verb is what a click asks for (off when it is on); it
    is there but disabled while the uplink is unread or unavailable."""
    row = _repair_row(state)
    if row is None or not row.present:
        return MenuEntry("repair", controls.REPAIR_LABEL, enabled=False, checked=False)
    return MenuEntry(
        kind="repair",
        text=controls.REPAIR_LABEL,
        enabled=controls.repair_enabled(row, state.acting),
        checked=controls.repair_active(row),
        verb=controls.repair_next_mode(row),
        duration=state.uplink_duration,
    )


def menu_model(state: TrayState, now: float | None = None) -> list[MenuEntry]:
    """``now`` is epoch seconds, for the Uplink expiry; the wall clock if None."""
    entries: list[MenuEntry] = []
    if not state.helper_missing:
        # First, before any heading: the one thing to reach for when the
        # network is down. Plain, one click.
        entries += [_repair_entry(state), MenuEntry("separator")]
    entries += [
        MenuEntry("heading", controls.HEADING),
        MenuEntry("heading", controls.GROUP_DEVICES),
    ]
    if state.helper_missing:
        entries += [
            MenuEntry("info", "Device control is not installed"),
            MenuEntry(
                "info",
                "Run `hammunition hardware apply` to install the helper "
                "and the polkit action that authorises it.",
            ),
        ]
    elif state.devices is None:
        entries.append(MenuEntry("info", "Reading device state…"))
    elif not state.devices:
        entries += [
            MenuEntry("info", "No parkable device is attached"),
            MenuEntry(
                "info",
                "A device is parkable when its catalog entry carries a "
                "power_control block and it is plugged in now.",
            ),
        ]
    else:
        entries += [_device_entry(d, state.acting) for d in state.devices]
    if state.last_error:
        entries.append(MenuEntry("error", state.last_error))
    if not state.helper_missing:
        entries += [MenuEntry("separator"), MenuEntry("footer", FOOTER)]
        # After the footer, which is about the devices above it.
        entries += _services_entries(state)
        entries += _radios_entries(state)
        entries += _uplink_entries(state, time.time() if now is None else now)
        entries += _modem_entries(state)
        entries += _time_entries(state)
    # The action's error last: it may be a park, a wake or a time mode.
    for error in (state.time_error, state.action_error):
        if error:
            entries.append(MenuEntry("error", error))
    entries += [MenuEntry("separator"), MenuEntry("quit", "Quit", enabled=True)]
    return entries
