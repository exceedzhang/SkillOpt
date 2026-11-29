"""Tests for dify_skill_loop.redact."""

from __future__ import annotations

import pytest

from dify_skill_loop.redact import redact_tasks
from skillopt_sleep.types import TaskRecord

OPENAI_KEY = "sk-abcdefghijklmnopqrstuvwxyz123456"
PLAIN = "向量数据库是专门存储和检索高维向量的数据库系统。"


def _task(**kw) -> TaskRecord:
    base = {"id": "dify-0123456789ab", "project": "p", "intent": PLAIN}
    base.update(kw)
    return TaskRecord(**base)


def test_openai_key_in_intent_redacted():
    t = _task(intent=f"用户贴了 {OPENAI_KEY} 到对话里")
    redact_tasks([t])
    assert OPENAI_KEY not in t.intent
    assert "[REDACTED_OPENAI_KEY]" in t.intent


def test_json_api_key_assignment_redacted():
    t = _task(attempted_solution='用户给了 {"api_key": "deadbeef1234"} 的凭据')
    redact_tasks([t])
    assert "deadbeef1234" not in t.attempted_solution
    assert "[REDACTED]" in t.attempted_solution


def test_plain_text_is_unchanged():
    t = _task(attempted_solution=PLAIN, context_excerpt=PLAIN)
    redact_tasks([t])
    assert t.attempted_solution == PLAIN
    assert t.context_excerpt == PLAIN


def test_reference_and_system_redacted():
    t = _task(
        reference=f"expected answer contains {OPENAI_KEY}",
        system=f"system with token abc in it and {OPENAI_KEY}",
    )
    redact_tasks([t])
    assert OPENAI_KEY not in t.reference
    assert OPENAI_KEY not in t.system


def test_extra_patterns_applied_after_builtin():
    t = _task(intent="查询内部代号-XYZ-77 的状态")
    redact_tasks([t], extra_patterns=[r"内部代号-XYZ-\d+"])
    assert "XYZ-77" not in t.intent
    assert "[REDACTED_EXTRA]" in t.intent


def test_invalid_extra_pattern_raises():
    import re

    t = _task(intent="x")
    with pytest.raises(re.error):
        redact_tasks([t], extra_patterns=["([bad"])


def test_idempotent():
    t = _task(attempted_solution=f"{OPENAI_KEY} again")
    redact_tasks([t])
    once = t.attempted_solution
    redact_tasks([t])
    assert t.attempted_solution == once


def test_tags_and_sessions_walked():
    t = _task(tags=["api_key=abc123", "dify"], source_sessions=["sess-1"])
    redact_tasks([t])
    assert "abc123" not in t.tags[0]
    assert t.tags[1] == "dify"
    assert t.source_sessions == ["sess-1"]


def test_redacts_in_place_and_returns_same_list():
    t = _task()
    tasks = [t]
    out = redact_tasks(tasks)
    assert out is tasks


def test_empty_fields_left_alone():
    t = _task(attempted_solution="", context_excerpt="")
    redact_tasks([t])
    assert t.attempted_solution == ""
