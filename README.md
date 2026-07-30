# Siebel Parser Service

面向 Siebel 迁移平台的独立结构化解析服务。该服务负责 SIF 基线导入、对象版本管理、异步解析、Workflow 图构建、Schema 候选生成、解析结果治理和统一 Code IR 发布，不承担需求分析、完成度计算或 Java 代码生成。

## 技术基线

- Python 3.12
- `pyproject.toml + uv.lock` 可复现依赖
- FastAPI 内部 API
- PostgreSQL 任务与解析资产存储
- 独立 Worker、数据库租约和失败恢复
- Pytest、Ruff、Mypy、Coverage
- 非 root Docker 运行

## 工程结构

```text
siebel-parser-service/
├── grammars/escript/           # eScript ANTLR grammar 与上游来源说明
├── scripts/                    # grammar 代码生成脚本
├── src/siebel_parser_service/  # 唯一生产代码包
├── tests/unit/                 # 无外部依赖的单元测试
├── tests/integration/          # PostgreSQL 集成测试
├── .run/                       # IDEA API/Worker 运行配置
├── .env.example               # 配置模板
├── pyproject.toml             # 工程、依赖、质量工具权威配置
├── uv.lock                    # 锁定的可复现依赖
├── Makefile                   # 本地与 CI 标准命令
└── Dockerfile                 # API/Worker 共用制品
```

## 进程模型

同一代码制品以两个角色运行：

- `api`：提供内部 HTTP API，接收 Java 后端导入和任务通知请求。
- `worker`：从 PostgreSQL 领取 `PENDING` 任务并执行解析。

API 不执行解析任务。PostgreSQL 是任务事实来源，因此 API 短暂不可用不会丢任务，Worker 可以独立扩容。

`SIEBEL_PARSER_WORKER_ID` 标识具体 Worker 实例，用于租约和并发归属；
`SIEBEL_PARSER_AUDIT_ACTOR_ID` 标识数据库审计账号，用于 `created_by/updated_by`，默认是 `0-SYSTEM`。

## 双层输出

一次对象解析在同一数据库事务中产生两层资产：

1. **专业解析层**：`siebel_script_ast`、`siebel_semantic_operation`、调用图、Workflow 图、Schema 候选和逐项诊断，保留 Siebel 专业细节。
2. **统一追踪层**：`trace_node_identity/version`、`code_element`、`semantic_fact` 和 `siebel_trace_publication`，使用 `contracts/1.0.0` 供需求、设计和代码确定性比较。

任一层持久化失败，当前对象解析事务整体回滚。Python 不写需求级正式追踪边，也不计算完成度。

- `SUCCESS + READY`：发布 `PUBLISHED`，CodeElement 生命周期为 `APPROVED`，可以成为当前版本。
- `PARTIAL_SUCCESS`：发布 `REVIEW_REQUIRED`，CodeElement 仅为 `CANDIDATE`，不改变当前已批准版本。
- `FAILED`：不发布统一 Code IR。

事实比较键固定为：

```text
SHA-256(subject | factType | property | trim(condition) | UPPER(operator))
```

`value` 不进入比较键，由 Java 评估器独立判断一致或冲突。

## 本地初始化

```bash
cd /Users/zhuzhongshi/projects/siebel-migration/siebel-parser-service
cp .env.example .env
# 修改 .env 中的 DB_PASSWORD、DB_PORT 等配置，并保持项目身份与 02_init_data.sql 一致
uv sync --all-extras
```

统一发布所需项目配置：

```dotenv
MIGRATION_PROJECT_ID=PROJECT-DEFAULT
TRACE_NAMESPACE=0-C001/siebel-loyalty-migration
SIEBEL_PARSER_VERSION=0.6.0
```

IDEA 使用 `siebel-parser-service/.venv/bin/python` 作为项目解释器。工程内已提供 `Siebel Parser API` 和 `Siebel Parser Worker` 两个运行配置。

先检查配置和数据库：

```bash
uv run siebel-parser check
```

## 启动

终端一：

```bash
make api
```

终端二：

```bash
make worker
```

健康检查：

```bash
curl http://localhost:8331/internal/v1/health/live
curl http://localhost:8331/internal/v1/ready
```

## 导入 SIF 基线

导入全部 BC：

```bash
uv run siebel-parser import \
  --sif '/Users/zhuzhongshi/Desktop/siebel迁移/bc.sif' \
  --type BC \
  --source-version 'baseline-2026-07-16' \
  --activate
```

导入全部 BS：

```bash
uv run siebel-parser import \
  --sif '/Users/zhuzhongshi/Desktop/siebel迁移/bs.sif' \
  --type BS \
  --source-version 'baseline-2026-07-16' \
  --activate
```

导入全部 Workflow：

```bash
uv run siebel-parser import \
  --sif '/Users/zhuzhongshi/Desktop/siebel迁移/wf.sif' \
  --type WORKFLOW \
  --source-version 'baseline-2026-07-16' \
  --activate
```

可重复使用 `--name` 精确筛选对象。不传 `--type` 时扫描全部支持类型：`BC`、`BS`、`WORKFLOW`、`BO`、`TABLE`、`INTEGRATION_OBJECT`、`APPLET`、`VIEW`、`RUNTIME_EVENT`。
批量导入默认只输出汇总；需要查看每个 identity/revision 时增加 `--verbose`。

## 质量门禁

```bash
make test
make lint
make build
```

数据库集成测试默认跳过，显式启用：

```bash
RUN_DB_INTEGRATION_TESTS=1 uv run pytest -m integration
```

真实 BS SIF 的 grammar 验收不写数据库，可在发布解析器前独立执行：

```bash
uv run siebel-parser validate-grammar \
  --sif '/Users/zhuzhongshi/Desktop/siebel迁移/bs.sif' \
  --workers 8 \
  --fail-under 0.95
```

该命令区分语法恢复与解析器内部异常：低于门槛返回 `1`，出现内部异常返回 `2`。当前基线样本包含 588 个 BS、4237 段脚本，其中 4235 段为 eScript/JavaScript，干净解析率为 `99.9764%`；2 段 SBL 会明确标记为不支持，不伪造 AST。

## 容器运行

API 和 Worker 使用同一镜像：

```bash
docker build -t siebel-parser-service:0.6.0 .
docker run --env-file .env -p 8331:8331 siebel-parser-service:0.6.0 api
docker run --env-file .env siebel-parser-service:0.6.0 worker
```

生产环境应使用只读文件系统、独立 SIF 挂载目录、Secret 注入数据库密码，并至少运行两个不同 `SIEBEL_PARSER_WORKER_ID` 的 Worker 实例。

## 当前解析边界

- Workflow 已生成标准图 JSON 和 Mermaid。
- BC、Table、Integration Object 已生成 Schema/实体候选。
- BS 使用 ANTLR 4.13.2 解析 eScript，保留 SIF 原始源码、方法名和准确行号，并生成 AST、语义操作 IR 与调用关系。
- grammar 基于 `antlr/grammars-v4` 的 JavaScript grammar，并扩展 Siebel typed parameter、typed variable、by-reference parameter 和 `goto`；上游提交与许可证记录在 `grammars/escript/UPSTREAM.md`。
- 语法错误会保留源码和诊断并产出可恢复结果，状态为 `PARTIAL_SUCCESS + REVIEW_REQUIRED`；解析器内部异常按单脚本隔离，不会丢失同一 BS 的其它脚本结果。
- SBL 不是 eScript，首期明确标记为不支持并进入人工审核。
