# Dify Skill Metrics — the 12 measures in Langfuse

How to compute each of the "twelve measures for each skill" from the self-hosted
Langfuse v4 data we already collect. **No tagging is required**: Langfuse records
skill usage natively, so the "per skill" dimension is a real column, not a hack.

## Where the data lives

All data is in ClickHouse (self-hosted Langfuse v4), one row per span:

- `default.events_core` — spans. Skill usage is recorded on each span in two arrays:
  - **`skills_resource_loaded`** — `Array(Tuple(langfuseSkillId, skillVersion, skillName, filePath))`:
    the skill(s) actually invoked on this span + at which version + which file. This is
    the authoritative "a skill was used" signal. Predicate: `notEmpty(skills_resource_loaded)`.
  - `skills_available` — the skills present in context (not necessarily loaded).
- `default.scores` — human/LLM eval scores (e.g. the `reviewed`/`comment` annotations
  the bridge reads). Relevant if you want a quality overlay on any metric.

The per-skill grain is: `... ARRAY JOIN skills_resource_loaded AS t ... GROUP BY t.skillName`.
A span with no loaded skill contributes no rows, so every metric below is already scoped
to skill usage.

The 12 measures split into three buckets:

| Bucket | Measures | Why |
|---|---|---|
| **Native field** (aggregate over a span column) | Usage, Context, Cost, Latency, Errors, Tools, Models, Versions, Agent | The value is on the span itself |
| **Computable** (aggregate over native fields) | Reach, Co-use, Retention | Derived from users / sessions / days |
| **Not in the model** | Installs | Package add/remove lifecycle has no runtime span |

Every query in the table is produced by a builder in `dify_skill_loop/metrics.py`
(same file as the validated ClickHouse helpers), so the SQL you run is the SQL we test.
Pass `skill="my-skill"` to any builder to scope one skill, or omit it to get all skills
as rows. Run with `CHClient(cfg)._query(sql, params)` (see `clickhouse.py`).

## The 12 measures

### 1. Usage — invocations, users, sessions per day
`metrics.build_skill_usage_query(cfg, since_hours=72)`

```sql
SELECT toStartOfDay(start_time) AS day, t.skillName AS skill,
       count(DISTINCT trace_id) AS invocations,
       uniqExact(user_id)        AS users,
       uniqExact(session_id)     AS sessions
FROM default.events_core ARRAY JOIN skills_resource_loaded AS t
WHERE start_time >= now() - toIntervalHour(72:UInt32)
GROUP BY day, t.skillName ORDER BY day, skill LIMIT 100:UInt32
```
Columns: `trace_id`, `user_id`, `session_id`, `start_time`. **Used for:** trends, spotting new skills.

### 2. Retention — users on 3+ days in 28
`metrics.build_skill_retention_query(cfg, since_hours=672, min_active_days=3)`

```sql
SELECT skill, count(*) AS retained_users FROM (
  SELECT t.skillName AS skill, user_id,
         count(DISTINCT toStartOfDay(start_time)) AS active_days
  FROM default.events_core ARRAY JOIN skills_resource_loaded AS t
  WHERE start_time >= now() - toIntervalHour(672:UInt32) AND user_id != ''
  GROUP BY t.skillName, user_id HAVING active_days >= 3:UInt32
) GROUP BY skill ORDER BY retained_users DESC LIMIT 100:UInt32
```
Columns: `user_id`, `start_time` (distinct active days). **Used for:** the recommended list.

### 3. Reach — users per skill, invocations per team
`metrics.build_skill_reach_query(cfg, since_hours=720)`

```sql
SELECT t.skillName AS skill, uniqExact(user_id) AS users,
       uniqExact(session_id) AS sessions, count(DISTINCT trace_id) AS invocations
FROM default.events_core ARRAY JOIN skills_resource_loaded AS t
WHERE start_time >= now() - toIntervalHour(720:UInt32)
GROUP BY t.skillName ORDER BY users DESC LIMIT 100:UInt32
```
Columns: `user_id`, `session_id`, `trace_id`. "Per team" needs a team dimension — carry it in
`metadata`/`tags` and add it to `GROUP BY`. **Used for:** adoption by team.

