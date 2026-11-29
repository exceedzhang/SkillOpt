"""Tests for dify_skill_loop.judge."""

from __future__ import annotations

import pytest

from dify_skill_loop.config import JudgeOptions
from dify_skill_loop.judge import JudgeSpec, validate
from skillopt_sleep.tasks_file import load_tasks_file, make_tasks_payload, write_tasks_file
from skillopt_sleep.types import TaskRecord


def _task_with(spec: JudgeSpec) -> TaskRecord:
    fields = spec.to_task_fields()
    return TaskRecord(
        id="t1",
        project="skillopt-dify",
        intent="画一张架构图",
        reference_kind=fields["reference_kind"],
        judge=fields["judge"],
        reference=fields["reference"],
    )


def _roundtrip(spec: JudgeSpec, tmp_path) -> TaskRecord:
    payload = make_tasks_payload([_task_with(spec)], project="skillopt-dify")
    path = write_tasks_file(str(tmp_path / "tasks.json"), payload)
    tasks, _meta = load_tasks_file(path)
    assert len(tasks) == 1
    return tasks[0]


def test_rule_fields_and_roundtrip(tmp_path):
    spec = JudgeSpec(kind="rule", checks=[{"op": "contains", "arg": "svg"}, {"op": "no_refusal"}])
    fields = spec.to_task_fields()
    assert fields["reference_kind"] == "rule"
    assert fields["judge"]["kind"] == "rule"
    assert fields["judge"]["checks"][0] == {"op": "contains", "arg": "svg"}
    loaded = _roundtrip(spec, tmp_path)
    assert loaded.reference_kind == "rule"
    assert loaded.judge["checks"][1]["op"] == "no_refusal"
    assert loaded.reference == ""


def test_exact_roundtrip(tmp_path):
    spec = JudgeSpec(kind="exact", exact="The answer is 42.")
    loaded = _roundtrip(spec, tmp_path)
    assert loaded.reference_kind == "exact"
    assert loaded.reference == "The answer is 42."
    assert loaded.judge == {}


def test_rubric_roundtrip_strips(tmp_path):
    spec = JudgeSpec(kind="rubric", rubric="  Coherent diagram matching the spec.  ")
    loaded = _roundtrip(spec, tmp_path)
    assert loaded.reference_kind == "rubric"
    assert loaded.reference == "Coherent diagram matching the spec."


def test_unknown_kind_raises():
    with pytest.raises(ValueError, match="unknown judge kind"):
        JudgeSpec(kind="vibe").to_task_fields()


def test_rule_without_checks_raises():
    with pytest.raises(ValueError, match="at least one check"):
        JudgeSpec(kind="rule", checks=()).to_task_fields()


def test_rubric_without_text_raises():
    with pytest.raises(ValueError, match="non-empty rubric"):
        JudgeSpec(kind="rubric", rubric="   ").to_task_fields()


def test_exact_without_text_raises():
    with pytest.raises(ValueError, match="non-empty reference"):
        JudgeSpec(kind="exact", exact=None).to_task_fields()


def test_bad_regex_raises():
    spec = JudgeSpec(kind="rule", checks=[{"op": "regex", "arg": "([unclosed"}])
    with pytest.raises(ValueError, match="invalid rule judge"):
        validate(spec)


def test_unknown_op_raises():
    spec = JudgeSpec(kind="rule", checks=[{"op": "contians", "arg": "x"}])
    with pytest.raises(ValueError, match="unknown op"):
        validate(spec)


def test_non_object_check_raises():
    spec = JudgeSpec(kind="rule", checks=[{"op": "contains", "arg": "x"}, "oops"])
    with pytest.raises(ValueError, match="must be an object"):
        validate(spec)


def test_shape_only_returns_warnings():
    spec = JudgeSpec(kind="rule", checks=[{"op": "max_chars", "arg": 5000}])
    warnings = validate(spec)
    assert any("shape-only" in w for w in warnings)


def test_valid_rule_returns_no_errors_and_shape_warning_only():
    spec = JudgeSpec(kind="rule", checks=[{"op": "contains", "arg": "svg"}, {"op": "max_chars", "arg": 5000}])
    assert validate(spec) == []


def test_from_config_maps_all_fields():
    spec = JudgeSpec.from_config(JudgeOptions(kind="rule", checks=[{"op": "no_refusal"}], rubric="x", exact="y"))
    assert spec.kind == "rule"
    assert spec.checks == ({"op": "no_refusal"},)
    assert spec.rubric == "x"
    assert spec.exact == "y"
