"""Export Dify traffic into a reviewed, redacted ``skillopt_sleep.tasks.v1`` file.

CLI entry point for the export half of the bridge (SPEC.md, Commands #1/#2).
The heavy lifting is the pure pipeline :func:`export_tasks`:

    config -> client -> ETL (TaskRecords) -> judge -> redact -> tasks-file

A ``ClickHouseClient`` (real or fixture) is always *passed in* — never
constructed inside the pipeline — so the full path is testable offline with a
``FixtureClient`` and no ClickHouse / no ``clickhouse-connect`` installed.

``--validate-only`` is a separate short-circuit: it loads an existing tasks
file with the *same* loader the sleep cycle uses, so "passes here" means
"passes there". It needs neither a config nor a client.

Two entry points share the same arguments (see SPEC.md deviation note):

    python -m dify_skill_loop.export --config ... --out ...
    python -m dify_skill_loop export    --config ... --out ...
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from dify_skill_loop.clickhouse import CHClient, ClickHouseClient
from dify_skill_loop.config import DifyIntegrationConfig, load_config
from dify_skill_loop.etl import extract_tasks, references_from_scores, review_sessions
from dify_skill_loop.judge import JudgeSpec, validate
from dify_skill_loop.redact import redact_tasks
from dify_skill_loop.tasks_file import build_payload, validate_payload_file, write_payload

__all__ = ["ExportResult", "build_client", "export_tasks", "add_arguments", "run", "main"]


# Many conversations collapse into one task (repeated templates are the whole
# point), so examine several recent conversations per requested task; otherwise
# a small ``--max-tasks`` would starve the clusterer and hide distinct tasks.
_TRACE_FETCH_PER_TASK = 5


def _fail(message: str) -> None:
    """Abort with a human-readable message (argparse-style, non-tracing)."""
    raise SystemExit(f"error: {message}")


@dataclass(frozen=True)
class ExportResult:
    """Outcome of one export run (logging + tests)."""

    path: str
    n_tasks: int
    n_traces: int
    n_sessions: int
    reviewed: bool
    splits: dict[str, int] = field(default_factory=dict)

    def summary(self) -> str:
        split_text = ", ".join(f"{k}={v}" for k, v in sorted(self.splits.items())) or "none"
        return (
            f"wrote {self.n_tasks} task(s) to {self.path} | "
            f"from {self.n_traces} trace(s), {self.n_sessions} session(s) | "
            f"split[{split_text}] | reviewed={str(self.reviewed).lower()}"
        )


def build_client(cfg: DifyIntegrationConfig) -> ClickHouseClient:
    """Real ClickHouse client (``clickhouse-connect`` imported lazily on first query)."""
    return CHClient(cfg.clickhouse)


def export_tasks(
    cfg: DifyIntegrationConfig,
    client: ClickHouseClient,
    *,
    out: str | Path,
    lookback_hours: int | None = None,
    max_tasks: int | None = None,
    reviewed: bool | None = None,
) -> ExportResult:
    """Run the export pipeline and write the tasks file.

    ``lookback_hours`` / ``max_tasks`` / ``reviewed`` override the config when
    given (``None`` keeps the config value). ``max_tasks`` caps the number of
    tasks kept; the raw trace fetch looks at up to
    ``max_tasks * _TRACE_FETCH_PER_TASK`` recent conversations so clustering
    has enough material.
    """
    lookback = cfg.etl.lookback_hours if lookback_hours is None else int(lookback_hours)
    budget = cfg.etl.max_tasks if max_tasks is None else int(max_tasks)
    if lookback < 0:
        raise ValueError(f"lookback_hours must be >= 0, got {lookback}")
    if budget <= 0:
        raise ValueError(f"max_tasks must be positive, got {budget}")

    # Validate the judge up front: a broken spec is caught before any I/O.
    judge_spec = JudgeSpec.from_config(cfg.judge)
    validate(judge_spec)

    batch = client.load_trace_batch(
        since_hours=lookback,
        trace_filter=cfg.trace,
        limit=budget * _TRACE_FETCH_PER_TASK,
    )
    # Human annotations (Langfuse "Annotate") are ClickHouse scores keyed by
    # session_id: a truthy review score auto-marks tasks reviewed, and a
    # comment score supplies the exact reference (the strongest judge).
    scores: list[dict[str, Any]] = []
    session_references: dict[str, str] | None = None
    reviewed_sessions: set[str] = set()
    if cfg.scores.enabled:
        scores = client.load_scores(
            since_hours=lookback,
            source=cfg.scores.source,
            limit=budget * _TRACE_FETCH_PER_TASK,
            project_id=cfg.project,
        )
        session_references = references_from_scores(
            batch, scores, source=cfg.scores.source, name=cfg.scores.reference_score_name
        )
        reviewed_sessions = review_sessions(
            batch, scores, source=cfg.scores.source, review_names=cfg.scores.review_score_names
        )

    tasks = extract_tasks(
        batch,
        project=cfg.project,
        trace_filter=cfg.trace,
        judge=judge_spec,
        max_tasks=budget,
        holdout_fraction=cfg.etl.holdout_fraction,
        seed=cfg.etl.seed,
        session_references=session_references,
    )

    if cfg.redact.enabled:
        redact_tasks(tasks, extra_patterns=tuple(cfg.redact.extra_patterns))

    n_sessions = len({s for t in tasks for s in t.source_sessions})
    if reviewed is not None:
        reviewed_eff = bool(reviewed)
    elif cfg.scores.enabled:
        # Auto-reviewed only when EVERY session of EVERY exported task carries a
        # truthy review score. One unreviewed session anywhere keeps the gate
        # closed (conservative): the sleep cycle refuses unreviewed payloads.
        reviewed_eff = bool(tasks) and all(
            all(session in reviewed_sessions for session in t.source_sessions) for t in tasks
        )
    else:
        reviewed_eff = cfg.output.reviewed
    payload = build_payload(tasks, project=cfg.project, reviewed=reviewed_eff, n_sessions=n_sessions)
    path = write_payload(str(out), payload)

    splits: dict[str, int] = {}
    for task in tasks:
        splits[task.split] = splits.get(task.split, 0) + 1

    return ExportResult(
        path=path,
        n_tasks=len(tasks),
        n_traces=len(batch.trace_ids),
        n_sessions=n_sessions,
        reviewed=reviewed_eff,
        splits=splits,
    )


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Register the export arguments (shared by both CLI entry points)."""
    parser.add_argument("--config", help="bridge config YAML (e.g. configs/dify/dify.yaml)")
    parser.add_argument("--out", help="output path for the skillopt_sleep.tasks.v1 file")
    parser.add_argument("--lookback-hours", type=int, default=None, help="override etl.lookback_hours")
    parser.add_argument("--max-tasks", type=int, default=None, help="override etl.max_tasks")
    parser.add_argument(
        "--mark-reviewed",
        action="store_true",
        help="write reviewed: true (requires --confirm-reviewed)",
    )
    parser.add_argument(
        "--confirm-reviewed",
        action="store_true",
        help="confirm the exported tasks have been reviewed",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="only validate an existing tasks file (no ClickHouse, no config)",
    )
    parser.add_argument("--in", dest="input", help="tasks file to validate (with --validate-only)")


