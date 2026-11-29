"""Tests for dify_skill_loop.tasks_file (payload assembly + reviewed gate)."""

from __future__ import annotations

import json

import pytest

from dify_skill_loop.tasks_file import (
    build_payload,
    mark_reviewed,
    validate_payload_file,
    write_payload,
)
from skillopt_sleep.types import TaskRecord


def _task(i: int, **kw) -> TaskRecord:
    base = {"id": f"dify-task-{i:04d}", "project": "p", "intent": f"task {i}"}
    base.update(kw)
    return TaskRecord(**base)


def test_build_payload_shape_and_defaults():
    payload = build_payload([_task(1)], project="skillopt-dify")
    assert payload["format"] == "skillopt_sleep.tasks.v1"
    assert payload["project"] == "skillopt-dify"
    assert payload["reviewed"] is False
    assert payload["transcript_source"] == "dify/langfuse"
    assert len(payload["tasks"]) == 1
    assert payload["tasks"][0]["intent"] == "task 1"


def test_build_payload_reviewed_flag():
    assert build_payload([_task(1)], project="p", reviewed=True)["reviewed"] is True


def test_write_and_roundtrip(tmp_path):
    path = write_payload(str(tmp_path / "tasks.json"), build_payload([_task(1), _task(2)], project="p"))
    tasks, meta = validate_payload_file(path)
    assert len(tasks) == 2
    assert meta["format"] == "skillopt_sleep.tasks.v1"
    # Two tasks, no holdout yet -> the sleep loader assigns train + val.
    assert sorted(t.split for t in tasks) == ["train", "val"]


def test_mark_reviewed_flips_and_is_idempotent(tmp_path):
    path = write_payload(str(tmp_path / "tasks.json"), build_payload([_task(1)], project="p"))
    mark_reviewed(path)
    mark_reviewed(path)
    with open(path, encoding="utf-8") as f:
        payload = json.load(f)
    assert payload["reviewed"] is True
    assert len(payload["tasks"]) == 1


def test_mark_reviewed_rejects_non_payload(tmp_path):
    path = tmp_path / "other.json"
    path.write_text('{"hello": "world"}', encoding="utf-8")
    with pytest.raises(ValueError, match="not a tasks payload"):
        mark_reviewed(str(path))


def test_validate_rejects_broken_rule_judge(tmp_path):
    bad = _task(1, reference_kind="rule", judge={"kind": "rule", "checks": [{"op": "regex", "arg": "([bad"}]})
    path = write_payload(str(tmp_path / "tasks.json"), build_payload([bad], project="p"))
    with pytest.raises(ValueError, match="unusable rule checks"):
        validate_payload_file(path)


def test_validate_missing_file_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        validate_payload_file(str(tmp_path / "nope.json"))
