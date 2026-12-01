# Implementation Plan: Langfuse Skill Registry + Dify 侧 Skill 加载

依据：`SPEC-langfuse-registry.md`（本计划实现该 spec 的 A 发布腿 + B 消费腿 + C 闭环）。

## Overview

在**不破坏**已实现的 `dify_skill_loop` 读取腿（ClickHouse→tasks）与 `--registry dify`（zip）路径的前提下，新增两段能力：

- **A. 发布腿（SkillOpt → Langfuse）**：`deploy --registry langfuse` 把 adopt 后的 `SKILL.md` 作为 Langfuse skill **新版本**发布并自动标 `staging`；内容未变则**幂等跳过**；`production` 标签**永不**由自动化移动。
- **B. 消费腿（Dify agent ← Langfuse）**：一段**无代码** OpenAPI（`langfuse_skills_search` + `langfuse_skills_get`）+ 可选 dispatcher `SKILL.md`，让 Dify agent 运行时搜索/加载 skill。
- **C. 闭环**：Dify agent 运行 trace 经既有 OTel 路径回流 Langfuse（无需本计划新增代码）。

核心约束：零新依赖（stdlib `urllib`）、`skillopt/` 与 `skillopt_sleep/` 零 diff、staging 自动/production 人工、单测离线可跑。

## 关于任务文件位置（重要说明）

`tasks/plan.md` 与 `tasks/todo.md` **已存在**，属于**已基本完成的 DifySkillLoop 桥接**，且仍有 **5 个未勾选**项（Task 13 M2、Task 14、3 个人工门）。本计划是**新的、不同的工作**，因此：

- **未改动** `tasks/plan.md` / `tasks/todo.md`。
- 本计划落 **`tasks/plan-langfuse-registry.md`**，任务清单落 **`tasks/todo-langfuse-registry.md`**。
- 如你希望我改用规范名 `tasks/plan.md`/`tasks/todo.md`，请先确认如何处理旧桥接计划（完成旧计划 / 明确丢弃 / 归档到 `tasks/archive/`）。

## Architecture Decisions

1. **复用确定性 SKILL.md 构造**：langfuse 分支复用 `deploy.py` 的 `_strip_frontmatter`/`_frontmatter_block`/`_validate_name`/`_validate_description`，与 zip 分支产出**同一份** canonical `SKILL.md`——两条发布腿内容一致、可对拍。
2. **使用 `langfuse` SDK（用户指定 @27@）**：`LangfuseClient` 用 `langfuse` Python SDK（`api.skills.create_version` / `set_labels` / `get`），认证 `pk`/`sk`。`langfuse` 作为**可选依赖**注册（新 `[langfuse]` extra 或并入 `[dify]`），**惰性 import**（仿 `clickhouse_connect`：缺包时 `RuntimeError` 提示 `pip install skillopt[langfuse]`）——单测全离线（`FixtureRegistry` 不 import SDK）。沿用 `ClickHouseClient` 的「Protocol + 真实客户端 + Fixture」三件套。
3. **配置独立**：新增 `configs/dify/langfuse.yaml` + `load_registry_config()`；**不**把 `${LANGFUSE_PK}` 塞进 `dify.yaml`——否则 export / deploy-dify 会被迫要求 Langfuse 密钥。
4. **权限边界前置（双保险）**：`LangfuseRegistryConfig.__post_init__` 拒绝 `stage_label == "production"`；`deploy --registry langfuse` 拒绝 `--label production`（退出码 2）；e2e 断言自动化从未移动 `production`。
5. **幂等**：`publish` 先 `GET` 该 skill 最新版本、比较 `SKILL.md` 内容 sha256；相同 → `created=False` 不发 POST；不同/不存在 → `POST /api/public/skills` + `PATCH .../versions/{v}` 标 `staging`。
6. **命名/粒度（Open Q #2 默认 a）**：每个 learn 出的 skill = 一个 Langfuse skill；`name` 由调用方给（kebab-case 校验），`description` 进 frontmatter，`tags = [任务类别, "skillopt"]`。
7. **Dify 侧无服务端代码**：一个 OpenAPI 资产 + 可选 dispatcher SKILL.md；Dify 导入/配认证为**人工门**。

## Dependency Graph

```
Task 1 registry.py (client+fixture) ─┐
Task 2 config.py  (registry config) ─┴─> Task 3 deploy --registry langfuse ─┐
                                                    │                        │
Task 4 langfuse_tool/*.openapi.yaml ──> Dify 人工导入（人力门）              │
Task 5 dispatcher_skill/SKILL.md ────────────────────────────────────────────┤
                                                    └─> Task 6 e2e（真实 Langfuse）
Task 7 rollback helper（依赖 Task 1）          Task 8 文档 + nightly 接入说明（依赖 3/4）
```

