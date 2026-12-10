# 接入新数据库的配置指南

## 1. 修改数据库连接

`config/config.yaml` 中的 `mysql` 字段改为新数据库的连接地址，`mysql_sys` 通常无需修改。

`mysql_readonly`（可选）为新数据库的只读账号，`exe_sql` 的 SELECT/SHOW 查询使用它；建表、改注释、导入等改库功能仍用 `mysql`。仅需 `SELECT`、`SHOW VIEW` 权限（可 show 表和视图）；留空或删除则不再启用只读查询（不会回退到 `mysql`，`exe_sql` 将被禁用）：

```sql
CREATE USER 'readonly'@'%' IDENTIFIED BY '123456';
GRANT SELECT, SHOW VIEW ON <数据库名>.* TO 'readonly'@'%';
FLUSH PRIVILEGES;
```

## 2. 表注释与字段注释

直接在 MySQL 中为表、字段添加 `COMMENT`，系统自动读取，无需额外配置。

## 3. 知识配置项

以下每个配置项均支持通过 **静态 MD 文件** 和/或 **数据库表** 配置，两者内容合并后一起注入提示词（并非二选一）。

> 注：下文列出的 `knowledge_docs/` 下各 MD 文件为**可选的合并来源**，仓库默认不提供（该目录被 `.gitignore` 忽略，仅保留 `.gitkeep`），需自行创建；实际内容默认来自对应的系统库表；当某个 MD 文件存在且有内容时，会与表内容合并后一起注入。

> 注：系统库的知识表 `base_knowledge`、`guide` **仅在 `enable_base_knowledge` 为 true 时由 `main.py` 启动创建**（`db_query_guide`、`brief_info` 不受此开关影响，始终创建）。因此当 `enable_base_knowledge` 为 false 时，依赖这两张表的注入源会因表不存在而静默为空（读取时打印 `[WARNING]`）：`guide`（`type='doc'` → 文档生成的 `DOC`；`type='think'` → `THINK_KNOWLEDGE`；`type='action'` → `ACTION_GUIDE`；`type='observe'` → `OBSERVE_GUIDE`；`type='code'` → `generate_and_execute`）、`base_knowledge`（`explore_base_knowledge`）——该开关虽名为「基础知识库检索」，也会连带关闭上述与之无关的指南类表。手动 `init.sql` 部署受此影响；Docker 部署使用 `docker/docker-init.sysdb.sql`（无条件建表），不受影响。

除直接改库外，系统自带知识管理接口：`/api/sys-knowledge/{base-knowledge|db-query-guide|guide}/…`（`guide` 通过 `type=code|think|doc|action|observe` 区分各类指南）与 `/api/sys-knowledge/brief-info/…`（增删改查，受 `enable_edit` 开关限制；启用鉴权时还要求 **admin** 登录），前端管理页面位于 `/knowledge` 路由下（仅 admin 可见），可直接在页面上维护这些配置。

> 注：五种 Brief（DB_BRIEF / BASE_KNOWLEDGE_BRIEF / MCP_BRIEF / CUSTOM_FUNC_BRIEF，以及硬编码的 Function Brief）全部通过 `BRIEF_INFO` 同时注入 **think 与 action** 两个阶段（`agent/think.py`、`agent/action.py`）；下文各节列出的 `explore_*` act 提示词是**额外**注入位置。其中 BASE_KNOWLEDGE_BRIEF / CUSTOM_FUNC_BRIEF 注入各自 act 提示词时**不带** `Domain Knowledge Brief` / `Custom Function Brief` 标签——这两个标签只存在于 `BRIEF_INFO` 的渲染中（DB_BRIEF / MCP_BRIEF 的值自带 `DataBase Brief:` / `MCP Brief:` 标签，随注入位置始终显示）。另注：`BRIEF_INFO` 中 `BASE_KNOWLEDGE_BRIEF` 受 `enable_base_knowledge`、`MCP_BRIEF` 受 `enable_mcp` 门控（`get_base_knowledge.py::_get_brief_info`）——对应开关为 `false` 时该 Brief 不会进入 `BRIEF_INFO`（默认均为 `true`，故默认五者全部注入）。

