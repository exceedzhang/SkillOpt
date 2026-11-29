# syntax=docker/dockerfile:1
# Nightly Dify -> SkillOpt automation image.
#
# One container runs the full closed loop:
#   1) export recent Dify traffic from Langfuse (dify_skill_loop; human
#      annotation scores auto-mark the tasks file `reviewed=true`),
#   2) run the skill-iteration sleep cycle with the OpenCode V2 backend
#      (`skillopt_sleep run --backend opencode`).
#
# Build context = repo root:  docker build -t dify-skill-loop -f deploy/Dockerfile .
# Secrets are NEVER baked in — pass CLICKHOUSE_PASSWORD and the opencode
# provider key at run time (see deploy/crontab.example / docker-compose.yml).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app \
    OPENCODE_DISABLE_AUTOUPDATE=1 \
    OPENCODE_DISABLE_MODELS_FETCH=1

# System deps: curl+git for the opencode installer, ca-certificates for TLS.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl git \
    && rm -rf /var/lib/apt/lists/*

# OpenCode V2 (the standalone installer -> /root/.opencode/bin/opencode).
# Do NOT `npm i -g opencode-ai`: that npm package is the old v1.x (1.19.6),
# not OpenCode V2 (verified locally as v2.4.1). resolve_opencode_path() finds
# the binary via SKILLOPT_SLEEP_OPENCODE_PATH below (or on PATH).
RUN curl -fsSL https://opencode.ai/install | bash \
    && ln -sf /root/.opencode/bin/opencode /usr/local/bin/opencode \
    && opencode --version

ENV SKILLOPT_SLEEP_OPENCODE_PATH=/usr/local/bin/opencode

WORKDIR /app

# Copy the checked-in code as-is (COPY . . is robust; see deploy/.dockerignore).
# PYTHONPATH=/app keeps every subpackage importable even if the packaging
# metadata does not list one of them.
COPY . .
RUN pip install ".[dify]" \
    && chmod +x /app/deploy/docker-entrypoint.sh

# Persistent skill state: /app/state/.claude/skills (the evolving SKILL.md) and
# /app/state/.skillopt-sleep (night state / history). Mount a host dir here.
ENV SKILLOPT_STATE_HOME=/app/state
VOLUME ["/app/state"]

ENTRYPOINT ["/app/deploy/docker-entrypoint.sh"]