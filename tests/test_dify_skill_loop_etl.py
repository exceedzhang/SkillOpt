"""Tests for dify_skill_loop.etl (TraceBatch -> TaskRecord)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from dify_skill_loop.clickhouse import FixtureClient, TraceBatch
from dify_skill_loop.config import TraceFilter
from dify_skill_loop.etl import extract_tasks, references_from_scores, review_sessions
from dify_skill_loop.judge import JudgeSpec

FIXTURE = Path(__file__).resolve().parent.parent / "dify_skill_loop" / "fixtures" / "sample_traces.jsonl"
# Pinned clock: the fixture traces are 2026-11-28, lookback covers them.
NOW = datetime(2026, 11, 29, 0, 0, tzinfo=timezone.utc)

DIAGRAM_PROMPT = "画一张架构图:前端、后端、Postgres、Redis 缓存\n\n"
QA_PROMPT = "解释一下什么是向量数据库\n\n"


def _batch(**kwargs) -> TraceBatch:
    client = FixtureClient(FIXTURE, now=NOW)
    return client.load_trace_batch(since_hours=72, trace_filter=TraceFilter(), limit=10, **kwargs)


def _tasks(**kwargs):
    judge = kwargs.pop("judge", None)
    return extract_tasks(_batch(), project="skillopt-dify", trace_filter=TraceFilter(), judge=judge, **kwargs)


def _root_span(**overrides):
    span = {
        "trace_id": "f" * 32,
        "span_id": "a" * 16,
        "parent_span_id": "",
        "name": "message",
        "type": "CHAIN",
        "trace_name": "app",
        "start_time": "2026-11-28T10:00:00+00:00",
        "session_id": "sess-1",
        "user_id": "user-1",
        "tags": [],
        "input": json.dumps([{"role": "user", "content": "hello world\n"}]),
        "output": json.dumps([{"role": "assistant", "content": "hi there"}]),
        "metadata_names": [],
        "metadata_values": [],
    }
    span.update(overrides)
    return span


def test_fixture_produces_two_clusters():
    tasks = _tasks()
    assert [t.intent for t in tasks] == [DIAGRAM_PROMPT, QA_PROMPT]


def test_cluster_intent_is_shortest_prompt():
    # Trace B's prompt extends A's; the cluster template is A (the generic form).
    tasks = _tasks()
    diagram = tasks[0]
    assert diagram.intent == DIAGRAM_PROMPT
    assert "加 CDN 层" in diagram.context_excerpt
    # The longer variant is recorded, the template is not.
    assert DIAGRAM_PROMPT not in diagram.context_excerpt


def test_singleton_cluster_has_no_context():
    tasks = _tasks()
    assert tasks[1].intent == QA_PROMPT
    assert tasks[1].context_excerpt == ""


def test_attempted_solution_is_latest_final():
    tasks = _tasks()
    # Trace B (10:05) is the newest diagram run; its output wins.
    assert "CDN 边缘节点" in tasks[0].attempted_solution
    assert "向量数据库是" in tasks[1].attempted_solution


def test_ids_stable_prefixed_and_deterministic():
    first = _tasks()
    second = _tasks()
    assert [t.id for t in first] == [t.id for t in second]
    assert all(t.id.startswith("dify-") and len(t.id) == 17 for t in first)
    assert [t.split for t in first] == [t.split for t in second]


def test_splits_are_train_and_val():
    tasks = _tasks()
    assert sorted(t.split for t in tasks) == ["train", "val"]


def test_max_tasks_keeps_largest_cluster():
    tasks = _tasks(max_tasks=1)
    assert len(tasks) == 1
    assert tasks[0].intent == DIAGRAM_PROMPT  # 2 traces > 1


def test_empty_batch_returns_empty():
    tasks = extract_tasks(TraceBatch(), project="p", trace_filter=TraceFilter())
    assert tasks == []


def test_trace_without_root_is_skipped():
    batch = TraceBatch(spans=[_root_span(type="GENERATION")])
    tasks = extract_tasks(batch, project="p", trace_filter=TraceFilter())
    assert tasks == []


def test_single_task_stays_in_train():
    batch = TraceBatch(spans=[_root_span()])
    tasks = extract_tasks(batch, project="p", trace_filter=TraceFilter())
    assert len(tasks) == 1
    assert tasks[0].split == "train"


def test_outcome_unknown_by_default():
    tasks = _tasks()
    assert all(t.outcome == "unknown" for t in tasks)


def test_outcome_from_metadata_feedback():
    ok = _root_span(metadata_names=["user_feedback"], metadata_values=["like"])
    bad = _root_span(
        metadata_names=["user_feedback"],
        metadata_values=["dislike"],
        trace_id="e" * 32,
        start_time="2026-11-28T11:00:00+00:00",
        input=json.dumps([{"role": "user", "content": "other task"}]),
    )
    batch = TraceBatch(spans=[ok, bad])
    tasks = extract_tasks(batch, project="p", trace_filter=TraceFilter())
    outcomes = {t.intent.strip(): t.outcome for t in tasks}
    assert outcomes == {"hello world": "success", "other task": "fail"}


def test_outcome_mixed_across_cluster():
    ok = _root_span(metadata_names=["feedback"], metadata_values=["like"])
    bad = _root_span(
        metadata_names=["feedback"],
        metadata_values=["dislike"],
        trace_id="d" * 32,
        input=json.dumps([{"role": "user", "content": "hello world extra"}]),
    )
    batch = TraceBatch(spans=[ok, bad])
    tasks = extract_tasks(batch, project="p", trace_filter=TraceFilter())
    assert len(tasks) == 1
    assert tasks[0].outcome == "mixed"


def test_tags_and_sessions():
    tasks = _tasks()
    assert tasks[0].tags == ["dify", "diagram-agent"]
    assert tasks[0].source_sessions == ["612cbdce-131c-49f9-a8c2-33b4c0a1e50e"]
    assert tasks[1].tags == ["dify", "qa-agent"]
    assert tasks[1].source_sessions == ["sess-qa-0001"]


def test_rubric_judge_applied_to_all_tasks():
    spec = JudgeSpec(kind="rubric", rubric="Coherent diagram matching the spec.")
    tasks = _tasks(judge=spec)
    for t in tasks:
        assert t.reference_kind == "rubric"
        assert t.reference == "Coherent diagram matching the spec."
        assert t.judge == {}


def test_rule_judge_dicts_are_independent_per_task():
    spec = JudgeSpec(kind="rule", checks=[{"op": "contains", "arg": "svg"}])
    tasks = _tasks(judge=spec)
    a, b = tasks
    assert a.judge["checks"][0] is not b.judge["checks"][0]
    a.judge["checks"][0]["arg"] = "mutated"
    assert b.judge["checks"][0]["arg"] == "svg"


def test_no_judge_defaults_to_none():
    tasks = _tasks()
    for t in tasks:
        assert t.reference_kind == "none"
        assert t.reference == ""
        assert t.judge == {}


def test_project_and_max_tasks_validation():
    with pytest.raises(ValueError, match="project"):
        extract_tasks(TraceBatch(), project="", trace_filter=TraceFilter())
    with pytest.raises(ValueError, match="max_tasks"):
        extract_tasks(TraceBatch(), project="p", trace_filter=TraceFilter(), max_tasks=0)


def test_prompt_with_only_punctuation_is_skipped():
    batch = TraceBatch(spans=[_root_span(input=json.dumps([{"role": "user", "content": "，,。."}]))])
    tasks = extract_tasks(batch, project="p", trace_filter=TraceFilter())
    assert tasks == []


def test_truncated_output_is_salvaged():
    # Langfuse's <=200-char preview cuts the output mid-JSON; salvage recovers it.
    trunc = '[{"role": "assistant", "content": "Line one\\nLine two is truncated mid-'
    span = _root_span(output=trunc)
    batch = TraceBatch(spans=[span])
    tasks = extract_tasks(batch, project="p", trace_filter=TraceFilter())
    assert len(tasks) == 1
    # The escape is decoded (real newline) and the partial text is kept, not dropped.
    assert tasks[0].attempted_solution == "Line one\nLine two is truncated mid-"
    assert "\n" in tasks[0].attempted_solution
    assert "truncated mid-" in tasks[0].attempted_solution


def test_truncated_input_keeps_task():
    # A long prompt cut mid-JSON previously failed to parse and the trace was
    # dropped entirely; salvage now keeps the partial prompt as the intent.
    trunc = '[{"role": "user", "content": "画一张很长的架构图：前端 后端 数据库 缓存 消息队列 网关 鉴权 '
    span = _root_span(
        input=trunc,
        output=json.dumps([{"role": "assistant", "content": "ok"}]),
    )
    batch = TraceBatch(spans=[span])
    tasks = extract_tasks(batch, project="p", trace_filter=TraceFilter())
    assert len(tasks) == 1  # not skipped
    assert tasks[0].intent.startswith("画一张很长的架构图")
    assert "鉴权" in tasks[0].intent


def test_truncated_output_with_trailing_backslash():
    # Truncation landing right after a backslash leaves a lone backslash; the
    # unescaper drops it rather than dropping the whole content.
    span = _root_span(output='[{"role": "assistant", "content": "ends with backslash\\')
    batch = TraceBatch(spans=[span])
    tasks = extract_tasks(batch, project="p", trace_filter=TraceFilter())
    assert tasks[0].attempted_solution == "ends with backslash"


def test_valid_output_still_parses_strictly():
    # Regression guard: a well-formed message array is unchanged by the salvage.
    span = _root_span(output=json.dumps([{"role": "assistant", "content": "done"}]))
    batch = TraceBatch(spans=[span])
    tasks = extract_tasks(batch, project="p", trace_filter=TraceFilter())
    assert tasks[0].attempted_solution == "done"


def test_prefix_clustering_is_symmetric():
    # Shorter prompt seen first; longer prompt must merge into it.
    short = _root_span(input=json.dumps([{"role": "user", "content": "画架构图"}]), trace_id="c" * 32)
    long = _root_span(
        input=json.dumps([{"role": "user", "content": "画架构图 前端 后端"}]),
        trace_id="b" * 32,
        start_time="2026-11-28T09:00:00+00:00",
    )
    batch = TraceBatch(spans=[short, long])
    tasks = extract_tasks(batch, project="p", trace_filter=TraceFilter())
    assert len(tasks) == 1
    assert tasks[0].intent == "画架构图"


# -------------------------------------------------
# Human annotations (Langfuse "Annotate" -> ClickHouse scores)
# -------------------------------------------------


def _review_score(**overrides):
    score = {
        "id": "s1",
        "timestamp": "2026-11-29T00:00:00+00:00",
        "trace_id": None,
        "session_id": "sess-1",
        "observation_id": None,
        "name": "reviewed",
        "value": 1,
        "data_type": "BOOLEAN",
        "source": "ANNOTATION",
        "string_value": "True",
        "comment": None,
        "long_string_value": "",
        "is_deleted": 0,
    }
    score.update(overrides)
    return score


def _comment_score(**overrides):
    score = _review_score(name="comment", value=0, data_type="TEXT", string_value="下载svg文件并确认显示正确")
    score.update(overrides)
    return score


def test_review_sessions_truthy():
    batch = TraceBatch(spans=[_root_span()])
    reviewed = review_sessions(batch, [_review_score()], source="ANNOTATION", review_names=["reviewed"])
    assert reviewed == {"sess-1"}


def test_review_sessions_ignores_falsy_wrong_name_or_source():
    batch = TraceBatch(spans=[_root_span()])
    scores = [
        _review_score(string_value="False", value=0),  # falsy
        _review_score(name="other"),  # wrong name
        _review_score(source="API"),  # wrong source
    ]
    assert review_sessions(batch, scores, source="ANNOTATION", review_names=["reviewed"]) == set()


def test_review_sessions_unknown_score_value_not_reviewed():
    """An unrecognized (non-boolean, non-numeric) score fails closed: not reviewed."""
    batch = TraceBatch(spans=[_root_span()])
    scores = [_review_score(string_value="n/a", value="not-a-number")]
    assert review_sessions(batch, scores, source="ANNOTATION", review_names=["reviewed"]) == set()


def test_references_from_scores_reads_comment_text():
    batch = TraceBatch(spans=[_root_span()])
    refs = references_from_scores(batch, [_comment_score()], source="ANNOTATION", name="comment")
    assert refs == {"sess-1": "下载svg文件并确认显示正确"}


def test_session_reference_upgrades_task_to_exact():
    batch = TraceBatch(spans=[_root_span()])
    tasks = extract_tasks(
        batch,
        project="p",
        trace_filter=TraceFilter(),
        judge=JudgeSpec(kind="rubric", rubric="r"),
        session_references={"sess-1": "下载svg文件并确认显示正确"},
    )
    assert len(tasks) == 1
    assert tasks[0].reference_kind == "exact"
    assert tasks[0].reference == "下载svg文件并确认显示正确"
    assert tasks[0].judge == {}


def test_session_reference_absent_keeps_configured_judge():
    batch = TraceBatch(spans=[_root_span()])
    tasks = extract_tasks(batch, project="p", trace_filter=TraceFilter(), judge=JudgeSpec(kind="rubric", rubric="r"))
    assert tasks[0].reference_kind == "rubric"
    assert tasks[0].reference == "r"


def test_review_sessions_resolves_session_from_trace_or_observation():
    """A score with no session_id is matched to a session through the batch's spans."""
    root = _root_span(trace_id="t-1", span_id="sp-1", session_id="sess-9")
    batch = TraceBatch(spans=[root])
    by_trace = review_sessions(
        batch, [_review_score(session_id=None, trace_id="t-1")], source="ANNOTATION", review_names=["reviewed"]
    )
    by_observation = review_sessions(
        batch, [_review_score(session_id=None, observation_id="sp-1")], source="ANNOTATION", review_names=["reviewed"]
    )
    assert by_trace == {"sess-9"}
    assert by_observation == {"sess-9"}
