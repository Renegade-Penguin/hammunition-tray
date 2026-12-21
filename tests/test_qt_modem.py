"""The Qt tray's Modem group, with no display: rules, words, state and menu.

controls.py holds the rules and the wording; logic.py the state. The applet's
controlslogic.js is held to them by test_modem_logic.py (the parity class);
test_qt_smoke drives the real Tray with a fake runner.
"""

import json
import sys
import unittest
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "qt"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from controls_fixtures import MODEMS  # noqa: E402
from hammunition_tray_qt import controls, logic  # noqa: E402
from hammunition_tray_qt.controls import ModemRow  # noqa: E402
from hammunition_tray_qt.logic import ProcResult, TrayState  # noqa: E402

HELPER = "/usr/local/libexec/hammunition-devctl"
PKEXEC = "/usr/bin/pkexec"


def ok(stdout="", code=0, stderr=""):
    return ProcResult(started=True, crashed=False, code=code, stdout=stdout, stderr=stderr)


def polled(name, state=None):
    return logic.apply_modem_poll(state or TrayState(devices=()), ok(json.dumps(MODEMS[name])))


class Parse(unittest.TestCase):
    def test_each_state_parses_and_a_future_one_reads_unknown(self):
        states = [controls.parse_modem(json.dumps(MODEMS[k])).state for k in MODEMS]
        self.assertEqual(states, ["detected", "not-detected", "absent", "unknown", "unknown"])

    def test_a_document_that_is_not_a_modem_document_is_refused(self):
        for bad in ("[]", json.dumps({"kind": "radios"}), "not json", "null"):
            with self.assertRaises(controls.ControlsError, msg=bad):
                controls.parse_modem(bad)


class Poll(unittest.TestCase):
    def outcome(self, code, stdout="", stderr="", started=True, crashed=False):
        return controls.poll_outcome("modem", started, crashed, code, stdout, stderr)

    def test_a_missing_helper_is_nothing_and_no_error(self):
        out = self.outcome(127, stderr="not found")
        self.assertEqual((out.doc, out.unsupported, out.error, out.keep), (None, False, "", False))

    def test_a_helper_without_the_verb_is_update_not_an_error(self):
        out = self.outcome(2, stderr="usage: x\nerror: argument verb: invalid choice: 'modem'")
        self.assertTrue(out.unsupported)

    def test_a_failed_read_keeps_the_last_rows_and_says_why(self):
        out = self.outcome(1, stderr="boom")
        self.assertEqual((out.doc, out.error, out.keep), (None, "boom", True))
        out = self.outcome(1)
        self.assertEqual(out.error, "Could not read the modem state")

    def test_unparseable_output_is_a_parse_error(self):
        self.assertEqual(self.outcome(0, "not json").error, "Could not parse the modem state")
        self.assertEqual(self.outcome(0, json.dumps({"kind": "radios"})).error, "Could not parse the modem state")

    def test_a_good_document_below_the_contract_floor_says_update(self):
        doc = dict(MODEMS["detected"], version=0)
        self.assertTrue(self.outcome(0, json.dumps(doc)).unsupported)

    def test_a_good_document_is_a_row(self):
        out = self.outcome(0, json.dumps(MODEMS["not-detected"]))
        self.assertEqual(out.doc, ModemRow("not-detected", "a Quectel device is on the USB bus"))


class Rules(unittest.TestCase):
    def test_the_group_shows_for_detected_and_not_detected_only(self):
        seen = {k: controls.modem_visible(controls.parse_modem(json.dumps(v))) for k, v in MODEMS.items()}
        self.assertEqual(
            seen,
            {"detected": True, "not-detected": True, "absent": False, "unknown": False, "future": False},
        )
        self.assertFalse(controls.modem_visible(None))

    def test_the_words_and_the_button(self):
        self.assertEqual(controls.modem_label(ModemRow("detected", "")), "Modem detected")
        self.assertEqual(controls.modem_label(ModemRow("not-detected", "")), "Modem not detected")
        self.assertEqual(controls.MODEM_STRINGS["modem_reset"], "Reset modem")
        for state in ("detected", "not-detected"):
            self.assertTrue(controls.modem_reset_enabled(ModemRow(state, ""), False))
            self.assertFalse(controls.modem_reset_enabled(ModemRow(state, ""), True), "disabled while acting")
        for state in ("absent", "unknown"):
            self.assertFalse(controls.modem_reset_enabled(ModemRow(state, ""), False))
        self.assertFalse(controls.modem_reset_enabled(None, False))

    def test_the_reset_command_is_one_fixed_argv(self):
        self.assertEqual(controls.modem_reset_argv(PKEXEC, HELPER), (PKEXEC, [HELPER + "-modem"]))
        self.assertEqual(logic.modem_reset_argv(), (PKEXEC, [HELPER + "-modem"]))
        self.assertEqual(logic.modem_poll_argv(), (HELPER, ["modem", "state"]))


