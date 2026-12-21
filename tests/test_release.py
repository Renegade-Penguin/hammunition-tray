"""The release job's version gate, runnable locally."""

import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from check_version import check  # noqa: E402


class VersionGate(unittest.TestCase):
    def tree(self, version="0.1.0", changelog="## [0.1.0] - 2026-09-27\n"):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d)
        meta = d / "plasmoid" / "package"
        meta.mkdir(parents=True)
        (meta / "metadata.json").write_text(json.dumps({"KPlugin": {"Version": version}}))
        (d / "CHANGELOG.md").write_text("# Changelog\n\n" + changelog)
        return d

    def test_agreeing_tag_passes(self):
        self.assertEqual(check("v0.1.0", self.tree()), "0.1.0")

    def test_tag_that_disagrees_with_metadata_fails(self):
        with self.assertRaisesRegex(ValueError, "metadata.json says 0.1.0"):
            check("v0.2.0", self.tree())

    def test_missing_changelog_section_fails(self):
        with self.assertRaisesRegex(ValueError, "CHANGELOG.md has no"):
            check("v0.1.0", self.tree(changelog="## [0.0.9]\n"))

    def test_tag_without_v_fails(self):
        with self.assertRaises(ValueError):
            check("0.1.0", self.tree())

    def test_the_repository_itself_agrees_with_its_own_version(self):
        meta = json.loads((ROOT / "plasmoid/package/metadata.json").read_text())
        version = meta["KPlugin"]["Version"]
        self.assertEqual(check("v" + version, ROOT), version)


if __name__ == "__main__":
    unittest.main()


GYST = "ChiefGyk3D/git-your-ship-together/.github/workflows/"

RELEASE = (ROOT / ".github/workflows/release.yml").read_text()
CI = (ROOT / ".github/workflows/ci.yml").read_text()
SECURITY = (ROOT / ".github/workflows/security.yml").read_text()
ALL_WORKFLOWS = {f.name: f.read_text() for f in sorted((ROOT / ".github/workflows").glob("*.yml"))}
PARROT = (ROOT / "scripts/parrot-install-check.sh").read_text()


def release_inputs():
    import yaml

    return yaml.safe_load(RELEASE)["jobs"]["artifacts"]["with"]


