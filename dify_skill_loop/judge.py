"""Judge construction for Dify-exported tasks.

Maps the three judge kinds supported by this package onto the task-file
contract consumed by ``skillopt_sleep.tasks_file.load_tasks_file``:

- ``rule``   -> ``reference_kind="rule"`` and
  ``judge={"kind": "rule", "checks": [...]}`` (scored locally, no judge API)
- ``exact``  -> ``reference_kind="exact"`` and the expected text as
  ``reference``
- ``rubric`` -> ``reference_kind="rubric"`` and the rubric text as
  ``reference`` (scored by the sleep cycle's LLM judge)

For Dify traffic without ground truth, ``rubric`` is the recommended default;
``rule`` judges add a hard, cheap signal on top (the two may both be used
across different task batches).

``validate`` reuses ``skillopt_sleep.judges.validate_checks`` so this package
can never emit a rule judge the sleep cycle rejects or silently ignores:
a regex that does not compile scores 0.0 on every rollout and reads exactly
like a model that never complies, so such checks raise ``ValueError`` here
instead of reaching the tasks file. Unknown ops are escalated from warnings
to errors for the same reason: a typo'd op always passes, which would
silently defeat the gate.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Tuple

from dify_skill_loop.config import JudgeOptions
from skillopt_sleep.judges import KNOWN_OPS, validate_checks

__all__ = ["JudgeSpec", "validate"]


@dataclass(frozen=True)
class JudgeSpec:
    """A declarative judge for exported Dify tasks.

    ``kind`` selects the reference kind written to each task. Only the
    fields matching ``kind`` are read:

    - ``rule``:   ``checks`` — a sequence of ``{"op": ..., "arg": ...}``
      dicts using the ops in ``skillopt_sleep.judges.KNOWN_OPS``
    - ``exact``:  ``exact`` — the expected answer text
    - ``rubric``: ``rubric`` — the grading rubric text for the LLM judge
    """

    kind: str = "rubric"
    rubric: str | None = None
    checks: Tuple[Dict[str, Any], ...] = ()
    exact: str | None = None

    @classmethod
    def from_config(cls, opts: JudgeOptions) -> "JudgeSpec":
        """Build a spec from the ``judge`` section of a DifyIntegrationConfig."""
        return cls(
            kind=getattr(opts, "kind", "rubric"),
            rubric=getattr(opts, "rubric", None),
            checks=tuple(opts.checks or ()),
            exact=getattr(opts, "exact", None),
        )

    def to_task_fields(self) -> Dict[str, Any]:
        """Return the TaskRecord fields this spec contributes.

        Raises ``ValueError`` for a kind whose required content is missing,
        so a broken spec is caught before any task is written.
        """
        if self.kind == "rule":
            if not self.checks:
                raise ValueError("rule judge requires at least one check")
            checks = []
            for i, check in enumerate(self.checks):
                if not isinstance(check, dict):
                    raise ValueError(f"check #{i} must be an object, got {type(check).__name__}")
                checks.append(dict(check))
            return {
                "reference_kind": "rule",
                "judge": {"kind": "rule", "checks": checks},
                "reference": "",
            }
        if self.kind == "exact":
            if self.exact is None or not str(self.exact).strip():
                raise ValueError("exact judge requires a non-empty reference text")
            return {"reference_kind": "exact", "judge": {}, "reference": str(self.exact)}
        if self.kind == "rubric":
            if self.rubric is None or not str(self.rubric).strip():
                raise ValueError("rubric judge requires a non-empty rubric text")
            return {
                "reference_kind": "rubric",
                "judge": {},
                "reference": str(self.rubric).strip(),
            }
        raise ValueError(f"unknown judge kind: {self.kind!r}")


def validate(spec: JudgeSpec) -> List[str]:
    """Validate ``spec`` against the sleep cycle's judge rules.

    Returns the warnings from ``validate_checks`` (for rule judges). Raises
    ``ValueError`` when the spec is unusable: unknown kind, missing required
    content, malformed rule checks, or an unknown rule op.
    """
    fields = spec.to_task_fields()
    if spec.kind != "rule":
        return []
    errors, warnings = validate_checks(fields["judge"])
    if errors:
        raise ValueError("invalid rule judge: " + "; ".join(errors))
    for i, check in enumerate(spec.checks):
        op = check.get("op") if isinstance(check, dict) else None
        if op not in KNOWN_OPS:
            raise ValueError(f"check #{i} has unknown op {op!r}; known ops: {sorted(KNOWN_OPS)}")
    return warnings
