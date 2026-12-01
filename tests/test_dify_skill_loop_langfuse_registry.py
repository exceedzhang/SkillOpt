"""Tests for the skill registry client (dify_skill_loop.registry)."""

from __future__ import annotations

import pytest

from dify_skill_loop.registry import FixtureRegistry, RegistryError, _file_content, _skill_md_sha256

CONTENT = "---\nname: refund\n---\nbody v1\n"


def test_publish_is_idempotent():
    reg = FixtureRegistry()
    first = reg.publish("refund", CONTENT, "d", "staging", tags=("skillopt",))
    second = reg.publish("refund", CONTENT, "d", "staging", tags=("skillopt",))
    assert first.created is True
    assert second.created is False
    assert second.version == first.version


def test_publish_new_content_creates_version():
    reg = FixtureRegistry()
    a = reg.publish("refund", "v1", "d", "staging")
    b = reg.publish("refund", "v2 different", "d", "staging")
    assert a.created and b.created
    assert a.version != b.version


def test_publish_rejects_production():
    reg = FixtureRegistry()
    with pytest.raises(RegistryError, match="production"):
        reg.publish("refund", "c", "d", "production")


def test_get_skill_by_label():
    reg = FixtureRegistry()
    reg.publish("refund", "v1", "d", "staging")
    got = reg.get_skill("refund", "staging")
    assert _file_content(got, "SKILL.md") == "v1"
    # the production label was never moved -> lookup fails
    with pytest.raises(RegistryError, match="production"):
        reg.get_skill("refund", "production")


def test_search_by_tag_and_query():
    reg = FixtureRegistry()
    reg.publish("refund-a", "c1", "d", "staging", tags=("skillopt",))
    reg.publish("billing-b", "c2", "d", "staging", tags=("other",))
    assert [m["name"] for m in reg.search(tag="skillopt")] == ["refund-a"]
    assert [m["name"] for m in reg.search(query="billing")] == ["billing-b"]
    assert reg.search(tag="nope") == []


def test_skill_md_sha256_deterministic():
    assert _skill_md_sha256("x") == _skill_md_sha256("x")
    assert _skill_md_sha256("x") != _skill_md_sha256("y")


def test_rollback_moves_production_to_to_label():
    reg = FixtureRegistry()
    reg.publish("a", "v1-content", None, "staging", tags=("skillopt",))
    reg.publish("a", "v2-content", None, "staging", tags=("skillopt",))  # staging now points at v2
    out = reg.rollback("a", "staging")  # manual: roll production back to the staged version
    assert out["version"] == "v2"
    assert reg.get_skill("a", "production")["version"] == "v2"


def test_rollback_unknown_label_raises():
    reg = FixtureRegistry()
    reg.publish("a", "c", None, "staging")
    with pytest.raises(RegistryError):  # 'production' not yet a set label
        reg.rollback("a", "production")
