"""Secret redaction for Dify-exported tasks.

Task text comes straight out of production conversation traces and can carry
credentials (a user pasting an API key into the prompt, a bearer token in an
assistant reply). Exported tasks files are persisted, shared and replayed, so
redaction is ON by default and applied to every string field before the file
is written (SPEC.md, Boundaries: "写任务文件前默认开启密钥脱敏").

The heavy lifting reuses ``skillopt_sleep.staging.redact_secrets`` — the same
key-aware walker the sleep cycle applies to its own persisted output — so the
two redactors cannot drift. ``extra_patterns`` (from the config's
``redact.extra_patterns``) are applied on top for org-specific markers.
"""

from __future__ import annotations

import re
from typing import Any, List, Sequence

from skillopt_sleep.staging import redact_secrets
from skillopt_sleep.types import TaskRecord

__all__ = ["redact_tasks"]

# TaskRecord string fields that may carry conversation-derived text.
# ``id`` is a deterministic hash (redacting it would break cross-run identity),
# ``split``/``origin`` are controlled enums, and ``reference_kind`` is a token.
_TEXT_FIELDS = (
    "intent",
    "context_excerpt",
    "system",
    "attempted_solution",
    "reference",
    "derived_from",
    "skill_hint",
)


def redact_tasks(tasks: List[TaskRecord], *, extra_patterns: Sequence[str] = ()) -> List[TaskRecord]:
    """Redact secret-looking text in ``tasks`` in place and return the list.

    ``extra_patterns`` are compiled here and applied as plain substitutions
    (``[REDACTED_EXTRA]``) after the built-in patterns. An invalid pattern
    raises ``re.error`` rather than silently leaving the text untouched.
    """
    extra = [re.compile(p) for p in extra_patterns]
    for task in tasks:
        for name in _TEXT_FIELDS:
            value: Any = getattr(task, name)
            if value:
                setattr(task, name, _redact_string(value, extra))
        task.tags = [str(t) for t in (redact_secrets(t) for t in task.tags)]
        task.source_sessions = [str(s) for s in (redact_secrets(s) for s in task.source_sessions)]
    return tasks


def _redact_string(value: str, extra: List["re.Pattern[str]"]) -> str:
    out = str(redact_secrets(value))
    for pattern in extra:
        out = pattern.sub("[REDACTED_EXTRA]", out)
    return out
