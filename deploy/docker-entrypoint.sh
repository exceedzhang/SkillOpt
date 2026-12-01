#!/usr/bin/env bash
# Nightly Dify -> SkillOpt loop.
#   1) export recent Dify traffic (auto-marks `reviewed` from annotation scores)
#   2) run the sleep cycle with the OpenCode V2 backend
#
# Fail fast: `set -euo pipefail` so a failed export or sleep aborts non-zero
# and never leaves a half-applied skill state behind.
set -euo pipefail

STATE_HOME="${SKILLOPT_STATE_HOME:-/app/state}"
CLAUDE_HOME="${CLAUDE_HOME:-${STATE_HOME}/.claude}"
CONFIG="${DIFY_CONFIG:-/app/configs/dify/dify.yaml}"
TASKS_FILE="${TASKS_FILE:-/tmp/dify-tasks.json}"

mkdir -p "${STATE_HOME}" "${CLAUDE_HOME}"

echo "[entrypoint] $(date -u +%FT%TZ) export Dify traffic -> ${TASKS_FILE}"
python -m dify_skill_loop.export --config "${CONFIG}" --out "${TASKS_FILE}"

# The sleep cycle requires the tasks file to be reviewed=true for a real
# (non-mock) backend; export produces that via the human-annotation scores.
sleep_args=(run --tasks-file "${TASKS_FILE}" --backend opencode --claude-home "${CLAUDE_HOME}")

# Unattended run: adopt the evolved skill automatically (the default stages it
# for manual adoption). Set SKILLOPT_SLEEP_AUTO_ADOPT=0 to stage instead.
if [[ "${SKILLOPT_SLEEP_AUTO_ADOPT:-1}" != "0" ]]; then
  sleep_args+=(--auto-adopt)
fi
# Optional model override, e.g. "anthropic/claude-sonnet-4-5".
if [[ -n "${SKILLOPT_SLEEP_MODEL:-}" ]]; then
  sleep_args+=(--model "${SKILLOPT_SLEEP_MODEL}")
fi

echo "[entrypoint] $(date -u +%FT%TZ) run sleep cycle (backend=opencode, state=${STATE_HOME})"
python -m skillopt_sleep "${sleep_args[@]}"

# OPTIONAL: publish the adopted skill to the Langfuse registry (STAGING only).
# Gated OFF by default; enable with SKILLOPT_PUBLISH_LANGFUSE=1 and name the skill:
#   SKILLOPT_PUBLISH_SKILL_MD  path to the adopted SKILL.md
#   SKILLOPT_PUBLISH_NAME      kebab-case skill name
#   SKILLOPT_PUBLISH_DESC      optional description (defaults to a generic one)
# Production is never auto-moved — promotion stays a manual step in the Langfuse UI.
if [[ "${SKILLOPT_PUBLISH_LANGFUSE:-0}" == "1" ]]; then
  if [[ -z "${SKILLOPT_PUBLISH_SKILL_MD:-}" || -z "${SKILLOPT_PUBLISH_NAME:-}" ]]; then
    echo "[entrypoint] SKILLOPT_PUBLISH_LANGFUSE=1 but SKILLOPT_PUBLISH_SKILL_MD/SKILLOPT_PUBLISH_NAME unset; skipping publish"
  else
    echo "[entrypoint] $(date -u +%FT%TZ) publish '${SKILLOPT_PUBLISH_NAME}' -> Langfuse staging"
    python -m dify_skill_loop.deploy --registry langfuse \
      --config "${DIFY_LANGFUSE_CONFIG:-/app/configs/dify/langfuse.yaml}" \
      --skill-md "${SKILLOPT_PUBLISH_SKILL_MD}" \
      --name "${SKILLOPT_PUBLISH_NAME}" \
      --description "${SKILLOPT_PUBLISH_DESC:-SkillOpt-learned skill}"
  fi
fi

echo "[entrypoint] $(date -u +%FT%TZ) nightly loop complete"
