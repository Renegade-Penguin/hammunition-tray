"""The applet's Modem group: states, outcomes and the one fixed command.

controlslogic.js and timelogic.js are run under node, as test_controls_parity
does; nothing is rendered and no helper runs. The Qt/QML itself cannot be drawn
in CI, so main.qml and FullRepresentation.qml are checked as text for the wiring
that matters (the one fixed argv, the poll, the outcome branch).

Skips with the reason when node is not installed, unless
HAMMUNITION_REQUIRE_NODE=1 is set, which CI sets.
"""

import json
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "plasmoid/package/contents/ui"
HELPER = "/usr/local/libexec/hammunition-devctl"
PKEXEC = "/usr/bin/pkexec"
NODE = shutil.which("node")
if NODE is None and os.environ.get("HAMMUNITION_REQUIRE_NODE") == "1":
    raise RuntimeError("node is not installed, and HAMMUNITION_REQUIRE_NODE=1")

HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const load = (file) => {
  const src = fs.readFileSync(file, "utf8").replace(/^\.pragma library\s*$/m, "");
  const L = {};
  vm.createContext(L);
  vm.runInContext(src, L, { filename: file });
  return L;
};
const L = load(process.argv[1]);
const T = load(process.argv[2]);
const tr = (m, ...a) => m.replace(/%(\d)/g, (_, n) => String(a[Number(n) - 1]));
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const out = {};
const attempt = (f) => { try { return { ok: f() }; } catch (e) { return { throws: String(e.message) }; } };
out.strings = L.modemStrings(tr);
out.parse = input.docs.map((d) => attempt(() => L.parseModem(d)));
out.polls = input.polls.map(([code, stdout, stderr]) => {
  const o = L.pollOutcome("modem", code, stdout, stderr, tr);
  return o;
});
out.rows = input.rows.map((r) => ({
  visible: L.modemVisible(r),
  label: r === null ? null : L.modemLabel(r, tr),
  enabled: L.modemResetEnabled(r, false),
  busy: L.modemResetEnabled(r, true),
}));
out.argv = L.modemResetArgv(input.pkexec, input.helper);
out.messages = input.results.map(([code, stdout, stderr]) => L.modemResetMessage(code, stdout, stderr, tr));
out.kinds = {};
for (const s of input.sources) out.kinds[s] = T.sourceKind(s);
process.stdout.write(JSON.stringify(out));
"""

DOCS = {
    "detected": {"kind": "modem", "version": 1, "state": "detected", "detail": ""},
    "not-detected": {"kind": "modem", "version": 1, "state": "not-detected", "detail": "x"},
    "absent": {"kind": "modem", "version": 1, "state": "absent", "detail": ""},
    "unknown": {"kind": "modem", "version": 1, "state": "unknown", "detail": "mmcli is not installed"},
    "future": {"kind": "modem", "version": 1, "state": "exploding", "detail": ""},
}
RESULTS = {
    "recovered-3": (0, "outcome: recovered rung=3\n", ""),
    "recovered-4b": (0, "outcome: recovered rung=4b\n", ""),
    "recovered-none": (0, "outcome: recovered rung=none\n", ""),
    "recovered-odd-rung": (0, "outcome: recovered rung=9\n", ""),
    "recovered-forged-rung": (0, "outcome: recovered rung=<b>9</b>\n", ""),
    "still-down": (1, "outcome: still-down\n", ""),
    "power-cycle": (1, "outcome: power-cycle\n", ""),
    "timeout": (1, "outcome: timeout\n", ""),
    "tool-missing": (2, "outcome: tool-missing\n", "error: x"),
    "unsafe": (2, "outcome: unsafe\n", "error: y"),
    "busy": (2, "outcome: busy\n", "error: z"),
    "no-containment": (2, "outcome: no-containment\n", "error: c"),
    "stuck": (1, "outcome: stuck\n", ""),
    "dismissed": (126, "", "Error: Dismissed"),
    "refused": (127, "", "Not authorized"),
    "no-outcome-line": (1, "", "error: something odd"),
    "no-outcome-no-stderr": (3, "", ""),
    "unknown-outcome": (0, "outcome: pwned\n", ""),
    "forged-trailing": (0, "outcome: recovered; reboot\n", ""),
}
SOURCES = [
    f"{PKEXEC} {HELPER} modem reset",
    f"{HELPER} modem state",
    f"{HELPER} state",
    f"{HELPER} radio state",
    f"{HELPER} time state",
    f"{PKEXEC} {HELPER} services start reset",
    f"{PKEXEC} {HELPER} park x@1-1",
    f"{HELPER} services start modem",
]


@unittest.skipIf(NODE is None, "node is not installed")
class ModemLogic(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rows = [None] + [
            {"state": d["state"] if d["state"] != "exploding" else "unknown", "detail": ""}
            for d in DOCS.values()
        ]
        cls.row_names = ["none"] + list(DOCS)
        polls = [
            [127, "", "command not found"],
            [2, "", "usage: hammunition-devctl\nerror: argument verb: invalid choice: 'modem'"],
            [1, "", "boom"],
            [0, "not json", ""],
            [0, json.dumps({"kind": "radios"}), ""],
            [0, json.dumps(DOCS["not-detected"]), ""],
            [0, json.dumps({**DOCS["detected"], "version": 0}), ""],
        ]
        cls.results = list(RESULTS)
        payload = {
            "docs": [json.dumps(d) for d in DOCS.values()] + ["[]", json.dumps({"kind": "radios"})],
            "polls": polls,
            "rows": rows,
            "pkexec": PKEXEC,
            "helper": HELPER,
            "results": [list(RESULTS[k]) for k in cls.results],
            "sources": SOURCES,
        }
        done = subprocess.run(
            [NODE, "-e", HARNESS, str(UI / "controlslogic.js"), str(UI / "timelogic.js")],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )
        cls.out = json.loads(done.stdout)

    def message(self, name):
        return self.out["messages"][self.results.index(name)]

    def test_each_state_parses_and_a_future_one_reads_unknown(self):
        states = [p["ok"]["state"] for p in self.out["parse"][:5]]
        self.assertEqual(states, ["detected", "not-detected", "absent", "unknown", "unknown"])

    def test_a_document_that_is_not_a_modem_document_throws(self):
        self.assertIn("throws", self.out["parse"][5])
        self.assertIn("throws", self.out["parse"][6])

    def test_the_poll_outcomes(self):
        missing, old, failed, junk, wrong, good, stale = self.out["polls"]
        self.assertEqual((missing["doc"], missing["unsupported"], missing["error"]), (None, False, ""))
        self.assertTrue(old["unsupported"])
        self.assertEqual((failed["doc"], failed["error"], failed["keep"]), (None, "boom", True))
        self.assertEqual(junk["error"], "Could not parse the modem state")
        self.assertEqual(wrong["error"], "Could not parse the modem state")
        self.assertEqual(good["doc"]["state"], "not-detected")
        self.assertTrue(stale["unsupported"], "a document below the contract floor says update")

    def test_the_group_shows_for_detected_and_not_detected_only(self):
        seen = dict(zip(self.row_names, self.out["rows"]))
        self.assertEqual(
            {k: v["visible"] for k, v in seen.items()},
            {"none": False, "detected": True, "not-detected": True, "absent": False,
             "unknown": False, "future": False},
        )

    def test_each_visible_state_has_its_words_and_a_button_that_works(self):
        seen = dict(zip(self.row_names, self.out["rows"]))
        self.assertEqual(seen["detected"]["label"], "Modem detected")
        self.assertEqual(seen["not-detected"]["label"], "Modem not detected")
        self.assertEqual(self.out["strings"]["modem_reset"], "Reset modem")
        for name in ("detected", "not-detected"):
            self.assertTrue(seen[name]["enabled"], name)
            self.assertFalse(seen[name]["busy"], f"{name} must be disabled while acting")
        for name in ("none", "absent", "unknown", "future"):
            self.assertFalse(seen[name]["enabled"], name)

    def test_the_reset_command_is_one_fixed_argv(self):
        self.assertEqual(self.out["argv"], [PKEXEC, HELPER, "modem", "reset"])

    def test_each_outcome_has_its_message(self):
        self.assertEqual(self.message("recovered-3"), {"message": "Modem recovered (recovery step 3)", "error": False})
        self.assertIn("4b", self.message("recovered-4b")["message"])
        self.assertEqual(self.message("recovered-odd-rung")["message"], "Modem recovered")
        self.assertEqual(self.message("recovered-none"), {"message": "Modem recovered", "error": False})
        self.assertIn("still down", self.message("still-down")["message"])
        self.assertIn("power cycle", self.message("power-cycle")["message"])
        self.assertIn("too long", self.message("timeout")["message"])
        self.assertIn("not installed", self.message("tool-missing")["message"])
        self.assertIn("refused", self.message("unsafe")["message"])
        self.assertIn("already running", self.message("busy")["message"])
        self.assertIn("safely contained", self.message("no-containment")["message"])
        self.assertIn("still running", self.message("stuck")["message"])
        for name in ("still-down", "power-cycle", "timeout", "tool-missing", "unsafe", "busy", "no-containment", "stuck"):
            self.assertTrue(self.message(name)["error"], name)

    def test_a_forged_rung_or_outcome_is_never_shown(self):
        for name in ("recovered-forged-rung", "unknown-outcome", "forged-trailing"):
            shown = self.message(name)
            self.assertEqual(shown, {"message": "The modem reset gave no clear answer.", "error": True}, name)

    def test_a_dismissed_or_refused_prompt_says_nothing(self):
        for name in ("dismissed", "refused"):
            self.assertEqual(self.message(name), {"message": "", "error": False})

    def test_a_run_with_no_outcome_line_shows_the_helpers_reason_or_the_exit(self):
        self.assertEqual(self.message("no-outcome-line")["message"], "error: something odd")
        self.assertEqual(self.message("no-outcome-no-stderr")["message"], "Action failed (exit 3)")

    def test_the_two_commands_are_told_apart_from_every_other(self):
        kinds = self.out["kinds"]
        self.assertEqual(kinds[f"{PKEXEC} {HELPER} modem reset"], "modem_reset")
        self.assertEqual(kinds[f"{HELPER} modem state"], "modem")
        self.assertEqual(kinds[f"{HELPER} state"], "devices")
        self.assertEqual(kinds[f"{HELPER} radio state"], "radios")
        self.assertEqual(kinds[f"{HELPER} time state"], "time")
        self.assertEqual(kinds[f"{PKEXEC} {HELPER} services start reset"], "action")
        self.assertEqual(kinds[f"{PKEXEC} {HELPER} park x@1-1"], "action")
        self.assertEqual(kinds[f"{HELPER} services start modem"], "control")


@unittest.skipIf(NODE is None, "node is not installed")
class ModemParity(unittest.TestCase):
    """The Qt tray's controls.py against the applet's controlslogic.js, over the
    same inputs, word for word: no copy-paste drift."""

    @classmethod
    def setUpClass(cls):
        import sys

        sys.path.insert(0, str(ROOT / "qt"))
        from hammunition_tray_qt import controls

        cls.controls = controls
        base = ModemLogic
        base.setUpClass()
        cls.js = base.out
        cls.row_names = base.row_names
        cls.results = base.results

    def test_every_fixed_sentence_is_the_same(self):
        self.assertEqual(self.controls.MODEM_STRINGS, self.js["strings"])

    def test_parsing_agrees(self):
        c = self.controls
        for raw, doc in zip(DOCS.values(), self.js["parse"]):
            self.assertEqual(c.parse_modem(json.dumps(raw)).state, doc["ok"]["state"])
        for n in (5, 6):
            self.assertIn("throws", self.js["parse"][n])

    def test_the_poll_outcomes_agree(self):
        c = self.controls
        polls = [
            (127, "", "command not found"),
            (2, "", "usage: hammunition-devctl\nerror: argument verb: invalid choice: 'modem'"),
            (1, "", "boom"),
            (0, "not json", ""),
            (0, json.dumps({"kind": "radios"}), ""),
            (0, json.dumps(DOCS["not-detected"]), ""),
            (0, json.dumps({**DOCS["detected"], "version": 0}), ""),
        ]
        for (code, out, err), js in zip(polls, self.js["polls"]):
            py = c.poll_outcome("modem", True, False, code, out, err)
            self.assertEqual(
                (py.doc is not None and py.doc.state, py.unsupported, py.error, py.keep),
                (js["doc"] is not None and js["doc"]["state"], js["unsupported"], js["error"], js["keep"]),
                (code, out),
            )

    def test_visibility_labels_and_enabling_agree(self):
        c = self.controls
        docs = [None] + [
            c.ModemRow(d["state"] if d["state"] != "exploding" else "unknown", "") for d in DOCS.values()
        ]
        for row, js in zip(docs, self.js["rows"]):
            self.assertEqual(c.modem_visible(row), js["visible"])
            self.assertEqual(c.modem_reset_enabled(row, False), js["enabled"])
            self.assertEqual(c.modem_reset_enabled(row, True), js["busy"])
            if row is not None:
                self.assertEqual(c.modem_label(row), js["label"])

    def test_the_command_agrees(self):
        self.assertEqual(
            [PKEXEC, *self.controls.modem_reset_argv(PKEXEC, HELPER)[1]][0:1]
            + self.controls.modem_reset_argv(PKEXEC, HELPER)[1],
            self.js["argv"],
        )

    def test_every_outcome_message_agrees(self):
        c = self.controls
        for name, js in zip(self.results, self.js["messages"]):
            code, stdout, stderr = RESULTS[name]
            message, is_error = c.modem_reset_message(code, stdout, stderr)
            self.assertEqual({"message": message, "error": is_error}, js, name)


class ModemWiring(unittest.TestCase):
    """The QML cannot be drawn here; its wiring is checked as text."""

    @classmethod
    def setUpClass(cls):
        cls.main = (UI / "main.qml").read_text()
        cls.full = (UI / "FullRepresentation.qml").read_text()

    def function(self, name):
        found = re.search(rf"function {name}\([^)]*\)\s*\{{(.*?)\n    \}}", self.main, re.S)
        self.assertIsNotNone(found, f"{name}() is gone or was renamed")
        return found.group(1)

    def test_the_tick_polls_the_modem_directly(self):
        body = self.function("refresh")
        self.assertIn('exec.run(helper + " modem state")', body)
        self.assertNotIn("pkexec", body)

    def test_reset_runs_only_the_checked_argv_through_pkexec(self):
        body = self.function("resetModem")
        self.assertIn('Controls.modemResetArgv("/usr/bin/pkexec", helper)', body)
        self.assertIn("if (acting) return;", body)
        self.assertIn("Controls.modemResetEnabled(row, acting)", body)

    def test_the_outcome_is_read_by_the_shared_rules(self):
        branch = self.main[self.main.index('if (kind === "modem_reset")'):]
        branch = branch[: branch.index('if (kind === "services"')]
        self.assertIn("Controls.modemResetMessage(code, stdout, stderr, root.tr)", branch)
        self.assertIn("acting = false", branch)

    def test_the_button_and_the_state_are_drawn_from_the_shared_rules(self):
        self.assertIn("Controls.modemVisible(root.modemRow)", self.full)
        self.assertIn("Controls.modemResetEnabled(root.modemRow, root.acting)", self.full)
        self.assertIn("onClicked: root.resetModem()", self.full)
        self.assertIn("Controls.modemStrings(root.tr).modem_reset", self.full)
        self.assertIn("root.modemMessage", self.full)


if __name__ == "__main__":
    unittest.main()
