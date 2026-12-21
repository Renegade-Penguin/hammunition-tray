# Hammunition Devices - tray for desktops other than Plasma
# Copyright (C) 2026 ChiefGyk3D
# SPDX-License-Identifier: GPL-3.0-or-later
"""The Qt half: a QSystemTrayIcon, a menu, and QProcess.

Every decision is made in logic.py; this file only turns state into widgets
and argv lists into processes. Nothing is ever run through a shell: QProcess
is given a program and a list, and the helper's output is only ever parsed
as JSON, never passed on to anything that runs.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from PyQt6.QtCore import QLockFile, QObject, QProcess, QStandardPaths, QTimer
from PyQt6.QtGui import QAction, QCursor, QIcon
from PyQt6.QtWidgets import QApplication, QMenu, QMessageBox, QStyle, QSystemTrayIcon

from . import controls, logic, timelogic
from .logic import MenuEntry, ProcResult, TrayState

# A poll that has not answered in this long is killed and reported as a
# failed read, rather than blocking every later poll behind it. pkexec gets
# no timeout: the operator may still be typing a password.
POLL_TIMEOUT_MS = 30_000

# From a checkout, where the icons are not installed into the theme.
_CHECKOUT_ICONS = Path(__file__).resolve().parents[2] / "plasmoid/package/contents/icons"
_CHECKOUT_FILES = {
    logic.ICON_AWAKE: "hammunition-devices-awake.svg",
    logic.ICON_PARKED: "hammunition-devices-parked.svg",
    logic.ICON_REPAIR: "hammunition-devices-repair.svg",
}

Done = Callable[[ProcResult], None]


class QtRunner:
    """Runs a program with an argument list and reports once when it ends."""

    def __init__(self, parent: QObject | None = None) -> None:
        self._parent = parent
        self._live: set[QProcess] = set()

    def run(self, program: str, args: list[str], done: Done, timeout_ms: int | None = None) -> None:
        proc = QProcess(self._parent)
        proc.setProgram(program)
        proc.setArguments(list(args))
        fired = False

        def finish(result: ProcResult) -> None:
            nonlocal fired
            if fired:
                return
            fired = True
            self._live.discard(proc)
            proc.deleteLater()
            done(result)

        def finished(code: int, status: QProcess.ExitStatus) -> None:
            out = bytes(proc.readAllStandardOutput().data()).decode(errors="replace")
            err = bytes(proc.readAllStandardError().data()).decode(errors="replace")
            crashed = status == QProcess.ExitStatus.CrashExit
            finish(ProcResult(started=True, crashed=crashed, code=code, stdout=out, stderr=err))

        def errored(error: QProcess.ProcessError) -> None:
            # Every other error is followed by finished(); this one is not.
            if error == QProcess.ProcessError.FailedToStart:
                finish(ProcResult(started=False))

        proc.finished.connect(finished)
        proc.errorOccurred.connect(errored)
        if timeout_ms is not None:
            timer = QTimer(proc)
            timer.setSingleShot(True)
            timer.timeout.connect(proc.kill)
            timer.start(timeout_ms)
        self._live.add(proc)
        proc.start()


# A helper refusal can list every attached device; one menu line of that
# length is wider than the screen. The whole text goes in the tooltip.
MENU_TEXT_MAX = 120


def _menu_text(text: str) -> str:
    # QAction treats & as a mnemonic marker and a tab as the shortcut column;
    # a device summary or an error from stderr is text, not markup. Elided
    # before escaping, so a && is never cut in half.
    flat = " ".join(text.split())
    if len(flat) > MENU_TEXT_MAX:
        flat = flat[: MENU_TEXT_MAX - 1] + "…"
    return flat.replace("&", "&&")


class Tray(QObject):
    def __init__(
        self, runner: QtRunner | None = None, confirm: Callable[[str], bool] | None = None
    ) -> None:
        super().__init__()
        self.runner = runner or QtRunner(self)
        # Asked before Network Repair, which uses mobile data. A test passes its
        # own, so no dialog is ever opened under test.
        self.confirm: Callable[[str], bool] = confirm or self._ask_confirm
        self.state = TrayState()
        self._polling = False
        self._repoll = False
        # The time poll has its own guard: a slow ntpq must not hold up the
        # device list, nor the other way round.
        self._time_polling = False
        # Likewise one guard each for the Services and Radios groups.
        self._services_polling = False
        self._radios_polling = False
        self._uplink_polling = False
        self._modem_polling = False
        self._modem_repoll_pending = False
        self._model: list[MenuEntry] | None = None

        self.menu = QMenu()
        self.menu.setToolTipsVisible(True)
        self.icon = QSystemTrayIcon()
        self.icon.setContextMenu(self.menu)
        self.icon.activated.connect(self._activated)
        self.menu.aboutToShow.connect(self.refresh)

        self.timer = QTimer(self)
        self.timer.setInterval(logic.POLL_MS)
        self.timer.timeout.connect(self.refresh)
        self._render()

    def start(self) -> None:
        self.icon.show()
        self.timer.start()
        self.refresh()

    def close(self) -> None:
        self.timer.stop()
        self.icon.hide()

    # -- polling ---------------------------------------------------------

    def refresh(self) -> None:
        # All six documents on every tick, each with its own guard.
        self._refresh_time()
        self._refresh_devices()
        self._refresh_services()
        self._refresh_radios()
        self._refresh_uplink()
        self._refresh_modem()

    def _refresh_services(self) -> None:
        if self._services_polling:
            return
        self._services_polling = True
        program, args = logic.services_poll_argv()
        started = self.state.epoch
        self.runner.run(
            program,
            args,
            lambda result: self._services_polled(result, started),
            timeout_ms=POLL_TIMEOUT_MS,
        )

    def _services_polled(self, result: ProcResult, started: int) -> None:
        self._services_polling = False
        self.state = logic.apply_services_poll(self.state, result, started)
        self._render()
        if started != self.state.epoch:
            # It began before a verb ended: ask again, so the confirmation
            # does not wait for the next tick.
            self._refresh_services()

    def _refresh_radios(self) -> None:
        if self._radios_polling:
            return
        self._radios_polling = True
        program, args = logic.radios_poll_argv()
        started = self.state.epoch
        self.runner.run(
            program,
            args,
            lambda result: self._radios_polled(result, started),
            timeout_ms=POLL_TIMEOUT_MS,
        )

    def _radios_polled(self, result: ProcResult, started: int) -> None:
        self._radios_polling = False
        self.state = logic.apply_radios_poll(self.state, result, started)
        self._render()
        if started != self.state.epoch:
            self._refresh_radios()

    def _refresh_uplink(self) -> None:
        if self._uplink_polling:
            return
        self._uplink_polling = True
        program, args = logic.uplink_poll_argv()
        started = self.state.epoch
        self.runner.run(
            program,
            args,
            lambda result: self._uplink_polled(result, started),
            timeout_ms=POLL_TIMEOUT_MS,
        )

    def _uplink_polled(self, result: ProcResult, started: int) -> None:
        self._uplink_polling = False
        self.state = logic.apply_uplink_poll(self.state, result, started)
        self._render()
        if started != self.state.epoch:
            self._refresh_uplink()

    def _refresh_modem(self) -> None:
        if self._modem_polling:
            self._modem_repoll_pending = True
            return
        self._modem_polling = True
        program, args = logic.modem_poll_argv()
        self.runner.run(program, args, self._modem_polled, timeout_ms=POLL_TIMEOUT_MS)

    def _modem_polled(self, result: ProcResult) -> None:
        try:
            self.state = logic.apply_modem_poll(self.state, result)
            self._render()
        finally:
            self._modem_polling = False
            if self._modem_repoll_pending:
                self._modem_repoll_pending = False
                self._refresh_modem()

    def _refresh_devices(self) -> None:
        if self._polling:
            self._repoll = True
            return
        self._polling = True
        program, args = logic.poll_argv()
        self.runner.run(program, args, self._polled, timeout_ms=POLL_TIMEOUT_MS)

    def _refresh_time(self) -> None:
        # Skipped, not queued, while one is running: the next tick asks again.
        if self._time_polling:
            return
        self._time_polling = True
        program, args = logic.time_poll_argv()
        self.runner.run(program, args, self._time_polled, timeout_ms=POLL_TIMEOUT_MS)

    def _time_polled(self, result: ProcResult) -> None:
        self._time_polling = False
        self.state = logic.apply_time_poll(self.state, result)
        self._render()

    def _polled(self, result: ProcResult) -> None:
        self._polling = False
        self.state, notice = logic.apply_poll(self.state, result)
        if notice:
            self.icon.showMessage("Kept off", notice, self._qicon(logic.ICON_PARKED), 10_000)
        self._render()
        if self._repoll:
            self._repoll = False
            self.refresh()

    # -- actions ---------------------------------------------------------

    def act_control(self, entry: MenuEntry) -> None:
        """A service or radio switch. The intent shows at once; the next
        poll confirms it, and a failed verb takes it back."""
        if self.state.acting or entry.verb is None:
            return
        try:
            program, args = logic.control_argv(entry)
        except ValueError as exc:
            self.state = replace(self.state, action_error=str(exc))
            self._render(force=True)
            return
        self.state = logic.begin_control(self.state, entry)
        self._render(force=True)
        self.runner.run(program, args, lambda result, e=entry: self._controlled(e, result))

    def _controlled(self, entry: MenuEntry, result: ProcResult) -> None:
        desktop = os.environ.get("XDG_CURRENT_DESKTOP", "")
        self.state = logic.apply_control(self.state, entry, result, desktop)
        self._render(force=True)
        self.refresh()

    def _ask_confirm(self, text: str, yes_label: str = controls.UPLINK_CONFIRM_YES) -> bool:
        """The default confirmation: a question box whose default and escape
        button is Cancel, so a stray Enter never confirms a disruptive change."""
        box = QMessageBox(QMessageBox.Icon.Question, logic.TITLE, text)
        yes = box.addButton(yes_label, QMessageBox.ButtonRole.AcceptRole)
        no = box.addButton(controls.UPLINK_CONFIRM_NO, QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(no)
        box.setEscapeButton(no)
        box.exec()
        return box.clickedButton() is yes

    def _confirm(self, text: str, yes_label: str) -> bool:
        if self.confirm == self._ask_confirm:
            return self._ask_confirm(text, yes_label=yes_label)
        return self.confirm(text)

    def act_uplink(self, entry: MenuEntry) -> None:
        if entry.kind == "uplink-duration":
            # Only the choice for the next Network Repair: nothing runs.
            if entry.duration is not None and not self.state.acting:
                self.state = logic.set_uplink_duration(self.state, entry.duration)
            self._render(force=True)
            return
        if self.state.acting or entry.verb is None or entry.duration is None:
            return
        if entry.checked and entry.kind != "repair":
            # Already the mode: the item unchecked itself on the click. (The
            # Network Repair item is a toggle: checked means a click turns it off.)
            self._render(force=True)
            return
        if controls.uplink_needs_confirm(entry.verb) and not self._confirm(
            controls.uplink_confirm_text(entry.duration),
            controls.UPLINK_CONFIRM_YES,
        ):
            self._render(force=True)
            return
        self.act_control(entry)

    def act_modem_reset(self) -> None:
        """Reset modem: the one fixed `pkexec HELPER modem reset`. Nothing from
        the menu entry reaches the command."""
        if self.state.acting or not controls.modem_reset_enabled(self.state.modem, self.state.acting):
            return
        program, args = logic.modem_reset_argv()
        self.state = logic.begin_modem_reset(self.state)
        self._render(force=True)
        self.runner.run(program, args, self._modem_reset_done)

    def _modem_reset_done(self, result: ProcResult) -> None:
        desktop = os.environ.get("XDG_CURRENT_DESKTOP", "")
        self.state = logic.apply_modem_reset(self.state, result, desktop)
        self._render(force=True)
        self.refresh()

    def act(self, entry: MenuEntry) -> None:
        if entry.kind == "modem-reset":
            self.act_modem_reset()
            return
        if entry.kind in ("uplink-mode", "uplink-duration", "repair"):
            self.act_uplink(entry)
            return
        if entry.kind in ("service-run", "service-login", "radio"):
            self.act_control(entry)
            return
        if self.state.acting or entry.verb is None:
            return
        if entry.kind == "mode" and entry.checked:
            # Already the mode: a checkable item unchecked itself on the
            # click, so put it back and ask for nothing.
            self._render(force=True)
            return
        try:
            if entry.verb == "time-mode" and entry.mode is not None:
                program, args = logic.time_mode_argv(entry.mode)
            elif entry.device is not None:
                program, args = logic.action_argv(entry.verb, entry.device)
            else:
                return
        except ValueError as exc:
            self.state = replace(self.state, action_error=str(exc))
            self._render(force=True)
            return
        if (
            entry.device is not None
            and entry.verb == "park"
            and timelogic.gps_park_needs_confirm(entry.device.name, self.state.time_state)
            and not self._confirm(
                timelogic.gps_park_confirm_text(self.state.time_state),
                timelogic.GPS_PARK_CONFIRM_YES,
            )
        ):
            self._render(force=True)
            return
        self.state = logic.begin_action(self.state)
        self._render()
        self.runner.run(program, args, self._acted)

    def _acted(self, result: ProcResult) -> None:
        desktop = os.environ.get("XDG_CURRENT_DESKTOP", "")
        self.state = logic.apply_action(self.state, result, desktop)
        # Forced: a dismissed prompt leaves the model as it was before the
        # click, but the checkable item toggled itself when clicked.
        self._render(force=True)
        self.refresh()

    # -- drawing ---------------------------------------------------------

    def _qicon(self, name: str) -> QIcon:
        icon = QIcon.fromTheme(name)
        if icon.isNull() and name in _CHECKOUT_FILES:
            icon = QIcon(str(_CHECKOUT_ICONS / _CHECKOUT_FILES[name]))
        if icon.isNull():
            style = QApplication.style()
            if style is not None:
                icon = style.standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning)
        return icon

    def _render(self, force: bool = False) -> None:
        self.icon.setIcon(self._qicon(logic.icon_name(self.state)))
        self.icon.setToolTip(logic.tooltip(self.state))
        model = logic.menu_model(self.state)
        # Rebuilt only when something changed, so a menu the operator has
        # open is not torn down under the pointer every five seconds.
        if not force and model == self._model:
            return
        self._model = model
        self.menu.clear()
        for entry in model:
            if entry.kind == "separator":
                self.menu.addSeparator()
                continue
            if entry.kind == "heading":
                self.menu.addSection(entry.text)
                continue
            action = QAction(_menu_text(entry.text), self.menu)
            action.setToolTip(entry.text)
            action.setEnabled(entry.enabled)
            if entry.kind in (
                "toggle", "mode", "service-run", "service-login", "radio", "uplink-mode", "uplink-duration",
                "repair",
            ):
                action.setCheckable(True)
                action.setChecked(bool(entry.checked))
            if entry.kind in (
                "toggle", "forget", "mode", "service-run", "service-login", "radio", "uplink-mode",
                "uplink-duration", "repair", "modem-reset",
            ):
                action.triggered.connect(lambda _=False, e=entry: self.act(e))
            elif entry.kind == "quit":
                action.triggered.connect(QApplication.quit)
            self.menu.addAction(action)

    def _activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        # Left click opens the same menu; a tray with only a right-click
        # menu hides the only thing it does.
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.menu.popup(QCursor.pos())


def _wait_for_tray(seconds: int) -> bool:
    """At login the panel may not be up yet. Wait for it, bounded."""
    deadline = time.monotonic() + seconds
    while not QSystemTrayIcon.isSystemTrayAvailable():
        if time.monotonic() >= deadline:
            return False
        QApplication.processEvents()
        time.sleep(0.5)
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="hammunition-tray-qt",
        description="Park and wake Hammunition's parkable radio devices from the system tray.",
    )
    parser.add_argument(
        "--wait",
        type=int,
        default=0,
        metavar="SECONDS",
        help="wait up to SECONDS for a system tray to appear (used at login)",
    )
    args = parser.parse_args(argv)

    app = QApplication(sys.argv[:1])
    app.setApplicationName("hammunition-tray-qt")
    app.setDesktopFileName("hammunition-tray-qt")
    app.setQuitOnLastWindowClosed(False)

    if not _wait_for_tray(max(0, args.wait)):
        print(
            "hammunition-tray-qt: no system tray on this desktop "
            "(GNOME needs the AppIndicator extension); exiting",
            file=sys.stderr,
        )
        return 0

    runtime = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.RuntimeLocation)
    lock = QLockFile(f"{runtime}/hammunition-tray-qt.lock") if runtime else None
    if lock is not None and not lock.tryLock(0):
        print("hammunition-tray-qt: already running in this session", file=sys.stderr)
        return 0

    tray = Tray()
    tray.start()
    return app.exec()
