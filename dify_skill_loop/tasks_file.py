"""Build and validate the reviewed tasks-file payload for skillopt-sleep.

Thin, opinionated wrappers over ``skillopt_sleep.tasks_file`` so the export
CLI has one place to enforce the workflow rules from SPEC.md:

- the payload is always the ``skillopt_sleep.tasks.v1`` format (delegated to
  ``make_tasks_payload`` — this package never re-serializes task records);
- ``reviewed`` defaults to ``False``; flipping it to ``True`` is a distinct
  human action (``mark_reviewed``), because the real sleep backend refuses
  unreviewed files;
- ``validate_payload_file`` is the CLI's ``--validate-only`` path: it runs
  the exact same loader (and rule-judge validation) the sleep cycle runs, so
  "passes here" means "passes there".
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Tuple

from skillopt_sleep.tasks_file import (
    load_tasks_file,
    make_tasks_payload,
    write_tasks_file,
)
from skillopt_sleep.types import TaskRecord

__all__ = ["build_payload", "write_payload", "mark_reviewed", "validate_payload_file"]


def build_payload(
    tasks: List[TaskRecord],
    *,
    project: str,
    reviewed: bool = False,
    transcript_source: str = "dify/langfuse",
    n_sessions: int = 0,
    target_skill_path: str = "",
) -> Dict[str, Any]:
    """Assemble the ``skillopt_sleep.tasks.v1`` payload for ``tasks``."""
    payload = make_tasks_payload(
        tasks,
        project=project,
        transcript_source=transcript_source,
        n_sessions=n_sessions,
        target_skill_path=target_skill_path,
    )
    payload["reviewed"] = bool(reviewed)
    return payload


def write_payload(path: str, payload: Dict[str, Any]) -> str:
    """Write ``payload`` (UTF-8, pretty, trailing newline) and return its path."""
    return write_tasks_file(path, payload)


def mark_reviewed(path: str) -> str:
    """Flip ``reviewed`` to ``True`` — the explicit human-confirmation step.

    Idempotent. Raises ``ValueError`` if the file is not a tasks payload
    (missing or non-object top level), so a typo'd path fails loudly instead
    of "confirming" an unrelated file.
    """
    source = os.path.abspath(os.path.expanduser(path))
    with open(source, encoding="utf-8") as f:
        payload = json.load(f)
    if not isinstance(payload, dict) or not isinstance(payload.get("tasks"), list):
        raise ValueError(f"not a tasks payload (expected object with 'tasks'): {source}")
    payload["reviewed"] = True
    write_tasks_file(source, payload)
    return source


def validate_payload_file(
    path: str, *, holdout_fraction: float = 0.34, seed: int = 42
) -> Tuple[List[TaskRecord], Dict[str, Any]]:
    """Load a tasks file exactly as the sleep cycle does (fail loudly on bad rule judges)."""
    return load_tasks_file(path, holdout_fraction=holdout_fraction, seed=seed)
