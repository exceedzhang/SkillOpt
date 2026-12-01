---
name: load-langfuse-skill
description: Use when the task may be covered by a reusable skill in the Langfuse registry. Search the registry by tag or keyword, load the best matching skill, and follow it.
metadata:
  version: "1.0"
  registry: langfuse
---

# Load a skill from the Langfuse registry

A skill registry (Langfuse) holds reusable `SKILL.md` skills. When a task matches
a known skill, load it and follow its guidance instead of reasoning from scratch.

## When to use
- The task looks like a recurring, well-defined job (e.g. "generate an architecture
  diagram", "handle a refund request") that a maintained skill might already cover.
- You are unsure how to handle a task and a skill may already encode the procedure.

## How
1. **Search** — call `search_skills`. Prefer `tag` when the skill category is known
   (e.g. `skillopt`); otherwise use `search` with a short keyword taken from the task.
2. **Pick** — choose the best match by `name` + `description`. If several match, prefer
   the one whose description is most specific to the task. If nothing matches, do not
   force a skill — proceed normally.
3. **Load** — call `get_skill` with that `name` and `label=production` (the default
   inlines file content). Read `files`; the `SKILL.md` entry holds the instructions.
4. **Follow** — apply the loaded skill's steps to the task. If the skill references
   supporting files (e.g. `references/...`), they come back in the same `files` list;
   read the relevant path.

## Rules
- Always load from `label=production` at runtime. `staging` is for review only.
- You only **read** skills at runtime. Never edit, create, or publish a skill here —
  publishing is done offline by SkillOpt (`skillopt-sleep`) into `staging`, then
  promoted to `production` manually.
- If `get_skill` fails (404), the skill is not in production; fall back to reasoning
  without the skill rather than guessing its contents.
