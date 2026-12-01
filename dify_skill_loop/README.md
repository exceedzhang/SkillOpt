# dify_skill_loop

Dify ↔ SkillOpt 持续迭代闭环桥接包（`SPEC.md` 的单一实现）。

把 **Dify 生产流量**（经 Langfuse → ClickHouse `default.events_core`）读进来，
聚类成 SkillOpt 的 `TaskRecord`，喂给 `skillopt-sleep` 在 held-out gate 保护下学出/改进
`SKILL.md`，再把学出的 skill 打成 **Dify 可导入的 `.zip`** 供人工导入。

本包**自包含、零核心写入**：对 `skillopt/`、`skillopt_sleep/` 只读复用其类型与
`tasks_file`/`judges` 工具；`deploy` 只产出 zip + 导入说明，**永不自动 publish**。

```
Dify app  ─(OTel/Langfuse)─▶  ClickHouse default.events_core
        │                                   │
        │        python -m dify_skill_loop.export  （ETL + judge + redact + tasks-file）
        │                                   ▼
        │                          skillopt_sleep.tasks.v1（reviewed 门）
        │                                   │
        │          skillopt-sleep dry-run/run --tasks-file ...（held-out gate）
        │                                   ▼
        │                          学出/改进的 SKILL.md（best_skill.md）
        │                                   │
        │        python -m dify_skill_loop.deploy（确定性 .zip）
        │                                   ▼
        └──────  人工在 Dify 技能库导入 + publish（≤20 skills/agent）
```

---

## 1. 安装

```bash
cd <repo-root>
pip install -e ".[dify]"          # 核心 + clickhouse-connect（只 [dify] 依赖它）
# 若只做离线/fixture 流程，不连真实 ClickHouse，则无需 [dify] 也能 import/跑单测。
```

环境变量（连真实 ClickHouse 时需要）：

```bash
export CLICKHOUSE_PASSWORD="$(grep '^CLICKHOUSE_PASSWORD=' ~/langfuse-selfhost/.env | cut -d= -f2)"
```

`configs/dify/dify.yaml` 里 `password: ${CLICKHOUSE_PASSWORD}` 会展开该变量；缺该变量会
明确报错（不会用空密码静默连）。

---

## 2. 离线可复现全流程（fixture，无网络 / 无 provider）

这是 SPEC "可按步骤复现" 的最小闭环。用仓内合成 fixture `dify_skill_loop/fixtures/sample_traces.jsonl`
（镜像 `events_core` 列；3 traces / 2 会话），固定时间基准 `2026-11-29`：

```python
# python - <<'PY'
from datetime import datetime, timezone
from pathlib import Path
from dify_skill_loop.clickhouse import FixtureClient
from dify_skill_loop.config import DifyIntegrationConfig, JudgeOptions
from dify_skill_loop.export import export_tasks
from skillopt_sleep.tasks_file import load_tasks_file

cfg = DifyIntegrationConfig(
    project="skillopt-dify",
    judge=JudgeOptions(kind="rubric", rubric="The answer must directly address the user's request."),
)
client = FixtureClient(
    "dify_skill_loop/fixtures/sample_traces.jsonl", now=datetime(2026, 11, 29, 0, 0, tzinfo=timezone.utc)
)
res = export_tasks(cfg, client, out=Path("/tmp/dify_tasks.json"))
print(res.summary())  # 2 tasks | 3 traces | 2 sessions | split[train=1, val=1] | reviewed=false
tasks, meta = load_tasks_file("/tmp/dify_tasks.json")  # 真实 sleep loader 接受（含 rule-judge 校验）
PY
```

然后跑真实 sleep 闭环（**mock backend**，无网络）：

```bash
skillopt-sleep dry-run --tasks-file /tmp/dify_tasks.json --backend mock --project skillopt-dify
# => [sleep] night 1: 0 sessions -> 2 tasks
#    [sleep] held-out X.XXX -> X.XXX => reject (accepted=False)   # mock no-op 被 gate 正确拒绝
```

