<h1 align="center">PetCare Agent</h1>

<p align="center"><strong>面向宠物家庭的本地优先护理助手</strong></p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&amp;logoColor=white" alt="Python 3.12">
  <img src="https://img.shields.io/badge/FastAPI-ASGI-009688?logo=fastapi&amp;logoColor=white" alt="FastAPI ASGI">
  <img src="https://img.shields.io/badge/LangGraph-1.x-466F64" alt="LangGraph 1.x">
  <img src="https://img.shields.io/badge/MCP_SDK-2.3_to_%3C3-7950A1" alt="MCP SDK 2.3 to below 3">
  <img src="https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&amp;logoColor=white" alt="PostgreSQL 16">
  <a href="https://github.com/ShadowXu1130/Petcare-Agent/actions/workflows/ci.yml"><img src="https://github.com/ShadowXu1130/Petcare-Agent/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
</p>

<p align="center"><a href="README.md">English</a> · <strong>简体中文</strong></p>

<p align="center"><a href="#核心功能">核心功能</a> · <a href="#快速开始">快速开始</a> · <a href="#系统架构">系统架构</a> · <a href="#api-接口">API 接口</a> · <a href="#测试与评估">测试与评估</a></p>

PetCare Agent 将自然语言输入整理为结构化护理记录，可根据家庭记录和导入文档回答问题，并为兽医就诊准备带时间线的摘要。可以在浏览器内导出 PDF，也可以在确认后通过邮件发送摘要或安排后续预约。

项目使用 **FastAPI、LangGraph、MCP 与 PostgreSQL / SQLite**。FastAPI 直接提供浏览器界面，无需单独构建前端。隔离演示使用虚构宠物数据，可在未配置模型密钥时浏览管理面板。

## 核心功能

| 使用场景 | 功能 |
| --- | --- |
| **日常护理记录** | 建立宠物档案，为喂食、用药、症状、体重和预约生成草稿，补齐缺失信息后确认保存。支持筛选记录与导出 CSV。 |
| **围绕宠物提问** | 查询家庭记录、导入文档，或在同一轮同时查询两者。Agent 对有证据支撑的知识结论附上来源，遇到宠物、时间范围或意图不明确时可发起追问。 |
| **就诊准备** | 按宠物和时间范围生成含记录统计的时间线，审阅后导出 PDF。可选用高德地图查询附近诊所，也可在确认后通过 SMTP 和 Google Calendar 执行后续安排。 |
| **定时提醒** | 支持单次、每日和每周提醒。重复提醒按配置的 IANA 时区保持当地时间，配置 VAPID 并运行提醒工作进程后可接收后台 Web Push。 |
| **知识库与记忆** | 导入 PDF、Markdown 或纯文本，查看被隔离的文档。显式保存的家庭偏好支持更新、恢复、设定过期时间和删除，护理记录独立保存。 |

PetCare Agent 用于记录和协调护理事项。诊断、处方和调整治疗方案由兽医负责。

## 快速开始

### 使用 SQLite 本地运行

需要 Python 3.12。在终端运行以下命令。

```bash
git clone https://github.com/ShadowXu1130/Petcare-Agent.git
cd Petcare-Agent
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
test -f .env || cp .env.example .env
python -m uvicorn backend.app.main:app --reload --host 127.0.0.1 --port 8000
```

