# Spec: Langfuse Skill Registry + Dify 侧 Skill 加载（dify_skill_loop 扩展）

> 本 spec 是 `dify_skill_loop` 桥接包的**扩展**：把 **Langfuse 升级为唯一的 skill 注册中心**（SkillOpt 学到的 `SKILL.md` 作为「版本 + 标签」发布进去），并让 **Dify Agent 在运行时从 Langfuse 搜索 + 加载 skill 来执行**。
> 本 spec **不修改**已实现的桥接**读取腿**（ClickHouse 读 `events_core`/`scores`），也**不删除** `--registry dify`（zip 导入 Dify）这条已发布的发布路径——它新增两条能力：**(A) 发布腿改走 Langfuse**，**(B) Dify 侧无代码 API tool + 可选 dispatcher skill**。
> 单一事实源：`dify_skill_loop/SPEC.md`（桥接规范）；本 spec 只覆盖增量部分，二者冲突时以本文 + 下文 Boundaries 为准。

---

## 0. 已确认的决策（ASSUMPTIONS — 已与你确认，2026-12-01）

1. **范围 = 完整闭环**：SkillOpt 学 skill → 发布进 Langfuse（版本/标签）→ Dify agent 运行时搜索/加载 → 执行 → trace 回流。
2. **代码位置 = 扩展 `dify_skill_loop`**（不新建顶层包）。
3. **Dify 侧取数 = 无代码 Dify Custom API Tool**（粘贴一段 OpenAPI，直接打 Langfuse `/api/public/skills`，**无服务端代码**）+ **可选 dispatcher skill**（SKILL.md，教 agent 何时/如何调用该 tool）。
4. **发布权限 = staging 自动、production 人工**：自动化只把新 skill 版本标到 `staging`；`production` 标签**由人**移动（沿用既有「永不自动发布」原则）。
5. **搜索 = Langfuse 原生关键词检索**（skill 名 + 最新版本 description，大小写不敏感）+ `tag` 过滤；**非**语义/向量（MVP 可接受；语义检索列为 Open Question #5）。
6. **环境**：自建 **Langfuse v4.88.0**（≥4.73.0 才支持 skill 管理）、**Dify v1.20.0**；Dify→Langfuse 网络**已通**（squid 代理 `SSRF_PROXY_ALLOW_PRIVATE_DOMAINS=langfuse-web` + 共享 `langfuse-selfhost_default` docker 网络；Dify 的 OTel trace 已在往 Langfuse 流）。
7. **密钥**（Langfuse `pk`/`sk`）只走 Dify tool 配置 / env，**绝不**进仓库、SKILL.md 或镜像。
8. **单一事实源**：skill 内容以 **Langfuse** 为准；Dify 本地 500 个的 skill 库**被旁路**（Dify 降级为纯消费方/运行宿主）。

---

## 1. Objective（目标）

为**运营 Dify Agent 的团队**搭一条**可重复、可审计、可回滚**的闭环，让 SkillOpt 学到的 skill 不再靠手工 zip 导入 + UI publish，而是**版本化地发布进 Langfuse**，并让 Dify agent 在运行时**按需搜索 + 加载**最相关的 skill 来执行：

- **A. 发布腿（SkillOpt → Langfuse）**：把 adopt 后的 `SKILL.md` 作为 Langfuse 的一个 skill **新版本**发布，并自动标 `staging`；内容未变则幂等跳过（不重复建版本）。
- **B. 消费腿（Dify agent ← Langfuse）**：给 Dify agent 一个**无代码 API tool `langfuse_skills`**（`search` + `get`），agent 据此在运行时搜索候选、按 `label`（默认 `production`）取回 `SKILL.md` 内容并执行。
- **C. 回流**：Dify agent 运行产生的 trace（含用了哪一版 skill）经 OTel 落回 Langfuse，喂给下一次 SkillOpt 迭代——闭环闭合。

**成功画像**：① 一条命令把 adopt 后的 skill 发布进 Langfuse 并标 `staging`（内容不变则幂等跳过）；② 一段可粘贴的 OpenAPI 让 Dify agent 能 `search`→`get` 取回 `SKILL.md`；③ `production` 标签只由人移动；④ 全链路密钥零泄漏、`skillopt/` 与 `skillopt_sleep/` 零 diff。

