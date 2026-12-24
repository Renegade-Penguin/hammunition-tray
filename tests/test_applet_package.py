"""Static checks on the Plasma applet package.

These exist because the failures they catch are all invisible until the
applet is on a real panel, and two of them are properties of the *design*
rather than of the code: reading device state must never prompt, and
writing must always prompt.

The KConfigLoader trap is inherited from dell-battery-balance, where it
cost an afternoon: an XML comment inside main.xml makes KConfigLoader drop
the defaults of every entry after it, so a poll interval silently becomes
NaN and the timer never fires.
"""

import json
import os
import re
import unittest
import xml.etree.ElementTree as ET

ROOT = os.path.join(os.path.dirname(__file__), os.pardir)
PKG = os.path.join(ROOT, "plasmoid", "package")
UI = os.path.join(PKG, "contents", "ui")
MAIN_XML = os.path.join(PKG, "contents", "config", "main.xml")
METADATA = os.path.join(PKG, "metadata.json")
APPLET_ID = "com.chiefgyk3d.hammunition.devices"
HELPER = "/usr/local/libexec/hammunition-devctl"


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def qml_files():
    return sorted(f for f in os.listdir(UI) if f.endswith(".qml"))


class Metadata(unittest.TestCase):
    def test_metadata_is_valid_json(self):
        json.loads(read(METADATA))

    def test_the_id_is_the_one_the_scripts_install_and_remove(self):
        meta = json.loads(read(METADATA))
        self.assertEqual(meta["KPlugin"]["Id"], APPLET_ID)
        self.assertIn(APPLET_ID, read(os.path.join(ROOT, "install.sh")))
        self.assertIn(APPLET_ID, read(os.path.join(ROOT, "uninstall.sh")))

    def test_it_declares_plasma_6(self):
        meta = json.loads(read(METADATA))
        self.assertEqual(meta["X-Plasma-API-Minimum-Version"], "6.0")
        self.assertEqual(meta["KPackageStructure"], "Plasma/Applet")

    def test_the_licence_matches_the_repository(self):
        meta = json.loads(read(METADATA))
        self.assertEqual(meta["KPlugin"]["License"], "GPL-3.0-or-later")


class ConfigSchema(unittest.TestCase):
    def test_no_xml_comments_anywhere(self):
        # An XML comment makes KConfigLoader drop the defaults of every
        # entry after it. The failure is silent and the symptom is a NaN
        # interval, which looks like a QML bug rather than a schema one.
        self.assertNotIn("<!--", read(MAIN_XML))

    def test_every_entry_has_a_typed_default(self):
        ns = {"k": "http://www.kde.org/standards/kcfg/1.0"}
        entries = ET.parse(MAIN_XML).getroot().findall(".//k:entry", ns)
        self.assertTrue(entries, "the schema declares no entries at all")
        for entry in entries:
            name = entry.get("name")
            self.assertIsNotNone(entry.get("type"), f"{name} has no type")
            self.assertIsNotNone(entry.find("k:default", ns), f"{name} has no default")

    def test_the_poll_default_is_what_the_design_says(self):
        ns = {"k": "http://www.kde.org/standards/kcfg/1.0"}
        root = ET.parse(MAIN_XML).getroot()
        entry = root.find(".//k:entry[@name='pollSeconds']", ns)
        self.assertIsNotNone(entry, "pollSeconds is gone")
        self.assertEqual(entry.find("k:default", ns).text, "5")


class PrivilegeBoundary(unittest.TestCase):
    """The two properties that make this applet safe to run.

    Both are design decisions from D-056, and both are the kind of thing a
    refactor breaks silently -- a prompt on every poll is merely annoying
    until people start clicking through prompts without reading them.
    """

    def test_reading_state_never_goes_through_pkexec(self):
        # Reading sysfs needs no privilege; only writing does. A poll that
        # prompted every few seconds would train the operator to authorise
        # without looking, which is worse than no prompt at all.
        #
        # Asserted against refresh()'s body specifically, not by scanning
        # the file: the first version of this test grepped every line for
        # "pkexec" near "state" and flagged the dispatch guard that exists
        # precisely to tell the two apart.
        body = read(os.path.join(UI, "main.qml"))
        refresh = re.search(r"function refresh\(\)\s*\{(.*?)\n    \}", body, re.S)
        self.assertIsNotNone(refresh, "refresh() is gone or was renamed")
        self.assertNotIn("pkexec", refresh.group(1), "the poll escalates")
        self.assertIn("state", refresh.group(1), "refresh() no longer reads state")

    def test_park_and_wake_always_go_through_pkexec(self):
        body = read(os.path.join(UI, "main.qml"))
        act = re.search(r"function act\([^)]*\)\s*\{(.*?)\n    \}", body, re.S)
        self.assertIsNotNone(act, "act() is gone or was renamed")
        self.assertIn("pkexec", act.group(1), "act() no longer escalates")

    def test_the_helper_path_matches_the_one_hammunition_installs(self):
        # The polkit action authorises this exact path. If the applet polls
        # a different one, it silently reports the helper as missing forever.
        self.assertIn(HELPER, read(os.path.join(UI, "main.qml")))
        self.assertIn(HELPER, read(os.path.join(ROOT, "install.sh")))

    def test_a_dismissed_prompt_is_not_reported_as_an_error(self):
        # pkexec exits 126 when the dialog is dismissed and 127 when
        # authorisation is refused. Nothing was written in either case.
        body = read(os.path.join(UI, "main.qml"))
        self.assertIn("126", body)
        self.assertIn("127", body)

    def test_actions_name_the_device_by_address(self):
        # Two receivers of one class share a catalog name; the helper
        # refuses a bare name rather than guessing, so a switch that sent
        # one would simply stop working the moment a second is plugged in.
        body = read(os.path.join(UI, "main.qml"))
        self.assertRegex(body, r'name\s*\+\s*"@"\s*\+\s*\w+\.address')


class Qml(unittest.TestCase):
    def test_every_qml_file_carries_the_licence_header(self):
        for name in qml_files():
            self.assertIn(
                "SPDX-License-Identifier: GPL-3.0-or-later",
                read(os.path.join(UI, name)),
                f"{name} has no SPDX header",
            )

    def test_the_representations_metadata_names_exist(self):
        main = read(os.path.join(UI, "main.qml"))
        for prop, component in (
            ("compactRepresentation", "CompactRepresentation"),
            ("fullRepresentation", "FullRepresentation"),
        ):
            self.assertIn(prop, main, f"{prop} is not set")
            self.assertTrue(
                os.path.exists(os.path.join(UI, component + ".qml")),
                f"{component}.qml is referenced and missing",
            )

    def test_expanded_is_not_addressed_through_plasmoid(self):
        # `plasmoid.expanded` is not a property in Plasma 6; clicking the
        # icon silently never opens the popup. Inherited lesson.
        for name in qml_files():
            self.assertNotIn(
                "plasmoid.expanded",
                read(os.path.join(UI, name)),
                f"{name} uses plasmoid.expanded, which does not exist in Plasma 6",
            )

    def test_the_config_page_the_model_names_exists(self):
        config = read(os.path.join(PKG, "contents", "config", "config.qml"))
        for source in re.findall(r'source:\s*"([^"]+)"', config):
            self.assertTrue(
                os.path.exists(os.path.join(UI, source)),
                f"config.qml names {source}, which does not exist",
            )



