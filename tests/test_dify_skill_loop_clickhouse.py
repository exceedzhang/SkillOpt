"""Unit tests for dify_skill_loop.clickhouse (offline fixture client + SQL builders)."""

from __future__ import annotations

import builtins
import inspect
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from dify_skill_loop.clickhouse import (
    CHClient,
    ClickHouseClient,
    FixtureClient,
    TraceBatch,
    build_root_trace_query,
    build_scores_query,
    build_trace_spans_query,
)
from dify_skill_loop.config import ClickHouseConfig, TraceFilter

FIXTURE = Path(__file__).resolve().parents[1] / "dify_skill_loop" / "fixtures" / "sample_traces.jsonl"
NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)


def _client() -> FixtureClient:
    return FixtureClient(FIXTURE, now=NOW)


def _batch(since_hours: int = 72, trace_filter: TraceFilter | None = None, limit: int = 10) -> TraceBatch:
    return _client().load_trace_batch(since_hours=since_hours, trace_filter=trace_filter or TraceFilter(), limit=limit)


# --------------------------------------------------------------------------- #
# FixtureClient
# --------------------------------------------------------------------------- #


def test_fixture_returns_all_spans_of_selected_traces() -> None:
    batch = _batch()
    assert len(batch.spans) == 6
    assert len(batch.trace_ids) == 3

    roots = [span for span in batch.spans if span["parent_span_id"] == ""]
    assert len(roots) == 3
    assert all(root["type"] == "CHAIN" and root["name"] == "message" for root in roots)

    generations = [span for span in batch.spans if span["type"] == "GENERATION"]
    assert len(generations) == 3
    assert all(gen["provided_model_name"] == "Qwen/Qwen3.6-27B-FP8" for gen in generations)


def test_fixture_lookback_window_excludes_old_traces() -> None:
    # All fixture traces are from 2026-11-28; a 1h window from 2026-11-29 has none.
    assert _batch(since_hours=1).spans == []


def test_fixture_limit_keeps_latest_traces() -> None:
    batch = _batch(limit=1)
    assert len(batch.spans) == 2
    assert batch.trace_ids == ["c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8"]  # 11:00, the latest


def test_fixture_trace_name_filter() -> None:
    batch = _batch(trace_filter=TraceFilter(trace_name="qa-agent"))
    assert batch.trace_ids == ["c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8"]
    assert len(batch.spans) == 2


def test_fixture_is_deterministic() -> None:
    assert _batch().spans == _batch().spans


def test_fixture_rejects_bad_arguments() -> None:
    with pytest.raises(ValueError, match="since_hours"):
        _batch(since_hours=-1)
    with pytest.raises(ValueError, match="limit"):
        _batch(limit=0)


def test_fixture_rows_are_valid_jsonl() -> None:
    for line in FIXTURE.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            assert {"trace_id", "span_id", "parent_span_id", "name", "type", "start_time"} <= set(row)


def test_both_clients_share_the_interface() -> None:
    for cls in (FixtureClient, CHClient):
        params = list(inspect.signature(cls.load_trace_batch).parameters)
        assert params == ["self", "since_hours", "trace_filter", "limit"]
    assert hasattr(ClickHouseClient, "load_trace_batch")


# --------------------------------------------------------------------------- #
# SQL builders
# --------------------------------------------------------------------------- #


def test_root_query_contains_all_filters() -> None:
    sql, params = build_root_trace_query(
        ClickHouseConfig(), TraceFilter(trace_name="diagram-agent"), since_hours=24, limit=5
    )
    assert "FROM default.events_core" in sql
    assert "type = {root_type:String}" in sql
    assert "name = {root_name:String}" in sql
    assert "parent_span_id = ''" in sql
    assert "INTERVAL {since_hours:UInt32} HOUR" in sql
    assert "ORDER BY start_time DESC" in sql
    assert "LIMIT {limit:UInt32}" in sql
    assert params == {
        "root_type": "CHAIN",
        "root_name": "message",
        "since_hours": 24,
        "limit": 5,
        "trace_name": "diagram-agent",
    }


def test_root_query_omits_trace_name_when_unset() -> None:
    _, params = build_root_trace_query(ClickHouseConfig(), TraceFilter(), since_hours=1, limit=1)
    assert "trace_name" not in params