### 3.1 DB_BRIEF — 数据库概览

| 来源 | 路径/表 |
|---|---|
| MD 文件 | `agent/tools/base_knowledge/knowledge_docs/db_brief.md` |
| 数据库表 | `brief_info` 中 `attr='db_brief'` 的行 |

- 注入位置：think + action 阶段（经 `BRIEF_INFO`，值自带 `DataBase Brief:` 标签，随注入位置始终显示）+ `explore_schema` act 提示词

### 3.2 BASE_KNOWLEDGE_BRIEF — 基础业务知识摘要

| 来源 | 路径/表 |
|---|---|
| MD 文件 | `agent/tools/base_knowledge/knowledge_docs/base_knowledge_brief.md` |
| 数据库表 | `brief_info` 中 `attr='base_knowledge_brief'` 的行 |

注入位置：think + action 阶段（经 `BRIEF_INFO` 的 `### Domain Knowledge Brief` 区段，该标签只存在于 `BRIEF_INFO` 渲染中）+ `explore_base_knowledge` act 提示词（不带该标签）。**仅摘要**，完整业务知识（`base_knowledge` 表）通过 `explore_base_knowledge` action 按需获取。

### 3.3 DB_QUERY_GUIDE — SQL 查询指南

| 来源 | 路径/表 |
|---|---|
| MD 文件 | `agent/tools/base_knowledge/knowledge_docs/db_query_guide.md` |
| 数据库表 | `db_query_guide` 表（key-value 结构，每条记录一条指南） |

两者合并后以 `SQL Query guide` 标签注入。DB 中的每条记录会附加 `[id=N]` 标记。仅用于 `explore_schema` action。

### 3.4 Function Brief — 函数摘要

| 来源 | 说明 |
|---|---|
| 代码硬编码 | `agent/tools/base_knowledge/get_base_knowledge.py` |

注入位置：think + action 阶段（经 `BRIEF_INFO` 的 `### Function Brief` 区段）。内容为代码中写死的静态摘要（仅 Database 与 Visualization 两大类）。

### 3.5 MCP_BRIEF — MCP 服务器摘要

| 来源 | 路径/表 |
|---|---|
| MD 文件 | `agent/tools/base_knowledge/knowledge_docs/mcp_brief.md` |
| 数据库表 | `brief_info` 中 `attr='mcp_brief'` 的行 |

注入位置：think + action 阶段（经 `BRIEF_INFO`，值自带 `MCP Brief:` 标签，随注入位置始终显示）+ `explore_mcp` act 提示词。

### 3.6 CUSTOM_FUNC_BRIEF — 自定义函数摘要

| 来源 | 路径/表 |
|---|---|
| MD 文件 | `agent/tools/base_knowledge/knowledge_docs/custom_func_brief.md` |
| 数据库表 | `brief_info` 中 `attr='custom_func_brief'` 的行 |

注入位置：think + action 阶段（经 `BRIEF_INFO` 的 `### Custom Function Brief` 区段，该标签只存在于 `BRIEF_INFO` 渲染中）+ `explore_functions` act 提示词（不带该标签）。描述自定义/额外注册的函数能力，与 Function Brief 互补。

### 3.7 BASE — 基础业务知识（完整）

| 来源 | 路径/表 |
|---|---|
| MD 文件 | `agent/tools/base_knowledge/knowledge_docs/base_knowledge.md` |
| 数据库表 | `base_knowledge` 表（key-value 结构） |

**不注入 think / action 提示词**：通过 `explore_base_knowledge` action 按需获取；`generate_and_execute` 与 `generate_document` 阶段均注入 blackboard 中 `explore_base_knowledge` 选中的条目（另注入 `base_knowledge.md` 的 MD 部分，即 `BASE_MD`，不重复注入该表全量）。`BASE_KNOWLEDGE_BRIEF` 为其摘要版本。

### 3.8 guide（type=doc）— 文档知识

