"""End-to-end: fixture -> export -> real ``skillopt_sleep`` dry-run (mock backend).

This is the integration seam between the Dify bridge and the Sleep loop: it proves
that a file produced by :func:`dify_skill_loop.export.export_tasks` is accepted by
the *real* ``skillopt_sleep`` loader (including rule-judge validation) and that the
full dry-run cycle (CLI -> loader -> ``run_sleep_cycle`` -> mock backend -> held-out
gate) runs cleanly and does NOT adopt any change (no regression).

Marked ``e2e`` (see ``pyproject.toml``); the sleep package is required but no network
is used. State is isolated under ``tmp_path`` via ``--claude-home`` so the test never
touches the user's ``~/.skillopt-sleep``.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from dify_skill_loop.clickhouse import FixtureClient
from dify_skill_loop.config import DifyIntegrationConfig, JudgeOptions
from dify_skill_loop.export import export_tasks
from skillopt_sleep.tasks_file import load_tasks_file

pytestmark = [pytest.mark.e2e]

FIXTURE = Path(__file__).resolve().parent.parent / "dify_skill_loop" / "fixtures" / "sample_traces.jsonl"
NOW = datetime(2026, 11, 29, 0, 0, tzinfo=timezone.utc)


def _export_fixture_tasks(tmp_path: Path) -> Path:
    cfg = DifyIntegrationConfig(
        project="skillopt-dify-e2e",
        judge=JudgeOptions(kind="rubric", rubric="The answer must directly address the user's request."),
    )
    client = FixtureClient(str(FIXTURE), now=NOW)
    out = tmp_path / "tasks.json"
    export_tasks(cfg, client, out=out)
    return out


def test_export_is_accepted_by_real_sleep_loader(tmp_path):
    """The exported file must pass the real load_tasks_file (incl. rule-judge validation)."""
    tasks_file = _export_fixture_tasks(tmp_path)
    tasks, meta = load_tasks_file(str(tasks_file))

    # Two clusters from the fixture: diagram (2 traces merged) + qa (1 trace).
    assert len(tasks) == 2
    assert meta["reviewed"] is False
    assert meta["format"] == "skillopt_sleep.tasks.v1"
    assert meta["n_sessions"] == 2

    ids = [t.id for t in tasks]
    assert all(re.fullmatch(r"dify-[0-9a-f]{12}", i) for i in ids)
    # Stable, distinct ids; splits are a valid partition.
    assert len(set(ids)) == 2
    splits = [t.split for t in tasks]
    assert set(splits) <= {"train", "val", "test"}
    # The rubric judge must be carried through (non-empty reference on every task).
    assert all(t.reference_kind == "rubric" and t.reference for t in tasks)
    # The diagram task's solution is non-empty (the 200-char-preview salvage works).
    diagram = next(t for t in tasks if "架构图" in t.intent)
    assert diagram.attempted_solution.strip()


def test_real_sleep_dry_run_runs_clean_and_adopts_nothing(tmp_path):
    """Full dry-run through the real CLI (isolated state) returns 0 and rejects the no-op."""
    tasks_file = _export_fixture_tasks(tmp_path)

    iso_home = tmp_path / "iso" / ".claude"
    iso_home.mkdir(parents=True)

    import skillopt_sleep.__main__ as sleep_main

    rc = sleep_main.main(
        [
            "dry-run",
            "--tasks-file",
            str(tasks_file),
            "--backend",
            "mock",
            "--project",
            "skillopt-dify-e2e",
            "--claude-home",
            str(iso_home),
            "--max-tasks",
            "50",
        ]
    )
    assert rc == 0

    # Isolation: any state the cycle wrote must live under the tmp dir, never the user home.
    iso_state = tmp_path / "iso" / ".skillopt-sleep"
    assert iso_state.exists(), f"expected isolated sleep state under {iso_state}"


def test_real_sleep_dry_run_rejects_noop_gate(capfd, tmp_path):
    """The held-out gate runs and rejects the mock no-op (no regression)."""
    tasks_file = _export_fixture_tasks(tmp_path)
    iso_home = tmp_path / "iso" / ".claude"
    iso_home.mkdir(parents=True)

    import skillopt_sleep.__main__ as sleep_main

    rc = sleep_main.main(
        [
            "dry-run",
            "--tasks-file",
            str(tasks_file),
            "--backend",
            "mock",
            "--project",
            "skillopt-dify-e2e",
            "--claude-home",
            str(iso_home),
        ]
    )
    assert rc == 0
    out = capfd.readouterr().out
    # The held-out gate line is present and the no-op was rejected (mock always rejects a no-op).
    assert "held-out" in out
    assert "reject" in out or "accepted=False" in out
