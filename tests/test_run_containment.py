"""``containment_problem``: fail closed, with no systemd needed to run the test."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from hammunition_devctl import run as run_mod


@pytest.fixture
def tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    boot = tmp_path / "systemd-system"
    boot.mkdir()
    srun = tmp_path / "systemd-run"
    sctl = tmp_path / "systemctl"
    for f in (srun, sctl):
        f.write_text("#!/bin/sh\n")
        f.chmod(0o755)
    monkeypatch.setattr(run_mod, "SYSTEMD_BOOT_DIR", str(boot))
    monkeypatch.setattr(run_mod, "SYSTEMD_RUN", str(srun))
    monkeypatch.setattr(run_mod, "SYSTEMCTL", str(sctl))
    monkeypatch.setattr(run_mod, "ROOT_UID", os.getuid())
    return {"boot": boot, "run": srun, "ctl": sctl}


def test_a_system_with_systemd_and_root_owned_tools_is_contained(tree: dict[str, Path]) -> None:
    assert run_mod.containment_problem() is None


def test_no_systemd_as_init_fails_closed(tree: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run_mod, "SYSTEMD_BOOT_DIR", str(tree["boot"] / "absent"))
    assert "running init" in str(run_mod.containment_problem())


@pytest.mark.parametrize("which", ["run", "ctl"])
def test_a_missing_program_fails_closed(tree: dict[str, Path], which: str) -> None:
    tree[which].unlink()
    assert "not available" in str(run_mod.containment_problem())


@pytest.mark.parametrize("which", ["run", "ctl"])
def test_a_program_others_can_write_fails_closed(tree: dict[str, Path], which: str) -> None:
    tree[which].chmod(0o775)
    assert "root-owned" in str(run_mod.containment_problem())


def test_a_program_root_does_not_own_fails_closed(
    tree: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_mod, "ROOT_UID", os.getuid() + 1)
    assert "root-owned" in str(run_mod.containment_problem())
