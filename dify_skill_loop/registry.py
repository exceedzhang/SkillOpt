"""Skill registry client for the Langfuse registry leg (SPEC: Langfuse Skill Registry).

The *publish* leg (A) sends SkillOpt-learned ``SKILL.md`` documents to the Langfuse
``/api/public/skills`` API as **versions**; the *consume* leg (B) is a no-code Dify
API tool that reads them back. This module owns the registry client side, mirroring
the bridge's ``ClickHouseClient`` pattern — a ``Protocol`` plus a real client plus an
offline ``FixtureRegistry`` for unit tests.

* :class:`LangfuseClient` — real client, backed by the ``langfuse`` Python SDK (lazy
  import; ``pip install skillopt[langfuse]``), ``pk``/``sk`` auth.
* :class:`FixtureRegistry` — in-memory client for unit tests: no SDK, no network.

**Idempotency:** ``publish`` first reads the latest version; if its ``SKILL.md``
content sha256 matches the incoming document it returns ``created=False`` without
creating a version. **Label policy:** automation may only ever move ``staging``;
``production`` is human-only (SPEC boundary) and is rejected up front.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Protocol

__all__ = [
    "RegistryError",
    "PublishResult",
    "RegistryClient",
    "LangfuseClient",
    "FixtureRegistry",
    "_skill_md_sha256",
    "_assert_not_production",
]

# The only label the automation leg is allowed to move. "production" is rejected.
_PRODUCTION_LABEL = "production"


class RegistryError(ValueError):
    """Raised for invalid registry arguments or a registry operation that cannot proceed."""


def _skill_md_sha256(content: str) -> str:
    """Stable identity of a ``SKILL.md`` document — the idempotency key for publish."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _assert_not_production(label: str) -> None:
    """Enforce the SPEC boundary: automation never moves the ``production`` label."""
    if label == _PRODUCTION_LABEL:
        raise RegistryError(
            f"label {label!r} is human-only; automation may only stage — promote to production manually"
        )


def _is_not_found(e: Exception) -> bool:
    """True when the SDK reports a missing skill (HTTP 404) — not a real failure."""
    status = getattr(e, "status_code", None) or getattr(e, "status", None)
    if isinstance(status, int) and status == 404:
        return True
    cls = type(e).__name__.lower()
    if "notfound" in cls or "not_found" in cls:
        return True
    msg = str(e).lower()
    return "404" in msg or "not found" in msg


_FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---", re.DOTALL)


def _frontmatter_name(content: str) -> str | None:
    """Best-effort read of the ``name:`` field from a SKILL.md frontmatter block."""
    m = _FRONTMATTER_RE.match(content)
    if not m:
        return None
    for line in m.group(1).splitlines():
        if line.startswith("name:"):
            return line.split(":", 1)[1].strip().strip("\"'")
    return None


@dataclass(frozen=True)
class PublishResult:
    """Outcome of an idempotent publish (version id, label applied, whether a new version was created)."""

    skill_name: str
    version: str
    label: str
    created: bool  # False = idempotent skip (content unchanged)


class RegistryClient(Protocol):
    """Minimal skill-registry contract (search / get_skill / publish; rollback is manual-only)."""

    def search(self, query: str | None = None, tag: str | None = None, limit: int = 20) -> list[dict]: ...

    def get_skill(self, name: str, label: str = "production", *, include_content: bool = True) -> dict: ...

    def publish(
        self, name: str, content: str, description: str | None, label: str, tags: tuple[str, ...] = ()
    ) -> PublishResult: ...

    def rollback(self, name: str, to_label: str) -> dict: ...


def _as_dict(obj) -> dict:
    """Coerce a SDK response object or dict to a plain ``dict``."""
    if isinstance(obj, dict):
        return obj
    try:
        return obj.model_dump()  # pydantic v2 / Fern response model
    except Exception:  # pragma: no cover - fall back to an attribute scan
        return {k: getattr(obj, k) for k in dir(obj) if not k.startswith("_") and not callable(getattr(obj, k))}