- Task 1 与 Task 2 **可并行**（无相互依赖）。
- Task 3 依赖 1+2；Task 6 依赖 3；Task 7 依赖 1；Task 4/5 为独立资产、可并行；Task 8 收尾。

## Task List

### Phase 1: Foundation — 注册中心客户端 + 配置

- Task 1: `registry.py`（RegistryClient 协议 + LangfuseClient + FixtureRegistry + PublishResult + 幂等）
- Task 2: `LangfuseRegistryConfig` + `load_registry_config` + `configs/dify/langfuse.yaml`

### Checkpoint: Foundation
- [ ] `pytest -k dify_skill_loop_langfuse`（registry+config）全绿
- [ ] `ruff check dify_skill_loop` 无错误
- [ ] 离线（无网络、无 provider）

### Phase 2: 发布垂直切片 — CLI

- Task 3: `deploy.py` 加 `--registry langfuse`（+ `--config`/`--label`/`--tags`/`--dry-run`）

### Checkpoint: Publish slice
- [ ] `--registry dify` 既有 deploy 测试零回归
- [ ] `--registry langfuse --dry-run` 不联网、载荷断言通过
- [ ] `--label production` 被拒（退出码 2）

### Phase 3: 消费垂直切片 — Dify 侧无代码资产

- Task 4: `langfuse_tool/langfuse_skills.openapi.yaml`（search + get）+ 结构校验 + README
- Task 5: `dispatcher_skill/SKILL.md`

### Checkpoint: Consume slice
- [ ] OpenAPI 3.0 结构校验通过
- [ ] Dify v1.20.0 人工导入一次成功（人力门）
- [ ] dispatcher SKILL.md 措辞人工审阅通过

### Phase 4: 集成 + 加固

- Task 6: e2e（真实/自建 Langfuse：publish→search→get；断言不自动移 production）
- Task 7: 人工 `rollback()` helper + 测试
- Task 8: 文档 + nightly 接入说明 + SPEC 状态同步

### Checkpoint: Complete
- [ ] 全部验收项满足
- [ ] `skillopt/`、`skillopt_sleep/` 零 diff
- [ ] 密钥零泄漏、脱敏默认开
- [ ] 可交人工复核

---

## Task Definitions

## Task 1: 注册中心客户端 `registry.py`

**Description:** 新增 `dify_skill_loop/registry.py`：`RegistryClient` Protocol（`search`/`get_skill`/`publish`）、真实 `LangfuseClient`（`langfuse` SDK，`pk`/`sk` 认证，惰性 import）、离线 `FixtureRegistry`（内存/JSON 夹具）、`PublishResult(skill_name, version, label, created)`。`publish` 幂等（GET 最新版比 SKILL.md sha256）；错误用 `RegistryError(ValueError)` 带上下文。

**Acceptance criteria:**
- [ ] `search(query, tag, limit)` 正确拼 querystring，解析 `data` 列表
- [ ] `get_skill(name)` 默认 `label="production"`、`includeContent=true`；`label+version` 同传按 Langfuse 规则处理
- [ ] `publish` 内容未变 → `created=False` 不发 POST；变更/不存在 → 建版本 + 标 `staging`
- [ ] 幂等、标签、错误路径单测覆盖（仅 FixtureRegistry，无网络）

**Verification:**
- [ ] `pytest tests/test_dify_skill_loop_langfuse_registry.py -q`
- [ ] `ruff check dify_skill_loop/registry.py`
- [ ] 无网络：单测全程只注入 FixtureRegistry

**Dependencies:** None
**Files likely touched:** `dify_skill_loop/registry.py`, `pyproject.toml`（新 `[langfuse]` extra，含 `langfuse`，用户 @27@ 批准），`tests/test_dify_skill_loop_langfuse_registry.py`
**Estimated scope:** M

## Task 2: 注册中心配置

**Description:** `config.py` 加 `LangfuseRegistryConfig`（`base_url`/`pk`/`sk`/`stage_label`/`tags`）+ `load_registry_config(path)`（复用 `_expand_env` 展开 `${LANGFUSE_PK}` 等）+ 新增 `configs/dify/langfuse.yaml`。`__post_init__` 拒绝 `stage_label == "production"`。

**Acceptance criteria:**
- [ ] 加载 YAML，`${VAR}` 展开；缺失变量抛 `ValueError` 且带变量名
- [ ] `stage_label="production"` → `ValueError`
- [ ] 不污染 `DifyIntegrationConfig` / `dify.yaml`（export 与 deploy-dify 无需 Langfuse 密钥）

