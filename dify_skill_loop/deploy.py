"""Package an optimized skill as a Dify-importable ``.zip``/``.skill`` archive.

Dify ships "library skills" as zip archives whose root holds a ``SKILL.md``
(YAML frontmatter with ``name`` + ``description``) plus an optional ``assets/``
tree. This module builds such an archive *deterministically* — fixed member
order, fixed member timestamps, fixed compression — so two builds of the same
input are byte-identical. A stable archive hash matters for diffing skill
versions and for the human confirm-and-import workflow (SPEC: deploy).

The optimized document comes from SkillOpt's ``best_skill.md`` (the *body*);
``name`` and ``description`` become the frontmatter. This module does **not**
publish to Dify — it only produces the artifact. A human imports it:

    1. Dify → 技能库 (Skill library) → 导入 (Import) → choose the archive.
    2. Confirm the skill appears (name + description) and publish the version.
    3. Attach the skill to the target agent (≤ 20 per agent), republish the app.

Boundaries (SPEC): human-confirmed import, deterministic artifact, secrets
already redacted upstream (``redact.py`` runs during export).
"""

from __future__ import annotations

import argparse
import hashlib
import io
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path

import yaml

from dify_skill_loop.config import load_registry_config
from dify_skill_loop.registry import LangfuseClient

__all__ = [
    "DeployResult",
    "DeployError",
    "build_skill_zip",
    "add_arguments",
    "run",
    "main",
    "MAX_ZIP_BYTES",
]

# Dify limits skill imports to 50 MB.
MAX_ZIP_BYTES = 50 * 1024 * 1024

# Fixed member timestamp → byte-identical rebuilds (1980-01-01 is the zip epoch minimum).
_FIXED_DT = (1980, 1, 1, 0, 0, 0)

# Skill name: kebab-case — lowercase letters/digits, single hyphens, no leading/trailing hyphen.
_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

# A leading YAML frontmatter block: "---\n ... \n---\n" (used to strip an existing one so
# we can always emit exactly one canonical block).
_FRONTMATTER_RE = re.compile(r"^---\n.*?\n---\n?", re.DOTALL)


class DeployError(ValueError):
    """Raised for an invalid skill name/description/body or an oversized archive."""


@dataclass(frozen=True)
class DeployResult:
    """The produced archive plus its stable identity (for diffing / reporting)."""

    path: Path
    size_bytes: int
    member_count: int
    sha256: str

    def summary(self) -> str:
        return f"{self.path} ({self.size_bytes} bytes, {self.member_count} member(s), sha256 {self.sha256[:12]}…)"


def _strip_frontmatter(text: str) -> str:
    """Remove a leading frontmatter block, if present, and return the remainder."""
    m = _FRONTMATTER_RE.match(text)
    return text[m.end() :] if m else text


def _frontmatter_block(name: str, description: str) -> str:
    """Render the canonical frontmatter block (stable key order, unicode-safe)."""
    dumped = yaml.safe_dump(
        {"name": name, "description": description},
        sort_keys=False,
        default_flow_style=False,
        allow_unicode=True,
    )
    return f"---\n{dumped}---\n\n"


def _validate_name(name: str) -> str:
    if not isinstance(name, str) or not name:
        raise DeployError("skill name must be a non-empty string")
    if not _NAME_RE.match(name):
        raise DeployError(f"skill name {name!r} must be kebab-case (lowercase letters, digits, hyphens)")
    return name


def _validate_description(description: str) -> str:
    if not isinstance(description, str) or not description.strip():
        raise DeployError("skill description must be a non-empty string")
    return description.strip()


def _validate_arcname(arc: str) -> str:
    if not arc or arc.startswith("/"):
        raise DeployError(f"invalid asset arcname: {arc!r}")
    parts = arc.replace("\\", "/").split("/")
    if any(p == ".." for p in parts):
        raise DeployError(f"asset arcname must not traverse paths: {arc!r}")
    return arc