| 来源 | 路径/表 |
|---|---|
| MD 文件 | `agent/tools/base_knowledge/knowledge_docs/doc_guide.md` |
| 数据库表 | `guide` 表（`type='doc'` 的行，key-value 结构） |

全量注入 `generate_document` 阶段 prompt（`DOC`）。内容为空时标签不显示。

### 3.9 guide（type=think）— 思考分析策略

| 来源 | 路径/表 |
|---|---|
| MD 文件 | `agent/tools/base_knowledge/knowledge_docs/think_guide.md` |
| 数据库表 | `guide` 表（`type='think'` 的行，key-value 结构） |

全量注入 think 阶段 prompt（`THINK_KNOWLEDGE`）。内容为空时标签不显示。

### 3.10 guide（type=action）— 动作决策指南

| 来源 | 路径/表 |
|---|---|
| MD 文件 | `agent/tools/base_knowledge/knowledge_docs/action_guide.md` |
| 数据库表 | `guide` 表（`type='action'` 的行，key-value 结构） |

全量注入 action 阶段 prompt（`ACTION_GUIDE`）。内容为空时标签不显示。

### 3.11 guide（type=observe）— 结果审查指南

| 来源 | 路径/表 |
|---|---|
| MD 文件 | `agent/tools/base_knowledge/knowledge_docs/observe_guide.md` |
| 数据库表 | `guide` 表（`type='observe'` 的行，key-value 结构） |

全量注入 observe 阶段 prompt（`OBSERVE_GUIDE`）。内容为空时标签不显示。

### 3.12 guide（type=code）— 代码生成指南

| 来源 | 路径/表 |
|---|---|
| MD 文件 | 无 |
| 数据库表 | `guide` 表（`type='code'` 的行，key-value 结构） |

全量注入 `generate_and_execute` 阶段 prompt。内容为空时标签不显示。

## 4. 汇总

| 配置项 | MD 文件 | DB 表 | 使用阶段 | 关系 |
|---|---|---|---|---|
| DB_BRIEF | `db_brief.md` | `brief_info.db_brief` | think + action / explore_schema | 合并，空时不显示标签 |
| BASE_KNOWLEDGE_BRIEF | `base_knowledge_brief.md` | `brief_info.base_knowledge_brief` | think + action / explore_base_knowledge | 合并 |
| MCP_BRIEF | `mcp_brief.md` | `brief_info.mcp_brief` | think + action / explore_mcp | 合并，空时不显示标签 |
| FUNCTION_BRIEF | 代码硬编码 | 无 | think + action | 固定 |
| CUSTOM_FUNC_BRIEF | `custom_func_brief.md` | `brief_info.custom_func_brief` | think + action / explore_functions | 合并 |
| Function Catalog | 代码自动生成 | 无 | explore_functions | 自动 |
| BASE_MD | `base_knowledge.md` | 无（表全量不注入） | generate_and_execute / generate_document | 仅 MD，空时不显示标签 |
| DOC | `doc_guide.md` | `guide`(type=doc) | generate_document | 合并，空时不显示标签 |
| THINK_KNOWLEDGE | `think_guide.md` | `guide`(type=think) | think | 合并，空时不显示标签 |
| ACTION_GUIDE | `action_guide.md` | `guide`(type=action) | action | 合并，空时不显示标签 |
| OBSERVE_GUIDE | `observe_guide.md` | `guide`(type=observe) | observe | 合并，空时不显示标签 |
| CODE_GUIDE | 无 | `guide`(type=code) | generate_and_execute | 仅 DB，空时不显示标签 |
| DB_QUERY_GUIDE | `db_query_guide.md` | `db_query_guide` | explore_schema | 合并，空时不显示标签 |

## 5. 验证

启动后访问 `GET /api/db-overview/` 查看是否正确读取了表和字段注释。注意：该接口受 `enable_edit` 开关限制，配置为 `false` 时返回 `403`；启用鉴权（`enable_auth=true`）时还需 admin 登录（未登录 `401`，非 admin `403`）。