ICONS = os.path.join(PKG, "contents", "icons")
SVG_NS = "{http://www.w3.org/2000/svg}"


class Icons(unittest.TestCase):
    """The penguin icon. Qt's SVG renderer, which Plasma draws icons with,
    silently ignores clipPath, mask and filter: the first draft clipped the
    hill to the disc with a clipPath and the hill spilled into the corners
    on screen while looking right in a browser."""

    UNSUPPORTED = {"clipPath", "mask", "filter", "foreignObject"}

    def svgs(self):
        return sorted(f for f in os.listdir(ICONS) if f.endswith(".svg"))

    def test_both_states_ship(self):
        self.assertEqual(
            self.svgs(),
            [
                "hammunition-devices-awake.svg",
                "hammunition-devices-parked.svg",
                "hammunition-devices-repair.svg",
            ],
        )

    def test_no_element_qt_ignores(self):
        for name in self.svgs():
            tree = ET.parse(os.path.join(ICONS, name))
            for el in tree.iter():
                tag = el.tag.replace(SVG_NS, "")
                self.assertNotIn(tag, self.UNSUPPORTED, f"{name} uses <{tag}>")
                self.assertNotIn("clip-path", el.attrib, f"{name} sets clip-path")
                self.assertNotIn("mask", el.attrib, f"{name} sets mask")

    def test_parked_has_no_signal_arcs(self):
        # The one visual difference that has to survive at 16 px.
        awake = read(os.path.join(ICONS, "hammunition-devices-awake.svg"))
        parked = read(os.path.join(ICONS, "hammunition-devices-parked.svg"))
        self.assertIn(" A8 8 ", awake)
        self.assertNotIn(" A8 8 ", parked)

    def test_the_repair_icon_is_dark_and_has_its_own_signal_bars(self):
        repair = read(os.path.join(ICONS, "hammunition-devices-repair.svg"))
        awake = read(os.path.join(ICONS, "hammunition-devices-awake.svg"))
        parked = read(os.path.join(ICONS, "hammunition-devices-parked.svg"))
        self.assertNotEqual(repair, awake)
        self.assertNotEqual(repair, parked)
        # The cellular bars are what has to read at 16 px: four rects.
        self.assertEqual(repair.count("<rect"), 4)
        self.assertEqual(repair.count('class="cell-bar"'), 4)
        # Dark theme only: no light fill but the penguin's own belly and eyes.
        for colour in re.findall(r'fill="(#[0-9a-fA-F]{6})"', repair):
            r, g, b = (int(colour[i : i + 2], 16) for i in (1, 3, 5))
            if (r + g + b) / 3 > 200:
                self.assertEqual(colour.lower(), "#f4f1ea", "the only light colour is the penguin's")
        disc = re.search(r'<circle cx="32" cy="32" r="30" fill="(#[0-9a-fA-F]{6})"', repair)
        self.assertIsNotNone(disc)
        r, g, b = (int(disc.group(1)[i : i + 2], 16) for i in (1, 3, 5))
        self.assertLess((r + g + b) / 3, 80, "the disc is dark")
        self.assertTrue(repair.isascii(), "no emoji or other symbols in the art")

    def test_every_icon_the_qml_names_exists(self):
        for name in qml_files():
            for rel in re.findall(r'"\.\./icons/([^"]+)"', read(os.path.join(UI, name))):
                self.assertTrue(
                    os.path.exists(os.path.join(ICONS, rel)),
                    f"{name} names icons/{rel}, which does not exist",
                )

    def test_install_puts_the_metadata_icon_where_the_name_resolves(self):
        icon = json.loads(read(METADATA))["KPlugin"]["Icon"]
        self.assertIn(f"/{icon}.svg", read(os.path.join(ROOT, "install.sh")))
        self.assertIn(f"/{icon}.svg", read(os.path.join(ROOT, "uninstall.sh")))


class KeptOff(unittest.TestCase):
    def test_the_notice_is_sent_at_most_once_per_load(self):
        main = read(os.path.join(UI, "main.qml"))
        self.assertIn("import org.kde.notification", main)
        self.assertIn("property bool keptNoticeSent: false", main)
        self.assertRegex(main, r"if \(!keptNoticeSent[^)]*\)")
        self.assertIn("keptNoticeSent = true", main)

    def test_an_absent_device_gets_no_switch(self):
        full = read(os.path.join(UI, "FullRepresentation.qml"))
        self.assertIn("visible: modelData.attached !== false", full)

    def test_an_absent_kept_device_can_be_forgotten(self):
        full = read(os.path.join(UI, "FullRepresentation.qml"))
        self.assertIn('i18n("Forget")', full)
        self.assertIn("root.forget(modelData)", full)

    def test_the_package_depends_on_the_notification_module(self):
        build = read(os.path.join(ROOT, "packaging", "debian", "build.sh"))
        self.assertIn("qml6-module-org-kde-notifications", build)


if __name__ == "__main__":
    unittest.main()


class ActionErrors(unittest.TestCase):
    """An action is followed at once by a poll. When one lastError served
    both, the poll cleared the action's error as it appeared, so a failed
    park or wake showed nothing. The two are kept apart now."""

    def poll_branch(self):
        main = read(os.path.join(UI, "main.qml"))
        start = main.index('if (kind === "devices")')
        end = main.index("// A park, a wake or a time mode finished", start)
        return main[start:end]

    def action_branch(self):
        main = read(os.path.join(UI, "main.qml"))
        start = main.index("// A park, a wake or a time mode finished")
        return main[start:main.index("\n    }", start)]

    def test_the_poll_never_touches_the_action_error(self):
        self.assertNotIn("actionError", self.poll_branch())

    def test_an_action_writes_its_error_to_its_own_property(self):
        action = self.action_branch()
        self.assertIn("actionError = stderr", action)
        self.assertNotIn("lastError", action)

    def test_the_next_action_clears_it(self):
        main = read(os.path.join(UI, "main.qml"))
        for fn in ("act", "forget"):
            body = re.search(rf"function {fn}\([^)]*\)\s*\{{(.*?)\n    \}}", main, re.S).group(1)
            self.assertIn('actionError = "";', body, fn)

    def test_the_popup_shows_it(self):
        full = read(os.path.join(UI, "FullRepresentation.qml"))
        self.assertIn("text: root.actionError", full)

    def test_no_polkit_agent_is_said(self):
        # Parity with the Qt tray; on Plasma the KDE agent is normally there.
        action = self.action_branch()
        self.assertIn("no authentication agent", action)
        self.assertIn("polkit-kde-agent-1", action)

    def test_modem_reset_reports_missing_polkit_agent(self):
        main = read(os.path.join(UI, "main.qml"))
        start = main.index('if (kind === "modem_reset")')
        end = main.index('if (kind === "services"', start)
        branch = main[start:end]
        self.assertIn("code === 127", branch)
        self.assertIn("no authentication agent", branch)
        self.assertIn("actionError =", branch)
        self.assertIn("polkit-kde-agent-1", branch)