class Messages(unittest.TestCase):
    def msg(self, code, stdout="", stderr=""):
        return controls.modem_reset_message(code, stdout, stderr)

    def test_each_outcome_has_its_message(self):
        self.assertEqual(self.msg(0, "outcome: recovered rung=3\n"), ("Modem recovered (recovery step 3)", False))
        self.assertIn("4b", self.msg(0, "outcome: recovered rung=4b\n")[0])
        self.assertEqual(self.msg(0, "outcome: recovered rung=none\n"), ("Modem recovered", False))
        self.assertEqual(self.msg(0, "outcome: recovered rung=9\n"), ("Modem recovered", False))
        expect = {
            "still-down": "still down",
            "power-cycle": "power cycle",
            "timeout": "too long",
            "tool-missing": "not installed",
            "unsafe": "refused",
            "busy": "already running",
            "no-containment": "safely contained",
            "stuck": "still running",
        }
        for name, words in expect.items():
            message, is_error = self.msg(1, f"outcome: {name}\n")
            self.assertIn(words, message, name)
            self.assertTrue(is_error, name)
        self.assertEqual(set(expect), set(controls.MODEM_OUTCOME_MESSAGES))

    def test_a_forged_or_unknown_line_is_never_shown(self):
        for line in (
            "outcome: recovered rung=<b>9</b>\n",
            "outcome: pwned\n",
            "outcome: recovered; reboot\n",
        ):
            self.assertEqual(self.msg(0, line), ("The modem reset gave no clear answer.", True), line)

    def test_a_dismissed_or_refused_prompt_says_nothing(self):
        self.assertEqual(self.msg(126, "", "Error: Dismissed"), ("", False))
        self.assertEqual(self.msg(127, "", "Not authorized"), ("", False))

    def test_a_run_with_no_outcome_line_shows_the_helpers_reason_or_the_exit(self):
        self.assertEqual(self.msg(1, "", "error: something odd"), ("error: something odd", True))
        self.assertEqual(self.msg(3), ("Action failed (exit 3)", True))