def run(args: argparse.Namespace) -> int:
    """Execute an export or validation given a parsed argument namespace."""
    if args.validate_only:
        if not args.input:
            _fail("--validate-only requires --in PATH")
        tasks, _meta = validate_payload_file(args.input)
        with open(args.input, encoding="utf-8") as f:
            payload: dict[str, Any] = json.load(f)
        print(
            f"OK: {args.input} is a valid skillopt_sleep.tasks.v1 file: "
            f"{len(tasks)} task(s), reviewed={payload.get('reviewed')!r}"
        )
        return 0

    if not args.config:
        _fail("export requires --config PATH")
    if not args.out:
        _fail("export requires --out PATH")
    if args.mark_reviewed and not args.confirm_reviewed:
        _fail("--mark-reviewed requires --confirm-reviewed (double confirmation)")

    cfg = load_config(args.config)
    client = build_client(cfg)
    result = export_tasks(
        cfg,
        client,
        out=args.out,
        lookback_hours=args.lookback_hours,
        max_tasks=args.max_tasks,
        reviewed=True if args.mark_reviewed else None,
    )
    print(result.summary())
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for ``python -m dify_skill_loop.export``."""
    parser = argparse.ArgumentParser(prog="dify_skill_loop.export", description=__doc__)
    add_arguments(parser)
    args = parser.parse_args(argv)
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
