"""Integration configuration for the Dify -> SkillOpt bridge.

A single YAML file (``configs/dify/dify.yaml`` by default) drives the whole
export pipeline. Secrets (e.g. the ClickHouse password) are referenced as
``${ENV_VAR}`` and expanded at load time; an unset variable is an error so a
missing credential fails fast instead of producing a confusing auth error.

All settings are plain frozen dataclasses: no I/O, no globals, trivially
serializable via :meth:`DifyIntegrationConfig.to_dict`.
"""

from __future__ import annotations

import dataclasses
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

_ENV_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_env(value: Any) -> Any:
    """Recursively expand ``${VAR}`` placeholders from the environment.

    Raises ``ValueError`` when a referenced variable is not set, so a missing
    secret is reported at config-load time with the variable name.
    """
    if isinstance(value, str):

        def _sub(match: re.Match[str]) -> str:
            name = match.group(1)
            if name not in os.environ:
                raise ValueError(f"Missing required environment variable: {name}")
            return os.environ[name]

        return _ENV_RE.sub(_sub, value)
    if isinstance(value, dict):
        return {key: _expand_env(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_expand_env(item) for item in value]
    return value


@dataclass(frozen=True)
class ClickHouseConfig:
    """Connection target for the ClickHouse behind Langfuse v4."""

    host: str = "localhost"
    port: int = 8123
    username: str = "clickhouse"
    password: str = ""
    database: str = "default"
    table: str = "events_core"
    scores_table: str = "scores"
    secure: bool = False


@dataclass(frozen=True)
class TraceFilter:
    """How to recognize one Dify conversation in ``events_core``.

    A conversation is the root span of its trace: a CHAIN named ``message``
    with an empty ``parent_span_id`` (verified against Dify v1.20.0 output;
    ``is_app_root`` is NOT reliable for Dify traces).
    """

    root_span_type: str = "CHAIN"
    root_span_name: str = "message"
    trace_name: str | None = None  # optional: only traces with this trace_name


@dataclass(frozen=True)
class EtlOptions:
    """Export window, task budget and train/val split parameters."""

    lookback_hours: int = 72
    max_tasks: int = 200
    holdout_fraction: float = 0.34
    seed: int = 42


@dataclass(frozen=True)
class JudgeOptions:
    """Judge applied to every exported task (see ``dify_skill_loop.judge``).

    ``kind`` is one of ``rule`` | ``exact`` | ``rubric``. For Dify traffic
    without ground truth, ``rubric`` (LLM judge) is the default; ``rule`` and
    ``exact`` need ``checks`` / ``exact`` respectively.
    """

    kind: str = "rubric"
    rubric: str | None = None
    checks: list[dict[str, Any]] = field(default_factory=list)
    exact: str | None = None


@dataclass(frozen=True)
class RedactOptions:
    """Secret redaction applied before any task file is written (default on)."""

    enabled: bool = True
    extra_patterns: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class OutputOptions:
    """Output flags for the exported tasks file."""

    reviewed: bool = False  # real backends refuse tasks unless this is True


@dataclass(frozen=True)
class ScoresConfig:
    """Read human annotations from the Langfuse ``scores`` table (ClickHouse).

    Langfuse's "Annotate" panel writes scores with ``source = ANNOTATION``
    keyed by the conversation's ``session_id``. A reviewer marks a session
    human-reviewed with a boolean score (default name ``reviewed``) and
    records a corrected answer with a text score (default name ``comment``)
    whose ``string_value`` is the expected output. Both map to a conversation
    via ``session_id``.
    """

    enabled: bool = False
    source: str = "ANNOTATION"
    # Boolean score(s) whose truthy value marks the session as reviewed.
    review_score_names: list[str] = field(default_factory=lambda: ["reviewed"])
    # Text score whose ``string_value`` is the reviewer's corrected answer;
    # it becomes the task's exact reference (the strongest judge). ``None``
    # disables reference extraction.
    reference_score_name: str | None = "comment"

    def __post_init__(self) -> None:
        # A score name must not be both a review marker and the reference text:
        # otherwise a truthy review's string_value could be misread as an answer.
        if self.reference_score_name is not None and self.reference_score_name in self.review_score_names:
            raise ValueError(
                f"scores.reference_score_name {self.reference_score_name!r} is also in "
                f"review_score_names {self.review_score_names!r}; they must be distinct"
            )


@dataclass(frozen=True)
class LangfuseRegistryConfig:
    """Connection + label policy for the Langfuse skill registry (publish leg A).

    ``pk``/``sk`` are referenced as ``${LANGFUSE_PK}``/``${LANGFUSE_SK}`` and expanded at
    load (unset → error). ``stage_label`` is the label automation is allowed to move;
    ``production`` is rejected up front (SPEC boundary: production is human-only).
    """

    base_url: str = "http://langfuse-web"
    pk: str = ""
    sk: str = ""
    stage_label: str = "staging"
    tags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.base_url:
            raise ValueError("registry.base_url must be a non-empty string")
        if self.stage_label == "production":
            raise ValueError("registry.stage_label must not be 'production'; production is human-only")


@dataclass(frozen=True)
class DifyIntegrationConfig:
    """Top-level bridge configuration (one YAML file)."""

    project: str = "skillopt-dify"
    clickhouse: ClickHouseConfig = field(default_factory=ClickHouseConfig)
    trace: TraceFilter = field(default_factory=TraceFilter)
    etl: EtlOptions = field(default_factory=EtlOptions)
    judge: JudgeOptions = field(default_factory=JudgeOptions)
    redact: RedactOptions = field(default_factory=RedactOptions)
    output: OutputOptions = field(default_factory=OutputOptions)
    scores: ScoresConfig = field(default_factory=ScoresConfig)

    def to_dict(self) -> dict[str, Any]:
        """Plain-dict view (stable key order = field order), for round-trip tests."""
        return dataclasses.asdict(self)


def _section(raw: dict[str, Any], key: str, cls: type) -> Any:
    data = raw.get(key)
    if data is None:
        return cls()
    if not isinstance(data, dict):
        raise ValueError(f"Config section {key!r} must be a mapping")
    known = {f.name for f in dataclasses.fields(cls)}
    unknown = set(data) - known
    if unknown:
        raise ValueError(f"Unknown config key(s) under {key!r}: {sorted(unknown)}")
    return cls(**data)


def load_config(path: str | Path) -> DifyIntegrationConfig:
    """Load and validate a bridge config YAML.

    Raises ``ValueError`` for unknown keys, an empty ``project``, or a
    ``${VAR}`` placeholder whose environment variable is unset.
    """
    raw: Any = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"Config root must be a mapping: {path}")
    raw = _expand_env(raw)

    project = raw.get("project", "skillopt-dify")
    if not isinstance(project, str) or not project.strip():
        raise ValueError("'project' must be a non-empty string")

    return DifyIntegrationConfig(
        project=project,
        clickhouse=_section(raw, "clickhouse", ClickHouseConfig),
        trace=_section(raw, "trace", TraceFilter),
        etl=_section(raw, "etl", EtlOptions),
        judge=_section(raw, "judge", JudgeOptions),
        redact=_section(raw, "redact", RedactOptions),
        output=_section(raw, "output", OutputOptions),
        scores=_section(raw, "scores", ScoresConfig),
    )


def load_registry_config(path: str | Path) -> LangfuseRegistryConfig:
    """Load and validate the Langfuse registry config (secrets referenced as ``${ENV}``).

    Raises ``ValueError`` for unknown keys, an empty ``base_url``, a ``production``
    ``stage_label`` (SPEC boundary), or a ``${VAR}`` placeholder whose variable is unset.
    """
    raw: Any = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"registry config root must be a mapping: {path}")
    raw = _expand_env(raw)
    known = {f.name for f in dataclasses.fields(LangfuseRegistryConfig)}
    unknown = set(raw) - known
    if unknown:
        raise ValueError(f"Unknown registry config key(s): {sorted(unknown)}")
    tags = raw.get("tags", [])
    if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
        raise ValueError("registry.tags must be a list of strings")
    raw = {**raw, "tags": tuple(tags)}
    return LangfuseRegistryConfig(**raw)