---

## 2. Tech Stack

- **语言/运行时**：Python 3.10+（发布腿）；Dify 侧**无代码**（OpenAPI YAML + 可选 SKILL.md）。
- **发布腿（repo 侧，新增 `dify_skill_loop/registry.py`）**：
  - **用 `langfuse` Python SDK**（用户指定 @27@；官方，含 `api.skills.create_version`/`set_labels`/`get`），`pk`/`sk` 认证，打 Langfuse 公共 API（`/api/public/skills`）。作为**可选** extra 注册、**惰性 import**（缺包 `RuntimeError` 提示 `pip install skillopt[langfuse]`），不污染核心安装（与 `[dify]` 同款模式）。
- **消费腿（Dify 侧，无代码）**：
  - 一个 **Dify Custom API Tool** = 一段 **OpenAPI 3.0** 文档，base URL 指向 `http://langfuse-web`，两个 operation（`search`、`get`），认证 `Authorization: Basic base64(pk:sk)` 写在 tool 配置里。
  - 一个 **dispatcher skill**（`SKILL.md`，可选但推荐），教 agent 在需要时调用该 tool。
- **Langfuse API（已逐条核对 OpenAPI，v4.88.0 自建）**：
  - `GET /api/public/skills`（`search`/`tag`/`name`/`page`/`limit`/`fromUpdatedAt`/`toUpdatedAt`）→ `SkillMeta[]`
  - `GET /api/public/skills/{name}?label=…&includeContent=true`（`label` 缺省 `production`，缺标签 404、不静默回落）
  - `POST /api/public/skills`（`files[]` = `{path, content}` 或 `{path, sha256Hash}`；`commitMessage`）
  - `PATCH /api/public/skills/{name}/versions/{version}`（**移动标签**，原子）
  - `PATCH /api/public/skills/{name}`（替换共享 `tags`）
- **标签语义**：`staging`（自动，发布腿产出）、`production`（**人工**移动）、`latest`（Langfuse 自动管理，不用手管）。
- **复用（只读，不改）**：`skillopt_sleep.types`/`tasks_file`/`judges`；`skillopt_sleep` 的 `redact_secrets`（发布前脱敏）；既有 `configs/dify/dify.yaml`。

---

## 3. Commands

```bash
# A. 发布腿：把 adopt 后的 skill 发布进 Langfuse（默认只标 staging，永不 production）
python -m dify_skill_loop.deploy \
    --registry langfuse \
    --config configs/dify/langfuse.yaml \
    --skill-md <path-to-adopted-SKILL.md> \
    --name refund-requests \
    --description "Handles refund requests: look up order, refund within 30 days." \
    --label staging            # 默认 staging

# 仅校验（不联网，校验 SKILL.md + name/description 结构；用 fixture）
python -m dify_skill_loop.deploy --registry langfuse --dry-run --skill-md <path> --name <n>

# 既有 zip 路径（保留为默认，不破坏）
python -m dify_skill_loop.deploy --registry dify --skill-md <path> --name <n> --out <out.zip>

# B. 消费腿：把 langfuse_skills 作为 Dify Custom API Tool 导入（人工，无代码）
#    → 打开 Dify → 工具 → 自定义 API 工具 → 粘贴 langfuse_skills.openapi.yaml →
#      base URL 填 http://langfuse-web，Basic 认证填 pk/sk → 保存到当前工作区

# C. 人工晋升：把 staging 版本移到 production（必须人工，CLI/UI 二选一）
#    CLI:  langfuse skills push . --label production        （或 UI：Skills → 版本 → 标签）
#    API:  PATCH /api/public/skills/<name>/versions/<v>  {"labels":["production"]}

# 手工核对（等效于 tool 内部调用，便于排障）
curl -s -u "$PK:$SK" 'http://langfuse-web/api/public/skills?search=refund'
curl -s -u "$PK:$SK" 'http://langfuse-web/api/public/skills/refund-requests?label=production&includeContent=true'

# 测试 / 质量门
python -m pytest tests/ -q -k dify_skill_loop_langfuse        # 单元（无网络/无 provider）
python -m pytest tests/ -m e2e -k dify_skill_loop_langfuse    # e2e：真实/自建 Langfuse（需 env）
ruff check dify_skill_loop tests
ruff format --check dify_skill_loop tests
```