class Time(unittest.TestCase):
    """The Time section (Hammunition D-058). The same two guarantees as the
    switches: reading never prompts, changing always does. Its wording and
    rules are timelogic.js, held to the Qt tray's by test_time_parity."""

    MODES = ["auto", "prefer-gps", "ntp-only", "gps-only"]

    def main(self):
        return read(os.path.join(UI, "main.qml"))

    def full(self):
        return read(os.path.join(UI, "FullRepresentation.qml"))

    def set_time_mode(self):
        found = re.search(r"function setTimeMode\([^)]*\)\s*\{(.*?)\n    \}", self.main(), re.S)
        self.assertIsNotNone(found, "setTimeMode() is gone or was renamed")
        return found.group(1)

    def test_the_time_poll_never_goes_through_pkexec(self):
        refresh = re.search(r"function refresh\(\)\s*\{(.*?)\n    \}", self.main(), re.S)
        self.assertIn('helper + " time state"', refresh.group(1))
        self.assertNotIn("pkexec", refresh.group(1))

    def test_a_mode_change_always_goes_through_pkexec_by_its_path(self):
        self.assertIn('"/usr/bin/pkexec " + helper + " time mode " + mode', self.set_time_mode())

    def test_only_the_engines_four_modes_can_reach_the_helper(self):
        found = re.search(r"readonly property var timeModes: \[([^\]]*)\]", self.main())
        self.assertIsNotNone(found)
        self.assertEqual(re.findall(r'"([^"]+)"', found.group(1)), self.MODES)
        body = self.set_time_mode()
        # The guard comes before the command is built.
        self.assertLess(body.index("timeModes.indexOf(mode) === -1"), body.index("exec.run"))

    def test_a_mode_change_clears_the_last_action_error(self):
        self.assertIn('actionError = "";', self.set_time_mode())

    def test_the_time_poll_has_its_own_error(self):
        main = read(os.path.join(UI, "main.qml"))
        self.assertIn('property string timeError: ""', main)
        branch = main[main.index('if (kind === "time")') : main.index('if (kind === "modem")')]
        self.assertIn("timeError = out.error", branch)
        self.assertNotIn("lastError", branch)
        self.assertNotIn("actionError", branch)
        self.assertIn("text: root.timeError", self.full())

    def test_the_library_is_imported_where_it_is_used(self):
        for text in (self.main(), self.full()):
            self.assertIn('import "timelogic.js" as TimeLogic', text)
        self.assertTrue(os.path.exists(os.path.join(UI, "timelogic.js")))

    def test_the_library_is_a_pragma_library_with_a_licence_header(self):
        js = read(os.path.join(UI, "timelogic.js"))
        self.assertTrue(js.startswith(".pragma library\n"))
        self.assertIn("SPDX-License-Identifier: GPL-3.0-or-later", js)
        # A library script has no QML context: an i18n call in it would be
        # a ReferenceError on the panel, so it only ever calls tr().
        self.assertNotRegex(js, r"\bi18n\(")

    def test_the_section_is_in_the_popup(self):
        full = self.full()
        self.assertIn('i18n("Time")', full)
        self.assertIn("model: root.timeModes", full)
        self.assertIn("root.setTimeMode(", full)
        self.assertIn("TimeLogic.headline(root.timeState, root.timeUnsupported, root.tr)", full)
        self.assertIn("TimeLogic.notes(root.timeState, root.tr)", full)

    def test_greyed_and_disabled_follow_the_shared_rules(self):
        main = self.main()
        self.assertIn("TimeLogic.greyed(timeState)", main)
        self.assertIn("TimeLogic.canChoose(timeState, timeUnsupported)", main)
        full = self.full()
        self.assertIn("opacity: root.timeGreyed ? 0.6 : 1.0", full)
        self.assertIn("enabled: !root.acting && root.timeChoosable", full)

    def test_a_dismissed_prompt_leaves_the_reported_mode_checked(self):
        full = self.full()
        self.assertIn("checked = Qt.binding(() => root.timeState !== null && root.timeState.mode === modelData)", full)

    def test_no_rtc_is_in_the_tooltip(self):
        tip = self.main()[self.main().index("toolTipSubText:"):]
        self.assertIn("TimeLogic.rtcNote(timeState, root.tr)", tip)

    def test_parking_gps_while_ntpsec_uses_it_asks_inline_first(self):
        main = self.main()
        full = self.full()
        act = re.search(r"function act\([^)]*\)\s*\{(.*?)\n    \}", main, re.S).group(1)
        self.assertIn("TimeLogic.gpsParkNeedsConfirm(device, timeState)", act)
        self.assertLess(act.index("gpsParkConfirming = device"), act.index("exec.run"))
        confirm = re.search(r"function confirmGpsPark\(\)\s*\{(.*?)\n    \}", main, re.S).group(1)
        self.assertIn("pkexec", confirm)
        self.assertIn("park ", confirm)
        cancel = re.search(r"function cancelGpsPark\(\)\s*\{(.*?)\n    \}", main, re.S).group(1)
        self.assertIn("gpsParkConfirming = null", cancel)
        self.assertNotIn("exec.run", cancel)
        self.assertIn("root.gpsParkConfirming !== null", full)
        self.assertIn("TimeLogic.gpsParkConfirmText(root.timeState, root.tr)", full)
        self.assertIn("TimeLogic.gpsParkConfirmButtons(root.tr).yes", full)
        self.assertIn("TimeLogic.gpsParkConfirmButtons(root.tr).no", full)
        self.assertIn("root.confirmGpsPark()", full)
        self.assertIn("root.cancelGpsPark()", full)


def Controls_js_uplink():
    js = read(os.path.join(UI, "controlslogic.js"))
    out = ""
    for name in ("uplinkPollArgv", "uplinkArgv"):
        start = js.index(f"function {name}(")
        out += js[start : js.index("\n}\n", start)]
    return out