### 4. Co-use — skills invoked in the same session
`metrics.build_session_co_use_query(cfg, since_hours=720)`

```sql
SELECT session_id, groupArrayDistinct(t.skillName) AS skills,
       uniqExact(t.skillName) AS distinct_skills
FROM default.events_core ARRAY JOIN skills_resource_loaded AS t
WHERE start_time >= now() - toIntervalHour(720:UInt32) AND session_id != ''
GROUP BY session_id HAVING uniqExact(t.skillName) > 1
ORDER BY distinct_skills DESC LIMIT 100:UInt32
```
Columns: `session_id` + the loaded-skill set. Returns sessions that used **>1 skill**.
**Used for:** workflows across skills.

### 5. Cost — session cost before and after each invocation
`metrics.build_skill_cost_query(cfg, since_hours=72)`

```sql
SELECT t.skillName AS skill, count(DISTINCT trace_id) AS invocations,
       sum(total_cost) AS total_cost,
       sum(usage_details['total']) AS total_tokens
FROM default.events_core ARRAY JOIN skills_resource_loaded AS t
WHERE start_time >= now() - toIntervalHour(72:UInt32)
GROUP BY t.skillName ORDER BY total_cost DESC LIMIT 100:UInt32
```
Columns: `total_cost` (alias of `cost_details['total']`), `usage_details['total']`.
`cost_details` is populated only when the model has a configured price. For the
before/after delta, sum `total_cost` over the trace ordered by `start_time` and take the
increment around the skill span. **Used for:** the cost of a change.

### 6. Context — input tokens each invocation adds
`metrics.build_skill_tokens_query(cfg, since_hours=72)`

```sql
SELECT t.skillName AS skill,
       sum(usage_details['input'])  AS input_tokens,
       sum(usage_details['output']) AS output_tokens,
       sum(usage_details['total'])  AS total_tokens,
       avg(usage_details['input'])  AS avg_input_tokens
FROM default.events_core ARRAY JOIN skills_resource_loaded AS t
WHERE start_time >= now() - toIntervalHour(72:UInt32)
GROUP BY t.skillName ORDER BY input_tokens DESC LIMIT 100:UInt32
```
Columns: `usage_details` (map; keys verified: `input`, `output`, `total`). Refinement:
token usage mostly sits on `GENERATION` spans — for "tokens the skill added to the
prompt," sum `usage_details['input']` over the trace where the skill loaded (join on
`trace_id`), not just the loading span. **Used for:** skills that fill context.

### 7. Latency — wall time, median and 90th percentile
`metrics.build_skill_latency_query(cfg, since_hours=72)`

```sql
SELECT t.skillName AS skill, count(*) AS spans,
       quantile(0.5)(dateDiff('millisecond', start_time, end_time)) AS median_ms,
       quantile(0.9)(dateDiff('millisecond', start_time, end_time)) AS p90_ms,
       avg(dateDiff('millisecond', start_time, end_time))            AS avg_ms
FROM default.events_core ARRAY JOIN skills_resource_loaded AS t
WHERE start_time >= now() - toIntervalHour(72:UInt32) AND end_time IS NOT NULL
GROUP BY t.skillName ORDER BY p90_ms DESC LIMIT 100:UInt32
```
Columns: `start_time`, `end_time` (wall time = `dateDiff('millisecond', …)`). **Used for:** slow skills.

### 8. Errors — tool failures after the skill was invoked
`metrics.build_skill_errors_query(cfg, since_hours=72)`

```sql
SELECT t.skillName AS skill, count(*) AS error_spans,
       count(DISTINCT trace_id) AS traces_with_errors
FROM default.events_core ARRAY JOIN skills_resource_loaded AS t
WHERE start_time >= now() - toIntervalHour(72:UInt32) AND level = 'ERROR'
GROUP BY t.skillName ORDER BY error_spans DESC LIMIT 100:UInt32
```
Columns: `level` (`DEFAULT`/`WARNING`/`ERROR`), `status_message`. For failures
*specifically after* the skill span, add `start_time >= <skill span start>` within the
trace (order by `start_time`). **Used for:** papercut triage.