---

## 4. Project Structure

```
dify_skill_loop/
├── registry.py            # NEW: RegistryClient 协议 + LangfuseClient(stdlib HTTP) + FixtureRegistry；
│                          #       publish 幂等（按 SKILL.md 内容 sha256）
├── deploy.py              # EXTEND: 新增 --registry {dify|langfuse}（dify=默认，保留）；langfuse 分支调 registry.py
├── config.py              # EXTEND: 追加 LangfuseRegistryConfig（base_url / pk_env / sk_env / stage_label / project）
├── langfuse_tool/         # NEW: 无代码 Dify Custom API Tool 资产
│   ├── langfuse_skills.openapi.yaml   # OpenAPI 3.0：search + get 两个 operation
│   └── README.md                          # 如何在 Dify 导入、配 base URL + Basic 认证、挂到 Agent 节点
├── dispatcher_skill/      # NEW（可选）：dispatcher skill
│   └── SKILL.md                   # 教 agent 何时/如何 search→get→遵循返回的 SKILL.md
└── fixtures/              # EXTEND: 加 Langfuse API 响应样例（search/get 的 fixture，测试用，脱敏/合成）

configs/dify/
└── langfuse.yaml          # NEW: 注册中心配置（base_url=http://langfuse-web、认证走 env 名、stage_label=staging）

tests/                     # FLAT 布局（test_*.py 在根，各自内联 helper）
├── test_dify_skill_loop_langfuse_registry.py    # 单元：search/get/publish 映射、标签、幂等（用 FixtureRegistry）
├── test_dify_skill_loop_langfuse_deploy.py      # 单元：--registry langfuse 请求载荷正确；--dry-run 不联网
└── test_dify_skill_loop_langfuse_e2e.py         # @pytest.mark.e2e：真实/自建 Langfuse 发布+搜索+取回
```

> 说明：发布腿**只**新增 `registry.py` 并给 `deploy.py`/`config.py` 加一个分支；**不**改动桥接读取腿（`clickhouse.py`/`etl.py`/`export.py`）与 `--registry dify` 行为。`langfuse_tool/`、`dispatcher_skill/` 是**资产/文档**（YAML/SKILL.md），不参与 Python 打包。

---

## 5. Code Style

沿用既有约定：`from __future__ import annotations`、frozen dataclass、全量类型标注、**依赖注入**（`client`/`path` 参数，默认真实、测试注入 fixture）、ruff（line-length 120，忽略 E501，仅作用于 dify 文件）、错误用 `ValueError`/`RuntimeError` 带上下文、日志用 `logging`（CLI 出口除外）。

发布客户端用 **`langfuse` SDK**（惰性 import），与桥接 `ClickHouseClient` 一样走「protocol + 真实 + fixture」三件套（`FixtureRegistry` 不 import SDK，单测全离线）；**幂等**：发布前先 `get(name, label='latest')` 取最新版本，若其 `SKILL.md` 内容 sha256 与本次相同则**跳过建版本**（`created=False`）。

```python
# dify_skill_loop/registry.py  (核心接口)
from __future__ import annotations
from dataclasses import dataclass
from typing import Protocol
# langfuse 在 LangfuseClient 内惰性 import（离线单测无需该依赖）

@dataclass(frozen=True)
class PublishResult:
    skill_name: str
    version: str        # 创建/确认到的版本 id
    label: str          # 本次标注（自动腿恒为 "staging"）
    created: bool       # False = 幂等跳过（内容未变）

class RegistryClient(Protocol):
    def get_skill(self, name: str, label: str = "production", *, include_content: bool = True) -> dict: ...
    def search(self, query: str | None = None, tag: str | None = None, limit: int = 20) -> list[dict]: ...
    def publish(self, name: str, content: str, description: str | None,
                label: str, tags: tuple[str, ...] = ()) -> PublishResult: ...

class LangfuseClient:
    """基于 langfuse SDK 的 /api/public/skills 薄客户端（惰性 import，pk/sk 认证）。"""
    def __init__(self, base_url: str, pk: str, sk: str) -> None:
        from langfuse import Langfuse        # 惰性 import：缺包 → RuntimeError(pip install skillopt[langfuse])
        self._lf = Langfuse(host=base_url, public_key=pk, secret_key=sk)
        self._skills = self._lf.api.skills   # create_version / set_labels / get / list

    def search(self, query=None, tag=None, limit=20) -> list[dict]:
        metas = list(self._skills.list(tag=tag, limit=limit))
        return [m for m in metas if query is None or query in (m.name, m.description or "")]

    # get_skill → self._skills.get(name, label=..., include_content=True)
    # publish   → 幂等检查(get latest 比 sha256) → create_version(name, files=[{path:"SKILL.md",content}]) → set_labels(name, version, ["staging"])
```

