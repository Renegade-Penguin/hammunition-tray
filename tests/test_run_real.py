"""The real runner's long-run branch, with a harmless stub and no fake.

``run(argv, timeout=...)`` is the path ``modem reset`` takes as root: a bound
that kills the whole process group, and an environment of three words. Every
other test fakes the runner, so these are the only ones that would notice that
branch being removed.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from hammunition_devctl import run as run_mod
from hammunition_devctl.run import run, set_runner


@pytest.fixture(autouse=True)
def _real_runner() -> None:
    set_runner(None)


def _script(tmp_path: Path, body: str) -> tuple[str, ...]:
    path = tmp_path / "stub.sh"
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return ("/bin/sh", str(path))


def _gone(pid: int) -> bool:
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.1)
    return False


def test_the_long_run_kills_a_term_ignoring_child_and_its_descendants(tmp_path: Path) -> None:
    pidfile = tmp_path / "pid"
    argv = _script(
        tmp_path,
        f"trap '' TERM\n(trap '' TERM; echo $$ > {pidfile}; while :; do sleep 1; done) &\n"
        "while :; do sleep 1; done\n",
    )
    started = time.monotonic()
    result = run(argv, timeout=1)
    assert result.returncode == 124
    assert time.monotonic() - started < 10
    assert _gone(int(pidfile.read_text()))


def test_the_long_run_gives_the_child_three_words_of_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SECRET_TOKEN", "hunter2")
    monkeypatch.setenv("LD_PRELOAD", "/nonexistent.so")
    result = run(_script(tmp_path, "echo \"$SECRET_TOKEN|$LD_PRELOAD|$PATH|$LC_ALL|$LANG\"\n"), timeout=5)
    assert result.ok
    assert result.stdout.strip() == f"||{run_mod.LONG_ENV['PATH']}|C|C"


def test_the_long_run_is_not_the_20_second_default(tmp_path: Path) -> None:
    result = run(_script(tmp_path, "echo done\n"), timeout=5)
    assert (result.ok, result.stdout.strip()) == (True, "done")


def test_the_ordinary_run_keeps_the_inherited_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SOME_VAR", "kept")
    result = run(_script(tmp_path, 'echo "$SOME_VAR"\n'))
    assert result.stdout.strip() == "kept"


def test_a_missing_program_is_127_on_the_long_path_too() -> None:
    assert run(("/nonexistent/prog",), timeout=5).returncode == 127