class Controls(unittest.TestCase):
    """The Controls panel (helper contract v1). The same two guarantees as
    the switches: reading never prompts, and a system-scope change always
    does. Its wording and rules are controlslogic.js, held to the Qt tray's
    by test_controls_parity."""

    def main(self):
        return read(os.path.join(UI, "main.qml"))

    def full(self):
        return read(os.path.join(UI, "FullRepresentation.qml"))

    def refresh(self):
        found = re.search(r"function refresh\(\)\s*\{(.*?)\n    \}", self.main(), re.S)
        self.assertIsNotNone(found, "refresh() is gone or was renamed")
        return found.group(1)

    def test_one_tick_asks_for_all_five_documents_and_never_through_pkexec(self):
        body = self.refresh()
        for verb in (" state", " time state", " services state", " radio state", " uplink state"):
            self.assertIn(f'helper + "{verb}"', body)
        self.assertNotIn("pkexec", body)

    def test_a_system_service_goes_through_pkexec_by_its_path(self):
        self.assertIn('Controls.serviceArgv("/usr/bin/pkexec", helper, row, verb)', self.main())

    def test_a_radio_never_does(self):
        found = re.search(r"function setRadio\([^)]*\)\s*\{(.*?)\n    \}", self.main(), re.S)
        self.assertIsNotNone(found, "setRadio() is gone or was renamed")
        self.assertNotIn("pkexec", found.group(1))
        self.assertIn("Controls.radioArgv(helper, row, on)", found.group(1))

    def test_nothing_reaches_the_shell_string_unchecked(self):
        # The command is a shell string, so the argv comes only from the
        # library that refuses anything the helper would not accept.
        main = self.main()
        run = re.search(r"function runControl\([^)]*\)\s*\{(.*?)\n    \}", main, re.S).group(1)
        self.assertIn("exec.run(words.join(\" \"))", run)
        for fn in ("setService", "setRadio"):
            body = re.search(rf"function {fn}\([^)]*\)\s*\{{(.*?)\n    \}}", main, re.S).group(1)
            self.assertLess(body.index("Controls."), body.index("runControl("), fn)
            self.assertIn("catch", body, fn)
            self.assertNotIn("exec.run", body, fn)

    def test_each_poll_has_its_own_error_and_flag(self):
        main = self.main()
        for name in ("servicesError", "radiosError", "servicesUnsupported", "radiosUnsupported"):
            self.assertIn("property", main[main.index(name) - 30 : main.index(name)])
        branch = main[main.index('if (kind === "services" || kind === "radios" || kind === "uplink")') : main.index('if (kind === "control")')]
        self.assertNotIn("lastError", branch)
        self.assertNotIn("actionError", branch)
        self.assertNotIn("timeError", branch)

    def test_a_failed_verb_takes_back_only_its_own_request(self):
        main = self.main()
        control = main[main.index('if (kind === "control")') : main.index('if (kind === "devices")')]
        self.assertIn("Controls.directError(code, stderr, root.tr)", control)
        self.assertIn("dropInflight()", control)
        # A pkexec verb (a system service) is an action: a dismissed prompt
        # takes the request back too.
        action = main[main.index("if (inflight.length > 0)") :]
        self.assertIn("dropInflight()", action[:200])

    def test_a_poll_only_drops_the_request_when_it_started_after_the_last_verb_ended(self):
        main = self.main()
        branch = main[main.index('if (kind === "services" || kind === "radios" || kind === "uplink")') : main.index('if (kind === "control")')]
        self.assertIn("Controls.pendingFresh(started, epoch, acting)", branch)
        # The decision comes before either early return, so a failed poll
        # and a missing helper are covered too.
        self.assertLess(branch.index("pendingFresh"), branch.index("if (out.keep)"))
        # A poll that began before a verb ended is followed by another.
        self.assertIn("started !== epoch", branch)
        # The epoch moves when a verb begins and when it ends, either way.
        run = re.search(r"function runControl\([^)]*\)\s*\{(.*?)\n    \}", main, re.S).group(1)
        self.assertIn("epoch += 1", run)
        self.assertEqual(main.count("epoch += 1"), 3)
        # The epoch a poll started in is recorded once, not overwritten by a
        # second request while the first is still running.
        start = re.search(r"function startPoll\([^)]*\)\s*\{(.*?)\n    \}", main, re.S).group(1)
        self.assertIn("hasOwnProperty(kind)", start)
        body = re.search(r"function dropPending\([^)]*\)\s*\{(.*?)\n    \}", main, re.S).group(1)
        self.assertNotIn("if (acting) return;", body)

    def test_the_library_is_imported_where_it_is_used(self):
        for text in (self.main(), self.full()):
            self.assertIn('import "controlslogic.js" as Controls', text)

    def test_the_library_is_a_pragma_library_with_a_licence_header(self):
        js = read(os.path.join(UI, "controlslogic.js"))
        self.assertTrue(js.startswith(".pragma library\n"))
        self.assertIn("SPDX-License-Identifier: GPL-3.0-or-later", js)
        self.assertNotRegex(js, r"\bi18n\(")

    def test_the_panel_is_one_panel_with_three_groups_and_a_scroll(self):
        full = self.full()
        self.assertIn("root.controlStrings.heading", full)
        for group in ("group_devices", "group_services", "group_radios"):
            self.assertIn(f"root.controlStrings.{group}", full)
        self.assertIn("PlasmaComponents.ScrollView", full)
        self.assertNotIn('i18n("Radio devices")', full)
        self.assertIn("Controls.strings(tr)", self.main())

    def test_each_service_has_a_running_switch_and_a_login_checkbox(self):
        full = self.full()
        self.assertIn("PlasmaComponents.CheckBox", full)
        self.assertIn("root.controlStrings.login_label", full)
        self.assertIn("root.setService(row, Controls.runVerb(row))", full)
        self.assertIn("root.setService(row, Controls.loginVerb(row))", full)
        self.assertIn("root.setRadio(row, wantOn)", full)

    def test_the_rows_drawn_are_the_pending_overlay_not_the_helpers_rows(self):
        main, full = self.main(), self.full()
        self.assertIn("Controls.effectiveServices(servicesRows, pending)", main)
        self.assertIn("Controls.effectiveRadios(radiosRows, pending)", main)
        self.assertIn("root.effectiveServices", full)
        self.assertIn("root.effectiveRadios", full)
        self.assertNotIn("root.servicesRows", full)
        self.assertNotIn("root.radiosRows", full)

    def test_unchanged_poll_rows_keep_their_existing_array(self):
        main = self.main()
        for rows, replacement in (
            ("devices", "nextDevices"),
            ("servicesRows", "nextServicesRows"),
            ("radiosRows", "nextRadiosRows"),
        ):
            with self.subTest(rows=rows):
                self.assertRegex(
                    main,
                    rf"if\s*\(!Controls\.sameRows\({rows}, {replacement}\)\)\s*"
                    rf"{rows}\s*=\s*{replacement}\s*;",
                )

    def test_unchanged_effective_rows_keep_their_cached_array(self):
        main = self.main()
        for name, cache, helper, rows in (
            ("Services", "effectiveServicesCache", "effectiveServices", "servicesRows"),
            ("Radios", "effectiveRadiosCache", "effectiveRadios", "radiosRows"),
        ):
            with self.subTest(name=name):
                self.assertIn(f"property var {cache}: null", main)
                match = re.search(
                    rf"function effective{name}Rows\(\)\s*\{{(.*?)\n    \}}",
                    main,
                    re.S,
                )
                self.assertIsNotNone(match, f"effective{name}Rows() is gone or was renamed")
                body = match.group(1)
                self.assertIn(f"Controls.{helper}({rows}, pending)", body)
                self.assertIn(f"Controls.sameRows({cache}, next)", body)
                self.assertIn(f"{cache} = next", body)

    def test_a_dismissed_prompt_leaves_the_truth_checked(self):
        full = self.full()
        self.assertIn("checked = Qt.binding(() => Controls.runChecked(modelData))", full)
        self.assertIn("checked = Qt.binding(() => Controls.loginChecked(modelData))", full)
        self.assertIn("checked = Qt.binding(() => modelData.enabled)", full)

    def test_an_absent_radio_and_a_missing_service_are_disabled_by_the_shared_rules(self):
        full = self.full()
        self.assertIn("enabled: Controls.radioEnabled(modelData, root.acting)", full)
        self.assertIn("enabled: Controls.runEnabled(modelData, root.acting)", full)
        self.assertIn("enabled: Controls.loginEnabled(modelData, root.acting)", full)

    def uplink_fn(self, name):
        found = re.search(rf"function {name}\([^)]*\)\s*\{{(.*?)\n    \}}", self.main(), re.S)
        self.assertIsNotNone(found, f"{name}() is gone or was renamed")
        return found.group(1)

    def test_the_uplink_never_goes_through_pkexec_or_sudo(self):
        for fn in ("setUplink", "confirmUplink", "cancelUplink", "runUplink", "setUplinkDuration"):
            body = self.uplink_fn(fn)
            self.assertNotIn("pkexec", body, fn)
            self.assertNotIn("sudo", body, fn)
        self.assertIn("Controls.uplinkArgv(helper, mode, uplinkDuration)", self.uplink_fn("runUplink"))
        self.assertNotIn("pkexec", Controls_js_uplink())
        self.assertNotIn("sudo", Controls_js_uplink())

    def test_cell_first_asks_before_anything_runs_and_auto_never_does(self):
        body = self.uplink_fn("setUplink")
        self.assertIn("Controls.uplinkNeedsConfirm(mode)", body)
        ask = body[body.index("Controls.uplinkNeedsConfirm(mode)") :]
        self.assertLess(ask.index("uplinkConfirming = mode"), ask.index("return;"))
        self.assertLess(ask.index("return;"), ask.index("runUplink(mode)"))
        # Nothing but the question's yes reaches runUplink for Cell first.
        self.assertIn("runUplink(mode)", self.uplink_fn("confirmUplink"))
        self.assertNotIn("runUplink", self.uplink_fn("cancelUplink"))
        self.assertNotIn("exec.run", body)

    def test_the_uplink_goes_through_the_same_checked_runner_as_a_radio(self):
        self.assertIn("runControl(words, Controls.uplinkPending(mode))", self.uplink_fn("runUplink"))
        self.assertIn("catch", self.uplink_fn("runUplink"))
        self.assertNotIn("exec.run", self.uplink_fn("runUplink"))

    def test_the_uplink_rows_drawn_are_the_pending_overlay(self):
        main, full = self.main(), self.full()
        self.assertIn("Controls.effectiveUplink(uplinkRow, pending)", main)
        self.assertIn("root.effectiveUplink", full)
        self.assertNotIn("root.uplinkRow", full)
        self.assertIn("property var effectiveUplinkCache: null", main)
        self.assertRegex(main, r"if\s*\(!Controls\.sameRows\(uplinkRow, out\.doc\)\)\s*uplinkRow\s*=\s*out\.doc\s*;")

    def test_the_duration_defaults_from_the_shared_library(self):
        self.assertIn("property string uplinkDuration: Controls.UPLINK_DEFAULT_DURATION", self.main())
        self.assertIn("Controls.UPLINK_DURATIONS", self.full())

    def test_the_uplink_group_sits_between_the_radios_and_time(self):
        full = self.full()
        self.assertLess(full.index("group_radios"), full.index("group_uplink"))
        self.assertLess(full.index("group_uplink"), full.index('i18n("Time")'))
        self.assertIn("Controls.uplinkIndicator(root.effectiveUplink, root.nowEpoch, root.tr)", full)
        self.assertIn("root.confirmUplink()", full)
        self.assertIn("root.cancelUplink()", full)
        self.assertIn("root.setUplink(wanted)", full)
        self.assertIn("root.controlStrings.reading_uplink", full)
        self.assertIn("enabled: root.effectiveUplink !== null && Controls.uplinkEnabled(root.effectiveUplink, root.acting)", full)

    def test_a_declined_question_leaves_the_truth_checked(self):
        self.assertIn(
            "checked = Qt.binding(() => root.effectiveUplink !== null && Controls.uplinkChecked(root.effectiveUplink, modelData))",
            self.full(),
        )

    # -- Network Repair: one click, an icon that changes -------------------

    def test_the_applet_knows_when_network_repair_is_on(self):
        self.assertRegex(
            self.main(),
            r"readonly property bool repairActive:\s*effectiveUplink !== null && Controls\.repairActive\(effectiveUplink\)",
        )

    def test_the_compact_icon_swaps_to_the_repair_art_and_is_not_hidden(self):
        compact = read(os.path.join(UI, "CompactRepresentation.qml"))
        self.assertIn('"../icons/hammunition-devices-repair.svg"', compact)
        self.assertLess(compact.index("root.repairActive"), compact.index("root.anyParked"))
        self.assertRegex(self.main(), r"Plasmoid\.status:\s*root\.anyParked \|\| root\.repairActive")

    def test_the_tooltip_says_network_repair_and_until_when(self):
        main = self.main()
        tip = main[main.index("toolTipSubText:") : main.index("compactRepresentation:")]
        self.assertIn("Controls.repairTooltip(effectiveUplink, root.nowEpoch, root.tr)", tip)

    def test_a_right_click_action_toggles_it_and_opens_the_question(self):
        main = self.main()
        start = main.index("Plasmoid.contextualActions")
        action = main[start : main.index("compactRepresentation:")]
        self.assertIn("PlasmaCore.Action", action)
        self.assertIn("root.controlStrings.repair_label", action)
        self.assertIn("checked: root.repairActive", action)
        self.assertIn("onTriggered: root.toggleRepair()", action)
        body = self.uplink_fn("toggleRepair")
        self.assertIn("Controls.repairNextMode(effectiveUplink)", body)
        self.assertIn("setUplink(", body)
        # Turning it on asks, in the popup, so the popup must be open to show it.
        self.assertIn("expanded = true", body)
        for word in ("pkexec", "sudo", "exec.run"):
            self.assertNotIn(word, body)

    def test_the_popup_leads_with_a_network_repair_button(self):
        full = self.full()
        button = full.index("root.controlStrings.repair_label")
        self.assertLess(button, full.index("root.controlStrings.group_devices"))
        self.assertIn("root.toggleRepair();", full)
        self.assertIn("checked = Qt.binding(() => root.repairActive);", full)
        self.assertIn(
            "enabled: root.effectiveUplink !== null && Controls.repairEnabled(root.effectiveUplink, root.acting)", full
        )
        self.assertIn("checked: root.repairActive", full)
        # The question shows beside the button as well as in the Uplink group.
        self.assertEqual(full.count("root.confirmUplink()"), 2)
        self.assertEqual(full.count("root.cancelUplink()"), 2)
        self.assertLess(full.index("root.confirmUplink()"), full.index("root.controlStrings.group_devices"))

    def test_no_file_the_owner_reads_says_cell_first(self):
        names = sorted(os.listdir(UI))
        self.assertIn("main.qml", names)
        for name in names:
            self.assertIsNone(re.search("cell first", read(os.path.join(UI, name)), re.I), name)

    def test_a_helper_without_the_verb_is_one_line_per_group(self):
        full = self.full()
        self.assertEqual(full.count("text: root.controlStrings.update"), 3)
        self.assertIn("root.servicesUnsupported", full)
        self.assertIn("root.radiosUnsupported", full)
        self.assertIn("root.uplinkUnsupported", full)

    def test_only_one_network_repair_confirmation_renders_at_a_time(self):
        main, full = self.main(), self.full()
        self.assertIn('property string uplinkConfirmSource: ""', main)
        self.assertIn('setUplink(next, "top")', self.uplink_fn("toggleRepair"))
        self.assertIn("uplinkConfirmSource =", self.uplink_fn("setUplink"))
        self.assertIn('uplinkConfirmSource = ""', self.uplink_fn("confirmUplink"))
        self.assertIn('uplinkConfirmSource = ""', self.uplink_fn("cancelUplink"))
        vis_lines = re.findall(r"visible:[^\n]*uplinkConfirming[^\n]*", full)
        self.assertEqual(len(vis_lines), 2)
        self.assertTrue(any('root.uplinkConfirmSource === "top"' in line for line in vis_lines))
        self.assertTrue(any('root.uplinkConfirmSource === "uplink"' in line for line in vis_lines))

    def test_modem_resetting_state_is_separate_from_acting(self):
        main, full = self.main(), self.full()
        self.assertIn("property bool modemResetting: false", main)
        reset_body = self.uplink_fn("resetModem")
        self.assertIn("modemResetting = true", reset_body)
        branch = main[main.index('if (kind === "modem_reset")') : main.index('if (kind === "services"')]
        self.assertIn("modemResetting = false", branch)
        self.assertIn(
            "text: root.modemResetting ? Controls.modemStrings(root.tr).modem_resetting : Controls.modemStrings(root.tr).modem_reset",
            full,
        )
        self.assertNotIn("root.acting ? Controls.modemStrings", full)

    def test_reactive_now_epoch_and_refresh_on_open(self):
        main, full = self.main(), self.full()
        self.assertIn("property double nowEpoch: Date.now() / 1000", main)
        self.assertIn("nowEpoch = Date.now() / 1000", self.refresh())
        self.assertIn("onExpandedChanged: if (expanded) root.refresh()", main)
        self.assertNotIn("Date.now()", full)
        self.assertNotIn("repairTooltip(effectiveUplink, Date.now()", main)