**Verification:**
- [ ] `pytest tests/test_dify_skill_loop_langfuse_config.py -q`
- [ ] `ruff check dify_skill_loop/config.py`

**Dependencies:** None（与 Task 1 可并行）
**Files likely touched:** `dify_skill_loop/config.py`, `configs/dify/langfuse.yaml`, `tests/test_dify_skill_loop_langfuse_config.py`
**Estimated scope:** S

## Task 3: deploy CLI 支持 `--registry langfuse`

**Description:** `deploy.add_arguments` 加 `--registry {dify,langfuse}`（默认 `dify`）、`--config`（默认 `configs/dify/langfuse.yaml`）、`--label`（默认取 `config.stage_label`）、`--tags`、`--dry-run`；`--out` 改为仅 dify 必填（`required=False`，在 `run()` 校验）。`run()` 分派：dify=原 `build_skill_zip`；langfuse=`load_registry_config` → `LangfuseClient.publish(name, canonical_skill_md, label, tags)`。`--dry-run` 只构造/断言载荷、不联网。`--label production` 在 langfuse 分支拒绝。

**Acceptance criteria:**
- [ ] `--registry dify` 行为与既有完全一致（既有 deploy 测试全绿）
- [ ] `--registry langfuse --dry-run` 不联网，产出正确请求载荷（断言 method/path/body）
- [ ] `--label production` → 退出码 2 + 明确错误信息
- [ ] langfuse 分支复用 `_frontmatter_block`+`_strip_frontmatter`（与 zip 同一 SKILL.md 内容）
- [ ] `python -m dify_skill_loop deploy ...` 与 `python -m dify_skill_loop.deploy ...` 两入口等价

**Verification:**
- [ ] `pytest tests/test_dify_skill_loop_langfuse_deploy.py tests/test_dify_skill_loop_deploy.py tests/test_dify_skill_loop_cli.py -q`
- [ ] `ruff check dify_skill_loop/deploy.py`

**Dependencies:** Task 1, Task 2
**Files likely touched:** `dify_skill_loop/deploy.py`, `tests/test_dify_skill_loop_langfuse_deploy.py`
**Estimated scope:** M

## Task 4: Dify 无代码 API tool（OpenAPI）

**Description:** 新增 `dify_skill_loop/langfuse_tool/langfuse_skills.openapi.yaml`（OpenAPI 3.0）：`servers:[{url: http://langfuse-web}]`、`security:[{basicAuth:[]}]`、两 operation——`langfuse_skills_search`（`GET /api/public/skills`；query `search`/`tag`/`limit`）与 `langfuse_skills_get`（`GET /api/public/skills/{skillName}`；path `skillName`；query `label`(默认 `production`)/`includeContent`(默认 `true`)）。加 `README.md`：Dify 导入、配 base URL + Basic `pk:sk`、挂到 Agent 节点。

**Acceptance criteria:**
- [ ] YAML 通过 OpenAPI 3.0 结构校验（两 operation、参数齐备、`security` 存在）
- [ ] 参数名/默认值与 Langfuse API 一致
- [ ] README 含可复制粘贴的导入与认证步骤

**Verification:**
- [ ] `pytest tests/test_dify_skill_loop_langfuse_tool.py -q`（结构校验）
- [ ] 人工按 README 在 Dify v1.20.0 导入一次

**Dependencies:** None（纯资产）
**Files likely touched:** `dify_skill_loop/langfuse_tool/langfuse_skills.openapi.yaml`, `dify_skill_loop/langfuse_tool/README.md`, `tests/test_dify_skill_loop_langfuse_tool.py`
**Estimated scope:** S

## Task 5: dispatcher skill（可选但默认启用）

**Description:** 新增 `dify_skill_loop/dispatcher_skill/SKILL.md`：frontmatter `name=langfuse-skill-router` + 非空 `description`；正文教 agent——遇到可能已有专门 skill 的任务时，先 `langfuse_skills_search`，命中后 `langfuse_skills_get(name, "production")`，阅读返回的 SKILL.md 并遵循。

**Acceptance criteria:**
- [ ] frontmatter 合法（name kebab-case、description 非空）
- [ ] 正文明确 `search → get → 遵循` 三步
- [ ] 可经 `deploy --registry langfuse`（或 `_frontmatter_block` 校验）发布

**Verification:**
- [ ] 人工审阅措辞；`_validate_name`/`_validate_description` 通过
- [ ] （可选）对测试 Langfuse 试发布一次

**Dependencies:** None
**Files likely touched:** `dify_skill_loop/dispatcher_skill/SKILL.md`
**Estimated scope:** XS

## Task 6: e2e（真实/自建 Langfuse）

