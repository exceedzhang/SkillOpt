"""E2E for the Langfuse registry publish leg.

Requires a reachable self-hosted Langfuse plus credentials via the environment:

    LANGFUSE_HOST  e.g. http://langfuse-web   (or http://localhost:3000)
    LANGFUSE_PK    a project public key (pk-lf-...)
    LANGFUSE_SK    the matching secret key (sk-lf-...)

Skipped when any are unset. NOTE: when it runs, it creates a throwaway skill
named ``e2e-skill-opt-probe`` in the configured project (namespaced to avoid
collisions) and asserts the `production` label was NOT auto-moved by publish.
Run explicitly:

    python -m pytest tests/ -m e2e -k dify_skill_loop_langfuse -v
"""

from __future__ import annotations

import os

import pytest

from dify_skill_loop.registry import LangfuseClient, _file_content

PROBE = "e2e-skill-opt-probe"
DESC = "e2e probe"
BODY = "E2E probe body"
# The Langfuse server requires BOTH name and description in the SKILL.md frontmatter
# (name-only is rejected with a 400 "expected string, received undefined"). Mirror what
# deploy._render_skill_md produces (name + description + body) so the probe is a valid
# skill document.
CONTENT = f"---\nname: {PROBE}\ndescription: {DESC}\n---\n{BODY}\n"


def _creds() -> tuple[str, str, str] | None:
    host, pk, sk = os.environ.get("LANGFUSE_HOST"), os.environ.get("LANGFUSE_PK"), os.environ.get("LANGFUSE_SK")
    return (host, pk, sk) if host and pk and sk else None


def _has_production(client, name: str) -> bool:
    try:
        client.get_skill(name, "production")
        return True
    except Exception:
        return False  # no production label set


@pytest.mark.e2e
def test_publish_staging_then_search_and_get():
    creds = _creds()
    if creds is None:
        pytest.skip("LANGFUSE_HOST / LANGFUSE_PK / LANGFUSE_SK not set")
    host, pk, sk = creds
    client = LangfuseClient(host, pk, sk)

    prod_before = _has_production(client, PROBE)
    result = client.publish(PROBE, CONTENT, "e2e probe", "staging", tags=("skillopt",))
    assert result.version, "publish did not return a version"

    # search back by tag (the tag the Dify tool would use)
    found = [m for m in client.search(tag="skillopt") if m.get("name") == PROBE]
    assert found, "published skill not found by tag search"

    # get back by the staging label and read the SKILL.md content
    got = client.get_skill(PROBE, "staging")
    body = _file_content(got, "SKILL.md")
    assert body and BODY in body, f"SKILL.md content not round-tripped: {body!r}"

    # Idempotency: re-publishing identical content must NOT create a new version. This
    # also validates the `label="latest"` read that publish's idempotency depends on —
    # if that read is unsupported, this assertion fails (created=True) and flags it.
    result2 = client.publish(PROBE, CONTENT, "e2e probe", "staging", tags=("skillopt",))
    assert result2.created is False, "re-publishing identical content should be idempotent (created=False)"
    assert result2.version == result.version

    # publish to staging must NEVER have turned on the `production` label.
    # Compared before/after so the check is re-run safe even if a prior run left a
    # production label behind (a pre-existing label is tolerated).
    assert not (_has_production(client, PROBE) and not prod_before), (
        "publish to staging auto-moved/created the production label"
    )
