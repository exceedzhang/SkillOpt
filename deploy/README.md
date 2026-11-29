# Deploy: Dify → SkillOpt nightly loop (OpenCode V2 backend)

One container runs the closed loop each night:

```
Dify traffic (Langfuse ClickHouse)
  └─ dify_skill_loop.export   → tasks file (auto `reviewed=true` via annotation scores)
       └─ skillopt_sleep run --backend opencode   → iterates the managed skill
```

## Build

```bash
docker build -t dify-skill-loop -f deploy/Dockerfile .
```

## Safe first run (throwaway state — does NOT touch real `~/.skillopt-sleep`)

```bash
mkdir -p /tmp/dify-smoke
docker run --rm --network host \
  -v /tmp/dify-smoke:/app/state \
  -e CLICKHOUSE_PASSWORD \
  dify-skill-loop
```

Inspect `/tmp/dify-smoke/.claude/skills/<skill>/SKILL.md` and the export log.
If it looks right, promote to the real state dir (below).

## Production run

```bash
docker run --rm --network host \
  -v "$HOME/.claude:/app/state/.claude" \
  -v "$HOME/.skillopt-sleep:/app/state/.skillopt-sleep" \
  -e CLICKHOUSE_PASSWORD \
  dify-skill-loop
```

The sleep cycle **refuses** a real-backend run unless the exported tasks file is
`reviewed=true` (`skillopt_sleep/__main__.py`). The export auto-sets that when the
human-annotation `reviewed` score is present (every exported task's session reviewed).
If a night fails to review, sleep bails out with exit code 2 instead of acting on
unreviewed data.

## Nightly schedule

See `crontab.example` (install with `crontab -e`). Secrets go in
`/etc/dify-skill-loop.env` (chmod 600) via `--env-file`, never in the image or on
the cron line.

## OpenCode V2

The image installs OpenCode V2 via the official installer (`curl -fsSL
https://opencode.ai/install | bash`) — **not** `npm i -g opencode-ai` (that
package is the old v1.x). Model/provider: set `SKILLOPT_SLEEP_MODEL` (e.g.
`anthropic/claude-sonnet-4-5`) and the provider's API key env var; `opencode.json`
is an optional global-config template.