def _load_workflow_uses(text):
    import yaml

    uses_entries = []

    class _StrictSafeLoader(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            self.flatten_mapping(node)
            seen = {}
            for key_node, _ in node.value:
                key = self.construct_object(key_node, deep=deep)
                norm = key.lower() if isinstance(key, str) else key
                if norm in seen:
                    raise yaml.constructor.ConstructorError(
                        "while constructing a mapping",
                        node.start_mark,
                        f"found duplicate key {key!r}",
                        key_node.start_mark,
                    )
                seen[norm] = (key, key_node.start_mark.line)
            mapping = super().construct_mapping(node, deep=deep)
            if "uses" in seen:
                orig_key, line_no = seen["uses"]
                uses_entries.append((orig_key, mapping[orig_key], line_no))
            return mapping

    doc = yaml.load(text, Loader=_StrictSafeLoader)
    return doc, uses_entries


class GystCallers(unittest.TestCase):
    """CI, release, security and project-sync are GYST's reusable workflows,
    pinned by commit SHA with a matching # vX.Y.Z comment and kept on one
    shared pin across every workflow."""

    STRICT = re.compile(
        r"^uses: (" + re.escape(GYST) + r"[a-z-]+\.yml@([0-9a-f]{40})) # (v\d+\.\d+\.\d+)\Z"
    )
    YAML_LINE_BREAK = re.compile(r"\r\n|[\r\n\u0085\u2028\u2029]")

    def extract_uses(self, name, text):
        """Parse workflow YAML strictly (no duplicate keys) and return `(value, line_no)` entries."""
        import yaml

        problems = []
        try:
            doc, raw_entries = _load_workflow_uses(text)
        except (yaml.YAMLError, TypeError) as exc:
            return [], [f"{name}: invalid YAML ({exc})"]
        if not isinstance(doc, dict):
            return [], [f"{name}: expected top-level YAML mapping, got {type(doc).__name__}"]
        entries = []
        for key, value, line_no in raw_entries:
            if key != "uses":
                problems.append(f"{name}: non-canonical uses key {key!r}")
            if not isinstance(value, str):
                problems.append(f"{name}: non-string uses value {value!r}")
            else:
                entries.append((value, line_no))
        return entries, problems

    def gyst_problems(self, name, text):
        """Bind every YAML-parsed GYST `uses` entry to its exact source line and validate strictly."""
        uses_entries, problems = self.extract_uses(name, text)
        raw_lines = self.YAML_LINE_BREAK.split(text)
        refs = []
        pins = []
        for val, line_no in uses_entries:
            if "chiefgyk3d/git-your-ship-together" not in val.lower():
                continue
            refs.append(val)
            if not (0 <= line_no < len(raw_lines)):
                problems.append(f"{name}: GYST uses line out of range: {val!r}")
                continue
            line = re.sub(r"^ *(?:- +)?", "", raw_lines[line_no])
            m = self.STRICT.match(line)
            if not m or m.group(1) != val:
                problems.append(f"{name}: line {line_no + 1}: {line!r} (parsed {val!r})")
            else:
                pins.append((name, m.group(2), m.group(3)))
        return refs, pins, problems

    def other_action_problems(self, name, text):
        """Verify every non-GYST `uses:` entry in parsed YAML is pinned by a 40-char lowercase hex SHA."""
        uses_entries, problems = self.extract_uses(name, text)
        refs = []
        for val, _ in uses_entries:
            if "chiefgyk3d/git-your-ship-together" in val.lower():
                continue
            if (
                val.startswith("./")
                and "@" not in val
                and ".." not in val.split("/")
                and not any(ch.isspace() for ch in val)
            ):
                continue
            refs.append(val)
            action, sep, ref = val.rpartition("@")
            if (
                not sep
                or not action
                or val.count("@") != 1
                or any(ch.isspace() for ch in val)
                or not re.match(r"^[0-9a-f]{40}\Z", ref)
            ):
                problems.append(f"{name}: non-GYST action not pinned by 40-hex SHA: {val!r}")
        return refs, problems

    def check_workflow_pins(self, workflows):
        """Require strict pinning on every GYST caller and one shared (sha, version) pin."""
        all_problems = []
        all_pins = []
        for name, text in sorted(workflows.items()):
            _, pins, problems = self.gyst_problems(name, text)
            all_problems.extend(problems)
            all_pins.extend(pins)
        unique_pins = {(sha, ver) for _, sha, ver in all_pins}
        if len(unique_pins) > 1:
            detail = ", ".join(f"{name}={sha} ({ver})" for name, sha, ver in all_pins)
            all_problems.append(f"mismatched GYST pins across workflows: {detail}")
        return all_pins, all_problems

    def test_every_gyst_call_is_pinned_by_commit_with_the_version_comment(self):
        all_pins, problems = self.check_workflow_pins(ALL_WORKFLOWS)
        self.assertEqual(problems, [])
        self.assertTrue(all_pins)
        for name in ("ci.yml", "release.yml", "security.yml", "project-sync.yml"):
            _, pins, _ = self.gyst_problems(name, ALL_WORKFLOWS[name])
            self.assertTrue(pins, name)

    def test_the_gyst_pin_check_rejects_a_floating_reference(self):
        sample_sha = "82443f4b25cf573d140dcfd6e0128feebe10a41d"
        good_text = f"    uses: {GYST}ci.yml@{sample_sha} # v1.43.0\n"
        _, good_pins, good_problems = self.gyst_problems("good.yml", good_text)
        self.assertEqual(good_problems, [])
        self.assertEqual(good_pins, [("good.yml", sample_sha, "v1.43.0")])

        for bad in (
            "@main",
            "@v1.43.0",
            "@" + sample_sha,
            "@" + sample_sha + "  # v1.43.0",
            "@" + sample_sha + " # v1.43.0 ",
            "@" + sample_sha + " # 1.43.0",
            "@" + sample_sha + " # v1.43",
            "@" + sample_sha[:-1] + " # v1.43.0",
            "@" + sample_sha.upper() + " # v1.43.0",
        ):
            text = "    uses: " + GYST + "ci.yml" + bad + "\n"
            self.assertTrue(self.gyst_problems("bad.yml", text)[2], bad)

    def test_non_canonical_gyst_casing_is_collected_and_rejected(self):
        sample_sha = "82443f4b25cf573d140dcfd6e0128feebe10a41d"
        for label, line in (
            (
                "lowercase owner floating ref",
                "    uses: chiefgyk3d/git-your-ship-together/.github/workflows/bash-ci.yml@main\n",
            ),
            (
                "lowercase owner with valid sha",
                f"    uses: chiefgyk3d/git-your-ship-together/.github/workflows/bash-ci.yml@{sample_sha} # v1.43.0\n",
            ),
            (
                "mixed-case repo with valid sha",
                f"    uses: ChiefGyk3D/Git-Your-Ship-Together/.github/workflows/bash-ci.yml@{sample_sha} # v1.43.0\n",
            ),
            (
                "uppercase uses key",
                f"    USES: {GYST}bash-ci.yml@{sample_sha} # v1.43.0\n",
            ),
        ):
            refs, pins, problems = self.gyst_problems("case.yml", line)
            self.assertEqual(len(refs), 1, label)
            self.assertEqual(pins, [], label)
            self.assertTrue(problems, label)

    def test_multiline_yaml_gyst_uses_is_rejected(self):
        sample_sha = "82443f4b25cf573d140dcfd6e0128feebe10a41d"
        for label, text in (
            (
                "multiline floating ref",
                "jobs:\n  build:\n    uses:\n      ChiefGyk3D/git-your-ship-together/.github/workflows/bash-ci.yml@main\n",
            ),
            (
                "multiline lowercase floating ref",
                "jobs:\n  build:\n    uses:\n      chiefgyk3d/git-your-ship-together/.github/workflows/bash-ci.yml@main\n",
            ),
            (
                "multiline valid sha",
                f"jobs:\n  build:\n    uses:\n      {GYST}bash-ci.yml@{sample_sha} # v1.43.0\n",
            ),
            (
                "one valid single-line plus one multiline duplicate",
                (
                    f"jobs:\n  a:\n    uses: {GYST}bash-ci.yml@{sample_sha} # v1.43.0\n"
                    f"  b:\n    uses:\n      {GYST}bash-ci.yml@{sample_sha} # v1.43.0\n"
                ),
            ),
            (
                "duplicate uses key in same job",
                (
                    f"jobs:\n  a:\n    uses: {GYST}bash-ci.yml@main\n"
                    f"    uses: {GYST}bash-ci.yml@{sample_sha} # v1.43.0\n"
                ),
            ),
            (
                "non-string uses value",
                "jobs:\n  a:\n    uses:\n      - ChiefGyk3D/git-your-ship-together/.github/workflows/bash-ci.yml@main\n",
            ),
        ):
            _, _, problems = self.gyst_problems("ml.yml", text)
            self.assertTrue(problems, label)

    def test_decoy_run_block_cannot_satisfy_aliased_gyst_uses(self):
        sample_sha = "82443f4b25cf573d140dcfd6e0128feebe10a41d"
        decoy = (
            f"x: &g {GYST}bash-ci.yml@{sample_sha}\n"
            "jobs:\n"
            "  a:\n"
            "    uses: *g\n"
            "  b:\n"
            "    steps:\n"
            "      - run: |\n"
            f"          uses: {GYST}bash-ci.yml@{sample_sha} # v1.43.0\n"
        )
        refs, pins, problems = self.gyst_problems("decoy.yml", decoy)
        self.assertEqual(len(refs), 1)
        self.assertEqual(pins, [])
        self.assertTrue(problems)

        legit = (
            "jobs:\n"
            "  a:\n"
            f"    uses: {GYST}bash-ci.yml@{sample_sha} # v1.43.0\n"
            "  b:\n"
            "    steps:\n"
            "      - run: |\n"
            "          echo 'example: uses: something'\n"
        )
        refs, pins, problems = self.gyst_problems("legit.yml", legit)
        self.assertEqual(problems, [])
        self.assertEqual(pins, [("legit.yml", sample_sha, "v1.43.0")])

    def test_mismatched_gyst_pins_across_workflows_are_rejected(self):
        sha_a = "82443f4b25cf573d140dcfd6e0128feebe10a41d"
        sha_b = "9d6825dd4e0e4d524fca3733f416437bbd7851e1"
        matched = {
            "ci.yml": f"    uses: {GYST}python-ci.yml@{sha_a} # v1.43.0\n",
            "security.yml": f"    uses: {GYST}security.yml@{sha_a} # v1.43.0\n",
        }
        self.assertEqual(self.check_workflow_pins(matched)[1], [])

        for label, workflows in (
            (
                "different sha and version",
                {
                    "ci.yml": f"    uses: {GYST}python-ci.yml@{sha_a} # v1.43.0\n",
                    "security.yml": f"    uses: {GYST}security.yml@{sha_b} # v1.31.0\n",
                },
            ),
            (
                "same sha different version comment",
                {
                    "ci.yml": f"    uses: {GYST}python-ci.yml@{sha_a} # v1.43.0\n",
                    "security.yml": f"    uses: {GYST}security.yml@{sha_a} # v1.42.0\n",
                },
            ),
            (
                "different sha same version comment",
                {
                    "ci.yml": f"    uses: {GYST}python-ci.yml@{sha_a} # v1.43.0\n",
                    "security.yml": f"    uses: {GYST}security.yml@{sha_b} # v1.43.0\n",
                },
            ),
        ):
            _, problems = self.check_workflow_pins(workflows)
            self.assertTrue(problems, label)
            self.assertIn("mismatched GYST pins", problems[0], label)

    def test_every_other_action_is_pinned_by_a_40_hex_sha(self):
        all_refs = []
        all_problems = []
        for name, text in sorted(ALL_WORKFLOWS.items()):
            refs, problems = self.other_action_problems(name, text)
            all_refs.extend(refs)
            all_problems.extend(problems)
        self.assertEqual(all_problems, [])
        self.assertTrue(all_refs)

    def test_multiline_and_unpinned_other_actions_are_rejected(self):
        valid_sha = "3d3c42e5aac5ba805825da76410c181273ba90b1"
        good = (
            "jobs:\n  qt:\n    steps:\n"
            f"      - uses: actions/checkout@{valid_sha} # v7.0.1\n"
            "      - uses: ./.github/actions/local\n"
        )
        refs, problems = self.other_action_problems("good.yml", good)
        self.assertEqual(problems, [])
        self.assertEqual(refs, [f"actions/checkout@{valid_sha}"])

        for label, text in (
            (
                "multiline floating tag",
                "jobs:\n  qt:\n    steps:\n      - uses:\n          actions/checkout@v4\n",
            ),
            (
                "folded block scalar floating tag",
                "jobs:\n  qt:\n    steps:\n      - uses: >-\n          actions/checkout@v4\n",
            ),
            (
                "yaml alias floating tag",
                "x: &a actions/checkout@v4\njobs:\n  qt:\n    steps:\n      - uses: *a\n",
            ),
            (
                "single-line floating tag",
                "jobs:\n  qt:\n    steps:\n      - uses: actions/checkout@v4\n",
            ),
            (
                "missing ref",
                "jobs:\n  qt:\n    steps:\n      - uses: actions/checkout\n",
            ),
            (
                "multiple @ separators",
                f"jobs:\n  qt:\n    steps:\n      - uses: actions/checkout@v4@{valid_sha}\n",
            ),
            (
                "uppercase sha",
                f"jobs:\n  qt:\n    steps:\n      - uses: actions/checkout@{valid_sha.upper()}\n",
            ),
            (
                "non-string uses value",
                "jobs:\n  qt:\n    steps:\n      - uses:\n          - actions/checkout@v4\n",
            ),
            (
                "duplicate uses key",
                (
                    "jobs:\n  qt:\n    steps:\n"
                    "      - uses: actions/checkout@v4\n"
                    f"        uses: actions/checkout@{valid_sha}\n"
                ),
            ),
        ):
            _, problems = self.other_action_problems("bad.yml", text)
            self.assertTrue(problems, label)

    def test_ci_calls_python_and_bash_ci_and_security_calls_security(self):
        self.assertIn(GYST + "python-ci.yml@", CI)
        self.assertIn(GYST + "bash-ci.yml@", CI)
        self.assertIn(GYST + "security.yml@", SECURITY)
        self.assertIn(GYST + "artifact-release.yml@", RELEASE)

    def test_no_workflow_hands_over_all_secrets_or_needs_doppler(self):
        for text in (CI, RELEASE, SECURITY):
            self.assertNotIn("secrets: inherit", text)
            self.assertNotIn("doppler-", text.replace("no Doppler", ""))


class Workflow(unittest.TestCase):
    """The release workflow's shape. It only runs for real on a pushed tag,
    so the parts that matter are pinned here where they can go red locally."""

    def test_a_manual_dry_run_exists(self):
        self.assertIn("workflow_dispatch:", RELEASE)

    def test_publishing_only_happens_for_a_tag(self):
        self.assertEqual(release_inputs()["publish"], "${{ startsWith(github.ref, 'refs/tags/v') }}")
        self.assertEqual(release_inputs()["tag-prefix"], "v")

    def test_a_pull_request_builds_and_verifies_but_the_publish_input_is_the_tag_test(self):
        self.assertIn("pull_request:", RELEASE)
        self.assertNotIn("publish: true", RELEASE)

    def test_the_gate_and_the_tests_run_before_the_build(self):
        build = release_inputs()["build-command"]
        self.assertLess(build.index("check_version.py"), build.index("pytest"))
        self.assertLess(build.index("pytest"), build.index("packaging/debian/build.sh dist"))

    def test_the_release_notes_are_the_changelog_section_and_must_not_be_empty_on_a_tag(self):
        notes = release_inputs()["release-notes-command"]
        self.assertIn("CHANGELOG.md", notes)
        self.assertIn("test -n \"$notes\"", notes)

    def test_the_debs_are_what_is_published_and_the_count_is_checked(self):
        self.assertEqual(release_inputs()["artifacts"], "dist/*.deb")
        verify = release_inputs()["verify-command"]
        self.assertIn("-eq 3", verify)
        self.assertIn("./scripts/parrot-install-check.sh dist", verify)

    def test_apt_in_the_container_is_non_interactive(self):
        self.assertIn("-e DEBIAN_FRONTEND=noninteractive", PARROT)

    def test_parrot_install_retries_fetch_failures_and_reports_exhaustion(self):
        build = PARROT
        self.assertIn("for attempt in 1 2 3", build)
        self.assertIn("sleep 10", build)
        self.assertIn("sleep 30", build)
        self.assertIn("PARROT_MIRROR_ATTEMPT", build)
        self.assertIn("https://parrotsec.org/docs/mirror-list", build)
        self.assertIn("https://mirror.parrot.sh/direct", build)
        self.assertIn("exit 75", build)
        self.assertIn("if [ \"$status\" -ne 75 ]; then", build)
        self.assertEqual(build.count("apt_fetch apt-get install"), 3)
        self.assertIn("Parrot install check was skipped due to the mirror after 3 attempts.", build)
        self.assertIn("test -f \"$d/metadata.json\"", build)

    def test_the_mirror_rewrite_does_not_double_the_direct_path(self):
        # deb.parrot.sh/direct/parrot became mirror.parrot.sh/direct/direct/parrot
        # and the second attempt died with "does not have a Release file".
        import subprocess

        m = re.search(r'-exec sed -i -E "([^"]+)"', PARROT)
        self.assertIsNotNone(m)
        for src in ("https://deb.parrot.sh/direct/parrot", "https://mirror.parrot.sh/direct/parrot"):
            out = subprocess.run(["sed", "-E", m.group(1)], input="deb " + src + " echo main\n",
                                 capture_output=True, text=True, check=True).stdout
            self.assertEqual(out, "deb https://mirror.parrot.sh/direct/parrot echo main\n")
        self.assertIn('! grep -Rqs "direct/direct" /etc/apt', PARROT)

    def test_the_parrot_hosts_are_named_for_the_egress_list(self):
        endpoints = release_inputs()["extra-allowed-endpoints"]
        for host in ("registry-1.docker.io:443", "deb.parrot.sh:443", "mirror.parrot.sh:443", "deb.debian.org:443"):
            self.assertIn(host, endpoints)

    def test_the_check_script_runs_under_bash_strict_mode(self):
        self.assertTrue(PARROT.startswith("#!/usr/bin/env bash\n"))
        self.assertIn("set -euo pipefail", PARROT.split("docker run")[0])
        self.assertTrue((ROOT / "scripts/parrot-install-check.sh").stat().st_mode & 0o111)


class QtInTheWorkflows(unittest.TestCase):
    """The second package is built, checked and installed like the first."""

    release = RELEASE + PARROT
    ci = CI

    def test_ci_runs_the_smoke_test_with_pyqt6_required_not_skipped(self):
        self.assertIn("python3-pyqt6", self.ci)
        self.assertIn('HAMMUNITION_REQUIRE_PYQT6: "1"', self.ci)

    def test_the_release_installs_runs_and_purges_the_qt_package_on_parrot(self):
        build = PARROT
        self.assertIn("apt-get install -y -qq /dist/hammunition-tray-qt_*_all.deb", build)
        self.assertIn("NotShowIn=KDE;", build)
        self.assertIn("QT_QPA_PLATFORM=offscreen", build)
        self.assertIn("apt-get purge -y -qq hammunition-tray-qt", build)
        self.assertIn("test ! -e /usr/share/hammunition-tray-qt", build)

    def test_ci_requires_node_for_the_time_parity_test_in_both_jobs(self):
        # Without it test_time_parity skips, and the applet's timelogic.js
        # would go untested on every pull request: once in the Python matrix
        # and once in the Qt job.
        self.assertIn("HAMMUNITION_REQUIRE_NODE=1 python -m pytest tests", self.ci)
        self.assertIn('HAMMUNITION_REQUIRE_NODE: "1"', self.ci)

    def test_shellcheck_covers_the_package_build_at_the_old_strictness(self):
        # bash-ci finds scripts by shebang; the scripts the old job named
        # must still have one, and the severity must not drop below style.
        for script in ("install.sh", "uninstall.sh", "packaging/debian/build.sh",
                       "packaging/debian/devctl/postinst", "packaging/debian/devctl/prerm",
                       "scripts/parrot-install-check.sh"):
            first = (ROOT / script).read_text().splitlines()[0]
            self.assertRegex(first, r"^#!.*\b(ba)?sh\b", script)
        self.assertIn("shellcheck-severity: style", self.ci)
        self.assertIn(GYST + "bash-ci.yml@", self.ci)

    def test_both_packages_are_counted_and_present_before_publishing(self):
        verify = release_inputs()["verify-command"]
        self.assertIn("hammunition-tray_", verify)
        self.assertIn("hammunition-tray-qt_", verify)
        self.assertIn("hammunition-devctl_", verify)


class HelperInTheRelease(unittest.TestCase):
    """The helper is versioned, built, checked and installed with the tray."""

    release = RELEASE
    ci = CI

    def test_the_helper_package_carries_the_trays_version(self):
        import tomllib

        meta = json.loads((ROOT / "plasmoid/package/metadata.json").read_text())
        project = tomllib.loads((ROOT / "devctl/pyproject.toml").read_text())["project"]
        self.assertEqual(project["version"], meta["KPlugin"]["Version"])
        self.assertEqual(project["scripts"], {"hammunition-devctl": "hammunition_devctl.devctl:main"})

    def test_ci_runs_the_helper_on_the_oldest_python_it_supports_and_type_checks_it(self):
        self.assertIn("python-versions: '[\"3.11\", \"3.13\"]'", self.ci)
        self.assertIn("mypy --strict --python-version 3.11 devctl/hammunition_devctl", self.ci)
        self.assertIn("mypy --strict --python-version 3.13 devctl/hammunition_devctl", self.ci)
        self.assertIn("python -m pip install ./devctl", self.ci)
        self.assertIn('test "$(hammunition-devctl --version)" = "hammunition-devctl contract 1"', self.ci)

    def test_ci_lints_the_maintainer_scripts(self):
        # Found by shebang, not listed: they must keep one.
        for script in ("postinst", "prerm"):
            self.assertTrue((ROOT / "packaging/debian/devctl" / script).read_text().startswith("#!"))

    def test_the_release_installs_the_helper_through_its_wrapper_and_removes_it(self):
        build = PARROT
        self.assertIn("apt-get install -y -qq /dist/hammunition-devctl_*_all.deb", build)
        self.assertIn("hammunition-devctl contract 1", build)
        self.assertIn("test ! -e /usr/local/libexec/hammunition-devctl", build)
        self.assertIn("-eq 3", release_inputs()["verify-command"])