**Description:** `@pytest.mark.e2e` 测试：发布 fixture SKILL.md → 断言版本存在且 `staging` 标签已设 → `search` 命中 → `get(label=staging, includeContent=true)` 取回内容；**断言自动化从未移动 `production` 标签**。需 `LANGFUSE_HOST`/`LANGFUSE_PK`/`LANGFUSE_SK` env，缺失则 `pytest.skip`。

**Acceptance criteria:**
- [ ] 缺 env 时 skip（不红）
- [ ] 有 env 时 publish→search→get 全过
- [ ] `production` 标签在测试前后不变

**Verification:**
- [ ] `pytest tests/ -m e2e -k dify_skill_loop_langfuse`

**Dependencies:** Task 3
**Files likely touched:** `tests/test_dify_skill_loop_langfuse_e2e.py`
**Estimated scope:** S

## Task 7: 人工 rollback helper（Open Q #6 默认加）

**Description:** `registry.py` 加 `rollback(name, to_version)`：把 `production` 标签原子移回指定版本（`PATCH .../versions/{v}` 的 labels）。**仅人工**调用，不被任何自动流程引用。

**Acceptance criteria:**
- [ ] `rollback` 发 PATCH 把 `production` 移到目标版本
- [ ] FixtureRegistry 单测覆盖
- [ ] 代码库内无自动调用点（grep 验证）

**Verification:**
- [ ] `pytest tests/test_dify_skill_loop_langfuse_registry.py -q`
- [ ] `grep -rn "rollback(" dify_skill_loop/` 仅测试/工具入口命中

**Dependencies:** Task 1
**Files likely touched:** `dify_skill_loop/registry.py`, `tests/test_dify_skill_loop_langfuse_registry.py`
**Estimated scope:** S

## Task 8: 文档 + 夜间循环接入说明

**Description:** 更新 `dify_skill_loop/README.md`（加 `deploy --registry langfuse` 用法 + 消费腿导入步骤）；在 `SPEC-langfuse-registry.md` 记录 nightly 接入（`deploy --registry langfuse` 作为 entrypoint 第 ③ 步的**文档示例**，不强行改 `deploy/` 代码）；同步实施状态。

**Acceptance criteria:**
- [ ] README 含 `deploy --registry langfuse` 可复制示例 + 消费腿导入步骤
- [ ] SPEC 实施状态更新
- [ ] nightly 接入以文档形式说明（不新增业务代码）

**Verification:**
- [ ] 人工审阅

**Dependencies:** Task 3, Task 4
**Files likely touched:** `dify_skill_loop/README.md`, `SPEC-langfuse-registry.md`
**Estimated scope:** S

---

## Risks and Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| 自建 Langfuse < 4.73 无 skills API | High | 开工前 `GET /api/public/skills` 探活；spec 记录最低版本 |
| 关键词检索命中率低（description 写得差） | Med | `tags`（任务类别）作主维度 + 规范 description 模板；写入 dispatcher/README |
| 误把 skill 推到 production | High | 双保险：config 拒 `stage_label=production` + CLI 拒 `--label production`；e2e 断言 |
| Dify→Langfuse 不可达（代理/网络） | High | 复用已验证 squid 放行 + 共享 docker 网络；e2e 前 `curl` 探活 |
| 幂等误判（hash 口径不一致） | Med | 用 canonical SKILL.md（与 zip 同构造）算 sha256；单测钉住 |
| 旧 `tasks/plan.md` 仍有未完成项 | Med | 新计划落独立文件名，未改旧文件；等人工确认位置/是否归档 |

## Open Questions（默认已选定，评审时可改）

1. ~~SDK vs urllib~~ **已定（@27@）**：用 `langfuse` Python SDK（可选 extra，惰性 import），不再用 stdlib urllib。
2. ~~粒度/命名~~ **已定（@29@）**：每个 learn 出的 skill = 一个 Langfuse skill（**不聚合**）；name 由调用方给（kebab-case 校验），tags=[任务类别, "skillopt"]。
3. dispatcher skill：**默认启用**。
4. 检索：**默认 `tag`（任务类别）主维度 + 关键词辅助**（project 已隔离）。
5. 语义检索：**MVP 关键词**；向量检索不在本计划范围。
6. rollback：**默认加**人工 `rollback()` helper（仍不自动执行）。

## Parallelization Opportunities

- **可并行**：Task 1 ∥ Task 2 ∥ Task 4 ∥ Task 5（互不依赖）。
- **顺序**：Task 1+2 → Task 3 → Task 6；Task 1 → Task 7；Task 3+4 → Task 8。
- **需协调**：Task 3 与 Task 1 的 `publish` 契约（先定 signature 再并行）。