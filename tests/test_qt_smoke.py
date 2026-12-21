"""The Qt glue, under QT_QPA_PLATFORM=offscreen.

Skips with the reason when PyQt6 is not importable, unless
HAMMUNITION_REQUIRE_PYQT6=1 is set -- which CI sets in the job that
installs python3-pyqt6, so a broken import there is a failure rather than a
quiet skip that passes forever.
"""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
QT = ROOT / "qt"
sys.path.insert(0, str(QT))
os.environ["QT_QPA_PLATFORM"] = "offscreen"

try:
    from PyQt6.QtWidgets import QApplication

    PYQT6 = None
except ImportError as exc:  # pragma: no cover - depends on the machine
    PYQT6 = f"PyQt6 is not importable ({exc}); install python3-pyqt6 to run this"

if PYQT6 and os.environ.get("HAMMUNITION_REQUIRE_PYQT6") == "1":
    raise RuntimeError(PYQT6)

HELPER = "/usr/local/libexec/hammunition-devctl"
PKEXEC = "/usr/bin/pkexec"

sys.path.insert(0, str(Path(__file__).resolve().parent))
from controls_fixtures import MODEMS, RADIOS, RADIOS_POLLS, SERVICES, SERVICES_POLLS, UPLINK_POLLS, UPLINKS  # noqa: E402
from time_fixtures import POLLS, STATES  # noqa: E402
from dataclasses import replace  # noqa: E402

from hammunition_tray_qt.logic import ProcResult  # noqa: E402


def _time_ok(row=None):
    from hammunition_tray_qt.logic import ProcResult

    return ProcResult(started=True, stdout=json.dumps(row or STATES["follows-gps"]))


TIME_OK = _time_ok()


def _doc_ok(doc):
    from hammunition_tray_qt.logic import ProcResult

    return ProcResult(started=True, stdout=json.dumps(doc))


def _poll(triple):
    from hammunition_tray_qt.logic import ProcResult

    code, out, err = triple
    return ProcResult(started=True, code=code, stdout=out, stderr=err)


def row(**kw):
    r = {
        "name": "gnss-ublox",
        "summary": "u-blox GNSS receiver",
        "address": "1-4",
        "parked": False,
        "kept": False,
        "attached": True,
    }
    r.update(kw)
    return r


class FakeRunner:
    """Answers synchronously from a queue, and records every argv."""

    def __init__(self):
        self.calls = []
        self.answers = {}

    def run(self, program, args, done, timeout_ms=None):
        from hammunition_tray_qt.logic import ProcResult

        self.calls.append((program, list(args)))
        # "state", "time state", "services state" and "radio state" for the
        # polls; "park", "wake" and "time mode MODE" for what goes through
        # pkexec; "services VERB NAME" through pkexec for a system-scope
        # service and straight to the helper for a user-scope one; and
        # "radio on|off NAME", always direct.
        if program == HELPER:
            key = " ".join(args)
        elif args == [HELPER + "-modem"]:
            key = "modem reset"
        else:
            key = args[1] if args[1] in ("park", "wake") else " ".join(args[1:])
        defaults = {
            "time state": TIME_OK,
            "services state": _doc_ok(SERVICES["empty"]),
            "radio state": _doc_ok(RADIOS["empty"]),
            "uplink state": _doc_ok(UPLINKS["auto-wifi"]),
            "modem state": _doc_ok(MODEMS["absent"]),
        }
        default = defaults.get(key, ProcResult(started=True, stdout="[]"))
        done(self.answers.get(key, default))