```python
# dify_skill_loop/deploy.py  (分派；dify 仍为默认)
if args.registry == "dify":
    make_zip(skill_md, name, description, out)        # 既有路径，不动
elif args.registry == "langfuse":
    cfg = load_config(args.config).registry           # LangfuseRegistryConfig
    reg = LangfuseClient(cfg.base_url, os.environ[cfg.pk_env], os.environ[cfg.sk_env])
    res = reg.publish(name, read(skill_md), description, label=args.label or cfg.stage_label, tags=tuple(cfg.tags))
    log.info("published %s -> version %s label %s created=%s", res.skill_name, res.version, res.label, res.created)
```

> 消费腿资产（`langfuse_skills.openapi.yaml`）示例骨架：`servers: [{url: http://langfuse-web}]`；`security: [{basicAuth: []}]`；`paths:` 下两个 operation——`GET /api/public/skills`（query：`search`、`tag`、`limit`，operationId `langfuse_skills_search`）、`GET /api/public/skills/{skillName}`（path `skillName`；query `label`（默认 production）、`includeContent`（默认 true），operationId `langfuse_skills_get`）。Dify 把每个 operation 暴露为 agent 可调用的函数，参数即函数入参。

---

## 6. Testing Strategy

- **框架**：`pytest`（FLAT 布局，`test_dify_skill_loop_langfuse_*.py`，前缀过滤本增量）。
- **单元（无网络、无 provider，用 `FixtureRegistry`）**：
  - `registry`：`search` 正确拼 `search`/`tag`/`limit` 并解析 `data`；`get_skill` 默认 `label=production`、`includeContent` 生效；`publish` 的**幂等**（latest 内容 hash 相同 → `created=False` 且不发 POST）；非法 `label`（如把 `production` 传进自动腿）在自动腿被拒绝。
  - `deploy`：`--registry langfuse --dry-run` 产出正确的请求载荷（path/body）而**不联网**；`--registry dify` 行为不回归（既有 133 用例保持绿）。
  - `config`：`LangfuseRegistryConfig` 加载（base_url、`pk_env`/`sk_env` 仅存 env 名、`stage_label` 默认 `staging`、`stage_label=="production"` 直接报错）。
  - 结构：`langfuse_skills.openapi.yaml` 通过 OpenAPI 3.0 结构校验（两个 operation、参数齐备、`security` 存在）。
- **e2e（`@pytest.mark.e2e`，需 `LANGFUSE_HOST`/`LANGFUSE_PK`/`LANGFUSE_SK` env，否则 skip）**：对真实/自建 Langfuse 发布一个 fixture SKILL.md → 断言版本存在且 `staging` 标签已设 → `search` 能命中 → `get(label=staging)` 取回内容；**断言 automation 从未移动 `production` 标签**。
- **覆盖率**：新增 `registry.py`/`deploy.py`(langfuse 分支)/`config.py` 新增部分 ≥ 85%；幂等与标签逻辑 100%。
- **Dify 侧（人工门，非自动化）**：`langfuse_skills` OpenAPI 在 Dify（v1.20.0）导入成功；挂到目标 Agent 节点后，给一个任务 → agent 调 `search`→`get` → 取回 `SKILL.md` 并执行（**人工验证一次**）；dispatcher skill（若启用）能正确触发。
- **零回归**：`skillopt/` 与 `skillopt_sleep/` 无 diff；既有 `dify_skill_loop` 读取腿 + `--registry dify` 测试保持绿。

---

## 7. Boundaries