_FULL_LINE_COMMENT_RE = re.compile(r"^[ \t]*//")
_SPDX_HEADER_RE = re.compile(
    r"\A/\*\n(?: \*(?: [^\n]*)?\n)* \* SPDX-License-Identifier: [^\n]*\n(?: \*(?: [^\n]*)?\n)* \*/\n"
)
_FORBIDDEN_LINE_BREAKS = ("\r", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029")
_FULL_ALLOWED_BACKTICK_LINES = (
    '                explanation: i18n("Run `hammunition hardware apply` to install the helper and the polkit action that authorises it.")',
)


def active_qml_after_spdx(source: str, *, allowed_backtick_lines: tuple[str, ...] = ()) -> str:
    """Strip the leading SPDX block comment and enforce single-line QML invariants."""
    match = _SPDX_HEADER_RE.match(source)
    if not match:
        raise AssertionError("QML file must begin with an SPDX block comment header")
    header_inner = match.group(0)[2:-3]
    if "/*" in header_inner or "*/" in header_inner:
        raise AssertionError("SPDX header must be a single block comment")
    if any(ch in source for ch in _FORBIDDEN_LINE_BREAKS):
        raise AssertionError("QML file must use LF line endings without non-LF line breaks")
    body = source[match.end() :]
    if "/*" in body or "*/" in body:
        raise AssertionError("QML file must not contain block comments after the SPDX header")
    for line in _drop_comments(body.splitlines()):
        if line.rstrip(" \t").endswith("\\"):
            raise AssertionError(f"QML line continuation is forbidden: {line.strip()!r}")
        if "`" in line and line not in allowed_backtick_lines:
            raise AssertionError(f"unexpected backtick in QML: {line.strip()!r}")
    return body


def _drop_comments(lines: list[str]) -> list[str]:
    return [line for line in lines if line.strip() and not _FULL_LINE_COMMENT_RE.match(line)]


def _assert_plain_prop_lines(lines: list[str], label: str) -> None:
    for line in lines:
        if any(tok in line for tok in ("`", "/*", "*/", "{", "}")) or line.rstrip(" \t").endswith("\\"):
            raise AssertionError(f"unexpected syntax in {label}: {line.strip()!r}")


def _panel_wrapper_blocks(section: str) -> tuple[list[str], list[tuple[int, int]]]:
    lines = section.splitlines()
    starts = [
        i
        for i in range(len(lines) - 1)
        if re.fullmatch(r" {8}ColumnLayout \{[ \t]*", lines[i])
        and re.fullmatch(r" {12}id: panel[ \t]*", lines[i + 1])
    ]
    if len(starts) != 1:
        raise AssertionError(f"expected 1 panel ColumnLayout at 8-space indent, found {len(starts)}")
    start = starts[0]
    end = next(
        (i for i in range(start + 2, len(lines)) if re.fullmatch(r" {8}\}[ \t]*", lines[i])),
        None,
    )
    if end is None:
        raise AssertionError("panel ColumnLayout closing brace not found")
    panel = lines[start : end + 1]
    blocks, i = [], 0
    while i < len(panel):
        if re.fullmatch(r" {12}ColumnLayout \{[ \t]*", panel[i]):
            close = next(
                (j for j in range(i + 1, len(panel)) if re.fullmatch(r" {12}\}[ \t]*", panel[j])),
                None,
            )
            if close is None:
                raise AssertionError("unclosed 12-space ColumnLayout block")
            blocks.append((i, close))
            i = close + 1
        else:
            i += 1
    return panel, blocks


def extract_radio_group_block(section: str, model_line: str) -> tuple[list[str], list[str], list[str]]:
    """Extract (container_props, delegate_props, toggled_lines) for one radio wrapper."""
    panel, blocks = _panel_wrapper_blocks(section)
    matches = [
        (s, e)
        for s, e in blocks
        if any(line.rstrip(" \t") == model_line for line in _drop_comments(panel[s : e + 1]))
    ]
    if len(matches) != 1:
        raise AssertionError(
            f"expected 1 wrapper ColumnLayout containing {model_line.strip()!r}, found {len(matches)}"
        )
    s, e = matches[0]
    block = panel[s : e + 1]

    def find_one(pattern: str, lo: int, hi: int, label: str) -> int:
        hits = [i for i in range(lo, hi) if re.fullmatch(pattern, block[i])]
        if len(hits) != 1:
            raise AssertionError(f"expected 1 {label} line, found {len(hits)}")
        return hits[0]

    rep = find_one(r" {16}Repeater \{[ \t]*", 1, len(block) - 1, "Repeater")
    dlg = find_one(
        r" {20}delegate: PlasmaComponents\.RadioButton \{[ \t]*",
        rep + 1,
        len(block) - 1,
        "RadioButton delegate",
    )
    tog = find_one(r" {24}onToggled: \{[ \t]*", dlg + 1, len(block) - 1, "onToggled")
    tog_end = next(
        (i for i in range(tog + 1, len(block) - 1) if re.fullmatch(r" {24}\}[ \t]*", block[i])),
        None,
    )
    if tog_end is None:
        raise AssertionError("unclosed onToggled block")
    trailing = _drop_comments(block[tog_end + 1 : -1])
    if len(trailing) != 2 or not (
        re.fullmatch(r" {20}\}[ \t]*", trailing[0]) and re.fullmatch(r" {16}\}[ \t]*", trailing[1])
    ):
        raise AssertionError("unexpected trailing lines after onToggled in radio wrapper")

    container_props = _drop_comments(block[1:rep])
    repeater_props = _drop_comments(block[rep + 1 : dlg])
    delegate_props = _drop_comments(block[dlg + 1 : tog])
    toggled_lines = _drop_comments(block[tog + 1 : tog_end])
    if not any(line.rstrip(" \t") == model_line for line in repeater_props):
        raise AssertionError(f"model line not directly inside Repeater: {model_line.strip()!r}")
    for label, slice_lines in (
        ("container_props", container_props),
        ("repeater_props", repeater_props),
        ("delegate_props", delegate_props),
        ("toggled_lines", toggled_lines),
    ):
        _assert_plain_prop_lines(slice_lines, label)
    return container_props, delegate_props, toggled_lines


def _find_anchored_line(lines: list[str], indent: int, text: str) -> int | None:
    pattern = rf" {{{indent}}}{re.escape(text)}(?:[ \t]*//[^\n]*)?"
    return next((i for i, line in enumerate(lines) if re.fullmatch(pattern, line)), None)


class RadioGroups(unittest.TestCase):
    """Regression tests for Plasma radio button exclusive groups (#77).

    In Qt Quick Controls 2, RadioButton defaults to autoExclusive: true and
    groups siblings that share the same direct parent Item. Repeater delegates
    are parented directly to the Repeater's parent, so putting both Repeaters
    directly inside the main panel ColumnLayout placed Uplink and Time in one
    shared exclusive group.
    """

    UPLINK_SPEC = (
        "                    model: (root.helperMissing || root.uplinkUnsupported || root.effectiveUplink === null || !root.effectiveUplink.present) ? [] : Controls.UPLINK_MODES",
        "visible: !root.helperMissing && !root.uplinkUnsupported && root.effectiveUplink !== null && root.effectiveUplink.present",
        "checked: root.effectiveUplink !== null && Controls.uplinkChecked(root.effectiveUplink, modelData)",
        "checked = Qt.binding(() => root.effectiveUplink !== null && Controls.uplinkChecked(root.effectiveUplink, modelData));",
        "root.setUplink(wanted);",
    )
    TIME_SPEC = (
        "                    model: root.timeModes",
        "visible: !root.helperMissing && !root.timeUnsupported && root.timeState !== null",
        "checked: root.timeState !== null && root.timeState.mode === modelData",
        "checked = Qt.binding(() => root.timeState !== null && root.timeState.mode === modelData);",
        "root.setTimeMode(wanted);",
    )

    def assert_radio_groups(self, qml_source: str) -> None:
        body = active_qml_after_spdx(qml_source, allowed_backtick_lines=_FULL_ALLOWED_BACKTICK_LINES)
        active = _drop_comments(body.splitlines())
        radio_lines = [line for line in active if "PlasmaComponents.RadioButton" in line]
        self.assertEqual(len(radio_lines), 2, "expected exactly 2 PlasmaComponents.RadioButton lines")
        self.assertFalse(
            any(re.search(r"\bautoExclusive\s*:\s*true\b", line) for line in active),
            "FullRepresentation.qml must not enable autoExclusive: true",
        )

        panel, blocks = _panel_wrapper_blocks(body)
        ranges = []
        for model_line, visible, checked, rebind, call in (self.UPLINK_SPEC, self.TIME_SPEC):
            matched = [
                (s, e)
                for s, e in blocks
                if any(line.rstrip(" \t") == model_line for line in _drop_comments(panel[s : e + 1]))
            ]
            self.assertEqual(len(matched), 1)
            ranges.append(matched[0])
            container, delegate, toggled = extract_radio_group_block(body, model_line)

            self.assertFalse(
                any(re.match(r"^[ \t]*id\s*:\s*panel\b", line) for line in container),
                "radio wrapper ColumnLayout must not be panel",
            )
            for prop in ("Layout.fillWidth: true", "spacing: Kirigami.Units.smallSpacing", visible):
                self.assertIsNotNone(
                    _find_anchored_line(container, 16, prop),
                    f"missing direct container property: {prop}",
                )
            self.assertTrue(
                any(re.fullmatch(r" {24}autoExclusive: false(?:[ \t]*//[^\n]*)?", line) for line in delegate),
                "RadioButton delegate must set active autoExclusive: false",
            )
            self.assertIsNotNone(
                _find_anchored_line(delegate, 24, checked),
                f"missing RadioButton checked binding: {checked}",
            )
            rebind_idx = _find_anchored_line(toggled, 28, rebind)
            call_idx = _find_anchored_line(toggled, 28, call)
            self.assertIsNotNone(rebind_idx, f"missing checked rebind in onToggled: {rebind}")
            self.assertIsNotNone(call_idx, f"missing handler call in onToggled: {call}")
            self.assertLess(rebind_idx, call_idx)
        self.assertNotEqual(ranges[0], ranges[1], "Uplink and Time wrappers must be distinct ColumnLayout blocks")

    def assert_main_radio_noops(self, main_source: str) -> None:
        active_source = active_qml_after_spdx(main_source)
        for name, guard, downstream in (
            (
                "setUplink",
                "if (Controls.uplinkChecked(effectiveUplink, mode)) return;",
                (
                    "if (Controls.uplinkNeedsConfirm(mode)) {",
                    "runUplink(mode);",
                ),
            ),
            (
                "setTimeMode",
                "if (timeState && timeState.mode === mode) return;",
                ('exec.run("/usr/bin/pkexec " + helper + " time mode " + mode);',),
            ),
        ):
            matches = re.findall(
                rf"^ {{4}}function {name}\([^)]*\) \{{\n(.*?)\n {{4}}\}}[ \t]*$",
                active_source,
                re.MULTILINE | re.DOTALL,
            )
            self.assertEqual(len(matches), 1, f"expected 1 {name} function in main.qml")
            lines = _drop_comments(matches[0].splitlines())
            guard_idx = _find_anchored_line(lines, 8, guard)
            self.assertIsNotNone(guard_idx, f"missing no-op guard in {name}")
            for stmt in downstream:
                idx = _find_anchored_line(lines, 8, stmt)
                self.assertIsNotNone(idx, f"missing {stmt!r} in {name}")
                self.assertLess(guard_idx, idx)

    def test_uplink_and_time_radio_groups_are_isolated_and_state_driven(self):
        self.assert_radio_groups(read(os.path.join(UI, "FullRepresentation.qml")))

    def test_clicking_already_checked_radio_noops_in_main(self):
        self.assert_main_radio_noops(read(os.path.join(UI, "main.qml")))

    def test_radio_group_checks_reject_regressions_and_decoys(self):
        full = read(os.path.join(UI, "FullRepresentation.qml"))
        uplink_fill = (
            "                Layout.fillWidth: true\n"
            "                spacing: Kirigami.Units.smallSpacing\n"
            "                visible: !root.helperMissing && !root.uplinkUnsupported"
        )
        uplink_wrapper_re = (
            r" {12}ColumnLayout \{\n {16}Layout\.fillWidth: true\n {16}spacing: Kirigami\.Units\.smallSpacing\n"
            r" {16}visible: !root\.helperMissing && !root\.uplinkUnsupported[^\n]*\n\n"
            r"( {16}Repeater \{[\s\S]*?\n {16}\})\n {12}\}"
        )
        time_wrapper_re = (
            r" {12}ColumnLayout \{\n {16}Layout\.fillWidth: true\n {16}spacing: Kirigami\.Units\.smallSpacing\n"
            r" {16}visible: !root\.helperMissing && !root\.timeUnsupported[^\n]*\n\n"
            r"( {16}Repeater \{[\s\S]*?\n {16}\})\n {12}\}"
        )
        uplink_wrapper = re.search(uplink_wrapper_re, full)
        time_wrapper = re.search(time_wrapper_re, full)
        self.assertIsNotNone(uplink_wrapper)
        self.assertIsNotNone(time_wrapper)
        copied_panel_template = (
            "    property string decoyPanel: `\n"
            "        ColumnLayout {\n"
            "            id: panel\n"
            f"{uplink_wrapper.group(0)}\n"
            f"{time_wrapper.group(0)}\n"
            "        }\n"
            "    `\n"
        )
        stripped_live_radios = re.sub(time_wrapper_re, "", re.sub(uplink_wrapper_re, "", full, count=1), count=1)
        unwrapped_both_radios = re.sub(
            time_wrapper_re,
            lambda m: re.sub(r"^ {4}", "", m.group(1), flags=re.MULTILINE),
            re.sub(
                uplink_wrapper_re,
                lambda m: re.sub(r"^ {4}", "", m.group(1), flags=re.MULTILINE),
                full,
                count=1,
            ),
            count=1,
        )
        mutations = {
            "line_comment": full.replace("autoExclusive: false", "// autoExclusive: false", 1),
            "block_comment": full.replace("autoExclusive: false", "/* autoExclusive: false */", 1),
            "double_quoted_decoy": full.replace(
                "autoExclusive: false", 'property string decoy: "autoExclusive: false"', 1
            ),
            "single_quoted_decoy": full.replace(
                "autoExclusive: false", "property string decoy: 'autoExclusive: false'", 1
            ),
            "nested_template_decoy": full.replace(
                "autoExclusive: false", "property string decoy: `prefix ${`autoExclusive: false`}`", 1
            ),
            "regex_template_decoy": full.replace(
                "autoExclusive: false",
                "property string decoy: `prefix ${/[}]/.test(x) ? `autoExclusive: false` : ''}`",
                1,
            ),
            "auto_exclusive_true": full.replace(
                "autoExclusive: false",
                "autoExclusive: false\n                        autoExclusive: true",
                1,
            ),
            "commented_container_fill": full.replace(
                uplink_fill,
                uplink_fill.replace("Layout.fillWidth: true", "// Layout.fillWidth: true"),
                1,
            ),
            "decoy_container_fill": full.replace(
                uplink_fill,
                uplink_fill.replace("Layout.fillWidth: true", 'property string decoy: "Layout.fillWidth: true"'),
                1,
            ),
            "unwrapped_uplink_repeater": re.sub(
                uplink_wrapper_re,
                lambda m: re.sub(r"^ {4}", "", m.group(1), flags=re.MULTILINE),
                full,
                count=1,
            ),
            "unwrapped_time_repeater": re.sub(
                time_wrapper_re,
                lambda m: re.sub(r"^ {4}", "", m.group(1), flags=re.MULTILINE),
                full,
                count=1,
            ),
            "template_copied_panel_removed_live": stripped_live_radios.replace(
                "        ColumnLayout {\n            id: panel\n",
                copied_panel_template + "        ColumnLayout {\n            id: panel\n",
                1,
            ),
            "template_copied_panel_unwrapped_live": unwrapped_both_radios.replace(
                "        ColumnLayout {\n            id: panel\n",
                copied_panel_template + "        ColumnLayout {\n            id: panel\n",
                1,
            ),
            "duplicate_panel": full.replace(
                "    }\n}",
                "        ColumnLayout {\n            id: panel\n        }\n    }\n}",
                1,
            ),
            "line_continuation_outside_wrappers": full.replace(
                "    id: full\n",
                '    id: full\n    property string cont: "a \\\n        b"\n',
                1,
            ),
            "unexpected_backtick_outside_wrappers": full.replace(
                "    id: full\n",
                "    id: full\n    property string tpl: `hello`\n",
                1,
            ),
        }
        for name, mutated in mutations.items():
            with self.subTest(mutation=name):
                self.assertNotEqual(mutated, full)
                with self.assertRaises(AssertionError):
                    self.assert_radio_groups(mutated)

    def test_main_radio_noop_checks_reject_regressions_and_decoys(self):
        main = read(os.path.join(UI, "main.qml"))
        mutations = {
            "run_uplink_decoy": main.replace(
                "        runUplink(mode);",
                '        const decoy = "runUplink(mode)";',
                1,
            ),
            "exec_run_decoy": main.replace(
                '        exec.run("/usr/bin/pkexec " + helper + " time mode " + mode);',
                '        const decoy = "exec.run(...)";',
                1,
            ),
            "uplink_confirm_decoy": main.replace(
                "        if (Controls.uplinkNeedsConfirm(mode)) {",
                '        const decoy = "Controls.uplinkNeedsConfirm(mode)";\n        if (false) {',
                1,
            ),
            "missing_uplink_guard": main.replace(
                "        if (Controls.uplinkChecked(effectiveUplink, mode)) return;\n",
                "",
                1,
            ),
            "missing_time_guard": main.replace(
                "        if (timeState && timeState.mode === mode) return;\n",
                "",
                1,
            ),
            "main_template_decoy": main.replace(
                "    id: root\n",
                "    id: root\n    property string decoy: `tpl`\n",
                1,
            ),
            "main_block_comment": main.replace(
                "    id: root\n",
                "    id: root\n    /* block comment */\n",
                1,
            ),
        }
        for name, mutated in mutations.items():
            with self.subTest(mutation=name):
                self.assertNotEqual(mutated, main)
                with self.assertRaises(AssertionError):
                    self.assert_main_radio_noops(mutated)
