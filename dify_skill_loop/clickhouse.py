"""ClickHouse access for Langfuse v4's ``events_core`` (plus an offline fake).

Langfuse v4 stores every span in one wide table. A Dify conversation is one
*trace*: its root span is a ``CHAIN`` named ``message`` with an empty
``parent_span_id`` (verified against Dify v1.20.0; ``is_app_root`` is NOT
reliable for Dify traces). A batch is therefore loaded in two steps — pick the
root spans in the time window, then fetch *all* spans of those trace ids.

``CHClient`` imports ``clickhouse-connect`` lazily (optional ``[dify]`` extra).
``FixtureClient`` reads a JSONL dump of rows with the same column names, so the
whole pipeline is testable offline and deterministically.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol

from dify_skill_loop.config import ClickHouseConfig, TraceFilter

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Columns selected for root spans (what the ETL needs to build a task).
_ROOT_COLUMNS: tuple[str, ...] = (
    "trace_id",
    "span_id",
    "parent_span_id",
    "name",
    "type",
    "trace_name",
    "start_time",
    "session_id",
    "user_id",
    "tags",
    "input",
    "output",
    "metadata_names",
    "metadata_values",
)

# Columns selected for the remaining spans of each trace.
_SPAN_COLUMNS: tuple[str, ...] = (
    "trace_id",
    "span_id",
    "parent_span_id",
    "name",
    "type",
    "start_time",
    "session_id",
    "user_id",
    "provided_model_name",
    "input",
    "output",
    "model_parameters",
)

# Columns selected for human scores/annotations (Langfuse ``scores`` table).
_SCORE_COLUMNS: tuple[str, ...] = (
    "id",
    "timestamp",
    "trace_id",
    "session_id",
    "observation_id",
    "name",
    "value",
    "data_type",
    "source",
    "string_value",
    "comment",
    "long_string_value",
    "is_deleted",
)


@dataclass
class TraceBatch:
    """All spans of the selected Dify traces (rows of ``events_core``)."""

    spans: list[dict[str, Any]] = field(default_factory=list)

    @property
    def trace_ids(self) -> list[str]:
        return sorted({str(span.get("trace_id")) for span in self.spans})


class ClickHouseClient(Protocol):
    """Minimal interface the export pipeline needs (real or fixture backed)."""

    def load_trace_batch(self, *, since_hours: int, trace_filter: TraceFilter, limit: int) -> TraceBatch: ...

    def load_scores(self, *, since_hours: int, source: str, limit: int, project_id: str | None = None) -> list[dict[str, Any]]: ...


def _ident(value: str, what: str) -> str:
    """Validate a ClickHouse identifier (database / table) against injection."""
    if not _IDENT_RE.match(value):
        raise ValueError(f"Invalid ClickHouse {what}: {value!r}")
    return value


def _table_ref(cfg: ClickHouseConfig) -> str:
    return f"{_ident(cfg.database, 'database')}.{_ident(cfg.table, 'table')}"


def _scores_table_ref(cfg: ClickHouseConfig) -> str:
    return f"{_ident(cfg.database, 'database')}.{_ident(cfg.scores_table, 'table')}"


def build_root_trace_query(
    cfg: ClickHouseConfig,
    trace_filter: TraceFilter,
    *,
    since_hours: int,
    limit: int,
) -> tuple[str, dict[str, Any]]:
    """SQL + params selecting root spans of recent Dify conversations."""
    if since_hours < 0:
        raise ValueError(f"since_hours must be >= 0, got {since_hours}")
    if limit <= 0:
        raise ValueError(f"limit must be > 0, got {limit}")

    conditions = [
        "type = {root_type:String}",
        "name = {root_name:String}",
        "parent_span_id = ''",
        "start_time >= now() - INTERVAL {since_hours:UInt32} HOUR",
    ]
    params: dict[str, Any] = {
        "root_type": trace_filter.root_span_type,
        "root_name": trace_filter.root_span_name,
        "since_hours": int(since_hours),
        "limit": int(limit),
    }
    if trace_filter.trace_name is not None:
        conditions.append("trace_name = {trace_name:String}")
        params["trace_name"] = trace_filter.trace_name

    sql = (
        f"SELECT {', '.join(_ROOT_COLUMNS)} FROM {_table_ref(cfg)} "
        f"WHERE {' AND '.join(conditions)} "
        "ORDER BY start_time DESC "
        "LIMIT {limit:UInt32}"
    )
    return sql, params


def build_trace_spans_query(cfg: ClickHouseConfig, trace_ids: list[str]) -> tuple[str, dict[str, Any]]:
    """SQL + params selecting every span of the given traces."""
    ids = [str(tid) for tid in trace_ids]
    if not ids:
        raise ValueError("trace_ids must be non-empty")
    sql = (
        f"SELECT {', '.join(_SPAN_COLUMNS)} FROM {_table_ref(cfg)} "
        "WHERE trace_id IN {trace_ids:Array(String)} "
        "ORDER BY trace_id, start_time"
    )
    return sql, {"trace_ids": ids}


def build_scores_query(
    cfg: ClickHouseConfig,
    *,
    since_hours: int,
    source: str,
    limit: int,
    project_id: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """SQL + params selecting human scores of a given source within a window.

    Human annotations from Langfuse's "Annotate" panel arrive as scores with a
    non-``API`` ``source`` (default ``ANNOTATION``), keyed by ``session_id``.
    They are filtered server-side to that source (and, when given, the project),
    live rows only, newest-first, and capped by ``limit``.
    """
    if since_hours < 0:
        raise ValueError(f"since_hours must be >= 0, got {since_hours}")
    if limit <= 0:
        raise ValueError(f"limit must be > 0, got {limit}")
    conditions = [
        "source = {source:String}",
        "is_deleted = 0",
        "timestamp >= now() - INTERVAL {since_hours:UInt32} HOUR",
    ]
    params: dict[str, Any] = {"source": source, "since_hours": int(since_hours), "limit": int(limit)}
    if project_id is not None:
        conditions.append("project_id = {project_id:String}")
        params["project_id"] = project_id
    sql = (
        f"SELECT {', '.join(_SCORE_COLUMNS)} FROM {_scores_table_ref(cfg)} "
        f"WHERE {' AND '.join(conditions)} "
        "ORDER BY timestamp DESC "
        "LIMIT {limit:UInt32}"
    )
    return sql, params


def parse_timestamp(value: Any) -> datetime:
    """Parse an events_core timestamp (ISO string or datetime), UTC-normalized."""
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value).strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


class CHClient:
    """ClickHouse-backed client (``clickhouse-connect`` imported on first use)."""

    def __init__(self, cfg: ClickHouseConfig, *, connection: Any | None = None) -> None:
        self._cfg = cfg
        self._conn = connection

    def _connect(self) -> Any:
        if self._conn is None:
            try:
                import clickhouse_connect
            except ImportError as exc:  # pragma: no cover - exercised by monkeypatch test
                raise RuntimeError(
                    "clickhouse-connect is required for CHClient; install with `pip install skillopt[dify]`"
                ) from exc
            self._conn = clickhouse_connect.get_client(
                host=self._cfg.host,
                port=self._cfg.port,
                username=self._cfg.username,
                password=self._cfg.password,
                database=self._cfg.database,
                secure=self._cfg.secure,
            )
        return self._conn

    def _query(self, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        result = self._connect().query(sql, parameters=params)
        columns = list(result.column_names)
        return [dict(zip(columns, row)) for row in result.result_rows]

    def load_trace_batch(self, *, since_hours: int, trace_filter: TraceFilter, limit: int) -> TraceBatch:
        root_sql, root_params = build_root_trace_query(self._cfg, trace_filter, since_hours=since_hours, limit=limit)
        roots = self._query(root_sql, root_params)
        trace_ids = [str(row["trace_id"]) for row in roots]
        if not trace_ids:
            return TraceBatch(spans=[])
        span_sql, span_params = build_trace_spans_query(self._cfg, trace_ids)
        return TraceBatch(spans=self._query(span_sql, span_params))

    def load_scores(
        self, *, since_hours: int, source: str, limit: int, project_id: str | None = None
    ) -> list[dict[str, Any]]:
        sql, params = build_scores_query(
            self._cfg, since_hours=since_hours, source=source, limit=limit, project_id=project_id
        )
        return self._query(sql, params)


class FixtureClient:
    """Offline client backed by a JSONL dump of ``events_core`` rows."""

    def __init__(self, path: str | Path, *, now: datetime | None = None, scores: list[dict[str, Any]] | None = None) -> None:
        self._path = Path(path)
        self._now = now or datetime.now(timezone.utc)
        self._scores = list(scores or [])

    def _rows(self) -> list[dict[str, Any]]:
        text = self._path.read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    def load_scores(
        self, *, since_hours: int, source: str, limit: int, project_id: str | None = None
    ) -> list[dict[str, Any]]:
        if since_hours < 0:
            raise ValueError(f"since_hours must be >= 0, got {since_hours}")
        if limit <= 0:
            raise ValueError(f"limit must be > 0, got {limit}")
        cutoff = self._now - timedelta(hours=since_hours)
        rows = [
            row
            for row in self._scores
            if str(row.get("source")) == source
            and row.get("is_deleted") not in (1, True, "1")
            and (project_id is None or row.get("project_id") in (None, project_id))
            and parse_timestamp(row.get("timestamp") or self._now) >= cutoff
        ]
        rows.sort(key=lambda row: parse_timestamp(row.get("timestamp") or self._now), reverse=True)
        return rows[:limit]

    def load_trace_batch(self, *, since_hours: int, trace_filter: TraceFilter, limit: int) -> TraceBatch:
        if since_hours < 0:
            raise ValueError(f"since_hours must be >= 0, got {since_hours}")
        if limit <= 0:
            raise ValueError(f"limit must be > 0, got {limit}")

        cutoff = self._now - timedelta(hours=since_hours)
        rows = self._rows()
        roots = [
            row
            for row in rows
            if str(row.get("type")) == trace_filter.root_span_type
            and str(row.get("name")) == trace_filter.root_span_name
            and not row.get("parent_span_id")
            and parse_timestamp(row["start_time"]) >= cutoff
            and (trace_filter.trace_name is None or row.get("trace_name") == trace_filter.trace_name)
        ]
        roots.sort(key=lambda row: parse_timestamp(row["start_time"]), reverse=True)
        selected = {str(row["trace_id"]) for row in roots[:limit]}

        spans = [row for row in rows if str(row.get("trace_id")) in selected]
        spans.sort(key=lambda row: (str(row.get("trace_id")), parse_timestamp(row["start_time"])))
        return TraceBatch(spans=spans)
