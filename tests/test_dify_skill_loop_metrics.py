"""Offline tests for dify_skill_loop.metrics (no network; a fake connection records calls)."""

import re

from dify_skill_loop import metrics
from dify_skill_loop.config import ClickHouseConfig


class _FakeConnection:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def query_dataframe(self, sql, params=None):
        self.calls.append((sql, params or {}))
        return None

    def close(self) -> None:
        pass


def _cfg() -> ClickHouseConfig:
    return ClickHouseConfig(
        host="localhost",
        port=8123,
        username="u",
        password="p",
        database="default",
        table="events_core",
    )


def test_usage_query_shape() -> None:
    sql, params = metrics.build_skill_usage_query(_cfg(), since_hours=72)
    assert "ARRAY JOIN skills_resource_loaded AS t" in sql
    assert "toStartOfDay(start_time) AS day" in sql
    assert "uniqExact(user_id) AS users" in sql
    assert "uniqExact(session_id) AS sessions" in sql
    assert "LIMIT {limit:UInt32}" in sql
    assert params == {"since_hours": 72, "limit": 100}


def test_skill_filter_adds_param() -> None:
    sql, params = metrics.build_skill_usage_query(_cfg(), since_hours=24, skill="refund-requests")
    assert "t.skillName = {skill:String}" in sql
    assert params == {"since_hours": 24, "skill": "refund-requests", "limit": 100}


def test_latency_query_uses_quantiles() -> None:
    sql, _ = metrics.build_skill_latency_query(_cfg(), since_hours=24)
    assert "quantile(0.5)(dateDiff('millisecond', start_time, end_time))" in sql
    assert "quantile(0.9)(dateDiff('millisecond', start_time, end_time))" in sql
    assert "end_time IS NOT NULL" in sql


def test_cost_query_uses_total_cost() -> None:
    sql, _ = metrics.build_skill_cost_query(_cfg(), since_hours=24)
    assert "sum(total_cost) AS total_cost" in sql
    assert "usage_details['total']" in sql


def test_tokens_query_maps_input_output_total() -> None:
    sql, _ = metrics.build_skill_tokens_query(_cfg(), since_hours=24)
    assert "usage_details['input']" in sql
    assert "usage_details['output']" in sql
    assert "usage_details['total']" in sql


def test_errors_query_filters_level() -> None:
    sql, _ = metrics.build_skill_errors_query(_cfg(), since_hours=24)
    assert "level = 'ERROR'" in sql


def test_models_query_self_joins_on_trace() -> None:
    sql, _ = metrics.build_skill_models_query(_cfg(), since_hours=24)
    assert "INNER JOIN default.events_core AS g ON g.trace_id = b.trace_id" in sql
    assert "g.provided_model_name" in sql


def test_tools_query_explodes_tool_names() -> None:
    sql, _ = metrics.build_skill_tools_query(_cfg(), since_hours=24)
    assert "ARRAY JOIN g.tool_call_names AS tn" in sql
    assert "groupArrayDistinct(tn) AS tools" in sql


def test_versions_query_uses_tuple_field() -> None:
    sql, _ = metrics.build_skill_versions_query(_cfg(), since_hours=24)
    assert "t.skillVersion AS skill_version" in sql
    assert "release" in sql


def test_co_use_requires_multiple_skills() -> None:
    sql, _ = metrics.build_session_co_use_query(_cfg(), since_hours=24)
    assert "HAVING uniqExact(t.skillName) > 1" in sql
    assert "groupArrayDistinct(t.skillName) AS skills" in sql


def test_retention_requires_min_days() -> None:
    sql, _ = metrics.build_skill_retention_query(_cfg(), since_hours=672, min_active_days=3)
    assert "count(DISTINCT toStartOfDay(start_time)) AS active_days" in sql
    assert "HAVING active_days >= {min_active_days:UInt32}" in sql
    assert "count(*) AS retained_users" in sql


def test_agent_query_groups_by_trace_name() -> None:
    sql, _ = metrics.build_agent_usage_query(_cfg(), since_hours=24)
    assert "trace_name AS agent" in sql
    assert "GROUP BY t.skillName, trace_name" in sql


def test_invalid_since_hours_raises() -> None:
    try:
        metrics.build_skill_usage_query(_cfg(), since_hours=0)
    except ValueError as e:
        assert "since_hours" in str(e)
    else:
        raise AssertionError("expected ValueError for since_hours=0")


def test_invalid_skill_raises() -> None:
    try:
        metrics.build_skill_usage_query(_cfg(), since_hours=24, skill="")
    except ValueError as e:
        assert "skill" in str(e)
    else:
        raise AssertionError("expected ValueError for empty skill")


def test_invalid_min_active_days_raises() -> None:
    try:
        metrics.build_skill_retention_query(_cfg(), since_hours=24, min_active_days=0)
    except ValueError as e:
        assert "min_active_days" in str(e)
    else:
        raise AssertionError("expected ValueError for min_active_days=0")


_BUILDERS = [
    "build_skill_usage_query",
    "build_skill_reach_query",
    "build_skill_retention_query",
    "build_session_co_use_query",
    "build_skill_cost_query",
    "build_skill_tokens_query",
    "build_skill_latency_query",
    "build_skill_errors_query",
    "build_skill_models_query",
    "build_skill_tools_query",
    "build_skill_versions_query",
    "build_agent_usage_query",
]


def test_all_builders_bind_every_placeholder() -> None:
    # Every {name:Type} placeholder in the emitted SQL must be supplied in params, or
    # ClickHouse's server-side binding fails at runtime with a missing-parameter error.
    for name in _BUILDERS:
        sql, params = getattr(metrics, name)(_cfg(), since_hours=24)
        needed = set(re.findall(r"\{(\w+):[^}]+\}", sql))
        missing = needed - set(params)
        assert not missing, f"{name}: placeholders not in params: {sorted(missing)}"