def test_spans_query_parameters() -> None:
    sql, params = build_trace_spans_query(ClickHouseConfig(), ["t1", "t2"])
    assert "trace_id IN {trace_ids:Array(String)}" in sql
    assert "ORDER BY trace_id, start_time" in sql
    assert params == {"trace_ids": ["t1", "t2"]}


def test_spans_query_rejects_empty_ids() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        build_trace_spans_query(ClickHouseConfig(), [])


def test_scores_query_contains_window_source_limit_and_project() -> None:
    sql, params = build_scores_query(
        ClickHouseConfig(), since_hours=24, source="ANNOTATION", limit=5, project_id="skillopt-dify"
    )
    assert "FROM default.scores" in sql
    assert "source = {source:String}" in sql
    assert "is_deleted = 0" in sql
    assert "INTERVAL {since_hours:UInt32} HOUR" in sql
    assert "project_id = {project_id:String}" in sql
    assert "ORDER BY timestamp DESC" in sql
    assert "LIMIT {limit:UInt32}" in sql
    assert params == {"source": "ANNOTATION", "since_hours": 24, "limit": 5, "project_id": "skillopt-dify"}


def test_scores_query_omits_project_when_unset() -> None:
    _, params = build_scores_query(ClickHouseConfig(), since_hours=1, source="ANNOTATION", limit=1)
    assert "project_id" not in params


def test_scores_query_rejects_bad_arguments() -> None:
    with pytest.raises(ValueError, match="since_hours"):
        build_scores_query(ClickHouseConfig(), since_hours=-1, source="ANNOTATION", limit=1)
    with pytest.raises(ValueError, match="limit"):
        build_scores_query(ClickHouseConfig(), since_hours=1, source="ANNOTATION", limit=0)


def test_identifier_injection_is_rejected() -> None:
    with pytest.raises(ValueError, match="database"):
        build_root_trace_query(
            ClickHouseConfig(database="default; DROP TABLE x"), TraceFilter(), since_hours=1, limit=1
        )


def test_root_query_rejects_bad_arguments() -> None:
    with pytest.raises(ValueError, match="since_hours"):
        build_root_trace_query(ClickHouseConfig(), TraceFilter(), since_hours=-1, limit=1)
    with pytest.raises(ValueError, match="limit"):
        build_root_trace_query(ClickHouseConfig(), TraceFilter(), since_hours=1, limit=0)


# --------------------------------------------------------------------------- #
# CHClient (injected connection stub — no clickhouse-connect needed)
# --------------------------------------------------------------------------- #


class _Result:
    def __init__(self, columns: list[str], rows: list[tuple]) -> None:
        self.column_names = columns
        self.result_rows = rows


class _Conn:
    def __init__(self, results: list[_Result]) -> None:
        self.results = results
        self.calls: list[tuple[str, dict]] = []

    def query(self, sql: str, parameters: dict | None = None) -> _Result:
        self.calls.append((sql, parameters or {}))
        return self.results.pop(0)


def test_chclient_two_step_load_with_injected_connection() -> None:
    conn = _Conn(
        [
            _Result(["trace_id", "span_id"], [("t1", "s1")]),
            _Result(
                ["trace_id", "span_id", "type"],
                [("t1", "s1", "CHAIN"), ("t1", "s2", "GENERATION")],
            ),
        ]
    )
    client = CHClient(ClickHouseConfig(), connection=conn)
    batch = client.load_trace_batch(since_hours=24, trace_filter=TraceFilter(), limit=5)

    assert [span["span_id"] for span in batch.spans] == ["s1", "s2"]
    assert len(conn.calls) == 2
    assert conn.calls[1][1] == {"trace_ids": ["t1"]}


def test_chclient_skips_span_query_when_no_roots() -> None:
    conn = _Conn([_Result(["trace_id"], [])])
    client = CHClient(ClickHouseConfig(), connection=conn)
    batch = client.load_trace_batch(since_hours=1, trace_filter=TraceFilter(), limit=5)
    assert batch.spans == []
    assert len(conn.calls) == 1


def test_chclient_without_dependency_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def fake_import(name: str, *args, **kwargs):
        if name == "clickhouse_connect":
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    client = CHClient(ClickHouseConfig())
    with pytest.raises(RuntimeError, match="clickhouse-connect"):
        client.load_trace_batch(since_hours=1, trace_filter=TraceFilter(), limit=1)
