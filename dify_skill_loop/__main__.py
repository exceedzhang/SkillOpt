"""``python -m dify_skill_loop <subcommand>`` entry point.

Subcommands:

    export   Export Dify traces (Langfuse → ClickHouse) into a SkillOpt sleep tasks file.
    deploy   Package an optimized skill as a Dify-importable zip archive.

Each subcommand also has its own entry point (``python -m dify_skill_loop.export`` /
``python -m dify_skill_loop.deploy``); see SPEC "Commands".
"""

from __future__ import annotations

import argparse

from dify_skill_loop.deploy import add_arguments as deploy_add_arguments
from dify_skill_loop.deploy import run as deploy_run
from dify_skill_loop.export import add_arguments as export_add_arguments
from dify_skill_loop.export import run as export_run


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dify_skill_loop", description="Dify ↔ SkillOpt skill loop")
    sub = parser.add_subparsers(dest="command", required=True)

    p_export = sub.add_parser("export", help="Export Dify traces to a SkillOpt sleep tasks file")
    export_add_arguments(p_export)
    p_export.set_defaults(func=export_run)

    p_deploy = sub.add_parser("deploy", help="Package an optimized skill as a Dify-importable zip")
    deploy_add_arguments(p_deploy)
    p_deploy.set_defaults(func=deploy_run)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
