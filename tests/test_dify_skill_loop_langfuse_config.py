"""Tests for the Langfuse registry config (dify_skill_loop.config, registry leg)."""

from __future__ import annotations

from pathlib import Path

import pytest

from dify_skill_loop.config import LangfuseRegistryConfig, load_registry_config


def _write(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "langfuse.yaml"
    p.write_text(text, encoding="utf-8")
    return p


def test_load_expands_env(tmp_path, monkeypatch):
    monkeypatch.setenv("LANGFUSE_PK", "pk-test")
    monkeypatch.setenv("LANGFUSE_SK", "sk-test")
    p = _write(
        tmp_path,
        "base_url: http://x\npk: ${LANGFUSE_PK}\nsk: ${LANGFUSE_SK}\nstage_label: staging\ntags: [skillopt]\n",
    )
    cfg = load_registry_config(p)
    assert cfg.base_url == "http://x"
    assert cfg.pk == "pk-test"
    assert cfg.sk == "sk-test"
    assert cfg.stage_label == "staging"
    assert cfg.tags == ("skillopt",)


def test_missing_env_raises(tmp_path, monkeypatch):
    monkeypatch.delenv("LANGFUSE_PK", raising=False)
    p = _write(tmp_path, "base_url: http://x\npk: ${LANGFUSE_PK}\nsk: sk\n")
    with pytest.raises(ValueError, match="LANGFUSE_PK"):
        load_registry_config(p)


def test_production_stage_label_rejected(tmp_path):
    p = _write(tmp_path, "base_url: http://x\npk: pk\nsk: sk\nstage_label: production\n")
    with pytest.raises(ValueError, match="production"):
        load_registry_config(p)


def test_unknown_key_rejected(tmp_path):
    p = _write(tmp_path, "base_url: http://x\npk: pk\nsk: sk\nbogus: 1\n")
    with pytest.raises(ValueError, match="bogus"):
        load_registry_config(p)


def test_dataclass_production_rejected():
    with pytest.raises(ValueError, match="production"):
        LangfuseRegistryConfig(base_url="http://x", stage_label="production")
