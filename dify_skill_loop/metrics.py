"""Per-skill metric queries for the 12 measures (Langfuse v4 `events_core`).

Langfuse records skill usage **natively**: each span carries
``skills_resource_loaded`` (which skill, at which version, which file was invoked)
and ``skills_available`` (which were in context). So "per skill" attribution needs
**no tagging** — the dimension is the loaded-skill field itself.

These builders produce ``(sql, params)`` tuples for each of the 12 measures,
following the same pattern as :mod:`dify_skill_loop.clickhouse` (validated inputs,
typed ``{name:Type}`` params, ``LIMIT {n:UInt32}``). The authoritative mapping of
metric → column → interpretation lives in ``docs/dify-skill-metrics.md``.

Coverage of the 12 measures:

- **Native fields** (aggregates over columns on the span): Usage, Context (tokens),
  Cost, Latency, Errors, Versions, Models, Tools, Agent.
- **Computable** (aggregates over native fields): Reach, Co-use, Retention.
- **Not in the telemetry model**: Installs (package add/remove lifecycle has no
  runtime signal; approximate via "first seen of a version" or a synthetic
  publish-marker trace — see the doc).

Every query ``ARRAY JOIN``s ``skills_resource_loaded`` so a span contributes one row
per loaded skill (spans with none are dropped). Models/Tools additionally self-join
the table on ``trace_id`` because the model and tool calls live on the generation
spans *within* the skill's trace, not on the span that loaded the skill.
"""

from __future__ import annotations

from dify_skill_loop.clickhouse import _table_ref
from dify_skill_loop.config import ClickHouseConfig