def build_skill_zip(skill_md: str, name: str, description: str, out, *, assets=()) -> DeployResult:
    """Build a deterministic Dify skill zip and write it to ``out``.

    ``skill_md`` is the *body* (SkillOpt ``best_skill.md``); any leading
    frontmatter is stripped and a canonical block is emitted. ``assets`` is a
    sequence of ``(arcname, data)`` pairs (``data`` is ``str`` or ``bytes``);
    ``SKILL.md`` itself is never an asset. Returns a :class:`DeployResult`.
    """
    skill_md_content = _render_skill_md(name, description, skill_md)

    members: list[tuple[str, bytes]] = [("SKILL.md", skill_md_content.encode("utf-8"))]
    for arc, data in assets:
        arc = _validate_arcname(arc)
        if arc == "SKILL.md" or any(arc == m for m, _ in members):
            raise DeployError(f"duplicate archive member: {arc!r}")
        if isinstance(data, bytes):
            payload = data
        else:
            payload = str(data).encode("utf-8")
        members.append((arc, payload))
    # Deterministic order: SKILL.md first, then assets by arcname.
    members.sort(key=lambda m: (m[0] != "SKILL.md", m[0]))

    out_path = Path(out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for arc, data in members:
            zi = zipfile.ZipInfo(arc, date_time=_FIXED_DT)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0
            zi.create_system = 0
            zf.writestr(zi, data)
    blob = buf.getvalue()

    if len(blob) > MAX_ZIP_BYTES:
        raise DeployError(f"skill archive is {len(blob)} bytes, exceeding the Dify {MAX_ZIP_BYTES}-byte limit")

    out_path.write_bytes(blob)
    return DeployResult(
        path=out_path,
        size_bytes=len(blob),
        member_count=len(members),
        sha256=hashlib.sha256(blob).hexdigest(),
    )


def add_arguments(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """Register the ``deploy`` arguments (SPEC: --skill-md --name --description + registry options).

    ``--registry dify`` (default) builds the archive (requires ``--out``); ``--registry
    langfuse`` publishes a version + label via the registry config (``--config``).
    """
    parser.add_argument("--skill-md", required=True, help="Path to the optimized skill body (SkillOpt best_skill.md)")
    parser.add_argument("--name", required=True, help="Skill name (kebab-case)")
    parser.add_argument("--description", required=True, help="One-line skill description")
    parser.add_argument("--out", help="Output archive path (.zip or .skill) — required when --registry dify")
    parser.add_argument(
        "--registry",
        choices=["dify", "langfuse"],
        default="dify",
        help="Publish target: dify (zip, manual import) or langfuse (version + label, default staging)",
    )
    parser.add_argument("--config", default="configs/dify/langfuse.yaml", help="Langfuse registry config (registry=langfuse)")
    parser.add_argument(
        "--label",
        default=None,
        help="Langfuse label to apply (default: config stage_label, else 'staging'; 'production' rejected)",
    )
    parser.add_argument("--tags", nargs="*", default=[], help="Langfuse tags (e.g. the task category)")
    parser.add_argument("--dry-run", action="store_true", help="registry=langfuse: build the payload, do not create a version")
    return parser


def _render_skill_md(name: str, description: str, skill_md: str) -> str:
    """Validate name/description and render canonical ``SKILL.md`` (frontmatter + body).

    Shared by :func:`build_skill_zip` and the Langfuse publish leg so the Dify zip and the
    Langfuse version carry byte-identical ``SKILL.md`` text by construction.
    """
    name = _validate_name(name)
    description = _validate_description(description)
    body = _strip_frontmatter(skill_md)
    if not body.strip():
        raise DeployError("skill body is empty (the document must contain instructions, not just frontmatter)")
    return _frontmatter_block(name, description) + body.strip() + "\n"


def _resolve_publish_target(args: argparse.Namespace, cfg) -> tuple[str, tuple[str, ...]]:
    """Resolve the effective ``(label, tags)`` for a publish from CLI args + config.

    The config is the source of truth for defaults: ``stage_label`` backs the ``--label``
    default and ``tags`` seed the tag set (CLI ``--tags`` appended, de-duped). ``cfg`` may
    be None (a dry-run without a loadable config / secrets), in which case the label falls
    back to ``--label`` or "staging" and only the CLI tags are used.
    """
    cli_tags = tuple(getattr(args, "tags", []) or [])
    label = getattr(args, "label", None)
    if cfg is None:
        return (label or "staging", cli_tags)
    return (label or cfg.stage_label or "staging", tuple(dict.fromkeys((*cfg.tags, *cli_tags))))


def run(args: argparse.Namespace) -> int:
    """Build the archive (dify) or publish a version (langfuse) from an argument namespace."""
    try:
        skill_md = Path(args.skill_md).read_text(encoding="utf-8")
    except FileNotFoundError:
        print(f"error: skill md file not found: {args.skill_md}")
        return 2
    except OSError as e:
        print(f"error: cannot read skill md: {e}")
        return 2

    registry = getattr(args, "registry", "dify")
    if registry == "dify":
        if not getattr(args, "out", None):
            print("error: --out is required when --registry dify")
            return 2
        try:
            result = build_skill_zip(skill_md, args.name, args.description, args.out)
        except DeployError as e:
            print(f"error: {e}")
            return 2
        print(result.summary())
        print(
            "Next: import in Dify — 技能库 (Skill library) → 导入 (Import) → choose this archive, then attach to the agent and publish."
        )
        return 0

    # --registry langfuse
    try:
        content = _render_skill_md(args.name, args.description, skill_md)
    except DeployError as e:
        print(f"error: {e}")
        return 2

    if getattr(args, "dry_run", False):
        # Best-effort: a dry-run shouldn't require secrets, so tolerate a config that
        # can't be loaded (missing env / file) and resolve label/tags the same way the
        # real path does, falling back when the config is unavailable.
        try:
            cfg = load_registry_config(args.config)
        except Exception:
            cfg = None
        label, tags = _resolve_publish_target(args, cfg)
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        print(f"dry-run: would publish '{args.name}' (label={label}, tags={list(tags)})")
        print(f"  SKILL.md {len(content)} chars, sha256 {digest[:12]}… (no version created)")
        return 0

    try:
        cfg = load_registry_config(args.config)
        label, tags = _resolve_publish_target(args, cfg)
        client = LangfuseClient(cfg.base_url, cfg.pk, cfg.sk)
        result = client.publish(args.name, content, args.description, label, tags)
    except Exception as e:  # config error, missing SDK, or a registry call — report cleanly
        print(f"error: {e}")
        return 2
    print(f"published '{result.skill_name}' version={result.version} label={label} created={result.created}")
    print(f"Next: verify in Langfuse (Skills → {result.skill_name} → {label}), then promote to production manually.")
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entry point: ``python -m dify_skill_loop.deploy``."""
    parser = argparse.ArgumentParser(prog="dify_skill_loop.deploy")
    add_arguments(parser)
    args = parser.parse_args(argv)
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