def _file_content(obj, path: str):
    """Extract one file's content from a skill-version response (object or dict)."""
    files = getattr(obj, "files", None)
    if files is None and isinstance(obj, dict):
        files = obj.get("files")
    if not files:
        return None
    for f in files:
        fd = f if isinstance(f, dict) else _as_dict(f)
        if fd.get("path") == path:
            return fd.get("content")
    return None


class LangfuseClient:
    """Real Langfuse ``/api/public/skills`` client backed by the ``langfuse`` SDK.

    The SDK is imported lazily so unit tests (which use :class:`FixtureRegistry`) and
    the rest of the bridge never require it. The exact SDK method/return shapes are
    validated against a live Langfuse by the e2e test; the unit-testable policy
    (idempotency + label rules) lives here and is shared with :class:`FixtureRegistry`.
    """

    def __init__(self, base_url: str, pk: str, sk: str) -> None:
        try:
            from langfuse import Langfuse
        except ImportError as e:  # pragma: no cover - exercised only when the SDK is absent
            raise RuntimeError(
                "the 'langfuse' SDK is required for the langfuse registry; "
                "install it with `pip install skillopt[langfuse]`"
            ) from e
        if not base_url or not pk or not sk:
            raise RegistryError("LangfuseClient requires base_url, pk and sk")
        self._skills = Langfuse(host=base_url, public_key=pk, secret_key=sk).api.skills

    def search(self, query: str | None = None, tag: str | None = None, limit: int = 20) -> list[dict]:
        # Server-side tag + keyword search; the client-side filter is kept as a
        # semantic safety net (the project is already isolated in Langfuse).
        kwargs: dict = {"tag": tag, "limit": limit}
        if query is not None:
            kwargs["search"] = query
        resp = self._skills.list(**kwargs)
        # `list` returns a paginated response object (``.data`` rows + ``.meta``), not a
        # bare list — unwrap ``.data`` (fall back to a plain list for fixtures/mocks).
        rows = getattr(resp, "data", None)
        if rows is None:
            rows = resp if isinstance(resp, list) else []
        # The server's `search` param is a case-insensitive match over name/description,
        # so results are trusted as-is (the project is isolated in Langfuse) — no
        # client-side re-filtering, which previously dropped valid case-differing hits.
        out: list[dict] = []
        for s in rows:
            d = _as_dict(s)
            out.append({"name": d.get("name"), "description": d.get("description"), "tags": list(d.get("tags") or [])})
        return out

    def get_skill(self, name: str, label: str = "production", *, include_content: bool = True) -> dict:
        return _as_dict(self._skills.get(skill_name=name, label=label, include_content=include_content))

    def publish(
        self, name: str, content: str, description: str | None, label: str, tags: tuple[str, ...] = ()
    ) -> PublishResult:
        _assert_not_production(label)
        fm_name = _frontmatter_name(content)
        if fm_name is not None and fm_name != name:
            raise RegistryError(f"skill name {name!r} does not match SKILL.md frontmatter name {fm_name!r}")
        new_hash = _skill_md_sha256(content)

        existing = None
        try:
            existing = self._skills.get(skill_name=name, label="latest", include_content=True)
        except Exception as e:
            # 404 = skill not created yet (a first version is created below). "latest" is
            # assumed to be a gettable label in Langfuse; the e2e idempotency test verifies
            # this read against the real backend (if unsupported, idempotency degrades to
            # always-create and that test will fail).
            if not _is_not_found(e):
                raise

        if existing is not None:
            prev = _file_content(existing, "SKILL.md")
            if prev is not None and _skill_md_sha256(prev) == new_hash:
                return PublishResult(
                    skill_name=name, version=str(_as_dict(existing).get("version", "?")), label=label, created=False
                )

        created = self._skills.create_version(
            files=[{"path": "SKILL.md", "content": content}], commit_message=description
        )
        created_d = _as_dict(created)
        created_version = created_d.get("version", created_d.get("id"))
        if label != "latest":
            self._skills.set_labels(skill_name=name, skill_version=created_version, labels=[label])
        if tags:
            self._skills.update(skill_name=name, tags=list(tags))
        return PublishResult(skill_name=name, version=str(created_version), label=label, created=True)

    def rollback(self, name: str, to_label: str) -> dict:
        """MANUAL, operator-invoked: move the ``production`` label to the version that
        ``to_label`` currently points to (e.g. roll production back to the staged version).
        A deliberate production change — SkillOpt never calls this automatically.

        The Langfuse server enforces a single ``production`` holder (verified against the
        live API), so the previous holder is cleared automatically — this call only sets
        the new holder, no manual label juggling required.
        """
        target = _as_dict(self._skills.get(skill_name=name, label=to_label, include_content=False))
        target_version = target.get("version", target.get("id"))
        cur = target.get("labels")
        labels = sorted(set(cur) | {_PRODUCTION_LABEL}) if cur else [_PRODUCTION_LABEL]
        return _as_dict(self._skills.set_labels(skill_name=name, skill_version=target_version, labels=labels))