__all__ = [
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


def _skill_scope(
    cfg: ClickHouseConfig,
    *,
    since_hours: int,
    skill: str | None = None,
    limit: int = 100,
) -> tuple[str, str, dict[str, object], int]:
    """Shared per-skill ``FROM ... ARRAY JOIN`` + ``WHERE`` + typed params.

    Returns ``(from_clause, where, params, limit)``. ``from_clause`` always
    ``ARRAY JOIN``s ``skills_resource_loaded AS t`` so each row is one
    (span, loaded-skill) pair and empty spans contribute no rows.
    """
    if since_hours <= 0:
        raise ValueError("since_hours must be > 0")
    if skill is not None and not skill:
        raise ValueError("skill must be a non-empty string or None")
    if limit <= 0:
        raise ValueError("limit must be > 0")
    table = _table_ref(cfg)
    conds = ["start_time >= now() - toIntervalHour({since_hours:UInt32})"]
    params: dict[str, object] = {"since_hours": since_hours, "limit": int(limit)}
    if skill is not None:
        conds.append("t.skillName = {skill:String}")
        params["skill"] = skill
    from_clause = f"{table} ARRAY JOIN skills_resource_loaded AS t"
    where = " AND ".join(conds)
    return from_clause, where, params, limit


def build_skill_usage_query(
    cfg: ClickHouseConfig, *, since_hours: int, skill: str | None = None, limit: int = 100
) -> tuple[str, dict[str, object]]:
    """Usage — per-day invocations / users / sessions per skill."""
    fc, where, params, limit = _skill_scope(cfg, since_hours=since_hours, skill=skill, limit=limit)
    sql = (
        "SELECT toStartOfDay(start_time) AS day, t.skillName AS skill, "
        "count(DISTINCT trace_id) AS invocations, uniqExact(user_id) AS users, "
        f"uniqExact(session_id) AS sessions FROM {fc} WHERE {where} "
        f"GROUP BY day, t.skillName ORDER BY day, skill LIMIT {{limit:UInt32}}"
    )
    return sql, params


def build_skill_reach_query(
    cfg: ClickHouseConfig, *, since_hours: int, skill: str | None = None, limit: int = 100
) -> tuple[str, dict[str, object]]:
    """Reach — distinct users / sessions / invocations per skill (adoption)."""
    fc, where, params, limit = _skill_scope(cfg, since_hours=since_hours, skill=skill, limit=limit)
    sql = (
        "SELECT t.skillName AS skill, uniqExact(user_id) AS users, "
        "uniqExact(session_id) AS sessions, count(DISTINCT trace_id) AS invocations "
        f"FROM {fc} WHERE {where} GROUP BY t.skillName ORDER BY users DESC LIMIT {{limit:UInt32}}"
    )
    return sql, params


def build_skill_retention_query(
    cfg: ClickHouseConfig,
    *,
    since_hours: int,
    skill: str | None = None,
    min_active_days: int = 3,
    limit: int = 100,
) -> tuple[str, dict[str, object]]:
    """Retention — users active on >= ``min_active_days`` distinct days per skill."""
    fc, where, params, limit = _skill_scope(cfg, since_hours=since_hours, skill=skill, limit=limit)
    if min_active_days <= 0:
        raise ValueError("min_active_days must be > 0")
    params["min_active_days"] = int(min_active_days)
    sql = (
        "SELECT skill, count(*) AS retained_users FROM ("
        "SELECT t.skillName AS skill, user_id, "
        "count(DISTINCT toStartOfDay(start_time)) AS active_days "
        f"FROM {fc} WHERE {where} AND user_id != '' "
        f"GROUP BY t.skillName, user_id HAVING active_days >= {{min_active_days:UInt32}}) "
        "GROUP BY skill ORDER BY retained_users DESC "
        f"LIMIT {{limit:UInt32}}"
    )
    return sql, params


def build_session_co_use_query(
    cfg: ClickHouseConfig, *, since_hours: int, limit: int = 100
) -> tuple[str, dict[str, object]]:
    """Co-use — sessions that invoked more than one skill (cross-skill workflows)."""
    fc, where, params, limit = _skill_scope(cfg, since_hours=since_hours, limit=limit)
    sql = (
        "SELECT session_id, groupArrayDistinct(t.skillName) AS skills, "
        "uniqExact(t.skillName) AS distinct_skills "
        f"FROM {fc} WHERE {where} AND session_id != '' "
        "GROUP BY session_id HAVING uniqExact(t.skillName) > 1 "
        f"ORDER BY distinct_skills DESC LIMIT {{limit:UInt32}}"
    )
    return sql, params


def build_skill_cost_query(
    cfg: ClickHouseConfig, *, since_hours: int, skill: str | None = None, limit: int = 100
) -> tuple[str, dict[str, object]]:
    """Cost — total cost (and tokens) per skill, over the window."""
    fc, where, params, limit = _skill_scope(cfg, since_hours=since_hours, skill=skill, limit=limit)
    sql = (
        "SELECT t.skillName AS skill, count(DISTINCT trace_id) AS invocations, "
        "sum(total_cost) AS total_cost, sum(usage_details['total']) AS total_tokens "
        f"FROM {fc} WHERE {where} GROUP BY t.skillName ORDER BY total_cost DESC LIMIT {{limit:UInt32}}"
    )
    return sql, params


def build_skill_tokens_query(
    cfg: ClickHouseConfig, *, since_hours: int, skill: str | None = None, limit: int = 100
) -> tuple[str, dict[str, object]]:
    """Context — input/output/total tokens per skill (how much context it adds)."""
    fc, where, params, limit = _skill_scope(cfg, since_hours=since_hours, skill=skill, limit=limit)
    sql = (
        "SELECT t.skillName AS skill, sum(usage_details['input']) AS input_tokens, "
        "sum(usage_details['output']) AS output_tokens, sum(usage_details['total']) AS total_tokens, "
        "avg(usage_details['input']) AS avg_input_tokens "
        f"FROM {fc} WHERE {where} GROUP BY t.skillName ORDER BY input_tokens DESC LIMIT {{limit:UInt32}}"
    )
    return sql, params


def build_skill_latency_query(
    cfg: ClickHouseConfig, *, since_hours: int, skill: str | None = None, limit: int = 100
) -> tuple[str, dict[str, object]]:
    """Latency — median / p90 / avg wall time per skill (ms, end_time - start_time)."""
    fc, where, params, limit = _skill_scope(cfg, since_hours=since_hours, skill=skill, limit=limit)
    sql = (
        "SELECT t.skillName AS skill, count(*) AS spans, "
        "quantile(0.5)(dateDiff('millisecond', start_time, end_time)) AS median_ms, "
        "quantile(0.9)(dateDiff('millisecond', start_time, end_time)) AS p90_ms, "
        "avg(dateDiff('millisecond', start_time, end_time)) AS avg_ms "
        f"FROM {fc} WHERE {where} AND end_time IS NOT NULL "
        f"GROUP BY t.skillName ORDER BY p90_ms DESC LIMIT {{limit:UInt32}}"
    )
    return sql, params


def build_skill_errors_query(
    cfg: ClickHouseConfig, *, since_hours: int, skill: str | None = None, limit: int = 100
) -> tuple[str, dict[str, object]]:
    """Errors — spans recorded at level ERROR per skill (papercut triage)."""
    fc, where, params, limit = _skill_scope(cfg, since_hours=since_hours, skill=skill, limit=limit)
    sql = (
        "SELECT t.skillName AS skill, count(*) AS error_spans, "
        "count(DISTINCT trace_id) AS traces_with_errors "
        f"FROM {fc} WHERE {where} AND level = 'ERROR' "
        f"GROUP BY t.skillName ORDER BY error_spans DESC LIMIT {{limit:UInt32}}"
    )
    return sql, params


def build_skill_models_query(
    cfg: ClickHouseConfig, *, since_hours: int, skill: str | None = None, limit: int = 100
) -> tuple[str, dict[str, object]]:
    """Models — which models ran in the traces where each skill was loaded."""
    fc, where, params, limit = _skill_scope(cfg, since_hours=since_hours, skill=skill, limit=limit)
    table = _table_ref(cfg)
    base = f"(SELECT trace_id, t.skillName AS skill FROM {fc} WHERE {where})"
    sql = (
        "SELECT b.skill AS skill, g.provided_model_name AS model, "
        "count(DISTINCT b.trace_id) AS invocations "
        f"FROM {base} AS b INNER JOIN {table} AS g ON g.trace_id = b.trace_id "
        f"AND g.start_time >= now() - toIntervalHour({{since_hours:UInt32}}) "
        "WHERE g.provided_model_name != '' "
        f"GROUP BY b.skill, g.provided_model_name ORDER BY skill, model LIMIT {{limit:UInt32}}"
    )
    return sql, params


def build_skill_tools_query(
    cfg: ClickHouseConfig, *, since_hours: int, skill: str | None = None, limit: int = 100
) -> tuple[str, dict[str, object]]:
    """Tools — the tool calls made in the traces where each skill was loaded."""
    fc, where, params, limit = _skill_scope(cfg, since_hours=since_hours, skill=skill, limit=limit)
    table = _table_ref(cfg)
    base = f"(SELECT trace_id, t.skillName AS skill FROM {fc} WHERE {where})"
    sql = (
        "SELECT b.skill AS skill, groupArrayDistinct(tn) AS tools, uniqExact(tn) AS distinct_tools "
        f"FROM {base} AS b INNER JOIN {table} AS g ON g.trace_id = b.trace_id "
        f"AND g.start_time >= now() - toIntervalHour({{since_hours:UInt32}}) "
        "ARRAY JOIN g.tool_call_names AS tn "
        f"GROUP BY b.skill ORDER BY distinct_tools DESC LIMIT {{limit:UInt32}}"
    )
    return sql, params


def build_skill_versions_query(
    cfg: ClickHouseConfig, *, since_hours: int, skill: str | None = None, limit: int = 100
) -> tuple[str, dict[str, object]]:
    """Versions — the skill version (and app release) seen per invocation."""
    fc, where, params, limit = _skill_scope(cfg, since_hours=since_hours, skill=skill, limit=limit)
    sql = (
        "SELECT t.skillName AS skill, t.skillVersion AS skill_version, release, "
        "count(DISTINCT trace_id) AS invocations "
        f"FROM {fc} WHERE {where} GROUP BY t.skillName, t.skillVersion, release "
        f"ORDER BY skill, skill_version DESC LIMIT {{limit:UInt32}}"
    )
    return sql, params


def build_agent_usage_query(
    cfg: ClickHouseConfig, *, since_hours: int, skill: str | None = None, limit: int = 100
) -> tuple[str, dict[str, object]]:
    """Agent — invocations per skill broken down by ``trace_name`` (the agent)."""
    fc, where, params, limit = _skill_scope(cfg, since_hours=since_hours, skill=skill, limit=limit)
    sql = (
        "SELECT t.skillName AS skill, trace_name AS agent, "
        "count(DISTINCT trace_id) AS invocations "
        f"FROM {fc} WHERE {where} AND trace_name != '' "
        f"GROUP BY t.skillName, trace_name ORDER BY skill, invocations DESC LIMIT {{limit:UInt32}}"
    )
    return sql, params