@unittest.skipIf(PYQT6, PYQT6 or "")
class Smoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def make(self, rows):
        from hammunition_tray_qt.logic import ProcResult
        from hammunition_tray_qt.tray import Tray

        runner = FakeRunner()
        runner.answers["state"] = ProcResult(started=True, stdout=json.dumps(rows))
        tray = Tray(runner=runner)
        notices = []
        tray.icon.showMessage = lambda *a: notices.append(a)
        tray.notices = notices
        self.addCleanup(tray.close)
        return tray, runner

    def texts(self, tray):
        return [a.text() for a in tray.menu.actions() if not a.isSeparator()]

    def action(self, tray, prefix):
        [a] = [a for a in tray.menu.actions() if a.text().startswith(prefix)]
        return a

    def test_it_polls_and_builds_the_menu(self):
        tray, runner = self.make([row(), row(address="1-5", parked=True, kept=True)])
        tray.refresh()
        self.assertEqual(runner.calls[:2], [(HELPER, ["time", "state"]), (HELPER, ["state"])])
        texts = self.texts(tray)
        self.assertIn("u-blox GNSS receiver (1-4) — awake", texts)
        self.assertIn("u-blox GNSS receiver (1-5) — kept off", texts)
        self.assertIn("Quit", texts)
        self.assertTrue(self.action(tray, "u-blox GNSS receiver (1-4)").isChecked())
        self.assertFalse(self.action(tray, "u-blox GNSS receiver (1-5)").isChecked())
        self.assertIn("1 device parked", tray.icon.toolTip())
        self.assertFalse(tray.icon.icon().isNull())

    def test_one_tick_asks_for_all_six_documents_with_no_pkexec(self):
        tray, runner = self.make([row()])
        tray.refresh()
        self.assertEqual(
            runner.calls,
            [
                (HELPER, ["time", "state"]),
                (HELPER, ["state"]),
                (HELPER, ["services", "state"]),
                (HELPER, ["radio", "state"]),
                (HELPER, ["uplink", "state"]),
                (HELPER, ["modem", "state"]),
            ],
        )

    def test_the_kept_notice_once(self):
        tray, _ = self.make([row(parked=True, kept=True)])
        tray.refresh()
        tray.refresh()
        self.assertEqual(len(tray.notices), 1)
        self.assertEqual(tray.notices[0][:2], ("Kept off", "u-blox GNSS receiver"))

    def test_a_toggle_runs_pkexec_with_exactly_three_arguments_then_repolls(self):
        tray, runner = self.make([row()])
        tray.refresh()
        del runner.calls[:]
        self.action(tray, "u-blox GNSS receiver (1-4)").trigger()
        self.assertEqual(runner.calls[0], (PKEXEC, [HELPER, "park", "gnss-ublox@1-4"]))
        self.assertIn((HELPER, ["state"]), runner.calls[1:])

    def test_a_dismissed_prompt_leaves_the_item_showing_the_truth(self):
        from hammunition_tray_qt.logic import ProcResult

        tray, runner = self.make([row()])
        runner.answers["park"] = ProcResult(started=True, code=126)
        tray.refresh()
        self.action(tray, "u-blox GNSS receiver (1-4)").trigger()
        self.assertTrue(self.action(tray, "u-blox GNSS receiver (1-4)").isChecked())
        self.assertEqual(tray.state.action_error, "")

    def test_no_polkit_agent_is_shown(self):
        from hammunition_tray_qt.logic import ProcResult

        tray, runner = self.make([row()])
        runner.answers["park"] = ProcResult(
            started=True,
            code=127,
            stderr="Error executing command as another user: No authentication agent found.\n",
        )
        tray.refresh()
        self.action(tray, "u-blox GNSS receiver (1-4)").trigger()
        self.assertIn("No polkit authentication agent is running", tray.state.action_error)

    def test_forget_is_wake(self):
        tray, runner = self.make([row(summary="", parked=None, kept=True, attached=False)])
        tray.refresh()
        del runner.calls[:]
        self.action(tray, "Forget gnss-ublox").trigger()
        self.assertEqual(runner.calls[0], (PKEXEC, [HELPER, "wake", "gnss-ublox@1-4"]))

    def test_a_name_that_is_not_a_catalog_name_never_reaches_pkexec(self):
        tray, runner = self.make([row(name="x; reboot")])
        tray.refresh()
        self.action(tray, "u-blox GNSS receiver").trigger()
        self.assertEqual([c for c in runner.calls if c[0] != HELPER], [])
        self.assertTrue(any("refusing device name" in t for t in self.texts(tray)))

    def test_an_ampersand_in_a_summary_is_not_a_mnemonic(self):
        tray, _ = self.make([row(summary="R&D receiver")])
        tray.refresh()
        self.assertIn("R&&D receiver (1-4) — awake", self.texts(tray))

    def test_a_long_error_is_elided_in_the_menu_and_whole_in_its_tooltip(self):
        from hammunition_tray_qt.logic import ProcResult

        long = "error: refusing; attached: " + ", ".join(f"gnss-{i}@1-{i}" for i in range(60))
        tray, runner = self.make([row()])
        runner.answers["park"] = ProcResult(started=True, code=2, stderr=long)
        tray.refresh()
        self.action(tray, "u-blox GNSS receiver (1-4)").trigger()
        [a] = [a for a in tray.menu.actions() if a.text().startswith("error: refusing")]
        self.assertLessEqual(len(a.text()), 121)
        self.assertTrue(a.text().endswith("…"))
        self.assertEqual(a.toolTip(), long)
        self.assertTrue(tray.menu.toolTipsVisible())

    # -- the Time section (Hammunition D-058) -----------------------------

    def modes(self, tray):
        labels = ("Automatic (the default)", "Prefer the GPS", "Network only", "GPS only")
        return [a for a in tray.menu.actions() if a.text() in labels]

    def test_the_time_section_is_a_heading_a_sentence_and_four_modes(self):
        tray, runner = self.make([row()])
        tray.refresh()
        self.assertIn((HELPER, ["time", "state"]), runner.calls)
        sections = [a.text() for a in tray.menu.actions() if a.isSeparator() and a.text()]
        self.assertEqual(sections, ["Controls", "Devices", "Services", "Radios", "Uplink", "Time"])
        self.assertIn("The clock follows the GPS (offset +3.3 ms)", self.texts(tray))
        modes = self.modes(tray)
        self.assertEqual(len(modes), 4)
        self.assertEqual([a.isChecked() for a in modes], [True, False, False, False])
        self.assertTrue(all(a.isEnabled() and a.isCheckable() for a in modes))

    def test_a_mode_runs_pkexec_helper_time_mode_then_repolls(self):
        tray, runner = self.make([row()])
        tray.refresh()
        del runner.calls[:]
        self.action(tray, "GPS only").trigger()
        self.assertEqual(runner.calls[0], (PKEXEC, [HELPER, "time", "mode", "gps-only"]))
        self.assertIn((HELPER, ["time", "state"]), runner.calls[1:])
        self.assertIn((HELPER, ["state"]), runner.calls[1:])

    def test_the_current_mode_asks_for_nothing(self):
        tray, runner = self.make([row()])
        tray.refresh()
        del runner.calls[:]
        self.action(tray, "Automatic (the default)").trigger()
        self.assertEqual(runner.calls, [])
        self.assertTrue(self.action(tray, "Automatic (the default)").isChecked())

    def test_a_dismissed_mode_prompt_leaves_the_reported_mode_checked(self):
        from hammunition_tray_qt.logic import ProcResult

        tray, runner = self.make([row()])
        runner.answers["time mode gps-only"] = ProcResult(started=True, code=126)
        tray.refresh()
        self.action(tray, "GPS only").trigger()
        self.assertFalse(self.action(tray, "GPS only").isChecked())
        self.assertTrue(self.action(tray, "Automatic (the default)").isChecked())
        self.assertEqual(tray.state.action_error, "")

    def test_an_unverified_mode_change_is_shown(self):
        from hammunition_tray_qt.logic import ProcResult

        tray, runner = self.make([row()])
        runner.answers["time mode gps-only"] = ProcResult(
            started=True, code=1, stderr="unverified: ntpsec did not restart\n"
        )
        tray.refresh()
        self.action(tray, "GPS only").trigger()
        self.assertIn("unverified: ntpsec did not restart", self.texts(tray))

    def test_an_old_engine_says_update_once_and_no_error(self):
        from hammunition_tray_qt.logic import ProcResult

        tray, runner = self.make([row()])
        code, out, err = POLLS["old-engine"]
        runner.answers["time state"] = ProcResult(started=True, code=code, stdout=out, stderr=err)
        for _ in range(3):
            tray.refresh()
        texts = self.texts(tray)
        self.assertEqual(sum("Update Hammunition" in t for t in texts), 1)
        self.assertEqual(self.modes(tray), [])
        self.assertFalse(any("invalid choice" in t for t in texts))

    def test_no_ntpsec_disables_the_modes(self):
        tray, runner = self.make([row()])
        runner.answers["time state"] = _time_ok(STATES["ntpsec-removed-conffile-left"])
        tray.refresh()
        self.assertTrue(all(not a.isEnabled() for a in self.modes(tray)))
        self.assertIn("GPS time unavailable: ntpsec is not this machine's time daemon", self.texts(tray))

    def test_no_rtc_is_in_the_tooltip(self):
        tray, runner = self.make([row()])
        runner.answers["time state"] = _time_ok(STATES["no-rtc"])
        tray.refresh()
        self.assertIn("No hardware clock", tray.icon.toolTip())

    # -- the Controls panel: services and radios (helper contract v1) -------

    def services_tray(self, doc="d2", rows=None):
        tray, runner = self.make(rows if rows is not None else [row()])
        runner.answers["services state"] = _doc_ok(SERVICES[doc])
        runner.answers["radio state"] = _doc_ok(RADIOS["d2"])
        tray.refresh()
        del runner.calls[:]
        return tray, runner

    def test_the_menu_has_the_three_groups_with_their_rows(self):
        tray, _ = self.services_tray()
        texts = self.texts(tray)
        self.assertIn("gps-tether — GPS position for QMapShack and the browser map on 127.0.0.1", texts)
        self.assertIn("rig — rigctld for this operator: not installed", texts)
        self.assertEqual(texts.count("↳ Start at login"), 5)
        self.assertIn("Mobile broadband (WWAN) — cdc-wdm0", texts)
        self.assertIn("Wi-Fi — wlan0", texts)
        self.assertIn("Bluetooth", texts)
        self.assertTrue(self.action(tray, "gps-tether").isChecked())
        self.assertFalse(self.action(tray, "rig").isEnabled())

    def test_a_user_service_runs_the_helper_directly_never_pkexec(self):
        tray, runner = self.services_tray()
        self.action(tray, "gps-tether").trigger()
        self.assertEqual(runner.calls[0], (HELPER, ["services", "stop", "gps-tether"]))
        self.assertTrue(all(c[0] == HELPER for c in runner.calls))
        # Every document is read again afterwards.
        self.assertIn((HELPER, ["services", "state"]), runner.calls[1:])
        self.assertIn((HELPER, ["radio", "state"]), runner.calls[1:])

    def test_a_system_service_goes_through_pkexec(self):
        tray, runner = self.services_tray()
        self.action(tray, "gpsd").trigger()
        self.assertEqual(runner.calls[0], (PKEXEC, [HELPER, "services", "stop", "gpsd"]))

    def test_the_login_checkbox_enables_or_disables(self):
        tray, runner = self.services_tray("disabled-at-login")
        [login] = [a for a in tray.menu.actions() if a.text() == "↳ Start at login"]
        self.assertFalse(login.isChecked())
        login.trigger()
        self.assertEqual(runner.calls[0], (HELPER, ["services", "enable", "gps-tether"]))

    def test_a_radio_runs_the_helper_directly(self):
        tray, runner = self.services_tray()
        self.action(tray, "Wi-Fi").trigger()
        self.assertEqual(runner.calls[0], (HELPER, ["radio", "off", "wifi"]))

    def test_the_intent_shows_at_once_and_the_next_poll_confirms(self):
        tray, runner = self.services_tray("running")
        runner.answers["services state"] = _doc_ok(SERVICES["stopped"])
        self.action(tray, "gps-tether").trigger()
        self.assertFalse(self.action(tray, "gps-tether").isChecked())
        self.assertEqual(tray.state.pending, ())

    def test_a_failed_verb_reverts_and_shows_the_one_line_error(self):
        from hammunition_tray_qt.logic import ProcResult

        tray, runner = self.services_tray("running")
        runner.answers["services stop gps-tether"] = ProcResult(
            started=True, code=1, stderr="error: gps-tether: failed to stop\nTraceback...\n"
        )
        self.action(tray, "gps-tether").trigger()
        self.assertTrue(self.action(tray, "gps-tether").isChecked())
        self.assertIn("error: gps-tether: failed to stop", self.texts(tray))
        self.assertFalse(any("Traceback" in t for t in self.texts(tray)))

    def test_a_dismissed_system_prompt_leaves_the_service_as_it_was(self):
        from hammunition_tray_qt.logic import ProcResult

        tray, runner = self.services_tray()
        runner.answers["services stop gpsd"] = ProcResult(started=True, code=126)
        self.action(tray, "gpsd").trigger()
        self.assertTrue(self.action(tray, "gpsd").isChecked())
        self.assertEqual(tray.state.action_error, "")

    def test_a_poll_already_running_when_a_verb_ends_does_not_undo_it_and_is_followed_by_another(self):
        from hammunition_tray_qt.logic import ProcResult

        # A runner that holds the services poll back, so it can land late.
        class Holding(FakeRunner):
            held = None

            def run(self, program, args, done, timeout_ms=None):
                if args == ["services", "state"] and self.held is None and self.hold:
                    self.calls.append((program, list(args)))
                    self.held = done
                    return
                super().run(program, args, done, timeout_ms)

        tray, _ = self.make([row()])
        runner = Holding()
        runner.hold = False
        runner.answers["state"] = ProcResult(started=True, stdout=json.dumps([row()]))
        runner.answers["services state"] = _doc_ok(SERVICES["running"])
        tray.runner = runner
        tray.refresh()
        runner.hold = True
        tray._services_polling = False
        tray.refresh()  # the poll that will land late
        stale = runner.held
        self.assertIsNotNone(stale)
        # The operator toggles while it is still running; the verb finishes.
        runner.answers["services stop gps-tether"] = ProcResult(started=True)
        self.action(tray, "gps-tether").trigger()
        self.assertFalse(self.action(tray, "gps-tether").isChecked())
        # Hold the next poll too, to look at the screen between the two.
        runner.held = None
        before = len([c for c in runner.calls if c[1] == ["services", "state"]])
        stale(_doc_ok(SERVICES["running"]))
        # The old picture landed and the intent is still on screen ...
        self.assertFalse(self.action(tray, "gps-tether").isChecked())
        self.assertNotEqual(tray.state.pending, ())
        # ... and another poll was asked for, which is the one that confirms.
        self.assertGreater(len([c for c in runner.calls if c[1] == ["services", "state"]]), before)
        fresh = runner.held
        self.assertIsNotNone(fresh)
        fresh(_doc_ok(SERVICES["stopped"]))
        self.assertEqual(tray.state.pending, ())
        self.assertFalse(self.action(tray, "gps-tether").isChecked())

    def test_a_helper_without_the_verbs_says_update_once_per_group(self):
        tray, runner = self.make([row()])
        runner.answers["services state"] = _poll(SERVICES_POLLS["old-helper"])
        runner.answers["radio state"] = _poll(RADIOS_POLLS["old-helper"])
        for _ in range(3):
            tray.refresh()
        texts = self.texts(tray)
        self.assertEqual(texts.count("update hammunition-tray"), 2)
        self.assertFalse(any("invalid choice" in t for t in texts))
        # The devices and the clock are untouched.
        self.assertIn("u-blox GNSS receiver (1-4) — awake", texts)
        self.assertEqual(len(self.modes(tray)), 4)

    def test_a_service_name_that_is_not_an_allow_list_name_never_runs(self):
        doc = {"kind": "services", "version": 1,
               "services": [{"name": "x; reboot", "unit": "u.service", "scope": "user",
                             "description": "d", "active": "active", "enabled": "enabled", "root": False}]}
        tray, runner = self.make([row()])
        runner.answers["services state"] = _doc_ok(doc)
        tray.refresh()
        del runner.calls[:]
        self.action(tray, "x; reboot").trigger()
        self.assertEqual(runner.calls, [])
        self.assertTrue(any("refusing service name" in t for t in self.texts(tray)))

    def test_an_absent_radio_tool_is_named_and_disabled(self):
        tray, runner = self.make([row()])
        runner.answers["radio state"] = _doc_ok(RADIOS["tool-missing"])
        tray.refresh()
        a = self.action(tray, "Bluetooth")
        self.assertEqual(a.text(), "Bluetooth — not available: bluetoothctl is not installed")
        self.assertFalse(a.isEnabled())

    # -- the Modem group (`modem state`, `pkexec modem reset`) ----------------

    def modem_tray(self, doc="detected"):
        tray, runner = self.make([row()])
        runner.answers["modem state"] = _doc_ok(MODEMS[doc])
        tray.refresh()
        del runner.calls[:]
        return tray, runner

    def test_a_detected_modem_shows_its_label_and_a_reset_button(self):
        tray, _ = self.modem_tray("detected")
        texts = self.texts(tray)
        self.assertIn("Modem detected", texts)
        self.assertTrue(self.action(tray, "Reset modem").isEnabled())

    def test_a_modem_that_is_not_detected_says_so_and_still_offers_the_reset(self):
        tray, _ = self.modem_tray("not-detected")
        self.assertIn("Modem not detected", self.texts(tray))
        self.assertTrue(self.action(tray, "Reset modem").isEnabled())

    def test_no_modem_at_all_shows_no_group(self):
        tray, _ = self.modem_tray("absent")
        self.assertNotIn("Modem", self.texts(tray))
        self.assertFalse([a for a in tray.menu.actions() if a.text().startswith("Reset modem")])

    def test_reset_runs_exactly_pkexec_helper_modem_reset_and_repolls(self):
        tray, runner = self.modem_tray("not-detected")
        runner.answers["modem reset"] = ProcResult(started=True, code=0, stdout="outcome: recovered rung=3\n")
        self.action(tray, "Reset modem").trigger()
        self.assertEqual(runner.calls[0], (PKEXEC, [HELPER + "-modem"]))
        self.assertIn((HELPER, ["modem", "state"]), runner.calls[1:])
        self.assertIn("Modem recovered (recovery step 3)", self.texts(tray))

    def test_reset_during_modem_poll_queues_one_follow_up(self):
        def exercise(result):
            tray, runner = self.modem_tray()
            original_run = runner.run
            callbacks = []

            def defer_modem(program, args, done, timeout_ms=None):
                if (program, args) == (HELPER, ["modem", "state"]):
                    runner.calls.append((program, list(args)))
                    callbacks.append(done)
                else:
                    original_run(program, args, done, timeout_ms=timeout_ms)

            runner.run = defer_modem
            tray._refresh_modem()
            tray.act_modem_reset()
            self.assertEqual(len(callbacks), 1)
            callbacks.pop(0)(result)
            self.assertEqual(len(callbacks), 1)
            self.assertEqual(runner.calls.count((HELPER, ["modem", "state"])), 2)
            callbacks.pop(0)(result)
            self.assertEqual(len(callbacks), 0)
            self.assertEqual(runner.calls.count((HELPER, ["modem", "state"])), 2)

        for result in (_doc_ok(MODEMS["detected"]), ProcResult(started=True, code=1)):
            with self.subTest(result=result):
                exercise(result)

    def test_each_outcome_is_shown_in_the_menu(self):
        for name, words in (
            ("still-down", "still down"),
            ("power-cycle", "power cycle"),
            ("tool-missing", "not installed"),
            ("busy", "already running"),
        ):
            tray, runner = self.modem_tray()
            runner.answers["modem reset"] = ProcResult(started=True, code=1, stdout=f"outcome: {name}\n")
            self.action(tray, "Reset modem").trigger()
            self.assertTrue(any(words in t for t in self.texts(tray)), name)

    def test_a_dismissed_prompt_shows_nothing_and_a_second_click_is_not_blocked(self):
        tray, runner = self.modem_tray()
        runner.answers["modem reset"] = ProcResult(started=True, code=126, stderr="Dismissed")
        self.action(tray, "Reset modem").trigger()
        self.assertEqual(tray.state.modem_message, "")
        self.assertFalse(tray.state.acting)
        self.assertTrue(self.action(tray, "Reset modem").isEnabled())

    def test_a_click_while_acting_runs_nothing(self):
        tray, runner = self.modem_tray()
        tray.state = replace(tray.state, acting=True)
        tray.act_modem_reset()
        self.assertEqual(runner.calls, [])

    def test_a_reset_with_no_modem_row_runs_nothing(self):
        tray, runner = self.modem_tray("absent")
        tray.act_modem_reset()
        self.assertEqual(runner.calls, [])

    # -- the Uplink control (helper contract v1, `uplink`) -------------------

    def uplink_tray(self, doc="auto-wifi", confirm=True):
        tray, runner = self.make([row()])
        runner.answers["uplink state"] = _doc_ok(UPLINKS[doc])
        asked = []

        def confirm_fn(text):
            asked.append(text)
            return confirm

        tray.confirm = confirm_fn
        tray.asked = asked
        tray.refresh()
        del runner.calls[:]
        return tray, runner

    def exact(self, tray, text):
        # The last match: "Network Repair" is also the menu's first entry
        # (see repair_action), and this is the Uplink group's own.
        found = [a for a in tray.menu.actions() if a.text() == text]
        self.assertTrue(found, text)
        return found[-1]

    def repair_action(self, tray):
        return tray.menu.actions()[0]

    def test_the_uplink_group_shows_the_indicator_the_modes_and_the_durations(self):
        tray, _ = self.uplink_tray()
        texts = self.texts(tray)
        self.assertIn("Auto: using Wi-Fi", texts)
        self.assertTrue(self.exact(tray, "Auto").isChecked())
        self.assertFalse(self.exact(tray, "Network Repair").isChecked())
        for label in ("30 minutes", "1 hour", "2 hours", "4 hours", "8 hours", "No expiry"):
            self.assertIn(label, texts)
        self.assertTrue(self.exact(tray, "2 hours").isChecked())
        self.assertFalse(self.exact(tray, "No expiry").isChecked())

    def test_cell_first_shows_its_expiry(self):
        tray, _ = self.uplink_tray("cell-first-no-expiry")
        self.assertIn("Network Repair: cellular first, no expiry", self.texts(tray))
        self.assertTrue(self.exact(tray, "Network Repair").isChecked())

    def test_cell_first_asks_first_then_runs_the_helper_directly_and_repolls(self):
        tray, runner = self.uplink_tray()
        self.exact(tray, "Network Repair").trigger()
        self.assertEqual(tray.asked, ["Network Repair makes cellular the main connection and takes Wi-Fi and Ethernet out of the default route until you turn it off or it expires in 2 hours. The VPN will reconnect over cellular. Cellular data is metered. Turn it on?"])
        self.assertEqual(runner.calls[0], (HELPER, ["uplink", "cell-first", "--for", "2h"]))
        self.assertIn((HELPER, ["uplink", "state"]), runner.calls[1:])
        self.assertTrue(all(c[0] == HELPER for c in runner.calls))
        self.assertFalse(any(w in ("pkexec", "sudo") for c in runner.calls for w in c[1]))

    def test_declining_the_confirmation_runs_nothing_and_changes_nothing(self):
        tray, runner = self.uplink_tray(confirm=False)
        self.exact(tray, "Network Repair").trigger()
        self.assertEqual(len(tray.asked), 1)
        self.assertEqual(runner.calls, [])
        self.assertEqual(tray.state.pending, ())
        self.assertTrue(self.exact(tray, "Auto").isChecked())
        self.assertFalse(self.exact(tray, "Network Repair").isChecked())

    def test_returning_to_auto_never_asks(self):
        tray, runner = self.uplink_tray("cell-first")
        tray.confirm = lambda text: self.fail("Auto must not ask for confirmation")
        self.exact(tray, "Auto").trigger()
        self.assertEqual(runner.calls[0], (HELPER, ["uplink", "auto"]))

    def test_the_current_uplink_mode_asks_for_nothing(self):
        tray, runner = self.uplink_tray()
        self.exact(tray, "Auto").trigger()
        self.assertEqual((runner.calls, tray.asked), ([], []))
        self.assertTrue(self.exact(tray, "Auto").isChecked())

    def test_a_chosen_duration_runs_nothing_and_goes_on_the_next_cell_first(self):
        tray, runner = self.uplink_tray()
        self.exact(tray, "No expiry").trigger()
        self.assertEqual(runner.calls, [])
        self.assertTrue(self.exact(tray, "No expiry").isChecked())
        self.assertFalse(self.exact(tray, "2 hours").isChecked())
        self.exact(tray, "Network Repair").trigger()
        self.assertEqual(tray.asked, ["Network Repair makes cellular the main connection and takes Wi-Fi and Ethernet out of the default route until you turn it off. The VPN will reconnect over cellular. Cellular data is metered. Turn it on?"])
        self.assertEqual(runner.calls[0], (HELPER, ["uplink", "cell-first", "--for", "0"]))

    def test_a_failing_switch_shows_the_one_line_and_changes_nothing(self):
        from hammunition_tray_qt.logic import ProcResult

        tray, runner = self.uplink_tray()
        runner.answers["uplink cell-first --for 2h"] = ProcResult(
            started=True, code=1, stderr="error: modem not connected\nmore\n"
        )
        self.exact(tray, "Network Repair").trigger()
        self.assertIn("error: modem not connected", self.texts(tray))
        self.assertEqual(tray.state.pending, ())
        self.assertTrue(self.exact(tray, "Auto").isChecked())

    def test_a_missing_cli_is_one_plain_line_and_offers_nothing(self):
        tray, _ = self.uplink_tray("missing")
        texts = self.texts(tray)
        self.assertIn("not available: quectel-usbnet is not installed", texts)
        self.assertEqual(texts.count("Network Repair"), 1)  # the disabled one-click action only
        for label in ("30 minutes", "No expiry"):
            self.assertNotIn(label, texts)

    def test_a_cli_that_fails_to_read_is_a_plain_error_and_changes_nothing(self):
        from hammunition_tray_qt.logic import ProcResult

        tray, runner = self.make([row()])
        runner.answers["uplink state"] = ProcResult(started=True, code=1, stderr="error: boom\n")
        tray.refresh()
        self.assertIn("error: boom", self.texts(tray))
        # The one-click action stays (disabled); the group offers nothing.
        self.assertEqual(self.texts(tray).count("Network Repair"), 1)
        self.assertFalse(self.repair_action(tray).isEnabled())

    # -- Network Repair: the one-click action at the top of the menu ----------

    def test_network_repair_is_the_first_entry_and_a_checkable_action(self):
        tray, _ = self.uplink_tray()
        a = self.repair_action(tray)
        self.assertEqual(a.text(), "Network Repair")
        self.assertTrue(a.isCheckable())
        self.assertFalse(a.isChecked())
        self.assertTrue(a.isEnabled())
        self.assertTrue(tray.menu.actions()[1].isSeparator())

    def test_one_click_asks_once_then_turns_it_on_for_two_hours(self):
        tray, runner = self.uplink_tray()
        self.repair_action(tray).trigger()
        self.assertEqual(len(tray.asked), 1)
        self.assertIn("Network Repair makes cellular the main connection", tray.asked[0])
        self.assertIn("The VPN will reconnect over cellular.", tray.asked[0])
        self.assertIn("Cellular data is metered.", tray.asked[0])
        self.assertEqual(runner.calls[0], (HELPER, ["uplink", "cell-first", "--for", "2h"]))
        self.assertIn((HELPER, ["uplink", "state"]), runner.calls[1:])
        self.assertFalse(any(w in ("pkexec", "sudo") for c in runner.calls for w in c[1]))

    def test_declining_leaves_it_off(self):
        tray, runner = self.uplink_tray(confirm=False)
        self.repair_action(tray).trigger()
        self.assertEqual(len(tray.asked), 1)
        self.assertEqual(runner.calls, [])
        self.assertFalse(self.repair_action(tray).isChecked())

    def test_one_click_turns_it_off_without_asking(self):
        tray, runner = self.uplink_tray("cell-first")
        self.assertTrue(self.repair_action(tray).isChecked())
        tray.confirm = lambda text: self.fail("turning it off must not ask")
        self.repair_action(tray).trigger()
        self.assertEqual(runner.calls[0], (HELPER, ["uplink", "auto"]))

    def test_the_chosen_duration_is_the_one_it_uses(self):
        tray, runner = self.uplink_tray()
        self.exact(tray, "30 minutes").trigger()
        self.repair_action(tray).trigger()
        self.assertEqual(runner.calls[0], (HELPER, ["uplink", "cell-first", "--for", "30m"]))

    def test_the_icon_and_tooltip_change_while_it_is_on(self):
        from hammunition_tray_qt import logic

        tray, _ = self.uplink_tray()
        self.assertEqual(logic.icon_name(tray.state), logic.ICON_AWAKE)
        self.assertNotIn("Network Repair", tray.icon.toolTip())
        tray, _ = self.uplink_tray("cell-first-no-expiry")
        self.assertEqual(logic.icon_name(tray.state), logic.ICON_REPAIR)
        self.assertTrue(tray.icon.toolTip().endswith("Network Repair: cellular first, no expiry"))
        tray, _ = self.uplink_tray("cell-first")
        self.assertRegex(tray.icon.toolTip(), r"Network Repair: cellular first, until (\d{4}-\d\d-\d\d )?\d\d:\d\d")

    def test_the_repair_icon_loads_from_the_checkout(self):
        from hammunition_tray_qt import logic, tray as tray_module

        path = tray_module._CHECKOUT_ICONS / tray_module._CHECKOUT_FILES[logic.ICON_REPAIR]
        self.assertTrue(path.is_file(), path)

    def test_a_missing_cli_leaves_the_action_there_and_disabled(self):
        tray, runner = self.uplink_tray("missing")
        a = self.repair_action(tray)
        self.assertEqual(a.text(), "Network Repair")
        self.assertFalse(a.isEnabled())
        a.trigger()
        self.assertEqual((runner.calls, tray.asked), ([], []))

    def test_a_helper_without_the_verb_says_update(self):
        tray, runner = self.make([row()])
        runner.answers["uplink state"] = _poll(UPLINK_POLLS["old-helper"])
        tray.refresh()
        self.assertEqual(self.texts(tray).count("update hammunition-tray"), 1)

    def test_the_default_confirmation_is_a_dialog_that_defaults_to_cancel(self):
        import inspect

        from hammunition_tray_qt import tray as tray_module

        src = inspect.getsource(tray_module.Tray._ask_confirm)
        self.assertIn("setDefaultButton", src)
        self.assertIn("UPLINK_CONFIRM_NO", src)

    def test_parking_gps_receiver_while_following_gps_asks_first(self):
        from hammunition_tray_qt import timelogic
        from hammunition_tray_qt.logic import ProcResult
        from hammunition_tray_qt.tray import Tray

        for accept in (False, True):
            with self.subTest(accept=accept):
                asked = []
                runner = FakeRunner()
                runner.answers["state"] = ProcResult(
                    started=True,
                    stdout=json.dumps([row(name="gps-receiver", summary="USB GNSS receiver")]),
                )
                runner.answers["time state"] = _time_ok(STATES["follows-gps"])
                tray = Tray(runner=runner, confirm=lambda text: (asked.append(text), accept)[1])
                self.addCleanup(tray.close)
                tray.refresh()
                del runner.calls[:]
                self.action(tray, "USB GNSS receiver (1-4)").trigger()
                self.assertEqual(asked, [timelogic.gps_park_confirm_text(tray.state.time_state)])
                if accept:
                    self.assertEqual(
                        runner.calls[0], (PKEXEC, [HELPER, "park", "gps-receiver@1-4"])
                    )
                else:
                    self.assertEqual(runner.calls, [])
                    self.assertTrue(self.action(tray, "USB GNSS receiver (1-4)").isChecked())

    def test_waking_gps_receiver_or_parking_when_following_network_never_asks(self):
        from hammunition_tray_qt.logic import ProcResult
        from hammunition_tray_qt.tray import Tray

        # Waking a parked gps-receiver in gps-only mode never asks
        runner = FakeRunner()
        runner.answers["state"] = ProcResult(
            started=True,
            stdout=json.dumps([row(name="gps-receiver", summary="USB GNSS receiver", parked=True)]),
        )
        runner.answers["time state"] = _time_ok(STATES["parked-gps-only"])
        tray = Tray(runner=runner, confirm=lambda _t: self.fail("wake must not ask"))
        self.addCleanup(tray.close)
        tray.refresh()
        del runner.calls[:]
        self.action(tray, "USB GNSS receiver (1-4)").trigger()
        self.assertEqual(runner.calls[0], (PKEXEC, [HELPER, "wake", "gps-receiver@1-4"]))

        # Parking gps-receiver when ntpsec follows network in auto mode never asks
        runner2 = FakeRunner()
        runner2.answers["state"] = ProcResult(
            started=True,
            stdout=json.dumps([row(name="gps-receiver", summary="USB GNSS receiver", parked=False)]),
        )
        runner2.answers["time state"] = _time_ok(STATES["follows-network"])
        tray2 = Tray(runner=runner2, confirm=lambda _t: self.fail("network time must not ask"))
        self.addCleanup(tray2.close)
        tray2.refresh()
        del runner2.calls[:]
        self.action(tray2, "USB GNSS receiver (1-4)").trigger()
        self.assertEqual(runner2.calls[0], (PKEXEC, [HELPER, "park", "gps-receiver@1-4"]))

    def test_parking_gps_receiver_when_time_state_is_unknown_asks_first(self):
        from hammunition_tray_qt import timelogic
        from hammunition_tray_qt.logic import ProcResult
        from hammunition_tray_qt.tray import Tray

        for accept in (False, True):
            with self.subTest(accept=accept):
                asked = []
                runner = FakeRunner()
                runner.answers["state"] = ProcResult(
                    started=True,
                    stdout=json.dumps([row(name="gps-receiver", summary="USB GNSS receiver")]),
                )
                runner.answers["time state"] = ProcResult(started=True, code=1, stderr="boom\n")
                tray = Tray(runner=runner, confirm=lambda text: (asked.append(text), accept)[1])
                self.addCleanup(tray.close)
                tray.refresh()
                self.assertIsNone(tray.state.time_state)
                del runner.calls[:]
                self.action(tray, "USB GNSS receiver (1-4)").trigger()
                self.assertEqual(asked, [timelogic.GPS_PARK_CONFIRM_UNKNOWN])
                if accept:
                    self.assertEqual(
                        runner.calls[0], (PKEXEC, [HELPER, "park", "gps-receiver@1-4"])
                    )
                else:
                    self.assertEqual(runner.calls, [])
                    self.assertTrue(self.action(tray, "USB GNSS receiver (1-4)").isChecked())

        # Non-GPS device with unknown time state does not ask
        runner_other = FakeRunner()
        runner_other.answers["state"] = ProcResult(
            started=True,
            stdout=json.dumps([row(name="gnss-ublox", summary="Other receiver")]),
        )
        runner_other.answers["time state"] = ProcResult(started=True, code=1, stderr="boom\n")
        tray_other = Tray(
            runner=runner_other, confirm=lambda _t: self.fail("non-gps device must not ask")
        )
        self.addCleanup(tray_other.close)
        tray_other.refresh()
        self.assertIsNone(tray_other.state.time_state)
        del runner_other.calls[:]
        self.action(tray_other, "Other receiver (1-4)").trigger()
        self.assertEqual(runner_other.calls[0], (PKEXEC, [HELPER, "park", "gnss-ublox@1-4"]))

    def test_helper_missing_hides_the_groups(self):
        from hammunition_tray_qt.logic import ProcResult

        tray, runner = self.make([])
        runner.answers["state"] = ProcResult(started=False)
        runner.answers["services state"] = ProcResult(started=False)
        runner.answers["radio state"] = ProcResult(started=False)
        tray.refresh()
        sections = [a.text() for a in tray.menu.actions() if a.isSeparator() and a.text()]
        self.assertNotIn("Services", sections)
        self.assertNotIn("Radios", sections)

    def test_helper_missing(self):
        from hammunition_tray_qt.logic import ProcResult

        tray, runner = self.make([])
        runner.answers["state"] = ProcResult(started=False)
        tray.refresh()
        self.assertIn("Device control is not installed", self.texts(tray))
        self.assertFalse(tray.icon.icon().isNull())

    def test_the_real_runner_reports_a_missing_program_as_not_started(self):
        from PyQt6.QtCore import QEventLoop, QTimer

        from hammunition_tray_qt.tray import QtRunner

        results = []
        loop = QEventLoop()
        runner = QtRunner()

        def done(r):
            results.append(r)
            loop.quit()

        runner.run("/nonexistent/hammunition-devctl", ["state"], done)
        QTimer.singleShot(5000, loop.quit)
        loop.exec()
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0].started)

    def test_the_real_runner_kills_a_poll_that_outlives_its_timeout(self):
        import time

        from PyQt6.QtCore import QEventLoop, QTimer

        from hammunition_tray_qt.tray import QtRunner

        results = []
        loop = QEventLoop()

        def done(r):
            results.append(r)
            loop.quit()

        started = time.monotonic()
        QtRunner().run(sys.executable, ["-c", "import time; time.sleep(10)"], done, timeout_ms=200)
        QTimer.singleShot(8000, loop.quit)
        loop.exec()
        self.assertLess(time.monotonic() - started, 8)
        [r] = results
        self.assertTrue(r.crashed)

    def test_the_real_runner_captures_code_and_output_without_a_shell(self):
        from PyQt6.QtCore import QEventLoop, QTimer

        from hammunition_tray_qt.tray import QtRunner

        results = []
        loop = QEventLoop()

        def done(r):
            results.append(r)
            loop.quit()

        # A shell metacharacter passed as an argument stays an argument.
        QtRunner().run(sys.executable, ["-c", "import sys; print(sys.argv[1]); sys.exit(3)", "$(id); x"], done)
        QTimer.singleShot(10000, loop.quit)
        loop.exec()
        [r] = results
        self.assertTrue(r.started)
        self.assertEqual(r.code, 3)
        self.assertEqual(r.stdout.strip(), "$(id); x")


@unittest.skipIf(PYQT6, PYQT6 or "")
class NoTray(unittest.TestCase):
    def test_no_tray_is_one_line_on_stderr_and_exit_0(self):
        # offscreen has no system tray, which is exactly GNOME without the
        # AppIndicator extension as far as Qt can tell.
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=str(QT))
        p = subprocess.run(
            [sys.executable, "-m", "hammunition_tray_qt"],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        lines = [line for line in p.stderr.splitlines() if line.startswith("hammunition-tray-qt:")]
        self.assertEqual(len(lines), 1, p.stderr)
        self.assertIn("no system tray", lines[0])


if __name__ == "__main__":
    unittest.main()
