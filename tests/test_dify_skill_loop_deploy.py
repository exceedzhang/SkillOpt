"""Tests for dify_skill_loop.deploy (deterministic Dify skill zip packaging)."""

from __future__ import annotations

import argparse
import hashlib
import zipfile

import pytest

from dify_skill_loop.deploy import (
    DeployError,
    build_skill_zip,
)
from dify_skill_loop.deploy import main as deploy_main
from dify_skill_loop.deploy import run as deploy_run

BODY = "当用户要求架构图时，输出独立 SVG，包含前端、后端、数据库与缓存节点。"


def _ns(**ov):
    base = {"skill_md": "best_skill.md", "name": "diagram-skill", "description": "生成架构图", "out": "out.zip"}
    base.update(ov)
    return argparse.Namespace(**base)


# --- build_skill_zip -----------------------------------------------------------


def _read_skill_md(zip_path):
    with zipfile.ZipFile(zip_path) as zf:
        return zf.read("SKILL.md").decode("utf-8")


def test_build_produces_zip_with_frontmatter(tmp_path):
    out = tmp_path / "skill.zip"
    result = build_skill_zip(BODY, "diagram-skill", "生成架构图", out)
    assert out.exists()
    assert result.path == out
    assert result.member_count == 1
    assert result.size_bytes == out.stat().st_size
    content = _read_skill_md(out)
    assert content.startswith("---\n")
    assert "name: diagram-skill" in content
    assert "description: 生成架构图" in content
    assert "架构图" in content  # body present
    # Exactly one frontmatter block.
    assert content.count("---\n") == 2


def test_build_is_deterministic_byte_identical(tmp_path):
    a = build_skill_zip(BODY, "diagram-skill", "生成架构图", tmp_path / "a.zip")
    b = build_skill_zip(BODY, "diagram-skill", "生成架构图", tmp_path / "b.zip")
    assert a.sha256 == b.sha256
    assert (tmp_path / "a.zip").read_bytes() == (tmp_path / "b.zip").read_bytes()
    # And the hash matches the file bytes (reported identity is real).
    assert a.sha256 == hashlib.sha256((tmp_path / "a.zip").read_bytes()).hexdigest()


def test_existing_frontmatter_is_stripped(tmp_path):
    with_fm = "---\nname: old\ndescription: stale\n---\n\n" + BODY
    out = tmp_path / "s.zip"
    build_skill_zip(with_fm, "diagram-skill", "新的描述", out)
    content = _read_skill_md(out)
    assert "name: old" not in content
    assert "name: diagram-skill" in content
    assert content.count("---\n") == 2  # exactly one frontmatter block


def test_description_newline_is_yaml_safe(tmp_path):
    out = tmp_path / "s.zip"
    build_skill_zip(BODY, "diagram-skill", "第一行\n第二行", out)
    content = _read_skill_md(out)
    assert content.startswith("---\n")
    assert "第二行" in content


def test_assets_are_included_sorted(tmp_path):
    out = tmp_path / "s.zip"
    result = build_skill_zip(BODY, "diagram-skill", "desc", out, assets=[("assets/b.txt", "b"), ("assets/a.txt", "a")])
    assert result.member_count == 3
    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()
        a_content = zf.read("assets/a.txt").decode("utf-8")
    assert names[0] == "SKILL.md"
    assert names[1:] == ["assets/a.txt", "assets/b.txt"]
    assert a_content == "a"


def test_invalid_name_rejected():
    for bad in ["", "UPPER", "with_underscore", "-leading", "trailing-", "a b", "café", "double--hyphen"]:
        with pytest.raises(DeployError):
            build_skill_zip(BODY, bad, "desc", "x.zip")


def test_empty_description_rejected():
    for bad in ["", "   "]:
        with pytest.raises(DeployError):
            build_skill_zip(BODY, "ok-name", bad, "x.zip")


def test_empty_body_rejected():
    with pytest.raises(DeployError):
        build_skill_zip("", "ok-name", "desc", "x.zip")
    # Frontmatter-only input is also empty body after strip.
    with pytest.raises(DeployError):
        build_skill_zip("---\nname: x\ndescription: y\n---\n", "ok-name", "desc", "x.zip")


def test_oversize_rejected(monkeypatch, tmp_path):
    import dify_skill_loop.deploy as dep

    monkeypatch.setattr(dep, "MAX_ZIP_BYTES", 1)
    with pytest.raises(DeployError, match="exceeding"):
        build_skill_zip(BODY, "ok-name", "desc", tmp_path / "big.zip")


def test_asset_path_traversal_rejected():
    with pytest.raises(DeployError):
        build_skill_zip(BODY, "ok-name", "desc", "x.zip", assets=[("../escape.txt", "bad")])


def test_duplicate_asset_rejected():
    with pytest.raises(DeployError):
        build_skill_zip(BODY, "ok-name", "desc", "x.zip", assets=[("SKILL.md", "dup")])


# --- CLI -----------------------------------------------------------------------


def test_cli_run_happy_path(tmp_path, capsys):
    body_file = tmp_path / "best_skill.md"
    body_file.write_text(BODY, encoding="utf-8")
    out = tmp_path / "out.zip"
    ns = _ns(skill_md=str(body_file), out=str(out))
    rc = deploy_run(ns)
    assert rc == 0
    assert out.exists()
    text = capsys.readouterr().out
    assert "sha256" in text
    assert "Dify" in text  # import hint


def test_cli_run_missing_file(tmp_path):
    ns = _ns(skill_md=str(tmp_path / "nope.md"))
    rc = deploy_run(ns)
    assert rc == 2


def test_cli_run_bad_name(tmp_path):
    body_file = tmp_path / "s.md"
    body_file.write_text(BODY, encoding="utf-8")
    ns = _ns(skill_md=str(body_file), name="BAD_NAME")
    rc = deploy_run(ns)
    assert rc == 2


def test_main_full(tmp_path):
    body_file = tmp_path / "best_skill.md"
    body_file.write_text(BODY, encoding="utf-8")
    out = tmp_path / "o.zip"
    rc = deploy_main(["--skill-md", str(body_file), "--name", "ok-name", "--description", "d", "--out", str(out)])
    assert rc == 0
    assert out.exists()


def test_main_requires_args():
    with pytest.raises(SystemExit):
        deploy_main([])
