"""Tests for the deploy registry branch (dify_skill_loop.deploy --registry langfuse)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from dify_skill_loop import deploy as dep
from dify_skill_loop.registry import PublishResult, RegistryError

BODY = "---\nname: old\n---\n# Diagram skill\nMake an SVG diagram.\n"


def _write(tmp_path: Path, text: str = BODY) -> Path:
    p = tmp_path / "best_skill.md"
    p.write_text(text, encoding="utf-8")
    return p


def _args(**ov):
    base = dict(
        skill_md="",
        name="diagram",
        description="d",
        registry="langfuse",
        out=None,
        config="x.yaml",
        label="staging",
        tags=["diagram"],
        dry_run=False,
    )
    base.update(ov)
    return SimpleNamespace(**base)


def test_dry_run_does_not_create(tmp_path, capsys, monkeypatch):
    p = _write(tmp_path)
    called = {"client": False}
    monkeypatch.setattr(dep, "LangfuseClient", lambda *a, **k: called.__setitem__("client", True))
    rc = dep.run(_args(skill_md=str(p), dry_run=True))
    out = capsys.readouterr().out
    assert rc == 0
    assert "dry-run" in out and "sha256" in out
    assert called["client"] is False


def test_publish_calls_client(tmp_path, capsys, monkeypatch):
    p = _write(tmp_path)
    seen = {}

    class FakeClient:
        def __init__(self, base_url, pk, sk):
            seen["config"] = (base_url, pk, sk)

        def publish(self, name, content, description, label, tags):
            seen["publish"] = (name, content, description, label, tags)
            return PublishResult(skill_name=name, version="v1", label=label, created=True)

    monkeypatch.setattr(
        dep,
        "load_registry_config",
        lambda path: SimpleNamespace(base_url="http://x", pk="pk", sk="sk", tags=(), stage_label="staging"),
    )
    monkeypatch.setattr(dep, "LangfuseClient", FakeClient)
    rc = dep.run(_args(skill_md=str(p), tags=["diagram"]))
    assert rc == 0
    name, content, desc, label, tags = seen["publish"]
    assert name == "diagram"
    assert content.startswith("---\n") and "Make an SVG diagram." in content
    assert label == "staging"
    assert tags == ("diagram",)
    assert "published 'diagram'" in capsys.readouterr().out


def test_publish_rejects_production(tmp_path, capsys, monkeypatch):
    p = _write(tmp_path)

    class ProdRejecting:
        def __init__(self, *a, **k):
            pass

        def publish(self, *a, **k):
            raise RegistryError("production is human-only")

    monkeypatch.setattr(
        dep,
        "load_registry_config",
        lambda path: SimpleNamespace(base_url="http://x", pk="pk", sk="sk", tags=(), stage_label="staging"),
    )
    monkeypatch.setattr(dep, "LangfuseClient", ProdRejecting)
    rc = dep.run(_args(skill_md=str(p), label="production"))
    assert rc == 2
    assert "production" in capsys.readouterr().out


def test_dify_requires_out(tmp_path, capsys):
    p = _write(tmp_path)
    rc = dep.run(_args(skill_md=str(p), registry="dify", out=None))
    assert rc == 2
    assert "--out" in capsys.readouterr().out
