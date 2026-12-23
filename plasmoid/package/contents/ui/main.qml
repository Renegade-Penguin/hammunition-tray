/*
 * Hammunition Devices - Plasma 6 applet
 * Copyright (C) 2026 ChiefGyk3D
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * A switch per parkable radio device. Parking writes 0 to the device's sysfs
 * `authorized`, so the kernel drops its interfaces and the port can suspend;
 * waking writes 1. Nothing here touches sysfs and nothing here runs as root:
 * every write goes through Hammunition's own helper behind one polkit action
 * (D-056), and this applet is a client of that engine, not part of it.
 */
import QtQuick
import org.kde.plasma.plasmoid
import org.kde.plasma.core as PlasmaCore
import org.kde.plasma.plasma5support as Plasma5Support
import org.kde.notification
import "timelogic.js" as TimeLogic
import "controlslogic.js" as Controls

PlasmoidItem {
    id: root

    // The wrapper `hammunition hardware apply` installs. The polkit action
    // authorises this exact path, so it is a constant here rather than
    // something discovered -- a path we went looking for would be a second
    // value crossing the privilege boundary.
    readonly property string helper: "/usr/local/libexec/hammunition-devctl"

    // Parsed `devctl state`: an array of parkable attached devices. Null
    // until the first poll returns, which is why "no devices" and "not polled
    // yet" are distinguishable in the UI.
    property var devices: null

    // True once a poll has come back saying the helper is not there. Shown as
    // a sentence with the fix in it, never as a dead switch -- a switch that
    // cannot work is worse than an explanation.
    property bool helperMissing: false

    // The poll's error, replaced by every poll.
    property string lastError: ""
    // The last park or wake's error, kept apart because every action is
    // followed at once by a poll: when one lastError served both, that poll
    // cleared the action's error as it appeared. Cleared when the next
    // action starts, never by a poll.
    property string actionError: ""
    property bool acting: false

    // A device waiting for a yes before parking (null when no question is
    // open): parking gps-receiver while ntpsec relies on GPS time asks first.
    property var gpsParkConfirming: null

    // Parsed `devctl time state`: one object, or null until the first poll
    // (Hammunition D-058). Read without pkexec, like the device list. The
    // rules and every sentence are in timelogic.js, shared word for word
    // with the Qt tray's timelogic.py.
    property var timeState: null

    // True when the installed engine predates the Time section: its helper
    // answers `time state` with a usage error, exit 2. Said once, as the
    // section's one line, never as an error on every poll.
    property bool timeUnsupported: false

    // The time poll's own error, kept apart from the device poll's so that
    // neither poll clears the other's.
    property string timeError: ""

    // The engine's modes, in its order. setTimeMode() refuses anything else,
    // so no other string can reach the privileged helper from here.
    readonly property var timeModes: ["auto", "prefer-gps", "ntp-only", "gps-only"]

    readonly property bool timeGreyed: TimeLogic.greyed(timeState)
    readonly property bool timeChoosable: TimeLogic.canChoose(timeState, timeUnsupported)

    // The Controls panel's Services and Radios groups (helper contract v1,
    // controlslogic.js, shared word for word with the Qt tray's
    // controls.py). Each group is the rows its poll returned (null until the
    // first answer), a flag for a helper without the verb, and its own error,
    // for the same reasons as the Time section.
    property var servicesRows: null
    property bool servicesUnsupported: false
    property string servicesError: ""
    property var radiosRows: null
    property bool radiosUnsupported: false
    property string radiosError: ""

    // The Modem group (`modem state`, controlslogic.js): the row its poll
    // returned (null until the first answer, and again for a helper without
    // the verb), its own error, and what the last Reset modem said. A reset
    // is one pkexec run; `acting` keeps every control disabled while it
    // runs, so a second click cannot start a second one (the helper refuses
    // one too).
    property var modemRow: null
    property string modemError: ""
    property string modemMessage: ""
    property bool modemMessageIsError: false
    property bool modemResetting: false

    // The Uplink control (`uplink state`, controlslogic.js): the row its poll
    // returned (null until the first answer), a flag for a helper without the
    // verb, and its own error. `uplinkDuration` is how long the next Cell
    // Repair lasts, the operator's choice and 2 h until they change it.
    // `uplinkConfirming` is the mode waiting for a yes ("" when no question
    // is open): Network Repair uses mobile data and is never run before it.
    // `uplinkConfirmSource` records which control opened the prompt ("top" or
    // "uplink") so only that one renders.
    property var uplinkRow: null
    property bool uplinkUnsupported: false
    property string uplinkError: ""
    property string uplinkDuration: Controls.UPLINK_DEFAULT_DURATION
    property string uplinkConfirming: ""
    property string uplinkConfirmSource: ""

    // Updated on every refresh() so time-sensitive bindings (such as the
    // Network Repair expiry date rolling over midnight) re-evaluate even when
    // sameRows() keeps effectiveUplink cached.
    property double nowEpoch: Date.now() / 1000

    // What the operator just asked for and no poll has confirmed: shown at
    // once, replaced by the next poll, dropped if the verb fails.
    // controlslogic.js has the keys; `inflight` is the key the running verb
    // added, so a failure takes back exactly that.
    property var pending: ({})
    property var inflight: []

    // Counts verb boundaries: one when a service or radio verb begins and one
    // when it ends. A services or radios poll records it when it starts, and
    // only one that started after the last verb ended may drop `pending`
    // (Controls.pendingFresh); an earlier one is a picture from before it.
    property int epoch: 0
    property var pollEpoch: ({})

    property var effectiveServicesCache: null
    property var effectiveRadiosCache: null
    property var effectiveUplinkCache: null

    // The rows as they should be drawn: the helper's, with the pending
    // requests applied.
    readonly property var effectiveServices: effectiveServicesRows()
    readonly property var effectiveRadios: effectiveRadiosRows()
    readonly property var effectiveUplink: effectiveUplinkRow()

    // Network Repair (the CLI's cell-first) is on, as drawn: a request just
    // made counts at once. Decides the icon, the tooltip and the panel status.
    readonly property bool repairActive: effectiveUplink !== null && Controls.repairActive(effectiveUplink)

    function effectiveServicesRows() {
        if (servicesRows === null) {
            effectiveServicesCache = null;
            return null;
        }
        const next = Controls.effectiveServices(servicesRows, pending);
        if (!Controls.sameRows(effectiveServicesCache, next))
            effectiveServicesCache = next;
        return effectiveServicesCache;
    }

    function effectiveRadiosRows() {
        if (radiosRows === null) {
            effectiveRadiosCache = null;
            return null;
        }
        const next = Controls.effectiveRadios(radiosRows, pending);
        if (!Controls.sameRows(effectiveRadiosCache, next))
            effectiveRadiosCache = next;
        return effectiveRadiosCache;
    }

    function effectiveUplinkRow() {
        if (uplinkRow === null) {
            effectiveUplinkCache = null;
            return null;
        }
        const next = Controls.effectiveUplink(uplinkRow, pending);
        if (!Controls.sameRows(effectiveUplinkCache, next))
            effectiveUplinkCache = next;
        return effectiveUplinkCache;
    }

    // The panel's fixed sentences, from the one table the parity test pins.
    readonly property var controlStrings: Controls.strings(tr)

    // i18n, handed to timelogic.js, which as a library script has no QML
    // context of its own. Spelled out by argument count rather than spread,
    // so no undefined ever reaches i18n as an argument.
    function tr(message, a1, a2) {
        if (a2 !== undefined) return i18n(message, a1, a2);
        if (a1 !== undefined) return i18n(message, a1);
        return i18n(message);
    }

    // True once the login notice has been sent for this load of the applet.
    // A poll runs every few seconds; without this guard the same kept
    // devices would renotify on every tick rather than once per login.
    property bool keptNoticeSent: false

    readonly property int parkedCount: {
        if (!devices) return 0;
        let n = 0;
        for (const d of devices) if (d.attached !== false && d.parked) n += 1;
        return n;
    }

    readonly property bool anyParked: parkedCount > 0

    Notification {
        id: keptNotice
        componentName: "plasma_workspace"
        eventId: "notification"
        iconName: "hammunition-devices"
        title: i18n("Kept off")
    }

    // Checked once, on the first poll after the applet loads (i.e. after
    // login) -- not on every poll tick. A device kept later in the session
    // was just switched off by the operator, who was already watching it
    // happen, so it is not announced.
    function noticeKept() {
        if (!keptNoticeSent && devices) {
            keptNoticeSent = true;
            const names = devices
                .filter(d => d.attached !== false && d.parked && d.kept)
                .map(d => d.summary || d.name);
            if (names.length > 0) {
                keptNotice.text = names.join(", ");
                keptNotice.sendEvent();
            }
        }
    }

    // Neither read needs privilege -- reading sysfs and asking ntpq do not,
    // only writing does -- so the poll runs the helper directly and no prompt
    // appears for either.
    // All six documents on every tick: the devices, the clock, the services,
    // the radios, the uplink and the modem. None of them needs privilege.
    function refresh() {
        nowEpoch = Date.now() / 1000;
        exec.run(helper + " state");
        exec.run(helper + " time state");
        startPoll("services", helper + " services state");
        startPoll("radios", helper + " radio state");
        startPoll("uplink", helper + " uplink state");
        exec.run(helper + " modem state");
    }

    // Fetch fresh state immediately when the operator opens the popup
    // (parity with the Qt tray's menu.aboutToShow).
    onExpandedChanged: if (expanded) root.refresh()

    // The epoch a services or radios poll started in, unless one is already
    // running (connecting a command that is still running does nothing, so
    // that one is the poll whose answer will come).
    function startPoll(kind, command) {
        if (!pollEpoch.hasOwnProperty(kind)) pollEpoch[kind] = epoch;
        exec.run(command);
    }

    // NAME@ADDRESS, always. Two receivers of one class share a catalog name
    // and differ only in bus address; the helper refuses a bare name in that
    // case rather than guessing, so qualifying it here means the switch works
    // whether one or two are plugged in.
    function target(device) {
        return device.name + "@" + device.address;
    }

    function act(device, park) {
        if (acting) return;
        if (park && TimeLogic.gpsParkNeedsConfirm(device, timeState)) {
            gpsParkConfirming = device;
            return;
        }
        gpsParkConfirming = null;
        acting = true;
        lastError = "";
        actionError = "";
        exec.run("/usr/bin/pkexec " + helper + " " + (park ? "park " : "wake ") + target(device));
    }

    function confirmGpsPark() {
        const device = gpsParkConfirming;
        gpsParkConfirming = null;
        if (acting || device === null) return;
        acting = true;
        lastError = "";
        actionError = "";
        exec.run("/usr/bin/pkexec " + helper + " park " + target(device));
    }

    function cancelGpsPark() {
        gpsParkConfirming = null;
    }

    // An unplugged kept device has nothing to wake, but the same "wake"
    // verb clears its kept flag -- that is what lets it drop off the list
    // instead of showing "kept off" forever for a device that is gone.
    function forget(device) {
        if (acting) return;
        acting = true;
        lastError = "";
        actionError = "";
        exec.run("/usr/bin/pkexec " + helper + " wake " + target(device));
    }

    // The time mode, through the same polkit action as park and wake. Only
    // one of the engine's four names gets as far as the command line.
    function setTimeMode(mode) {
        if (acting || timeModes.indexOf(mode) === -1) return;
        if (timeState && timeState.mode === mode) return;
        acting = true;
        lastError = "";
        actionError = "";
        exec.run("/usr/bin/pkexec " + helper + " time mode " + mode);
    }

    // A service or radio switch. `words` is the argv, program first, which
    // controlslogic.js has already refused anything odd for; `pend` is the
    // [key, value] the request expects. The intent shows at once.
    function runControl(words, pend) {
        acting = true;
        epoch += 1;
        lastError = "";
        actionError = "";
        const next = {};
        for (const k in pending) next[k] = pending[k];
        next[pend[0]] = pend[1];
        pending = next;
        inflight = [pend[0]];
        exec.run(words.join(" "));
    }

    // User scope runs the helper directly; system scope goes through
    // /usr/bin/pkexec by its path, the same polkit action as park and wake.
    function setService(row, verb) {
        if (acting) return;
        let words;
        try {
            words = Controls.serviceArgv("/usr/bin/pkexec", helper, row, verb);
        } catch (e) {
            actionError = e.message;
            return;
        }
        runControl(words, Controls.servicePending(verb, row.name));
    }

    // Always direct: a radio switch needs no root in the active session.
    function setRadio(row, on) {
        if (acting) return;
        let words;
        try {
            words = Controls.radioArgv(helper, row, on);
        } catch (e) {
            actionError = e.message;
            return;
        }
        runControl(words, Controls.radioPending(row.name, on));
    }

    // Reset modem: the one fixed modem-reset wrapper, through its own uncached
    // polkit action (com.chiefgyk3d.hammunition.devctl.modem). Nothing
    // but the two paths is on the line.
    function resetModem() {
        if (acting) return;
        const row = modemRow;
        if (!Controls.modemResetEnabled(row, acting)) return;
        acting = true;
        modemResetting = true;
        lastError = "";
        actionError = "";
        modemMessage = "";
        modemMessageIsError = false;
        exec.run(Controls.modemResetArgv("/usr/bin/pkexec", helper).join(" "));
    }

    // Uplink: Auto or Network Repair, always direct (the manager runs as the user,
    // so never pkexec or sudo). Network Repair asks first: the question is
    // `uplinkConfirming`, answered by confirmUplink() or cancelUplink().
    function setUplink(mode, source) {
        if (acting || effectiveUplink === null) return;
        if (!Controls.uplinkEnabled(effectiveUplink, acting)) return;
        if (Controls.uplinkChecked(effectiveUplink, mode)) return;
        if (Controls.uplinkNeedsConfirm(mode)) {
            uplinkConfirmSource = source === "top" ? "top" : "uplink";
            uplinkConfirming = mode;
            return;
        }
        uplinkConfirming = "";
        uplinkConfirmSource = "";
        runUplink(mode);
    }

    function confirmUplink() {
        const mode = uplinkConfirming;
        uplinkConfirming = "";
        uplinkConfirmSource = "";
        if (mode !== "" && effectiveUplink !== null && Controls.uplinkEnabled(effectiveUplink, acting))
            runUplink(mode);
    }

    function cancelUplink() {
        uplinkConfirming = "";
        uplinkConfirmSource = "";
    }

    function runUplink(mode) {
        if (acting) return;
        let words;
        try {
            words = Controls.uplinkArgv(helper, mode, uplinkDuration);
        } catch (e) {
            actionError = e.message;
            return;
        }
        runControl(words, Controls.uplinkPending(mode));
    }

    // Only the choice for the next Network Repair: nothing runs.
    function setUplinkDuration(value) {
        if (acting) return;
        if (Controls.UPLINK_DURATIONS.some(d => d[0] === value))
            uplinkDuration = value;
    }

    // The one click: Network Repair off when it is on, else on (which asks
    // first, in the popup, so the popup is opened to show the question).
    function toggleRepair() {
        if (acting || effectiveUplink === null) return;
        if (!Controls.repairEnabled(effectiveUplink, acting)) return;
        const next = Controls.repairNextMode(effectiveUplink);
        if (Controls.uplinkNeedsConfirm(next)) expanded = true;
        setUplink(next, "top");
    }

    // A failed verb takes back exactly the request it added.
    function dropInflight() {
        const next = {};
        for (const k in pending) if (inflight.indexOf(k) === -1) next[k] = pending[k];
        pending = next;
    }

    // Called only for a poll Controls.pendingFresh accepts: one that started
    // after the last verb ended.
    function dropPending(prefix) {
        const next = {};
        for (const k in pending) if (k.indexOf(prefix) !== 0) next[k] = pending[k];
        pending = next;
    }

    Plasma5Support.DataSource {
        id: exec
        engine: "executable"
        connectedSources: []

        onNewData: (source, data) => {
            disconnectSource(source);
            root.handleResult(source, data);
        }

        function run(cmd) {
            connectSource(cmd);
        }
    }

    function handleResult(source, data) {
        const stdout = (data["stdout"] || "").trim();
        const stderr = (data["stderr"] || "").trim();
        const code = data["exit code"];
        // " time state" is tested before " state", which it contains;
        // sourceKind() has the order and the parity test pins it.
        const kind = TimeLogic.sourceKind(source);

        if (kind === "time") {
            const out = TimeLogic.pollOutcome(code, stdout, stderr, root.tr);
            timeError = out.error;
            if (!out.keep) {
                timeState = out.state;
                timeUnsupported = out.unsupported;
            }
            return;
        }

        if (kind === "modem") {
            const out = Controls.pollOutcome("modem", code, stdout, stderr, root.tr);
            modemError = out.error;
            if (out.keep) return;
            // No helper, or one without the verb: the group is not shown.
            const nextModem = out.doc;
            if (!Controls.sameRows(modemRow, nextModem))
                modemRow = nextModem;
            return;
        }

        if (kind === "modem_reset") {
            // The helper's own outcome line, read against a closed list
            // (controlslogic.js). A dismissed prompt says nothing; a missing
            // polkit agent is reported in actionError like every other pkexec
            // action (parity with logic.py's apply_modem_reset).
            acting = false;
            modemResetting = false;
            if (code === 127 && stderr.toLowerCase().indexOf("no authentication agent") !== -1) {
                actionError = i18n("No polkit authentication agent is running, so no password prompt could appear. Install one (polkit-kde-agent-1) and log in again.");
            } else {
                const said = Controls.modemResetMessage(code, stdout, stderr, root.tr);
                modemMessage = said.message;
                modemMessageIsError = said.error;
            }
            refresh();
            return;
        }

        if (kind === "services" || kind === "radios" || kind === "uplink") {
            const out = Controls.pollOutcome(kind, code, stdout, stderr, root.tr);
            const isServices = kind === "services";
            const isUplink = kind === "uplink";
            const started = pollEpoch.hasOwnProperty(kind) ? pollEpoch[kind] : null;
            delete pollEpoch[kind];
            // A poll that was running before a verb began, or lands while one
            // runs, must not take the request off the screen. Any poll that
            // started after the last verb ended is the truth, a failed one
            // included.
            if (Controls.pendingFresh(started, epoch, acting))
                dropPending(isServices ? "service:" : (isUplink ? "uplink:" : "radio:"));
            // It began before a verb ended: ask again, so the confirmation
            // does not wait for the next tick.
            if (started !== null && started !== epoch)
                startPoll(kind, helper + (isServices ? " services state" : (isUplink ? " uplink state" : " radio state")));
            if (out.keep) {
                if (isServices) servicesError = out.error;
                else if (isUplink) uplinkError = out.error;
                else radiosError = out.error;
                return;
            }
            // No helper: the device poll says so, this group changes nothing.
            if (out.doc === null && !out.unsupported) {
                if (isServices) servicesError = "";
                else if (isUplink) uplinkError = "";
                else radiosError = "";
                return;
            }
            if (isUplink) {
                if (!Controls.sameRows(uplinkRow, out.doc))
                    uplinkRow = out.doc;
                uplinkUnsupported = out.unsupported;
                uplinkError = out.error;
            } else if (isServices) {
                const nextServicesRows = out.doc === null ? null : out.doc.rows;
                if (!Controls.sameRows(servicesRows, nextServicesRows))
                    servicesRows = nextServicesRows;
                servicesUnsupported = out.unsupported;
                servicesError = out.error;
            } else {
                const nextRadiosRows = out.doc;
                if (!Controls.sameRows(radiosRows, nextRadiosRows))
                    radiosRows = nextRadiosRows;
                radiosUnsupported = out.unsupported;
                radiosError = out.error;
            }
            return;
        }

        if (kind === "control") {
            // A user-scope service or a radio, run without pkexec: any
            // failure is the helper's own one line, and takes the request
            // back off the screen.
            acting = false;
            epoch += 1;
            actionError = Controls.directError(code, stderr, root.tr);
            if (code !== 0) dropInflight();
            inflight = [];
            refresh();
            return;
        }

        if (kind === "devices") {
            // 127 from a direct (non-pkexec) run is the shell saying the
            // binary is not there. Unambiguous here precisely because the
            // poll does not go through pkexec, which overloads 127.
            if (code === 127) {
                helperMissing = true;
                devices = null;
                return;
            }
            helperMissing = false;
            if (code !== 0) {
                lastError = stderr !== "" ? stderr : i18n("Could not read device state");
                return;
            }
            try {
                const nextDevices = JSON.parse(stdout);
                if (!Controls.sameRows(devices, nextDevices))
                    devices = nextDevices;
                lastError = "";
                root.noticeKept();
            } catch (e) {
                // The helper always prints a JSON array, including an empty
                // one, so a parse failure means something else answered.
                lastError = i18n("Could not parse the device list");
            }
            return;
        }

        // A park, a wake or a time mode finished. The time mode's exit 1 is
        // "written, but not verified", and its stderr says what; 2 is a
        // refusal naming why. Both are shown like any other failure.
        // pkexec exits 126 when the prompt is
        // dismissed and 127 when authorisation is refused; neither is an
        // error worth showing, because nothing was written either way. The
        // switch has already snapped back to the real state, so the operator
        // can see nothing happened. The one 127 that is said: no polkit
        // agent at all, where every click would otherwise do nothing and say
        // nothing (the Qt tray's rule, here for parity).
        acting = false;
        // A system-scope service verb is an action too: whatever did not
        // succeed, a dismissed prompt included, takes its request back.
        if (inflight.length > 0) {
            epoch += 1;
            if (code !== 0) dropInflight();
            inflight = [];
        }
        if (code === 127 && stderr.toLowerCase().indexOf("no authentication agent") !== -1) {
            actionError = i18n("No polkit authentication agent is running, so no password prompt could appear. Install one (polkit-kde-agent-1) and log in again.");
        } else if (code !== 0 && code !== 126 && code !== 127) {
            actionError = stderr !== "" ? stderr : i18n("Action failed (exit %1)", code);
        }
        refresh();
    }

    Timer {
        interval: Plasmoid.configuration.pollSeconds * 1000
        running: true
        repeat: true
        triggeredOnStart: true
        onTriggered: root.refresh()
    }

    // Active while Network Repair is on, so the icon stays in the tray proper
    // and not in the hidden overflow, where the owner cannot see it.
    Plasmoid.status: root.anyParked || root.repairActive
        ? PlasmaCore.Types.ActiveStatus
        : PlasmaCore.Types.PassiveStatus

    toolTipMainText: i18n("Hammunition Devices")
    toolTipSubText: {
        if (helperMissing) return i18n("Hammunition's device helper is not installed");
        let text;
        if (!devices) text = i18n("Reading device state…");
        else if (devices.length === 0) text = i18n("No parkable device is attached");
        else text = i18np("%1 device parked", "%1 devices parked", parkedCount);
        const rtc = TimeLogic.rtcNote(timeState, root.tr);
        if (rtc !== "") text = text + "\n" + rtc;
        const repair = effectiveUplink === null ? "" : Controls.repairTooltip(effectiveUplink, root.nowEpoch, root.tr);
        return repair !== "" ? text + "\n" + repair : text;
    }

    // Right-click on the icon: Network Repair, one click, with a check while
    // it is on. Always present; disabled while the uplink is not available.
    Plasmoid.contextualActions: [
        PlasmaCore.Action {
            text: root.controlStrings.repair_label
            checkable: true
            checked: root.repairActive
            enabled: root.effectiveUplink !== null && Controls.repairEnabled(root.effectiveUplink, root.acting)
            onTriggered: root.toggleRepair()
        }
    ]

    compactRepresentation: CompactRepresentation {}
    fullRepresentation: FullRepresentation {}
}