class FixtureRegistry:
    """Offline in-memory registry for unit tests (no SDK, no network).

    State model per skill: ``{"tags": [..], "versions": {version: {path: content}},
    "labels": {label: version}}``. Publish mirrors :class:`LangfuseClient`: idempotent
    by ``SKILL.md`` sha256, ``latest`` auto-set, the requested label applied, and
    ``production`` rejected.
    """

    def __init__(self, skills: dict[str, dict] | None = None) -> None:
        self._skills: dict[str, dict] = skills if skills is not None else {}
        self._counter = 0

    def _bump(self) -> str:
        self._counter += 1
        return f"v{self._counter}"

    def search(self, query: str | None = None, tag: str | None = None, limit: int = 20) -> list[dict]:
        results: list[dict] = []
        for name, rec in self._skills.items():
            if tag is not None and tag not in rec.get("tags", ()):
                continue
            latest = rec.get("labels", {}).get("latest")
            meta = {
                "name": name,
                "description": None,
                "tags": list(rec.get("tags", ())),
                "latestVersion": latest,
                "productionVersion": rec.get("labels", {}).get("production"),
            }
            if query is not None and query not in name:
                continue
            results.append(meta)
            if len(results) >= limit:
                break
        return results

    def get_skill(self, name: str, label: str = "production", *, include_content: bool = True) -> dict:
        rec = self._skills.get(name)
        if rec is None:
            raise RegistryError(f"skill not found: {name!r}")
        version = rec["labels"].get(label)
        if version is None:
            raise RegistryError(f"label {label!r} is not set on skill {name!r}")
        files = rec["versions"][version]
        shown = files if include_content else {p: "" for p in files}
        return {"name": name, "version": version, "files": [{"path": p, "content": c} for p, c in shown.items()]}

    def publish(
        self, name: str, content: str, description: str | None, label: str, tags: tuple[str, ...] = ()
    ) -> PublishResult:
        _assert_not_production(label)
        rec = self._skills.get(name)
        if rec is not None:
            latest = rec["labels"].get("latest")
            if latest is not None and _skill_md_sha256(rec["versions"][latest].get("SKILL.md", "")) == _skill_md_sha256(
                content
            ):
                return PublishResult(skill_name=name, version=latest, label=label, created=False)
        version = self._bump()
        rec = self._skills.setdefault(name, {"tags": [], "versions": {}, "labels": {}})
        rec["versions"][version] = {"SKILL.md": content}
        rec["labels"]["latest"] = version
        if label != "latest":
            rec["labels"][label] = version
        if tags:
            rec["tags"] = list(tags)
        return PublishResult(skill_name=name, version=version, label=label, created=True)

    def rollback(self, name: str, to_label: str) -> dict:
        """Mirror :meth:`LangfuseClient.rollback`: move ``production`` to the version that
        ``to_label`` points to. Manual-only."""
        rec = self._skills.get(name)
        if rec is None:
            raise RegistryError(f"skill not found: {name!r}")
        version = rec["labels"].get(to_label)
        if version is None:
            raise RegistryError(f"label {to_label!r} is not set on skill {name!r}")
        rec["labels"]["production"] = version
        return {"name": name, "version": version, "labels": dict(rec["labels"])}
