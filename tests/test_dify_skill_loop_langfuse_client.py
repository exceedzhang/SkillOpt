"""Unit tests for the real ``LangfuseClient`` SDK adapter (mocked SDK, no network).

These lock the exact SDK method names and keyword arguments the Fern-generated
Langfuse client exposes (``skill_name=``, ``skill_version=``, and ``create_version``
taking NO ``name``), which the ``FixtureRegistry`` tests cannot cover because they
never touch the SDK. The client is built via ``__new__`` to bypass ``__init__``
(which imports the ``langfuse`` package, not installed in CI).
"""

from __future__ import annotations

import pytest

from dify_skill_loop.registry import LangfuseClient, RegistryError, _file_content


class _NotFound(Exception):
    status_code = 404


class _PagedResponse:
    """Stand-in for the SDK's paged list response (``.data`` + ``.meta``)."""

    def __init__(self, data: list) -> None:
        self.data = data
        self.meta = {"page": 1, "totalPages": 1, "hasNextPage": False}


class _FakeSkills:
    """In-memory stand-in for ``Langfuse().api.skills``; records every call."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self._get_result = None
        self._get_raises: Exception | None = None
        self._created = {"version": 8, "name": "refund"}
        self._list_rows: list[dict] = []

    def list(self, **kw):
        self.calls.append(("list", kw))
        # The real SDK returns a paged response (`.data` list + `.meta`), not a bare
        # list — mirror that so this test guards the client's unwrap of `.data`.
        return _PagedResponse(data=list(self._list_rows))

    def get(self, **kw):
        self.calls.append(("get", kw))
        if self._get_raises is not None:
            raise self._get_raises
        return self._get_result

    def create_version(self, **kw):
        self.calls.append(("create_version", kw))
        return self._created

    def set_labels(self, **kw):
        self.calls.append(("set_labels", kw))
        return {"ok": True}

    def update(self, **kw):
        self.calls.append(("update", kw))
        return {"ok": True}


def _client() -> tuple[LangfuseClient, _FakeSkills]:
    c = LangfuseClient.__new__(LangfuseClient)  # bypass __init__ (avoids the langfuse import)
    fake = _FakeSkills()
    c._skills = fake
    return c, fake


def _calls(fake: _FakeSkills, method: str) -> list[dict]:
    return [kw for (m, kw) in fake.calls if m == method]


def test_publish_first_version_calls_sdk_correctly():
    c, fake = _client()
    fake._get_raises = _NotFound("nope")  # skill not yet created
    res = c.publish("refund", "plain body", "d", "staging", tags=("skillopt",))
    # get() used skill_name (not the API-invalid `name`)
    assert _calls(fake, "get") and all("skill_name" in kw for kw in _calls(fake, "get"))
    # create_version took NO name; files + commit_message only
    cv = _calls(fake, "create_version")
    assert len(cv) == 1 and "name" not in cv[0]
    assert cv[0]["files"] == [{"path": "SKILL.md", "content": "plain body"}]
    # set_labels used skill_name + skill_version (int), not name/version
    assert _calls(fake, "set_labels") == [{"skill_name": "refund", "skill_version": 8, "labels": ["staging"]}]
    # update used skill_name
    assert _calls(fake, "update") == [{"skill_name": "refund", "tags": ["skillopt"]}]
    assert res.created is True and res.version == "8"


def test_publish_idempotent_skips_create():
    c, fake = _client()
    fake._get_result = {"version": 7, "name": "refund", "files": [{"path": "SKILL.md", "content": "same"}]}
    res = c.publish("refund", "same", "d", "staging")
    assert res.created is False
    assert _calls(fake, "create_version") == []  # no new version when content is unchanged


def test_publish_frontmatter_name_mismatch_rejected():
    c, _ = _client()
    with pytest.raises(RegistryError, match="frontmatter"):
        c.publish("refund", "---\nname: other\n---\nbody\n", "d", "staging")


def test_publish_rejects_production_on_real_client():
    c, _ = _client()
    with pytest.raises(RegistryError, match="production"):
        c.publish("refund", "body", "d", "production")


def test_get_skill_passes_skill_name_and_label():
    c, fake = _client()
    fake._get_result = {"version": 5, "name": "a", "files": [{"path": "SKILL.md", "content": "hi"}]}
    got = c.get_skill("a", "production")
    assert _calls(fake, "get") == [{"skill_name": "a", "label": "production", "include_content": True}]
    assert _file_content(got, "SKILL.md") == "hi"


def test_search_passes_server_side_search_when_query_given():
    c, fake = _client()
    fake._list_rows = [{"name": "a", "description": "d", "tags": ["skillopt"]}]
    rows = c.search(query="kw", tag="skillopt", limit=5)
    # server-side search kwargs are forwarded, and the paged `.data` is unwrapped
    assert _calls(fake, "list") == [{"tag": "skillopt", "limit": 5, "search": "kw"}]
    assert [m["name"] for m in rows] == ["a"]
