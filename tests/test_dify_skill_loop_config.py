"""Unit tests for dify_skill_loop.config (YAML load, env expansion, validation)."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from dify_skill_loop.config import DifyIntegrationConfig, ScoresConfig, load_config


def _write(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "dify.yaml"
    p.write_text(textwrap.dedent(body), encoding="utf-8")
    return p


def test_empty_file_gives_defaults(tmp_path: Path) -> None:
    cfg = load_config(_write(tmp_path, ""))
    assert cfg == DifyIntegrationConfig()
    assert cfg.project == "skillopt-dify"
    assert cfg.clickhouse.table == "events_core"
    assert cfg.trace.root_span_name == "message"
    assert cfg.judge.kind == "rubric"
    assert cfg.output.reviewed is False


def test_full_config_round_trip(tmp_path: Path) -> None:
    p = _write(
        tmp_path,
        """\
        project: my-project
        clickhouse:
          host: ch.example
          port: 9000
          username: alice
          password: secret
          database: default
          table: events_core
          secure: true
        trace:
          trace_name: diagram-agent
        etl:
          lookback_hours: 24
          max_tasks: 50
          holdout_fraction: 0.5
          seed: 7
        judge:
          kind: exact
          exact: "hello"
        redact:
          enabled: false
          extra_patterns: ["token-[A-Z]+"]
        output:
          reviewed: true
        scores:
          enabled: true
          source: ANNOTATION
          review_score_names: [reviewed, approved]
          reference_score_name: comment
        """,
    )
    cfg = load_config(p)
    assert cfg.project == "my-project"
    assert cfg.clickhouse.host == "ch.example"
    assert cfg.clickhouse.port == 9000
    assert cfg.clickhouse.secure is True
    assert cfg.trace.trace_name == "diagram-agent"
    assert cfg.etl.seed == 7
    assert cfg.judge.kind == "exact"
    assert cfg.judge.exact == "hello"
    assert cfg.redact.enabled is False
    assert cfg.redact.extra_patterns == ["token-[A-Z]+"]
    assert cfg.output.reviewed is True
    assert cfg.scores.enabled is True
    assert cfg.scores.review_score_names == ["reviewed", "approved"]
    assert cfg.scores.reference_score_name == "comment"

    # to_dict is a stable plain-dict view of every field.
    d = cfg.to_dict()
    assert d["project"] == "my-project"
    assert d["clickhouse"]["port"] == 9000
    assert d["etl"]["seed"] == 7
    assert set(d) == {"project", "clickhouse", "trace", "etl", "judge", "redact", "output", "scores"}


def test_scores_config_rejects_overlapping_review_and_reference_names() -> None:
    """A score name cannot be both a review marker and the reference text."""
    with pytest.raises(ValueError, match="distinct"):
        ScoresConfig(review_score_names=["comment"], reference_score_name="comment")


def test_env_var_expansion(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TEST_CH_PW", "s3cret")
    p = _write(
        tmp_path,
        """\
        clickhouse:
          password: ${TEST_CH_PW}
        """,
    )
    assert load_config(p).clickhouse.password == "s3cret"


def test_missing_env_var_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("NOT_SET_CH_PW", raising=False)
    p = _write(tmp_path, "clickhouse:\n  password: ${NOT_SET_CH_PW}\n")
    with pytest.raises(ValueError, match="NOT_SET_CH_PW"):
        load_config(p)


def test_unknown_key_raises(tmp_path: Path) -> None:
    p = _write(tmp_path, "etl:\n  bogus_option: 1\n")
    with pytest.raises(ValueError, match="bogus_option"):
        load_config(p)


def test_empty_project_raises(tmp_path: Path) -> None:
    p = _write(tmp_path, "project: ''\n")
    with pytest.raises(ValueError, match="project"):
        load_config(p)


def test_non_mapping_section_raises(tmp_path: Path) -> None:
    p = _write(tmp_path, "etl: 42\n")
    with pytest.raises(ValueError, match="mapping"):
        load_config(p)


def test_shipped_default_config_loads_with_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """configs/dify/dify.yaml must load (with its env placeholder satisfied)."""
    monkeypatch.setenv("CLICKHOUSE_PASSWORD", "x")
    repo_root = Path(__file__).resolve().parents[1]
    cfg = load_config(repo_root / "configs" / "dify" / "dify.yaml")
    assert cfg.project == "skillopt-dify"
    assert cfg.clickhouse.password == "x"
    assert cfg.judge.kind == "rubric"
    assert cfg.output.reviewed is False