**Always do（永远做）:**
- `skillopt/` 与 `skillopt_sleep/` **零 diff**；不改动桥接读取腿（`clickhouse.py`/`etl.py`/`export.py`）。
- 发布腿**默认只标 `staging`**；`--label production` 在自动腿被拒绝（`production` 仅人工）。
- 发布**幂等**（按 `SKILL.md` 内容 sha256；内容未变不建版本）。
- 发布前**默认开启**脱敏（复用 `skillopt_sleep` 的 `redact_secrets`）。
- 密钥（`pk`/`sk`）**只经 env**（config 里存 env 名），**绝不**进仓库 / SKILL.md / 镜像 / Dify tool 的可见产物。
- 保留 `--registry dify`（zip）为**默认**，不破坏既有行为。

**Ask first（先问）:**
- 新增依赖（`langfuse` SDK 已获用户 @27@ 批准，不再计入）。
- 改默认 `stage_label`、`base_url`、认证机制、skill 命名/分组规则（见 Open Question #2）。
- 任何 CI / 构建 / `pyproject.toml` 变更。
- **移动 `production` 标签**（永远人工/你确认）。

**Never do（绝不做）:**
- **自动把 skill 移到 `production`**（必须人工）。
- 提交密钥 / 凭据 / 未脱敏 transcript 到仓库。
- 覆盖/破坏现有 `dify_skill_loop/SPEC.md` 与 `--registry dify` 发布路径。
- 为让测试通过而删除/弱化失败用例。
- 让夜间/批量发布失败时**清空或破坏**既有 Langfuse skill 版本/标签（失败仅以非零码退出，不删除）。

---

## 8. Success Criteria（可测的“完成”标准）

1. `python -m dify_skill_loop.deploy --registry langfuse --config ... --skill-md ... --name ... --label staging` 对真实/自建 Langfuse 发布一个**新版本**并设 `staging` 标签；**重复执行**同一内容 → 幂等（无新版本、`created=False`）。
2. `--dry-run` 在**无网络**下产出正确请求载荷（path 与 body 断言通过），不联网。
3. `langfuse_skills.openapi.yaml` 通过 OpenAPI 3.0 结构校验，并在 Dify v1.20.0 **人工导入成功**；挂到 Agent 节点后，agent 能 `search`→`get(label=production)` 取回 `SKILL.md` 并据以执行（**人工验证一次**）。
4. 全自动化路径**从不**移动 `production` 标签（e2e 断言）；`production` 只能由 `PATCH .../versions/{v}`/CLI/UI **人工**移动。
5. `python -m pytest tests/ -q -k dify_skill_loop_langfuse` 全绿；新增代码覆盖率 ≥ 85%；`ruff check`/`ruff format --check` 全绿；`skillopt/` 与 `skillopt_sleep/` 无 diff；既有 `dify_skill_loop` 测试保持绿。
6. 全链路密钥零泄漏：仓库内无 `pk`/`sk`/凭据；脱敏默认开。

---

## 9. Open Questions（需你确认后细化）

1. ~~**发布客户端**~~ **已定（@27@）**：用 `langfuse` SDK（可选 extra，惰性 import），不再用 stdlib urllib。
2. ~~**skill 命名 / 分组**~~ **已定（@29@）**：采用 (a) —— **每个 learn 出的 skill 一个 Langfuse skill（不聚合）**；`name` 由调用方给（kebab-case 校验，取自 SkillOpt skill 标识），`tags` = [任务类别, "skillopt"]。
3. **dispatcher skill**：默认**启用**（推荐，提升 agent 调用 tool 的可靠性）；是否需要？还是要「只装 tool、不装 dispatcher skill」？
4. **搜索范围/可见性**：`search` 是**全项目**关键词检索（Langfuse 按 project 隔离）。当前 project = `skillopt-dify`（专用）即可，无需 app 级过滤；若将来多 app 共用 project，用 `tag` 区分。**默认按 `tag`（任务类别）做主要检索维度 + 关键词辅助**。是否认可？
5. **语义检索**：Langfuse `search` 是**关键词**（非向量）。MVP 接受；若后续需要语义级发现，需另做（embedding 索引或外部检索），**不在本 spec 范围**。是否同意 MVP 用关键词 + `tag`？
6. **回滚**：需要时通过把 `production` 标签移回旧版本实现（零代码）。是否要我在 `registry.py` 里加一个 `rollback(name, to_label)` 的**人工**辅助命令（仍不自动执行）？