---

## 3. 真实数据流程（live ClickHouse）

```bash
# 导出真实 Dify 流量（configs/dify/dify.yaml 默认 project=skillopt-dify）
python -m dify_skill_loop.export \
    --config configs/dify/dify.yaml \
    --out /tmp/dify_tasks.json \
    --lookback-hours 168 --max-tasks 200

# 仅校验已导出文件（不连 ClickHouse；schema + judge 合法性 + 真实 loader 往返）
python -m dify_skill_loop.export --validate-only --in /tmp/dify_tasks.json

# 人工审阅后，允许 real backend（未审阅文件喂 real backend 会被 sleep 拒绝）
python -m dify_skill_loop.export --validate-only --in /tmp/dify_tasks.json   # 先确认
#   审阅 OK 后翻 reviewed=true：
python -c "from dify_skill_loop.tasks_file import mark_reviewed; print(mark_reviewed('/tmp/dify_tasks.json'))"
skillopt-sleep run --tasks-file /tmp/dify_tasks.json --backend <real>
```

`--max-tasks` 是**任务上限**（不是原始 trace 上限）：`export` 按 `max_tasks * 5` 拉取原始 trace，
因为多个会话会聚类成一个任务。

---

## 4. 部署（deploy）：把学出的 skill 打成 Dify zip

`build_skill_zip(skill_md, name, description, out, assets=())` 产出**确定性** zip
（固定成员顺序 / mtime / 压缩；跨进程两次构建 sha256 相同，便于版本 diff）：

```bash
python -m dify_skill_loop.deploy \
    --skill-md <path-to-adopted-SKILL.md> \
    --name diagram-svg \
    --description "生成独立 SVG 架构图" \
    --out /tmp/diagram-svg.zip
```

zip 结构：根 `SKILL.md`（canonical YAML frontmatter `name`+`description` + body）+ 可选 `assets/`。
`name` 必须 kebab-case，`description` 非空，body 非空；>50MB 报错；已有 frontmatter 会被剥离后
重发一份（幂等）。

**Dify 导入（人工，`deploy` 不自动 publish）：**
1. Dify → 技能库 → 导入 → 选该 `.zip`。
2. 核对 name/description，发布版本。
3. 挂到目标 agent（≤20 个/agent），重新 publish 应用。

> 若 Dify 要求 zip 内 `SKILL.md` 位于**顶层同名文件夹**（而非根），给 `build_skill_zip`
> 的每个成员 arcname 加 `<skill-name>/` 前缀即可（一行改动，尚未加——以实际导入为准）。

---

## 4.5 Langfuse skill registry（publish + consume，新增）

`deploy` 新增 `--registry langfuse`：把学出的 skill 作为 **version** 发布到自建 Langfuse
的 skill registry（`POST /api/public/skills` + label），并在 Dify 侧用**无代码 OpenAPI
工具**让 agent 在运行时 search/load 它。`--registry dify`（zip）仍是默认，二者并存。
详见 `SPEC-langfuse-registry.md`。

### 发布（publish leg，staging 自动 / production 人工）
```bash
pip install -e ".[langfuse]"          # 新增可选依赖：langfuse SDK
export LANGFUSE_PK=... LANGFUSE_SK=...     # configs/dify/langfuse.yaml 会展开
python -m dify_skill_loop.deploy --registry langfuse \
    --skill-md <adopted-SKILL.md> --name diagram-svg \
    --description "生成独立 SVG 架构图" \
    --label staging --tags skillopt      # 幂等：SKILL.md 内容不变则不建新版本
python -m dify_skill_loop.deploy --registry langfuse ... --dry-run   # 不联网，只看 payload
```
- **idempotent**：先读 `latest` 的 `SKILL.md` sha256，相同则跳过（`created=False`）。
- **label 策略**：自动化只允许移动 `staging`（`--label production` 直接报错，rc=2）；
  `production` 由人工在 Langfuse UI 点 label 提升，或显式调用
  `LangfuseClient.rollback(name, to_label)` 回滚（**永不自动**）。
