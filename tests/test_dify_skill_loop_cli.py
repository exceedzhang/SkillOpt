"""Tests for the dify_skill_loop export CLI (export_tasks + both entry points).

Covers the full config -> ETL -> judge -> redact -> write pipeline using a
fixture-backed client (no ClickHouse), the ``--validate-only`` path, argument
validation, and the ``python -m dify_skill_loop.export`` / subcommand dispatch.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from dify_skill_loop import __main__ as bridge_main
from dify_skill_loop import export
from dify_skill_loop.clickhouse import FixtureClient, TraceBatch
from dify_skill_loop.config import DifyIntegrationConfig, JudgeOptions, RedactOptions, ScoresConfig
from dify_skill_loop.export import ExportResult, export_tasks

FIXTURE = Path(__file__).resolve().parent.parent / "dify_skill_loop" / "fixtures" / "sample_traces.jsonl"
# Pinned clock: the fixture traces are 2026-11-28, within the 72h default lookback.
NOW = datetime(2026, 11, 29, 0, 0, tzinfo=timezone.utc)


def _cfg(**overrides) -> DifyIntegrationConfig:
    base = dict(
        project="skillopt-dify",
        judge=JudgeOptions(kind="rubric", rubric="The final answer must address the user's request."),
    )
    base.update(overrides)
    return DifyIntegrationConfig(**base)


def _client() -> FixtureClient:
    return FixtureClient(FIXTURE, now=NOW)


def _ns(**overrides) -> argparse.Namespace:
    base = dict(
        validate_only=False,
        input=None,
        config=None,
        out=None,
        lookback_hours=None,
        max_tasks=None,
        mark_reviewed=False,
        confirm_reviewed=False,
    )
    base.update(overrides)
    return argparse.Namespace(**base)


def _load(path) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


class _StaticClient:
    """Client that returns a fixed TraceBatch regardless of the window."""

    def __init__(self, batch: TraceBatch) -> None:
        self._batch = batch

    def load_trace_batch(self, *, since_hours, trace_filter, limit):
        return self._batch

    def load_scores(self, *, since_hours, source, limit, project_id=None):
        return []


def _root_row(trace_id: str, prompt: str, final: str) -> dict:
    return {
        "trace_id": trace_id,
        "span_id": "a" * 16,
        "parent_span_id": "",
        "name": "message",
        "type": "CHAIN",
        "trace_name": "app",
        "start_time": "2026-11-28T10:00:00+00:00",
        "session_id": "sess-1",
        "user_id": "user-1",
        "tags": [],
        "input": json.dumps([{"role": "user", "content": prompt}]),
        "output": json.dumps([{"role": "assistant", "content": final}]),
        "metadata_names": [],
        "metadata_values": [],
    }


# --- full pipeline (fixture) ------------------------------------------------


def test_export_tasks_full_pipeline(tmp_path):
    out = tmp_path / "tasks.json"
    result = export_tasks(_cfg(), _client(), out=out)

    assert isinstance(result, ExportResult)
    assert result.n_tasks == 2
    assert result.n_traces == 3
    assert result.reviewed is False
    assert sum(result.splits.values()) == 2
    assert result.path == str(out.resolve())

    payload = _load(out)
    assert payload["format"] == "skillopt_sleep.tasks.v1"
    assert payload["reviewed"] is False
    assert len(payload["tasks"]) == 2
    for task in payload["tasks"]:
        assert task["reference_kind"] == "rubric"
        assert task["reference"].strip()
        assert task["judge"] == {}


def test_export_tasks_deterministic(tmp_path):
    a = export_tasks(_cfg(), _client(), out=tmp_path / "a.json")
    b = export_tasks(_cfg(), _client(), out=tmp_path / "b.json")
    assert a.splits == b.splits
    assert _load(tmp_path / "a.json") == _load(tmp_path / "b.json")


def test_export_tasks_lookback_override(tmp_path):
    # 1h lookback excludes the 2026-11-28 fixture traces -> zero tasks.
    result = export_tasks(_cfg(), _client(), out=tmp_path / "t.json", lookback_hours=1)
    assert result.n_tasks == 0
    assert result.n_traces == 0


def test_export_tasks_max_tasks_override(tmp_path):
    result = export_tasks(_cfg(), _client(), out=tmp_path / "t.json", max_tasks=1)
    # The 2-trace diagram cluster beats the 1-trace qa cluster.
    assert result.n_tasks == 1
    assert "向量数据库" not in _load(tmp_path / "t.json")["tasks"][0]["intent"]


def test_export_tasks_mark_reviewed(tmp_path):
    export_tasks(_cfg(), _client(), out=tmp_path / "t.json", reviewed=True)
    assert _load(tmp_path / "t.json")["reviewed"] is True


def test_export_auto_reviewed_and_exact_reference_from_scores(tmp_path):
    """Human annotation in ClickHouse scores -> auto reviewed + exact reference."""
    fixture = tmp_path / "traces.jsonl"
    fixture.write_text(
        json.dumps(_root_row("1" * 32, "画一张架构图\n", "已生成 SVG")) + "\n", encoding="utf-8"
    )
    scores = [
        {
            "id": "r1",
            "timestamp": "2026-11-29T00:00:00+00:00",
            "trace_id": None,
            "session_id": "sess-1",
            "observation_id": None,
            "name": "reviewed",
            "value": 1,
            "data_type": "BOOLEAN",
            "source": "ANNOTATION",
            "string_value": "True",
            "is_deleted": 0,
        },
        {
            "id": "c1",
            "timestamp": "2026-11-29T00:00:01+00:00",
            "trace_id": None,
            "session_id": "sess-1",
            "observation_id": None,
            "name": "comment",
            "value": 0,
            "data_type": "TEXT",
            "source": "ANNOTATION",
            "string_value": "下载svg文件并确认显示正确",
            "is_deleted": 0,
        },
    ]
    client = FixtureClient(fixture, now=NOW, scores=scores)
    cfg = _cfg(scores=ScoresConfig(enabled=True))
    out = tmp_path / "tasks.json"
    result = export_tasks(cfg, client, out=out)

    assert result.reviewed is True  # the only task's session is reviewed
    payload = _load(out)
    assert payload["reviewed"] is True
    assert len(payload["tasks"]) == 1
    task = payload["tasks"][0]
    assert task["reference_kind"] == "exact"
    assert task["reference"] == "下载svg文件并确认显示正确"
    assert task["judge"] == {}


def _score(session_id: str, name: str, *, value: int, string_value: str) -> dict:
    return {
        "id": f"{name}-{session_id}",
        "timestamp": "2026-11-29T00:00:00+00:00",
        "trace_id": None,
        "session_id": session_id,
        "observation_id": None,
        "name": name,
        "value": value,
        "data_type": "BOOLEAN" if name == "reviewed" else "TEXT",
        "source": "ANNOTATION",
        "string_value": string_value,
        "is_deleted": 0,
    }


def test_export_reviewed_requires_every_task_reviewed(tmp_path):
    """C1: the reviewed gate is conservative — one unreviewed task keeps it False."""
    rows = [
        _root_row("a" * 32, "画一张架构图\n", "已生成 SVG"),
        {**_root_row("b" * 32, "解释向量数据库\n", "向量数据库是…"), "session_id": "sess-2"},
    ]
    fixture = tmp_path / "traces.jsonl"
    fixture.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    client = FixtureClient(fixture, now=NOW, scores=[_score("sess-1", "reviewed", value=1, string_value="True")])
    result = export_tasks(_cfg(scores=ScoresConfig(enabled=True)), client, out=tmp_path / "t.json")

    assert result.n_tasks == 2
    assert result.reviewed is False  # sess-2's task is not reviewed
    assert _load(tmp_path / "t.json")["reviewed"] is False


def test_export_reviewed_requires_all_sessions_of_cluster(tmp_path):
    """C2: a multi-session cluster is reviewed only when EVERY session is reviewed."""
    rows = [
        _root_row("a" * 32, "画一张架构图\n", "已生成 SVG"),  # sess-1
        {**_root_row("b" * 32, "画一张架构图\n", "已生成 SVG2"), "session_id": "sess-2"},
    ]
    fixture = tmp_path / "traces.jsonl"
    fixture.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    client = FixtureClient(fixture, now=NOW, scores=[_score("sess-1", "reviewed", value=1, string_value="True")])
    result = export_tasks(_cfg(scores=ScoresConfig(enabled=True)), client, out=tmp_path / "t.json")

    assert result.n_tasks == 1  # the two traces cluster (same prompt)
    assert result.reviewed is False  # sess-2 not reviewed -> inner all() holds


def test_export_tasks_rejects_bad_overrides(tmp_path):
    with pytest.raises(ValueError):
        export_tasks(_cfg(), _client(), out=tmp_path / "a.json", lookback_hours=-1)
    with pytest.raises(ValueError):
        export_tasks(_cfg(), _client(), out=tmp_path / "b.json", max_tasks=0)


def test_export_tasks_rejects_broken_judge(tmp_path):
    cfg = _cfg(judge=JudgeOptions(kind="rubric", rubric="   "))  # empty rubric
    with pytest.raises(ValueError):
        export_tasks(cfg, _client(), out=tmp_path / "t.json")


def test_export_tasks_redact_applied(tmp_path):
    secret = "sk-abcDEF1234567890"  # matches sk-[A-Za-z0-9_-]{10,}
    batch = TraceBatch(spans=[_root_row("f" * 32, f"please use key {secret} ok", "done")])
    export_tasks(_cfg(), _StaticClient(batch), out=tmp_path / "t.json")
    intent = _load(tmp_path / "t.json")["tasks"][0]["intent"]
    assert "[REDACTED_OPENAI_KEY]" in intent
    assert secret not in intent


def test_export_tasks_disabled_redact(tmp_path):
    cfg = DifyIntegrationConfig(
        project="skillopt-dify",
        judge=JudgeOptions(kind="rubric", rubric="r"),
        redact=RedactOptions(enabled=False),
    )
    batch = TraceBatch(spans=[_root_row("f" * 32, "key sk-abcDEF1234567890", "done")])
    export_tasks(cfg, _StaticClient(batch), out=tmp_path / "t.json")
    assert "sk-abcDEF1234567890" in _load(tmp_path / "t.json")["tasks"][0]["intent"]


# --- --validate-only --------------------------------------------------------


def test_run_validate_only_ok(tmp_path, capsys):
    out = tmp_path / "t.json"
    export_tasks(_cfg(), _client(), out=out)
    rc = export.run(_ns(validate_only=True, input=str(out)))
    assert rc == 0
    out_text = capsys.readouterr().out
    assert "valid" in out_text
    assert "2 task(s)" in out_text


def test_run_validate_only_missing_in():
    with pytest.raises(SystemExit) as exc:
        export.run(_ns(validate_only=True, input=None))
    assert "--in" in str(exc.value)


def test_run_validate_only_broken_rule_judge(tmp_path):
    # A rule judge with a bad regex fails the same loader the sleep cycle uses.
    payload = {
        "format": "skillopt_sleep.tasks.v1",
        "project": "skillopt-dify",
        "transcript_source": "dify/langfuse",
        "n_sessions": 1,
        "target_skill_path": "",
        "reviewed": False,
        "tasks": [
            {
                "id": "dify-000000000001",
                "project": "skillopt-dify",
                "intent": "do X",
                "reference_kind": "rule",
                "judge": {"kind": "rule", "checks": [{"op": "regex", "arg": "([unclosed"}]},
                "reference": "",
            }
        ],
    }
    out = tmp_path / "bad.json"
    out.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError):
        export.run(_ns(validate_only=True, input=str(out)))


# --- argument validation ----------------------------------------------------


def test_run_export_requires_config():
    with pytest.raises(SystemExit) as exc:
        export.run(_ns(validate_only=False, config=None, out="x"))
    assert "--config" in str(exc.value)


def test_run_export_requires_out():
    with pytest.raises(SystemExit) as exc:
        export.run(_ns(validate_only=False, config="c.yaml", out=None))
    assert "--out" in str(exc.value)


def test_run_mark_reviewed_requires_confirm():
    with pytest.raises(SystemExit) as exc:
        export.run(
            _ns(
                validate_only=False,
                config="c.yaml",
                out="x",
                mark_reviewed=True,
                confirm_reviewed=False,
            )
        )
    assert "--confirm-reviewed" in str(exc.value)


# --- entry points -----------------------------------------------------------


def test_module_main_validate_only(tmp_path):
    out = tmp_path / "t.json"
    export_tasks(_cfg(), _client(), out=out)
    rc = export.main(["--validate-only", "--in", str(out)])
    assert rc == 0


def test_module_main_missing_args():
    with pytest.raises(SystemExit):
        export.main([])  # no --config / --validate-only -> argparse error


def test_subcommand_export_validate_only(tmp_path):
    out = tmp_path / "t.json"
    export_tasks(_cfg(), _client(), out=out)
    rc = bridge_main.main(["export", "--validate-only", "--in", str(out)])
    assert rc == 0


def test_subcommand_deploy_builds(tmp_path):
    body = tmp_path / "s.md"
    body.write_text("生成架构图。", encoding="utf-8")
    out = tmp_path / "skill.zip"
    rc = bridge_main.main(
        ["deploy", "--skill-md", str(body), "--name", "ok-skill", "--description", "d", "--out", str(out)]
    )
    assert rc == 0
    assert out.exists()


def test_subcommand_deploy_requires_args():
    with pytest.raises(SystemExit):
        bridge_main.main(["deploy"])


def test_subcommand_requires_command():
    with pytest.raises(SystemExit):
        bridge_main.main([])