### 9. Tools and models — tools the skill calls, models that run it
`metrics.build_skill_tools_query(cfg, since_hours=72)` and
`metrics.build_skill_models_query(cfg, since_hours=72)`

```sql
-- models (self-join: models live on generation spans within the skill's trace)
SELECT b.skill AS skill, g.provided_model_name AS model,
       count(DISTINCT b.trace_id) AS invocations
FROM (SELECT trace_id, t.skillName AS skill
      FROM default.events_core ARRAY JOIN skills_resource_loaded AS t
      WHERE start_time >= now() - toIntervalHour(72:UInt32)) AS b
INNER JOIN default.events_core AS g ON g.trace_id = b.trace_id
WHERE g.provided_model_name != ''
GROUP BY b.skill, g.provided_model_name ORDER BY skill, model LIMIT 100:UInt32
```
```sql
-- tools
SELECT b.skill AS skill, groupArrayDistinct(tn) AS tools, uniqExact(tn) AS distinct_tools
FROM (SELECT trace_id, t.skillName AS skill
      FROM default.events_core ARRAY JOIN skills_resource_loaded AS t
      WHERE start_time >= now() - toIntervalHour(72:UInt32)) AS b
INNER JOIN default.events_core AS g ON g.trace_id = b.trace_id
ARRAY JOIN g.tool_call_names AS tn
GROUP BY b.skill ORDER BY distinct_tools DESC LIMIT 100:UInt32
```
Columns: `provided_model_name` (model), `tool_call_names` (tools). The self-join on
`trace_id` is why these capture the models/tools on the *child* generation spans, not just
the loading span. **Used for:** dependencies.

### 10. Versions — plugin versions seen at run time
`metrics.build_skill_versions_query(cfg, since_hours=72)`

```sql
SELECT t.skillName AS skill, t.skillVersion AS skill_version, release,
       count(DISTINCT trace_id) AS invocations
FROM default.events_core ARRAY JOIN skills_resource_loaded AS t
WHERE start_time >= now() - toIntervalHour(72:UInt32)
GROUP BY t.skillName, t.skillVersion, release
ORDER BY skill, skill_version DESC LIMIT 100:UInt32
```
Columns: `t.skillVersion` (the version of the loaded skill, from the loaded-skill tuple),
`release`/`version` (the app release). **Used for:** how fast a fix arrives — compare the
first-seen day of a new `skill_version` against when the bug reports started.

### 11. Agent — invocations by agent
`metrics.build_agent_usage_query(cfg, since_hours=72)`

```sql
SELECT t.skillName AS skill, trace_name AS agent,
       count(DISTINCT trace_id) AS invocations
FROM default.events_core ARRAY JOIN skills_resource_loaded AS t
WHERE start_time >= now() - toIntervalHour(72:UInt32) AND trace_name != ''
GROUP BY t.skillName, trace_name ORDER BY skill, invocations DESC LIMIT 100:UInt32
```
Columns: `trace_name` (in Dify, the app/agent name of the trace). If your agent identity
lives in `metadata` instead, use that column in `GROUP BY`. **Used for:** comparing agents.

### 12. Installs — plugin add and remove commands
**Not in the telemetry model.** Langfuse observes *runtime* spans; there is no span for a
package being installed or removed. Two ways to approximate:

- **First-seen-of-a-version:** `min(toStartOfDay(start_time))` per `(skillName, skillVersion)`
  in `events_core` — a new version first appearing ≈ a deploy/rollout event.
- **Publish-marker trace:** emit a synthetic Langfuse trace when the registry publishes a
  version (the `dify_skill_loop` publish leg already knows the version), then count those.

**Used for:** installs against use (are skills being adopted after they ship?).

## Notes

- Every builder returns `(sql, params)` with typed placeholders — pass the `params` dict
  through to `CHClient._query` (never f-string user values).
- `input`/`output` columns hold a ≤200-char preview (full content is in S3 at
  `blob_storage_file_path`); none of the 12 measures need full content, only the
  token/cost/latency/level metadata, which is stored in full.
- The `scores` table can layer human quality onto any of these (e.g. `value` of a
  `reviewed` score per `session_id`) if you want a quality-adjusted view.