- 配置：`configs/dify/langfuse.yaml`（`base_url` 默认 `http://langfuse-web`，pk/sk 走 env）。

### 消费（consume leg，Dify 无代码工具）
1. Dify → Tools → Import OpenAPI，粘贴
   `dify_skill_loop/langfuse_tool/langfuse_skills.openapi.yaml`（生成 `search_skills` / `get_skill`）。
2. Basic auth：username = 公开 key，password = secret key；server 已默认 `http://langfuse-web`
   （Dify 经 squid SSRF 代理可达，放行 `langfuse-web`）。
3. （可选）把 `dify_skill_loop/dispatcher_skill/SKILL.md` 作为 skill 挂到 agent，教会它
   *何时/如何* 调这两个工具（search → get by `production`）。

```
Langfuse（registry, production label）
        ▲  search_skills / get_skill（Dify API 工具, HTTP Basic pk:sk）
   Dify Agent（运行时只读）
        ▼  读 SKILL.md 内容 → 按它执行
```

> 运行时一律读 `label=production`；`staging` 仅人工审阅用。工具**只读**，不写 registry。

- **信任边界（prompt-injection）**：agent 会**遵循**它从 `production` 读到的 `SKILL.md`，
  因此恶意的 production skill 是**指令注入**路径。控制手段是**只有人工能提升到 `production`**
  （publish 只到 `staging`；此工具只读 GET，不能创建/改 label）。把 `production` 提升视为
  对「agent 将要遵循什么」的**审阅门**。详见 `langfuse_tool/README.md`。

---

## 5. 测试

```bash
python -m pytest tests/ -q -k dify_skill_loop          # 单测 + e2e（无网络 / 无 provider）
python -m pytest tests/ -q -k dify_skill_loop -m "not e2e"   # 仅单测
python -m pytest tests/ -m e2e -k dify_skill_loop      # 仅 e2e（真实 skillopt-sleep dry-run, mock backend, 状态隔离到 tmp）
```

- 单测**零网络零 provider**；`FixtureClient` 镜像 `events_core` 列。
- `@pytest.mark.e2e`（见 `pyproject.toml` 注册）：fixture → export → **真实 `skillopt-sleep` dry-run**
  （mock backend，`--claude-home` 隔离状态），断言无错接受 + held-out gate 拒绝 no-op（不回归）。
- ruff：`python -m ruff check dify_skill_loop tests/test_dify_skill_loop_*.py`
  （**不要**对全仓 `tests/` 跑 `ruff format`——存量 115+ 文件未格式化，仅对本包新文件跑）。

---

## 6. 边界与注意（见 `SPEC.md`）

- **只读核心**：不写 `skillopt/`、`skillopt_sleep/` 任何文件。
- **数据保真**：Langfuse v4 的 `events_core.input/output` 只存 **≤200 字符预览**（完整事件在
  S3/MinIO）。ETL 用**容错 JSON 解析**（Open Question #7 选项 B）salvage 出已存文本；要完整长文本
  走选项 C（S3 回填，未实现）。
- **reviewed 门**：导出默认 `reviewed: false`；**只有人工确认**后才 `reviewed: true`，否则
  `skillopt-sleep` 拒绝 real backend 重放。
- **脱敏**：写文件前默认开启密钥脱敏（复用 `skillopt_sleep.staging.redact_secrets` + `extra_patterns`）。
- **judge 优先级**：rule/exact > LLM/rubric（非 rule judge 只给 fail-closed 泛化反馈）> like/dislike
  （outcome 信号）。首期图文生成 agent 无 ground truth，默认 **rubric** judge。
