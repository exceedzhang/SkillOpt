"""ETL: Dify traces (Langfuse ``events_core``) -> ``skillopt_sleep.TaskRecord``.

Pure function: no I/O. The caller owns loading a ``TraceBatch`` (ClickHouse
or fixture) and writing the tasks file; this module only converts.

Design (see SPEC.md, ETL section):

- One trace = one observed execution of the Dify app. The root span is the
  Dify ``message`` chain (``type='CHAIN'``, ``name='message'``, empty
  ``parent_span_id``); its ``input``/``output`` carry the user prompt and the
  assistant's final answer as JSON-string message arrays.
- Similar prompts are clustered into one task (the *recurring task* the sleep
  cycle is designed for). Clustering is deterministic and dependency-free:
  two prompts cluster when one normalized form is a prefix of the other
  (normalization = casefold + strip all non-word characters, which keeps
  CJK). The cluster intent is the shortest observed prompt (the template),
  which is exactly what makes a template usable as a replay prompt.
- ``outcome``: Dify like/dislike feedback when it is present in the root
  span's metadata or tags (conservative mapping); otherwise ``unknown``.
- ``attempted_solution``: the most recent assistant final in the cluster.
- Splits: ``skillopt_sleep.mine.assign_splits`` (stable hash, seed from
  config) so the same real task lands in the same split across runs — the
  held-out gate must not drift between nights.

Data-fidelity caveat (verified against the live self-hosted Langfuse v4.88.0):
``events_core`` stores only a <=200-character *preview* of each span's
``input``/``output`` (JSON); the full event is written to S3/MinIO at
``blob_storage_file_path`` (``event_bytes`` is its size). Short inputs are
complete, but a long prompt or a long assistant answer is cut mid-content, so
the preview's JSON may not parse and ``attempted_solution`` (and, for very
long prompts, ``intent``) can be a truncated/empty value unless the caller
hydrates the full event from S3. See SPEC.md, Open Question #1.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List

from dify_skill_loop.clickhouse import TraceBatch, parse_timestamp
from dify_skill_loop.config import TraceFilter
from dify_skill_loop.judge import JudgeSpec
from skillopt_sleep.mine import assign_splits
from skillopt_sleep.types import TaskRecord

__all__ = ["extract_tasks", "review_sessions", "references_from_scores"]

_NON_WORD_RE = re.compile(r"\W")
# String values a human score may hold that mean "yes/reviewed".
_TRUTHY = {"true", "1", "yes", "y", "t", "ok", "good", "correct", "pass", "success"}
_FALSY = {"false", "0", "no", "n", "fail", "failed"}
# Metadata keys / tags that carry a user feedback signal (Dify like/dislike).
_FEEDBACK_KEY_RE = re.compile(r"feedback|like|rating|thumbs", re.IGNORECASE)
_FEEDBACK_OK = {"like", "liked", "thumbs_up", "positive", "yes", "true", "👍", "1"}
_FEEDBACK_BAD = {
    "dislike",
    "disliked",
    "thumbs_down",
    "negative",
    "no",
    "false",
    "👎",
    "0",
}
# Per-variant context excerpt is truncated so tasks files stay reviewable.
_VARIANT_LIMIT = 200
_VARIANTS_KEPT = 3


@dataclass
class _Cluster:
    """Accumulator for one recurring task."""

    rep_text: str  # current template: shortest observed prompt
    rep_key: str  # normalized form of rep_text
    rep_start: float  # epoch seconds of the trace that set rep_text
    variants: List[str] = field(default_factory=list)
    finals: List[tuple] = field(default_factory=list)  # (start_epoch, text)
    outcomes: List[str] = field(default_factory=list)
    sessions: set = field(default_factory=set)
    trace_names: set = field(default_factory=set)
    first_start: float = 0.0
    last_start: float = 0.0
    count: int = 0


# Recover role/content from a Langfuse preview cut mid-JSON (the <=200-char
# input/output stored in events_core; the full event is in S3). Matches each
# object's role and as-much-content-as-present; the last object's content runs
# to the truncation point (no closing quote), which is exactly what we want.
_OBJ_RE = re.compile(r'\{\s*"role"\s*:\s*"((?:[^"\\]|\\.)*)"\s*,\s*"content"\s*:\s*"((?:[^"\\]|\\.)*)')


def _unescape(s: str) -> str:
    """Decode a JSON string body, tolerating truncation that drops the close.

    If the preview was cut right after a backslash the body is left mid-escape;
    drop that trailing backslash and retry before giving up (raw return).
    """
    for candidate in (s, s.rstrip("\\")):
        try:
            return json.loads('"' + candidate + '"')
        except (json.JSONDecodeError, ValueError):
            continue
    return s


def _parse_truncated(text: str) -> List[Dict[str, Any]]:
    """Tolerantly extract role/content from a truncated message-array preview."""
    msgs = []
    for role, content in _OBJ_RE.findall(text):
        msgs.append({"role": _unescape(role), "content": _unescape(content)})
    return msgs


def _parse_messages(raw: Any) -> List[Dict[str, Any]]:
    """Parse an ``events_core`` input/output column into message dicts.

    The column is a JSON string of a message array (Langfuse v4 stores OTel
    message arrays as JSON strings). Well-formed strings parse strictly; a
    string cut mid-JSON (Langfuse's <=200-char preview of a long field) falls
    back to a tolerant extract that recovers each role and its partial content.
    Empty / unrecognizable values return ``[]``.
    """
    if raw is None:
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            return _parse_truncated(raw)
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    msgs = []
    for m in raw:
        if isinstance(m, dict) and "content" in m:
            msgs.append(m)
    return msgs


def _norm_key(text: str) -> str:
    """Cluster key: casefold + strip every non-word character.

    CJK characters are word characters and survive, so Chinese prompts
    cluster by content. Punctuation, spaces, digits-only noise are dropped:
    "画一张架构图:前端、后端" and "画一张架构图 前端 后端 (v2)" share a key prefix.
    """
    return _NON_WORD_RE.sub("", (text or "").casefold())


def _feedback_outcome(root: Dict[str, Any]) -> str:
    """Map conservative like/dislike signals on the root span to an outcome."""
    names = [str(n) for n in (root.get("metadata_names") or [])]
    values = [str(v).strip().lower() for v in (root.get("metadata_values") or [])]
    for name, value in zip(names, values):
        if _FEEDBACK_KEY_RE.search(name) and value:
            if value in _FEEDBACK_OK:
                return "success"
            if value in _FEEDBACK_BAD:
                return "fail"
    tags = {str(t).strip().lower() for t in (root.get("tags") or [])}
    if tags & _FEEDBACK_BAD:
        return "fail"
    if tags & _FEEDBACK_OK:
        return "success"
    return "unknown"


def _aggregate_outcomes(outcomes: List[str]) -> str:
    known = [o for o in outcomes if o != "unknown"]
    if not known:
        return "unknown"
    if all(o == "success" for o in known):
        return "success"
    if all(o == "fail" for o in known):
        return "fail"
    return "mixed"


def _root_of(spans: List[Dict[str, Any]], trace_filter: TraceFilter) -> Dict[str, Any] | None:
    for span in spans:
        if (
            span.get("type") == trace_filter.root_span_type
            and span.get("name") == trace_filter.root_span_name
            and span.get("parent_span_id", "") == ""
        ):
            return span
    return None


def _epoch(value: Any) -> float:
    try:
        return parse_timestamp(value).timestamp()
    except (TypeError, ValueError):
        return 0.0


def _task_id(project: str, intent: str) -> str:
    digest = hashlib.sha1(f"{project}\n{intent}".encode("utf-8")).hexdigest()
    return f"dify-{digest[:12]}"


def _fresh_judge_fields(judge_fields: Dict[str, Any]) -> Dict[str, Any]:
    """Copy per task so no two tasks share one mutable judge dict."""
    fields = dict(judge_fields)
    judge = fields.get("judge")
    if judge:
        fields["judge"] = {
            key: ([dict(c) for c in value] if key == "checks" else value) for key, value in judge.items()
        }
    return fields


def _score_truthy(score: Dict[str, Any]) -> bool:
    """Whether a boolean-ish human score counts as a positive review.

    Langfuse stores the value either as ``string_value`` (e.g. ``"True"``) or,
    for numeric scores, as the float ``value``. Both are consulted.
    """
    sv = str(score.get("string_value") or "").strip().lower()
    if sv in _TRUTHY:
        return True
    if sv in _FALSY:
        return False
    try:
        return float(score.get("value") or 0) != 0
    except (TypeError, ValueError):
        # Fail closed: an unrecognized score (neither a known token nor a
        # number) must not count as a positive review.
        return False


def _span_session_index(batch: TraceBatch) -> Dict[str, str]:
    """Map span id / trace id / observation id -> session_id (for score joins)."""
    index: Dict[str, str] = {}
    for span in batch.spans:
        session = str(span.get("session_id") or "")
        if not session:
            continue
        for key in ("span_id", "trace_id"):
            value = str(span.get(key) or "")
            if value:
                index.setdefault(key + ":" + value, session)
    return index


def _score_session(score: Dict[str, Any], index: Dict[str, str]) -> str:
    session = str(score.get("session_id") or "")
    if session:
        return session
    # A trace/observation-scoped score is matched to a session through the
    # batch's spans: try the trace-id key, then the span-id key.
    for value in (str(score.get("trace_id") or ""), str(score.get("observation_id") or "")):
        if not value:
            continue
        session = index.get("trace_id:" + value) or index.get("span_id:" + value) or ""
        if session:
            return session
    return ""


def review_sessions(
    batch: TraceBatch,
    scores: list[Dict[str, Any]],
    *,
    source: str,
    review_names: list[str],
) -> set[str]:
    """Set of session_ids marked human-reviewed by a truthy review score.

    A review score is one whose ``source`` and ``name`` match and whose value
    is truthy. Scores are matched to a session directly via ``session_id`` or,
    when the score is trace/observation-scoped, through the batch's spans.
    """
    if not scores:
        return set()
    names = set(review_names)
    index = _span_session_index(batch)
    reviewed: set[str] = set()
    for score in scores:
        if str(score.get("source")) != source:
            continue
        if str(score.get("name")) not in names:
            continue
        if not _score_truthy(score):
            continue
        session = _score_session(score, index)
        if session:
            reviewed.add(session)
    return reviewed


def references_from_scores(
    batch: TraceBatch,
    scores: list[Dict[str, Any]],
    *,
    source: str,
    name: str | None,
) -> Dict[str, str]:
    """Map session_id -> the reviewer's corrected answer (the score's text).

    The reference score (default name ``comment``) carries the corrected
    output in ``string_value`` (Langfuse TEXT scores). Scores arrive sorted
    newest-first, so the first match per session (the most recent) wins.
    """
    if not name or not scores:
        return {}
    index = _span_session_index(batch)
    refs: Dict[str, str] = {}
    for score in scores:
        if str(score.get("source")) != source:
            continue
        if str(score.get("name")) != name:
            continue
        answer = str(score.get("string_value") or "").strip()
        if not answer:
            continue
        session = _score_session(score, index)
        if session:
            refs.setdefault(session, answer)
    return refs


def extract_tasks(
    batch: TraceBatch,
    *,
    project: str,
    trace_filter: TraceFilter,
    judge: JudgeSpec | None = None,
    max_tasks: int = 200,
    holdout_fraction: float = 0.34,
    seed: int = 42,
    session_references: dict[str, str] | None = None,
) -> List[TaskRecord]:
    """Convert a ``TraceBatch`` into reviewed-ready ``TaskRecord``s.

    Pure and deterministic: same batch in -> same tasks out (stable ids and
    splits). Traces whose root span lacks a parseable user prompt are
    skipped; they carry nothing the sleep cycle can replay.

    ``session_references`` maps a session_id to a reviewer's corrected answer
    (from a Langfuse ``comment`` score). Any task whose cluster was seen in a
    reviewed session with a reference is upgraded to an ``exact`` reference —
    the strongest judge — overriding the configured judge for that task.
    """
    if not project:
        raise ValueError("project must be a non-empty string")
    if max_tasks <= 0:
        raise ValueError(f"max_tasks must be positive, got {max_tasks}")

    judge_fields = (
        judge.to_task_fields()
        if judge is not None
        else {
            "reference_kind": "none",
            "judge": {},
            "reference": "",
        }
    )

    # Group spans by trace.
    by_trace: Dict[str, List[Dict[str, Any]]] = {}
    for span in batch.spans:
        by_trace.setdefault(str(span.get("trace_id", "")), []).append(span)

    # One observation per trace: prompt, final, outcome, provenance.
    clusters: List[_Cluster] = []
    for trace_id in sorted(by_trace):
        spans = by_trace[trace_id]
        root = _root_of(spans, trace_filter)
        if root is None:
            continue
        start = _epoch(root.get("start_time"))
        prompt = ""
        for msg in reversed(_parse_messages(root.get("input"))):
            if msg.get("role") == "user":
                prompt = str(msg.get("content") or "")
                break
        if not prompt.strip():
            continue
        final = ""
        for msg in reversed(_parse_messages(root.get("output"))):
            if msg.get("role") == "assistant":
                final = str(msg.get("content") or "")
                break
        outcome = _feedback_outcome(root)

        key = _norm_key(prompt)
        if not key:
            continue

        merged: _Cluster | None = None
        for cluster in clusters:
            if key.startswith(cluster.rep_key) or cluster.rep_key.startswith(key):
                merged = cluster
                break
        if merged is None:
            merged = _Cluster(rep_text=prompt, rep_key=key, rep_start=start)
            merged.first_start = start
            merged.last_start = start
            clusters.append(merged)

        # Shortest prompt is the template (the replayable generic form).
        old_rep = merged.rep_text
        if len(key) < len(merged.rep_key) or (len(key) == len(merged.rep_key) and start < merged.rep_start):
            merged.rep_text, merged.rep_key, merged.rep_start = prompt, key, start
            if old_rep != prompt:
                merged.variants.append(old_rep)
        elif prompt != merged.rep_text:
            merged.variants.append(prompt)
        merged.count += 1
        merged.first_start = min(merged.first_start, start)
        merged.last_start = max(merged.last_start, start)
        if final:
            merged.finals.append((start, final))
        merged.outcomes.append(outcome)
        session = str(root.get("session_id") or "")
        if session:
            merged.sessions.add(session)
        trace_name = str(root.get("trace_name") or "")
        if trace_name:
            merged.trace_names.add(trace_name)

    # Deterministic ordering: biggest clusters first, then earliest seen.
    clusters.sort(key=lambda c: (-c.count, c.first_start, c.rep_text))
    clusters = clusters[:max_tasks]

    tasks: List[TaskRecord] = []
    for c in clusters:
        variants = []
        seen = {c.rep_text}
        for v in c.variants:
            if v not in seen:
                seen.add(v)
                variants.append(v)
        context = ""
        if variants:
            context = "\n".join(f"- {v[:_VARIANT_LIMIT]}" for v in variants[:_VARIANTS_KEPT])
        latest_final = max(c.finals, key=lambda f: f[0])[1] if c.finals else ""
        trace_names = sorted(c.trace_names)
        reference = ""
        if session_references:
            # A cluster may span several sessions; if more than one has a
            # reviewer reference, the alphabetically-first session's answer
            # is used as a deterministic tie-break.
            for session in sorted(c.sessions):
                candidate = (session_references.get(session) or "").strip()
                if candidate:
                    reference = candidate
                    break
        if reference:
            reference_kind, judge, reference_field = "exact", {}, reference
        else:
            jf = _fresh_judge_fields(judge_fields)
            reference_kind, judge, reference_field = jf["reference_kind"], jf["judge"], jf["reference"]
        tasks.append(
            TaskRecord(
                id=_task_id(project, c.rep_text),
                project=project,
                intent=c.rep_text,
                context_excerpt=context,
                system="",
                attempted_solution=latest_final,
                outcome=_aggregate_outcomes(c.outcomes),
                reference_kind=reference_kind,
                judge=judge,
                reference=reference_field,
                tags=["dify"] + trace_names,
                source_sessions=sorted(c.sessions),
                origin="real",
            )
        )

    if len(tasks) >= 2:
        assign_splits(tasks, holdout_fraction=holdout_fraction, seed=seed)
    return tasks