打开 [Web 界面](http://127.0.0.1:8000/app/) 或 [交互式 API 文档](http://127.0.0.1:8000/docs)。在 Web 界面或 Swagger 的 **Authorize** 中填入 `.env` 里的 `PETCARE_API_KEY`。示例密钥仅用于本地开发。创建护理记录前先登记宠物。使用模型对话时，在 `.env` 中设置 `GEMINI_API_KEY` 并重启服务。默认 SQLite 数据库位于 `data/petcare.db`。

### 运行隔离演示

完成上述虚拟环境和 `.env` 配置后，写入虚构家庭数据并启动演示服务。

```bash
python scripts/seed_demo_data.py
docker compose --profile demo up --build -d pet-care-demo
```

打开 [8001 端口的演示界面](http://127.0.0.1:8001/app/)，查看 Mochi 的护理历史或生成就诊摘要。配置模型后，可以问「结合 Mochi 的护理记录和知识库里的就诊记录，分别说明两边查到了什么？」演示数据独立保存在 `data/demo/petcare.db`。详见 [演示初始化与重置](scripts/README.md#isolated-demo-data)。

### 运行 PostgreSQL 和提醒工作进程

在 `.env` 中设置 `PETCARE_API_KEY` 和 `POSTGRES_PASSWORD`，然后启动服务。

```bash
docker compose up --build -d
```

Compose 先通过 Alembic 初始化 PostgreSQL，再启动 API 和独立提醒工作进程。Web 界面使用 8000 端口，API 绑定本机回环地址，数据库数据保存在 `postgres_data` 卷。详见 [数据库迁移与回滚](backend/migrations/README.md)和[备份与恢复](scripts/README.md)。

| 配置项 | 用途 |
| --- | --- |
| `PETCARE_API_KEY` | 通过 `X-API-Key` 传入的家庭访问凭据，真实值保存在本地 `.env`。 |
| `GEMINI_API_KEY`、`MODEL_BASE_URL`、`MODEL_NAME` | 配置模型对话。默认使用 Google 的 OpenAI 兼容端点，也可通过模型配置选用其他受支持的适配器。 |
| `KNOWLEDGE_RETRIEVER`、`KNOWLEDGE_VECTOR_BACKEND`、`KNOWLEDGE_RERANKER` | 选择检索和重排策略。默认使用 BM25，也可在向量检索不可用时回退到 BM25。可选的向量检索默认使用内存后端，需要配置嵌入模型。 |
| `PETCARE_GOOGLE_CALENDAR_*`、`PETCARE_SMTP_*`、`PETCARE_AMAP_KEY` | 按需启用日历、邮件或诊所搜索。 |
| `PETCARE_VAPID_*`、`PETCARE_REMINDER_WORKER_MODE` | 配置后台推送及内嵌、独立或禁用的提醒运行模式。 |

完整配置见 [环境变量模板](.env.example)。凭据、数据库、备份和个人文档应保存在版本控制之外。

## 系统架构

```mermaid
flowchart TD
    UI["浏览器界面或 API 客户端"] --> API["FastAPI · 家庭身份校验"]
    API --> Supervisor["LangGraph Supervisor"]
    Supervisor --> Household["家庭记录 Agent · 有执行预算的 ReAct"]
    Supervisor --> Knowledge["知识检索 Agent · 有执行预算的 ReAct"]
    Household --> MCP["MCP 工具发现、授权与校验"]
    Knowledge --> MCP
    MCP --> Records["宠物档案与护理记录"]
    MCP --> Retrieval["BM25 与向量检索 · RRF · 可选重排"]
    API --> Approval["草稿 → 确认 → 执行 → 核验"]
    Approval --> Outbox["持久化检查点与 Outbox"]
    Outbox --> Providers["Google Calendar 与 SMTP"]
    Records --> DB["PostgreSQL 或 SQLite"]
    Outbox --> DB
```

- **任务编排**。Supervisor 根据结构化路由结果选择家庭记录、知识库、两者、直接回答或追问。两个专业 Agent 可并行运行或按依赖顺序执行。各自仅接收与任务相关的工具，并受调用次数、轮数和耗时预算约束。
- **检索与证据**。家庭护理记录与导入文档各自检索。文档依次解析、清理、分块和索引。混合检索使用 RRF 融合关键词与向量排序，再按需重排。证据检查支持附上引用，并在材料不足时避免给出缺乏依据的结论。
- **确认与恢复**。护理记录写入和外部发送采用持久化草稿与显式确认。日历和邮件操作绑定获批输入，记录服务商返回结果，并使用租约和幂等控制管理重试。就诊计划可从日历步骤之后恢复，授权过期、撤销或源记录变化均可能停止后续执行。
- **上下文与隐私**。对话历史、工具返回、记忆与生成输出各有预算。上下文压缩可保留结构化任务决策与引用。家庭记忆按家庭隔离，工具权限由独立的授权规则决定，护理历史以数据库记录为准。

详见 [架构与设计决策](docs/architecture/README.md)、[MCP 互操作说明](mcp_server/README.md)和[安全边界](docs/security/README.md)。API Key 身份方案面向本地或受信任环境。面向互联网部署时需要配置身份认证、传输安全和运行环境。

## API 接口

受保护的 `/api/v1` 接口通过 `X-API-Key` 识别家庭。请求字段和响应结构见 [OpenAPI 文档](http://127.0.0.1:8000/docs)。

| 接口 | 用途 |
| --- | --- |
| `GET /health` | 检查服务状态 |
| `GET /api/v1/pets`、`GET /api/v1/care-events` | 查询宠物档案与护理记录 |
| `POST /api/v1/agent/chat`、`POST /api/v1/agent/chat/stream` | 获取 JSON 或 SSE 流式回复 |
| `POST /api/v1/agent/actions`、`POST /api/v1/agent/actions/{conversation_id}/approve` | 创建持久化护理草稿并确认 |
| `GET /api/v1/care-events/visit-summary`、`POST /api/v1/agent/actions/visit-plans` | 生成事实时间线与后续安排草稿 |
| `POST /api/v1/agent/read-tasks`、`POST /api/v1/agent/read-tasks/{task_id}/advance` | 启动或继续持久化的只读任务 |
| `POST /api/v1/knowledge/documents`、`GET /api/v1/knowledge/search` | 导入文档与检索片段 |
| `GET /api/v1/memories`、`POST /api/v1/memories` | 查询或保存显式家庭记忆 |
| `GET /api/v1/mcp/tools`、`POST /api/v1/mcp/tools/call` | 通过 HTTP 发现并调用获准的 MCP 工具 |

启动演示并配置模型后，可以发起流式查询。若修改过演示密钥，请把终端中的 `PETCARE_API_KEY` 设为与 `.env` 相同的值。

```bash
curl --no-buffer http://127.0.0.1:8001/api/v1/agent/chat/stream \
  -H "X-API-Key: ${PETCARE_API_KEY:-local-dev-key-change-me}" \
  -H "Content-Type: application/json" \
  -d '{"message":"Mochi 最近一次喂食记录是什么？"}'
```

## 测试与评估

GitHub Actions 运行 Python 代码风格、Python 与前端测试、离线工程检查、PostgreSQL 验证和 MCP 兼容性测试。MCP 兼容性矩阵覆盖固定的最低 SDK 版本与当前支持的版本范围。

| 评估 | 记录结果 | 适用范围 |
| --- | --- | --- |
| 本地工作流矩阵 | 六类场景 **300/300**，固定验收子集 **60/60** | API 与 MCP 契约、证据回放、确认流程、记忆和受控故障恢复 |
| RAG 检索 | **200 个问题 / 50 份合成文档**。140 个可回答问题的 Recall@3 为 BM25 **100%**、向量 **76.4%**、RRF **99.3%**、RRF 加词法重排 **100%** | 本地合成语料。其余 60 个不可回答问题独立进行证据回放评估 |
| API 并发 | 并发 **1、5、10** 下共 **1,800 次请求**，记录到零错误。P95 分别为 **19.84、128.11、238.34 ms** | 本地 Mac 上的进程内 ASGI、隔离 SQLite、脚本化模型和 MCP 测试替身 |
| 故障恢复 | 日历创建后进程退出，工作进程继续处理已获批计划。日历创建和邮件发送各一次。恢复前撤销批准凭据时，邮件发送次数为零。 | 本地进程退出、持久化状态与模拟外部服务 |

完整的在线模型重复实验以及扩展的架构、ReAct、上下文与 RAG 生成实验受 Gemini HTTP 429 中断。上表记录的是本地测试结果。

```bash
python -m ruff check .
python -m ruff format --check .
python -m pytest -q tests/unit tests/integration
node --test tests/frontend/*.test.cjs
python scripts/check_mcp_contracts.py
python scripts/evaluate_engineering.py
python scripts/evaluate_local_workflow_matrix.py --split holdout
```

详见 [评估指南](evals/README.md)、[数据集与留出集定义](evals/datasets/README.md)和 [API 性能复现说明](docs/agent-api-performance.md)。

## 仓库结构

```text
backend/      FastAPI 路由、Agent 工作流、领域服务、工作进程和迁移
frontend/     浏览器界面、SSE 客户端与就诊摘要 PDF 导出
mcp_server/   Stdio 与 Streamable HTTP 服务、工具契约基线
knowledge/    示例知识素材
evals/        版本化的合成评估场景与验收定义
scripts/      初始化演示、评估、性能测试和维护脚本
tests/        单元、集成、PostgreSQL、MCP 与前端测试
docs/         架构、安全、评估和运维文档
```

提交问题或改动时，请使用虚构测试数据，附上可复现的场景和预期结果。模块说明见 [文档索引](docs/README.md)。

本仓库目前尚未声明许可证。