class State(unittest.TestCase):
    def test_a_poll_sets_the_row_and_a_missing_helper_clears_it(self):
        s = polled("not-detected")
        self.assertEqual(s.modem.state, "not-detected")
        s = logic.apply_modem_poll(s, ok(code=127, stderr="not found"))
        self.assertIsNone(s.modem)
        self.assertEqual(s.modem_error, "")

    def test_a_failed_poll_keeps_the_last_row(self):
        s = polled("detected")
        s = logic.apply_modem_poll(s, ok(code=1, stderr="boom"))
        self.assertEqual((s.modem.state, s.modem_error), ("detected", "boom"))
        s = logic.apply_modem_poll(s, ok(json.dumps(MODEMS["detected"])))
        self.assertEqual(s.modem_error, "")

    def test_begin_disables_everything_and_clears_the_last_message(self):
        s = replace(polled("detected"), modem_message="old", modem_message_is_error=True)
        s = logic.begin_modem_reset(s)
        self.assertEqual(
            (s.acting, s.modem_resetting, s.modem_message, s.modem_message_is_error),
            (True, True, "", False),
        )

    def test_the_outcome_lands_and_acting_ends(self):
        s = logic.begin_modem_reset(polled("detected"))
        s = logic.apply_modem_reset(s, ok("outcome: power-cycle\n", code=1))
        self.assertFalse(s.acting)
        self.assertFalse(s.modem_resetting)
        self.assertEqual(s.modem_message, controls.MODEM_OUTCOME_MESSAGES["power-cycle"])
        self.assertTrue(s.modem_message_is_error)

    def test_pkexec_that_cannot_run_or_crashes_or_has_no_agent_is_an_action_error(self):
        base = logic.begin_modem_reset(polled("detected"))
        s = logic.apply_modem_reset(base, ProcResult(started=False))
        self.assertFalse(s.modem_resetting)
        self.assertIn("Could not run pkexec", s.action_error)
        s = logic.apply_modem_reset(base, ProcResult(started=True, crashed=True))
        self.assertFalse(s.modem_resetting)
        self.assertIn("stopped unexpectedly", s.action_error)
        s = logic.apply_modem_reset(base, ok(code=127, stderr="No authentication agent found"))
        self.assertFalse(s.modem_resetting)
        self.assertIn("No polkit authentication agent", s.action_error)
        for s in (s,):
            self.assertEqual(s.modem_message, "")

    def test_a_dismissed_prompt_leaves_no_message_and_no_error(self):
        s = logic.apply_modem_reset(logic.begin_modem_reset(polled("detected")), ok(code=126, stderr="Dismissed"))
        self.assertEqual((s.acting, s.modem_resetting, s.modem_message, s.action_error), (False, False, "", ""))


class Menu(unittest.TestCase):
    def entries(self, state):
        return [e for e in logic.menu_model(state, 0.0)]

    def group(self, state):
        kinds = self.entries(state)
        try:
            i = next(n for n, e in enumerate(kinds) if e.kind == "heading" and e.text == "Modem")
        except StopIteration:
            return None
        return kinds[i : i + 3]

    def test_detected_shows_the_label_and_an_enabled_button(self):
        [heading, label, button] = self.group(polled("detected"))
        self.assertEqual((label.text, button.kind, button.text, button.enabled), ("Modem detected", "modem-reset", "Reset modem", True))

    def test_not_detected_says_so_and_still_offers_the_button(self):
        [_, label, button] = self.group(polled("not-detected"))
        self.assertEqual((label.text, button.enabled), ("Modem not detected", True))

    def test_absent_and_unknown_show_no_group(self):
        for name in ("absent", "unknown", "future"):
            self.assertIsNone(self.group(polled(name)), name)

    def test_while_a_reset_runs_the_button_says_so_and_is_disabled(self):
        [_, _, button] = self.group(logic.begin_modem_reset(polled("detected")))
        self.assertEqual((button.text, button.enabled), ("Resetting modem…", False))

    def test_unrelated_acting_keeps_reset_modem_label_while_disabled(self):
        [_, _, button] = self.group(logic.begin_action(polled("detected")))
        self.assertEqual((button.text, button.enabled), ("Reset modem", False))

    def test_the_outcome_is_shown_as_an_error_or_a_plain_line(self):
        s = logic.apply_modem_reset(logic.begin_modem_reset(polled("detected")), ok("outcome: recovered rung=2\n"))
        line = [e for e in self.entries(s) if e.text.startswith("Modem recovered")][0]
        self.assertEqual(line.kind, "info")
        s = logic.apply_modem_reset(logic.begin_modem_reset(polled("detected")), ok("outcome: still-down\n", code=1))
        line = [e for e in self.entries(s) if "still down" in e.text][0]
        self.assertEqual(line.kind, "error")

    def test_the_message_stays_when_the_group_goes_away(self):
        s = logic.apply_modem_reset(logic.begin_modem_reset(polled("detected")), ok("outcome: recovered rung=1\n"))
        s = logic.apply_modem_poll(s, ok(json.dumps(MODEMS["absent"])))
        self.assertIsNone(self.group(s))
        self.assertTrue(any(e.text.startswith("Modem recovered") for e in self.entries(s)))

    def test_nothing_shows_when_the_helper_is_missing(self):
        s = replace(polled("detected"), helper_missing=True)
        self.assertIsNone(self.group(s))


if __name__ == "__main__":
    unittest.main()
