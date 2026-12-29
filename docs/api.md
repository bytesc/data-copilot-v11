# Data Copilot API 文档

Base URL: `http://<host>:8019`

> **统一请求信封（必填）**：JSON `POST/PUT/PATCH` 必须发送
> `{"meta": {"model": "...", "reasoning_effort": "...", "style": "...", "use_images": true}, "data": {...}}`。
> 下文请求体示例若无特别说明，展示的是 `data` 内容。
> 信封为**必填**：中间件解包 `meta`（用于本次 LLM 调用）与 `data`（作为转发给接口的新请求体）；请求体缺少 `meta`(对象) 或 `data` 字段时返回 `400`（`code` 为 `envelope_required`），不再兼容旧的普通 JSON 主体。
> 唯一例外是 `POST /api/doc-workspace/save/{filename}`：该路由豁免信封解包，裸 `{"content": ...}` 与信封两种格式均接受。
> 模型选项（`model`/`reasoning_effort`/`style`/`use_images`）只能经信封（JSON）或 Multipart 的 `meta` 表单字段传入；后者目前仅 `/upload-txt/` 会读取。`reasoning_effort` / `style` 为空字符串表示 `Default`。
> `use_images` 控制是否随请求上传 blackboard 图片，仅对 `supports_images=true` 的模型生效；未携带时按模型能力取默认值。后端不保存选择，GET/DELETE 不使用信封。
> **用户上传图片**不走 Multipart、也没有独立接口：前端把图片以 base64 放进 `data.conversation_history` 的 user 条目的 `uploaded` 字段（`[{"name": "a.png", "data": "data:image/png;base64,..."}]`）。后端信封中间件会解码保存为 `tmp_imgs/upload_<8位小写字母>.png`，把 `uploaded` 改写为文件名列表，并追加合并进 blackboard 的 `selected_images` 区域。详见 [4. Agent 核心流程](#4-agent-核心流程-sse-流式) 的「用户上传图片」小节。

---

## 目录

- [配置与元数据](#1-配置与元数据)
- [数据库管理](#2-数据库管理)
- [会话与日志](#3-会话与日志)
- [Agent 核心流程 (SSE 流式)](#4-agent-核心流程-sse-流式)
- [图表与工具](#5-图表与工具)
- [文档生成](#6-文档生成)
- [系统知识管理 (CRUD)](#7-系统知识管理-crud)
- [文件上传](#8-文件上传)
- [注释管理](#9-注释管理)
- [通用错误响应](#10-通用错误响应)
- [认证与用户](#11-认证与用户)

---

## 1. 配置与元数据

### GET `/api/config`

返回功能开关配置与模型列表。

**响应** `200`
```json
{
  "enable_mcp": false,
  "enable_base_knowledge": true,
  "enable_web_search": true,
  "enable_fetch_url": true,
  "enable_target_knowledge": false,
  "enable_edit": true,
  "enable_auth": true,
  "allow_guest": true,
  "email_verification": { "enabled": false, "code_ttl_seconds": 600 },
  "role": "admin",
  "is_admin": true,
  "username": "admin",
  "max_steps": 99,
  "models": [
    {
      "id": "deepseek-v4.1-flash",
      "name": "DeepSeek V4.1 Flash",
      "model": "deepseek-v4.1-flash",
      "reasoning_effort_options": ["none", "low", "high", "max"],
      "reasoning_effort_selected": "none",
      "style_options": ["Formal", "Casual", "Technical"],
      "style_selected": "",
      "supports_images": true
    },
    {
      "id": "deepseek-v4-flash",
      "name": "DeepSeek V4 Flash",
      "model": "deepseek-v4-flash",
      "reasoning_effort_options": ["none", "low", "high", "max"],
      "reasoning_effort_selected": "",
      "style_options": ["Formal", "Casual", "Technical"],
      "style_selected": "",
      "supports_images": false
    }
  ],
  "current_model": "deepseek-v4.1-flash",
  "current_reasoning_effort": "none",
  "current_style": ""
}
```

> **`models`** 按 `config/config.yaml` 的 `llm_models` 全量返回（上例仅列出前两个；实际还包含 `glm-5.3-flash`、`glm-5.3-flashx`，以及经 token_proxy 的 `deepseek-v4.1-flash-p`）；默认（第一个）模型为 `deepseek-v4.1-flash`。

> **`enable_edit`**: 设为 `false` 时，数据管理（`/api/db-overview/`、删表、数据/注释导出、注释编辑、上传）与系统知识管理（`/api/sys-knowledge/*`）等接口全部返回 `403`；前端同时隐藏 Data、Knowledge 页面并拦截其路由。
> **启用鉴权后为"有效值"**：`enable_edit = 配置开关 && 调用者是 admin`。匿名/普通用户看到 `false`，用于前端一致地隐藏编辑入口。

> **`enable_auth` / `allow_guest` / `role` / `is_admin` / `username`**（鉴权相关，新增）：`enable_auth` 为部署总开关；`allow_guest` 为是否允许游客（`false` 时 chat/查询接口也强制登录，见 [11. 认证与用户](#11-认证与用户)）；`role` 为 `admin`/`user`/`anonymous`（鉴权开启但无有效 token 时为 `anonymous`）；`enable_auth=false` 时 `role` 恒为 `guest`、`enable_edit` 回退为配置值（原行为）；`is_admin` 为布尔；`username` 为当前用户名（匿名/guest 时空串）。后端据请求的 `Authorization: Bearer <access_token>` 判断。

> **`max_steps`**: 前端 Agent 循环的步数上限（取自 `config/config.yaml` 的 `max_steps`，`0` 表示不限制）。前端据此在步数超限时暂停该轮（等同 Interrupt），配置注释见 `config/config.yaml`。

> **`email_verification`**（鉴权相关，新增）：注册是否需邮箱验证码，供前端决定是否渲染验证码输入。后端从 authserver `GET /auth/email/status` 取值（60s 缓存），authserver 不可达或未配置该功能时**按关闭**回退。字段：`enabled`（布尔）、`code_ttl_seconds`（验证码有效期秒，前端做提示用）。启用流程见 [11. 认证与用户](#11-认证与用户)。

> GET 请求没有 `meta`，因此 `current_*` 返回默认值（第一个模型、Depth 第一个值、Style `Default`）。前端用 localStorage 的 `data-copilot-llm-config` 缓存模型配置列表和选择；启动时从后端获取并校验，不一致或选择失效时回退默认值。

> **`models`**: 配置的模型列表及 Depth/Style 可选值，前端据此渲染下拉框；对应配置缺失时下拉禁用。出于安全考虑，响应**不包含**模型上游 `url` 字段（内部地址不外泄），前端只需 `id`/`name`/`model`/`*_options`/`supports_images`。
> **`supports_images`**: 模型是否支持图片多模态输入。前端据此渲染 Images 开关：支持时默认开启，不支持时关闭并置灰；实际提交还受请求 `meta.use_images` 控制。

### GET `/api/models/`

返回配置的模型列表与默认选择。

**响应** `200` — 结构同 `/api/config` 中的 `models`、`current_model`、`current_reasoning_effort`、`current_style`。

模型/Depth/Style 选择完全由前端本地保存与校验（localStorage `data-copilot-llm-config`），后端仅提供只读的 `GET /api/config` 与 `GET /api/models/`，不存在对应的 POST 选择端点。

### GET `/api/tools/functions`

列出所有内置 Python 函数（排除自定义函数 `CUSTOM_FUNC_NAMES`；供 Agent 调用）。

**响应** `200`
```json
[
  {
    "name": "exe_sql",
    "description": "exe_sql(sql: str) -> pd.DataFrame:\nExecute the sql query string. Must be used in case of data query with sql database.\nReturns the query results in pandas DataFrame.",
    "doc": "exe_sql(sql: str) -> pd.DataFrame:\n..."
  }
]
```

> `description` 由函数 docstring 的第 2–4 行拼接（`agent/tools/get_function_info.py` 的 `FUNCTION_DESCRIPTION`），`doc` 为完整 docstring；两者均取自代码，因此多为英文文本（上面的中文仅为示意，实际返回以 docstring 为准）。

### GET `/api/tools/custom-functions`

列出用户注册的自定义 Python 函数。

**响应** `200` — 同上格式。

### GET `/api/tools/mcp`

列出所有配置的 MCP 服务器及其工具（超时 35s）。

**响应** `200`
```json
[
  {
    "server_name": "calculator",
    "server_description": "",
    "url": "http://localhost:8101/sse",
    "tools": [
      { "name": "add", "description": "Add two numbers", "parameters": ["a","b"] }
    ],
    "error": null
  }
]
```

---

## 2. 数据库管理

> 以下接口受 `enable_edit` 控制。设为 `false` 时返回 `403`（`{ "detail": "Editing is disabled by configuration" }`）：
> `GET /api/db-overview/`、`DELETE /api/table/{table_name}`、`GET /api/table/{table_name}/export-data-csv`，以及"注释管理"一节的全部接口（查看、导入、导出、编辑）。
>
> **启用鉴权时**（`enable_auth=true`）这些接口还要求 **admin**：未登录返回 `401`（`code: unauthorized`），非 admin 返回 `403`（`code: forbidden`），在进入处理函数前由中间件拦截。

### GET `/api/db-overview/`

获取所有数据库表的概览（表名、注释、列、前 5 行样例数据）。

**响应** `200`
```json
{
  "tables": [
    {
      "name": "users",
      "comment": "用户表",
      "columns": [{"name": "id", "comment": "主键"}],
      "rows": [{"id": "1", "name": "Alice"}]
    }
  ]
}
```

### GET `/api/table-names/`

获取所有表名列表。

**响应** `200`
```json
{ "tables": ["users", "orders"] }
```

### DELETE `/api/table/{table_name}`

删除指定表。

**参数**: `table_name` (路径)

**响应** `200`
```json
{ "deleted": true, "table": "users" }
```

**错误** `404`: 表不存在。`403`: `enable_edit=false` 或非 admin。`401`: 启用鉴权且未登录。

### GET `/api/table/{table_name}/export-data-csv`

导出表数据为 CSV 文件。

**参数**: `table_name` (路径)

**响应** `200` — `text/csv` 文件下载。

**错误** `404`: 表不存在（`{"detail": "Table '<name>' not found"}`）。`403`: `enable_edit=false` 或非 admin。`401`: 启用鉴权且未登录。

### GET `/tmp_imgs/{filename}`

获取静态文件（图片、CSV 等）。目录固定为项目根目录下的 `tmp_imgs/`。

**参数**: `filename` (路径), `download` (可选查询参数)

**查询参数**:
- `download` — 只要请求携带该参数（无论取值，如 `download=1`、`download=`），即强制浏览器下载（`Content-Disposition: attachment`）；不携带则在线展示

**响应** `200` — 文件内容。

---

## 3. 会话与日志

> 本节接口在启用鉴权时的可见范围**逐条见下**（列表类强制登录；单会话读取允许游客按 `session_id` 访问无主会话）；`enable_auth=false` 时以 guest 身份放行、回退单用户行为（见 [11. 认证与用户](#11-认证与用户)）。

### GET `/api/sessions/?limit=50&include_deleted=false`

列出最近会话。**需登录**：游客返回 `401`。可见范围按角色固定：普通用户只列出**自己的**会话且**不含已删除**（`include_deleted` 对普通用户无效，始终按“自己的、未删除”过滤）；admin 可列出**全部**会话，是否含已软删除由 `include_deleted` 决定——默认 `false` 时 admin 也**不含已删除**，传 `include_deleted=true` 才含软删除（每条会话带 `deleted` 标记，1=已删除，0=未删除）。

**查询参数**: `limit` (int, 默认 50), `include_deleted` (bool, 默认 false)

**响应** `200`
```json
{ "sessions": [{ "session_id": "xxx", "deleted": 0, ... }] }
```

### GET `/api/session/{session_id}/history`

获取会话的完整对话历史。直接返回 `data_access/observe_log.py` 的 `reconstruct_conversation_history(session_id, owner_uid=...)` 结果。按 `session_id` 读取**不要求登录**（与列表类接口不同，见 `utils/auth.py` 的 `require_viewer_or_guest` 与 `main.py` 的 `_can_read_session`）：admin 可读任意会话；登录用户仅能读**自己的**会话（他人 `404`）；游客（`allow_guest=true` 默认，或 `enable_auth=false`）只能读 `uid=NULL` 的游客会话，其余 `404`。`allow_guest=false` 时游客 `401`（`code: login_required`）。

**参数**: `session_id` (路径)

**响应** `200`
```json
{
  "session_id": "xxx",
  "question": "查询上个月销售额",
  "status": "active",
  "created_at": "2026-01-01 10:00:00",
  "updated_at": "2026-01-01 10:05:00",
  "conversation_history": [...]
}
```

**错误** `404`: 会话不存在（`{"error": "Session not found"}`）。

### DELETE `/api/session/{session_id}`

软删除会话（仅置 `deleted=1`，数据保留，可通过下方恢复接口还原）。**需登录**且仅本人（admin 可任意）：非本人返回 `404`；游客 `401`。

**参数**: `session_id` (路径)

**响应** `200`
```json
{ "deleted": true, "session_id": "xxx" }
```

**错误** `404`: 会话不存在（`{"error": "Session not found"}`）。

### POST `/api/session/{session_id}/restore`

恢复（取消软删除）会话，置 `deleted=0`。**需登录**且仅本人（admin 可任意）：非本人返回 `404`；游客 `401`。

**参数**: `session_id` (路径)

**响应** `200`
```json
{ "restored": true, "session_id": "xxx" }
```

**错误** `404`: 会话不存在（`{"error": "Session not found"}`）。

### GET `/api/session/{session_id}/generated-files`

列出会话生成的报告文件（来自 `data_access/report_log.py` 的 `get_generated_files`，每项为对象而非文件名字符串）。访问规则与 `GET /api/session/{session_id}/history` 一致：**不要求登录**；admin 可读全部；登录用户仅能读取**自己的**会话；游客（`allow_guest=true` 默认，或 `enable_auth=false`）只能读取 `uid=NULL` 会话的文件；不满足返回 `404`。`allow_guest=false` 时游客 `401`。

**参数**: `session_id` (路径)

**响应** `200`
```json
{
  "files": [
    {
      "id": 1,
      "title": "销售分析报告",
      "downloadUrlMd": "http://127.0.0.1:8019/tmp_imgs/doc_xxxx.md",
      "downloadUrlDocx": "http://127.0.0.1:8019/tmp_imgs/doc_xxxx.docx",
      "downloadUrlPdf": "http://127.0.0.1:8019/tmp_imgs/doc_xxxx.pdf",
      "createdAt": "2026-01-01T10:05:00"
    }
  ]
}
```

### GET `/api/web-access-logs/`

列出 `web_access_log` 表中的 `web_search` / `fetch_webpage` 调用记录（由 `data_access/web_access_log.py` 的 `list_web_access_logs` 读取，开关 `enable_web_access_log`），按 `created_at` 倒序。**需登录**：游客 `401`；普通用户仅返回自己的记录（按 `uid`），admin 返回全部。

**查询参数**: `limit` (int, 默认 100), `access_type` (string, 可选：`web_search` 或 `fetch_webpage`；空字符串表示不过滤), `session_id` (string, 可选；空字符串表示不过滤)

**响应** `200`
```json
{
  "logs": [
    {
      "id": 1,
      "session_id": "xxx",
      "access_type": "web_search",
      "query": "搜索关键词",
      "urls": "",
      "success": true,
      "error": "",
      "duration_ms": 1234,
      "created_at": "2026-01-01T10:00:00"
    }
  ]
}
```

> 列表**不含**体积较大的 `result` 字段（工具返回的原始 JSON 字符串）；需要完整结果时用下方的详情接口。`web_search` 记录填 `query`（`urls` 为空串），`fetch_webpage` 记录填 `urls`（JSON 数组字符串，`query` 为空串）。全部字段语义见 [`config_and_models.md`](config_and_models.md) 的「web_access_log」表。

### GET `/api/web-access-log/{log_id}`

获取单条 Web 访问记录的完整内容（**含** `result`）。

**参数**: `log_id` (路径, int)

**响应** `200`
```json
{
  "log": {
    "id": 1,
    "session_id": "xxx",
    "access_type": "web_search",
    "query": "搜索关键词",
    "urls": "",
    "success": true,
    "error": "",
    "duration_ms": 1234,
    "result": "{\"query\": \"...\", \"count\": 10, \"results\": [...]}",
    "created_at": "2026-01-01T10:00:00"
  }
}
```

**错误** `404`: 记录不存在（`{"detail": "Web access log not found"}`）。

---

## 4. Agent 核心流程 (SSE 流式)

所有流式接口使用 `text/event-stream`，格式为 `data: {json}\n\n`。

> **LLM 流量控制（token 限额）**：开启 `enable_llm_token_limit` 后，调用 LLM 的接口会在**入口检查一次**该调用方**近 24 小时（滚动窗口）**已消耗的 token（数据来自 `llm_log`）：登录用户按其**生效限额**（本人 `user_profile.token_limit`，未设置则用 config 默认 `llm_token_limit_default`）比较；游客按 config `llm_token_limit_guest`（对**所有游客会话的合并**用量）。达到限额时，在**发出任何 SSE 事件之前**返回 `HTTP 429`，响应体 `{"error": "...", "code": "llm_token_limit"}`；同一请求内部的多次 LLM 调用/重试不再检查，但仍计入用量。前端把该 429 当作 interrupt 处理：暂停当前轮、展示报错，可 Continue 继续。**仅调用 LLM 的接口**受影响，不调用 LLM 的接口（`exe-sql`、`db-*`、`finalize`、`yaml-to-prompt` 等）不受影响；`enable_llm_log=false` 或限额为 `0`（不限）时该功能不生效（直接放行）。

| 阶段 | 端点 | 说明 |
|------|------|------|
| **Think** | `POST /api/think/stream/` | LLM 生成结构化计划 |
| **Action** | `POST /api/action/stream/` | LLM 决定下一步操作 |
| **Act** | `POST /api/act/stream/` | 执行指定操作 |
| **Observe** | `POST /api/observe/stream/` | LLM 审查结果并更新计划 |

### 通用事件格式

```
data: {"type":"chunk","sub_type":"code_chunk","content":"..."}
data: {"type":"chunk","sub_type":"exec_chunk","content":"..."}
data: {"type":"chunk","content":"...","phase":"think"}
data: {"type":"error","content":"..."}
data: {"type":"done","content":""}
```

> **Think / Action / Observe 三个流的完整事件集**：除 `chunk` 外，还会发出 `msg`（阶段提示）、`reasoning_chunk`、终态 `done`（Think/Observe 附带 `plan_result`，Action 附带 `action_result`）、收尾的 `history` 事件（携带保存后的会话历史），以及失败时的 `error`。`fatal` 的触发条件（Think/Action/Observe/Act 顶层未处理异常，或 Think/Action/Observe 解析重试耗尽）与 `history` 的补发规则见 `docs/sse_event_flow.md` 的「说明」节；各事件的字段与顺序亦详见该文档。

### POST `/api/think/stream/`

**请求体 — `ThinkInput`**
```json
{
  "question": "分析上个月销售趋势",
  "session_id": "xxx",
  "conversation_history": [...]
}
```

**事件**: `msg`、`chunk` (phase: think)、`reasoning_chunk`、`done`（含 `plan_result`）、`history`、`error`

### POST `/api/action/stream/`

**请求体 — `ActionInput`**
```json
{
  "question": "分析上个月销售趋势",
  "session_id": "xxx",
  "conversation_history": [...]
}
```

**事件**: `msg`、`chunk` (JSON 动作描述)、`reasoning_chunk`、`done`（含 `action_result`）、`history`、`error`

### POST `/api/act/stream/`

**请求体 — `ActInput`**
```json
{
  "question": "分析上个月销售趋势",
  "action": "explore_schema",
  "session_id": "xxx",
  "conversation_history": [...],
  "params": {}
}
```

**`action` 可选值**（`agent/action.py` 的 `VALID_ACTIONS`）: `explore_schema`, `explore_functions`, `generate_and_execute`, `ask_question`, `ask_choice`, `summary_and_pause`, `attempt_completion`, `generate_document`, `select_images`；以及按配置开关追加的 `explore_base_knowledge`（`enable_base_knowledge`）、`web_search`（`enable_web_search`）、`fetch_webpage`（`enable_fetch_url`）、`explore_mcp` / `exe_mcp`（`enable_mcp`）。

`select_images` 的 `params` 形如 `{"images": [{"path": "xxx.png", "reason": "一句话选中原因"}]}`；`path` 为本地 `tmp_imgs` 文件名或完整 `http(s)` 链接，整体覆盖 blackboard 的 `selected_images` 区域，`images: []` 表示清空。用户上传的图片会**追加合并**进同一区域（不通过本 action），见「用户上传图片」小节。

**事件**: 依 action 而定，完整清单见 `docs/sse_event_flow.md`。`generate_and_execute` 的典型事件为 `status`、`msg`、`chunk`（`sub_type` 为 `code_chunk` / `code_complete` / `exec_chunk` / `exec_complete` / `code_gen_error` / `code_exe_error`）、`reasoning_chunk`、`done`（带 `code` / `content` / `images` / `result`）、`error`；explore_* 及 `web_search` / `fetch_webpage` / `explore_mcp` / `exe_mcp` / `select_images` / 用户交互类各有自己的 `msg` / `status` / `chunk` / `done` / `error` 序列。除 action 被配置禁用（直接结束、不发 `history`）外，其余路径都会在末尾补一条 `history` 事件（未知 action 仅在传入的 `conversation_history` 非空时发出原历史）。

### POST `/api/observe/stream/`

**请求体 — `ObserveInput`**
```json
{
  "question": "分析上个月销售趋势",
  "session_id": "xxx",
  "conversation_history": [...]
}
```

**事件**: `status`、`msg`、`chunk` (phase: observe)、`reasoning_chunk`、`done`（含 `plan_result`）、`history`、`error`（顶层未处理异常或解析重试耗尽时附带 `fatal: true`）

---

### 用户上传图片

图片随任意携带 `conversation_history` 的 JSON 请求一起提交（通常是本轮第一个请求：Think 模式为 `POST /api/think/stream/`，Chat 模式为 `POST /api/action/stream/`），**没有独立的上传接口，也不走 Multipart**。前端在浏览器内暂存图片，点击发送时才编码为 base64。

**请求体中 user 条目带 `uploaded`**（在 `data.conversation_history` 内）：

```json
{
  "meta": {"model": "deepseek-v4.1-flash", "use_images": true},
  "data": {
    "question": "分析这些图片",
    "session_id": "xxx",
    "conversation_history": [
      {"role":"user","type":"question","content":"分析这些图片","uploaded":[
        {"name":"cat.jpg","data":"data:image/jpeg;base64,..."}
      ]}
    ]
  }
}
```

**后端处理**（`main.py` 的 `unified_request_envelope` → `utils/image_ingest.py` 的 `ingest_uploaded_images`）：

1. 解码每个 base64 项并保存为 `tmp_imgs/upload_<8位小写字母>.png`（扩展名与生成图片一致，非 `RGB`/`RGBA` 会转换；单张 ≤20MB）。
2. 把该条目的 `uploaded` 改写为文件名列表 `["upload_abcd1234.png"]`。
3. 把这些文件名追加合并进 blackboard 的 `selected_images` 区域（每项 `{"path", "reason": "user uploaded image"}`，按 `path` 去重，不覆盖已有选中项）。

处理发生在路由之前且**幂等**：后续阶段收到的 `conversation_history` 里 `uploaded` 已是文件名，不会再解码或重复合并；当前请求构建的 `## Context` 已能看到 `Uploaded images: ...` 文件名列表。文件名随会话历史持久化；若 `meta.use_images` 开启且模型 `supports_images=true`，图片会按 `selected_images` 规则作为 `image_url` 提交。该摄取发生在 `unified_request_envelope` 解包信封时；由于 `{meta, data}` 信封是 JSON 请求的必填格式，携带 `uploaded` 的合法 JSON 请求一定会经过这里被解码保存并合并进 blackboard。

> 前端卡控最多 10 张；后端同样有硬性上限（`utils/image_ingest.py`）：单请求最多解码/保存 10 张（`MAX_IMAGES_PER_REQUEST`），总字节上限 50 MB（`MAX_TOTAL_IMAGE_BYTES`，按 base64 长度保守估算）。超限的图片会被静默丢弃（原始 base64 同时从历史中剔除），图片保存失败或为空也会被跳过，均不影响其余消息。

---

### POST `/api/generate-and-execute/stream/`

一步生成并执行代码（跳过 Think/Action/Observe 流程）。

**请求体 — `AgentInput`**
```json
{
  "question": "计算每个月的总销售额",
  "tables": ["orders"],
  "selected_fields": {"orders": ["amount", "date"]},
  "selected_functions": ["exe_sql"],
  "session_id": "xxx"
}
```

**事件**（`agent/agent.py` 的 `generate_and_execute_stream`，`phase` 恒为 `"act"`）:
```
data: {"type":"msg","content":"Analyzing question...","phase":"act","sub_phase":"code"}
data: {"type":"msg","content":"Generating code...","phase":"act","sub_phase":"code"}
data: {"type":"chunk","sub_type":"code_chunk","content":"...","phase":"act","sub_phase":"code"}
data: {"type":"reasoning_chunk","content":"...","phase":"act","sub_phase":"code"}
data: {"type":"chunk","sub_type":"code_complete","content":"def ...","phase":"act","sub_phase":"code"}
data: {"type":"chunk","sub_type":"code_gen_error","content":"code generation error","error_kind":"code_format_error","phase":"act","sub_phase":"code"}
data: {"type":"msg","content":"Executing code...","phase":"act","sub_phase":"exec"}
data: {"type":"chunk","sub_type":"exec_chunk","content":"...","phase":"act","sub_phase":"exec"}
data: {"type":"chunk","sub_type":"code_exe_error","content":"...","error_kind":"runtime_error","phase":"act","sub_phase":"exec"}
data: {"type":"chunk","sub_type":"exec_complete","content":"...","phase":"act","sub_phase":"exec","images":["xxx.png"]}
data: {"type":"done","code":"...","content":"...","phase":"act","sub_phase":"exec","images":["xxx.png"]}
data: {"type":"error","content":"generate_and_execute_stream_error","error_kind":"runtime_error","error":"...","phase":"act","sub_phase":"exec"}
```

> 终态成功事件为 `done`（含 `code` / `content` / `images`，**没有** `ans` 字段）；`code_gen_error` 的 `phase` 为 `"act"`。重试耗尽时发出终态 `error`：`content` 恒为 `generate_and_execute_stream_error`，`error_kind` 为具体类型（沙箱：`policy_violation` / `syntax_error` / `timeout` / `resource_limit` / `runtime_error` / `environment_error` / `job_error` / `config_error`；生成层：`code_format_error`，以及代码块缺 `def func(` 时在执行前即拦下的 `no_func`；另有兜底值 `execution_error`，出现在 `enable_code_sandbox=false` 走主进程执行、或异常未带 `kind` 时），`error` 为真实原因，并带 `sub_phase:"exec"`。`code_gen_error` / `code_exe_error` 与终态 `error` 均携带 `error_kind`；该错误会记入 `generate_and_execute` 的 act 条目（`error` 带 `[error_kind]` 前缀，另带结构化 `error_kind`）并喂给下一步 LLM。

### POST `/api/plain-chat/stream/`

纯 LLM 聊天，无需 Agent 管道步骤。

**请求体 — `AgentInput`**

**事件**:
```
data: {"type":"chunk","content":"..."}
data: {"type":"done","content":""}
```

---

## 5. 图表与工具

### POST `/api/exe-sql/`

直接执行 SQL 查询。

**请求体**
```json
{
  "question": "SELECT * FROM orders LIMIT 5",
  "session_id": "xxx"
}
```

**响应** `200`
```json
{
  "ans": [{"id": 1, "amount": 100}],
  "type": "success",
  "msg": "处理成功",
  "session_id": "xxx"
}
```

**错误** `503`: 未配置只读数据库（`mysql_readonly` 缺失/为空）时返回 `{"detail": "No read-only database is configured (mysql_readonly is missing)"}`——只读查询被禁用，不会回退到特权账号。

### POST `/api/db-slice/`

获取所有表的前 5 行数据。

**响应** `200`
```json
{
  "ans": {
    "orders": {
      "columns": ["id", "amount"],
      "data": [[1, 100], [2, 200]]
    }
  },
  "type": "success",
  "msg": "处理成功"
}
```

### POST `/api/db-comments/`

获取所有表和列注释。

**响应** `200`
```json
{
  "ans": {
    "orders": {
      "table_comment": "订单表",
      "columns": {"id": "主键", "amount": "金额"}
    }
  },
  "type": "success",
  "msg": "Table comments and column comments fetched successfully"
}
```

### POST `/api/table-comments/`

获取所有表的表注释（不含列注释）。

**响应** `200`
```json
{
  "ans": {"orders": "订单表", "users": ""},
  "type": "success",
  "msg": "Table comments fetched successfully"
}
```

---

## 6. 文档生成

### POST `/api/generate-document/stream/`

多步文档生成：生成大纲 → 逐部分编写 → 保存 MD/DOCX/PDF。

**请求体 — `DocumentInput`**
```json
{
  "conversation_history": [...],
  "session_id": "xxx"
}
```

**事件**（`agent/document_generator.py` 的 `_event_stream_generate_document`）:
```
data: {"phase":"outline","type":"msg","content":"Generating document outline..."}
data: {"phase":"outline","type":"chunk","content":"..."}
data: {"phase":"outline","type":"done","content":"...","outline":{"title":"...","parts":[{"heading":"...","description":"..."}]}}
data: {"phase":"part","type":"msg","content":"Generating part 1/N: ...","part_index":0,"heading":"..."}
data: {"phase":"part","type":"chunk","content":"...","part_index":0}
data: {"phase":"part","type":"done","content":"...","part_index":0,"heading":"..."}
data: {"phase":"document","type":"done","content":"...","title":"...","parts_count":N,"file_name":"doc_xxxx","download_url_md":"...","download_url_docx":"...","download_url_pdf":"...","conversation_history":[...]}
```

> 阶段依次为 `outline` → `part`（每个部分一次 msg/chunk/done），终态 `done` 事件的 `phase` 为 `"document"`。大纲无 parts 时发出 `{"phase":"outline","type":"error","content":"No parts generated in outline"}`。

### POST `/api/generate-document/stream/unified/`

单次通过的文档生成（统一提示）。由 `agent/document_generator.py` 的 `_event_stream_generate_document_unified` 实现（`agent/act.py` 的 `generate_document` action 复用同一实现），事件带 `phase:"act"` 与 `sub_phase:"generate_document"`。

**请求体 — `DocumentInput`**

**事件**（`_event_stream_generate_document_unified`）:
```
data: {"phase":"act","sub_phase":"generate_document","type":"msg","content":"Generating document..."}
data: {"phase":"act","sub_phase":"generate_document","type":"chunk","content":"..."}
data: {"phase":"act","sub_phase":"generate_document","type":"done","content":"..."}
data: {"phase":"act","sub_phase":"generate_document","type":"done","content":"<full markdown>","title":"...","file_name":"doc_xxxx","download_url_md":"...","download_url_docx":"...","download_url_pdf":"...","conversation_history":[...]}
```

> 统一模式会先发一个仅含 `content` 的 `done`，再发一个含完整文件元数据的 `done`。

### POST `/api/generate-document/generate-yaml-outline/`

从对话历史生成 YAML 格式的文档大纲。

**请求体 — `YamlOutlineInput`**
```json
{
  "conversation_history": [...],
  "session_id": "xxx",
  "user_prompt": "生成一份关于销售分析的报告"
}
```

### POST `/api/generate-document/yaml-to-prompt/`

将 YAML 大纲转换为聊天提示（纯格式化，不调用 LLM）。

**请求体**
```json
{ "yaml_content": "sections:\n  - title: 概述\n    prompt: ..." }
```

**响应** `200`
```json
{ "prompt": "The following document outline is a YAML template. ..." }
```

**错误** `400` — `yaml_content` 为空/缺失时返回 `{"error": "yaml_content is required"}`。

### POST `/api/generate-document/stream/from-yaml/`

从 YAML 大纲生成文档内容。

**请求体 — `YamlDocumentInput`**
```json
{
  "conversation_history": [...],
  "yaml_outline": "title: 销售分析报告\nsections:\n  - heading: 概述\n    description: 报告背景与分析目标",
  "session_id": "xxx",
  "section_index": null,
  "confirmed_sections": [],
  "yaml_base": "outline_xxx"
}
```

> `yaml_outline` 为**必填的 YAML 字符串**（`YamlDocumentInput` 中声明为 `str`）；传 JSON 对象会因校验失败返回 `422`。

`section_index` 为 `null` 时生成全部内容。

### POST `/api/generate-document/finalize/`

将编辑后的 Markdown 转换为 MD/DOCX/PDF。

**请求体 — `FinalizeInput`**
```json
{
  "markdown_content": "# 报告\n...",
  "session_id": "xxx",
  "yaml_base": "outline_xxx",
  "conversation_history": [...]
}
```

### 文档工作区

> 唯一的 **GET** 读取接口 `GET /api/doc-workspace/file/{filename}` 与静态文件接口
> `GET /tmp_imgs/{filename}` 一致：**不鉴权**，即使 `allow_guest=false` 也可匿名访问，
> 但只有给出**完整文件名**才能读到（不提供**全局**列目录接口，无法枚举）。其余写接口
> （`save`/`outline`/`drafts`）仍受 `allow_guest=false` 的强制登录限制。
>
> 唯一的例外是**单会话受限列表** `GET /api/session/{session_id}/outlines`：它按
> `session_id` 只返回该会话的 `outline_*` 文件，受登录门槛 + 会话所有权校验
> （`main._can_read_session`），不提供跨会话枚举。

#### GET `/api/doc-workspace/file/{filename}`

读取工作区文件内容。`filename` 禁止包含 `../` 或 `/`。**不鉴权**（同 `/tmp_imgs`）。
没有全局“列出工作区文件”的接口：文件名由前端内部持有（本地记忆 + 单会话列表接口），前端不再提供手动输入文件名的入口。

#### GET `/api/session/{session_id}/outlines`

列出该会话在 `doc_workspace/` 下的大纲文件（匹配 `outline_{session_id}_{token}.yaml`）。
与 `/api/session/{session_id}/history`、`/generated-files` 相同的鉴权与所有权校验：
未登录游客仅可访问无主会话（`allow_guest=false` 时需登录），非本人 / 不存在的会话返回 `404`。

**响应** `200`
```json
{ "files": [ { "name": "outline_xxx_ab12cd34.yaml", "mtime": 1730000000.0 } ] }
```

#### POST `/api/doc-workspace/save/{filename}`

保存/覆盖工作区文件。**唯一豁免统一信封的 JSON POST 路由**（`main.py` 的 `_RAW_JSON_BODY_PREFIXES`）：接受裸 `{"content": ...}`，也接受信封形式 `{"meta": {...}, "data": {"content": ...}}`。

**请求体**
```json
{ "content": "文件内容..." }
```

#### DELETE `/api/doc-workspace/outline/{filename}`

删除 YAML 大纲文件。`filename` 必须以 `.yaml` 结尾。

#### DELETE `/api/doc-workspace/drafts/{session_id}/{yaml_id}`

删除匹配 `draft_{session_id}_{yaml_id}*.md` 的草稿文件。

---

## 7. 系统知识管理 (CRUD)

> 该节全部接口受 `enable_edit` 控制，设为 `false` 时返回 `403`（`/api/sys-knowledge/*` 路由级拦截）。启用鉴权时还要求 **admin**（未登录 `401`，非 admin `403`）。

通用 CRUD 模式，适用于以下资源：

| 资源 | 端点前缀 | 说明 |
|------|----------|------|
| 基础知识 | `/api/sys-knowledge/base-knowledge/` | 领域基础知识库 |
| DB 查询指南 | `/api/sys-knowledge/db-query-guide/` | SQL 查询最佳实践 |
| 指南 | `/api/sys-knowledge/guide/` | 统一指南表，按 `type` 区分：`code`（代码生成规则）/ `think`（思考策略）/ `action`（动作决策）/ `observe`（结果审查）/ `doc`（文档生成规则） |

> `guide` 资源比其他资源多一个 `type` 字段（`code` / `think` / `doc` / `action` / `observe`，其他值返回 `400`）。LIST 支持可选查询参数 `?type=code` 过滤；GET/CREATE/PUT/DELETE 的响应与请求体中均含 `type`；`(type, key)` 组合唯一（重复返回 `409`）。

每个资源 5 个操作：

### LIST — `GET /api/sys-knowledge/{resource}/`

**响应** `200`（仅返回 `id` / `key` / `value`，不含时间戳）
```json
[
  {
    "id": 1,
    "key": "数据库命名规范",
    "value": "表名使用小写蛇形命名"
  }
]
```

### GET — `GET /api/sys-knowledge/{resource}/{item_id}`

**参数**: `item_id` (路径, int)

**响应** `200` — 单条记录。

### CREATE — `POST /api/sys-knowledge/{resource}/`

**请求体**
```json
{
  "key": "数据库命名规范",
  "value": "表名使用小写蛇形命名"
}
```

**响应** `200` — 创建后的记录（`{"id": ..., "key": ..., "value": ...}`；FastAPI 默认状态码）。

**错误** `409`: 键已存在。

### UPDATE — `PUT /api/sys-knowledge/{resource}/{item_id}`

**请求体**
```json
{
  "key": "新键名",
  "value": "新值"
}
```

两个字段都是可选的（只更新提供的字段）。

**响应** `200` — 更新后的记录。

**错误** `400`: 两个字段都未提供时返回 `{"detail": "No fields to update"}`。

### DELETE — `DELETE /api/sys-knowledge/{resource}/{item_id}`

**响应** `200`
```json
{ "deleted": true, "id": 1 }
```

### 简讯 Brief Info

#### GET `/api/sys-knowledge/brief-info/`

列出所有系统简讯属性。

**响应** `200`
```json
[{"attr": "database_type", "value": "MySQL"}]
```

#### PUT `/api/sys-knowledge/brief-info/{attr}`

**请求体**
```json
{ "value": "PostgreSQL" }
```

`attr` 不存在时不会创建，返回 `404 {"detail": "Attribute '<attr>' not found"}`（brief-info 不支持新增/删除）。

**响应** `200`
```json
{ "attr": "database_type", "value": "PostgreSQL" }
```

---

## 8. 文件上传

> 本节接口受 `enable_edit` 控制，设为 `false` 时返回 `403`；启用鉴权时还要求 **admin**（未登录 `401`，非 admin `403`）。
> 图片上传不在本节：图片以 base64 随 JSON 请求的 `conversation_history[].uploaded` 提交，见 [4. Agent 核心流程](#4-agent-核心流程-sse-流式) 的「用户上传图片」小节。

### 上传大小限制

各上传接口对上传体积设有硬性上限，超限返回 `413`。上限由后端常量定义（`main.py`）：

| 接口 | 上限 | 常量 |
|------|------|------|
| `POST /upload-csv/` | 50 MB | `MAX_CSV_UPLOAD_BYTES` |
| `POST /upload-txt/` | 20 MB | `MAX_DOC_UPLOAD_BYTES` |
| `POST /api/comment-manage/{table_name}/import-csv` | 5 MB | `MAX_COMMENT_CSV_BYTES` |

执行方式：

1. **入口预检** — 中间件 `limit_multipart_upload_size` 在解析 `multipart/form-data` 之前读取 `Content-Length`，超过三者的最大值（50 MB，`MAX_MULTIPART_BYTES`）直接返回 `413`，避免超大请求体被解析/落盘。
2. **端点读取** — 每个处理函数通过 `_read_upload_limited(file, 上限)` 以 1 MiB 分块读取，累计超过该接口上限立即返回 `413`。因此即使客户端未提供 `Content-Length`（分块传输）也能按接口上限拦截，且不会把整包读入内存。

> `front.py` 反向代理不做大小限制（请求体整体读入内存后转发，并非流式透传）；限制一律以后端为准。

### POST `/upload-csv/`

上传 CSV 文件并插入数据库。

**请求体** — `multipart/form-data`

| 字段 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `file` | File | — | CSV 文件 |
| `table_name` | Form | `"uploaded_data"` | 目标表名 |

> `file` 大小上限 **50 MB**，超限返回 `413`（见「上传大小限制」）。

**响应** `200`（成功）
```json
{
  "success": true,
  "message": "Successfully created table 'uploaded_data' and inserted 100 records.",
  "row_count": 100,
  "table_name": "uploaded_data"
}
```

失败分两类：

- **HTTP `400`（请求级校验失败）**：非 `.csv` 文件返回 `{"detail": "Only CSV files are supported"}`；空文件返回 `{"detail": "Uploaded file is empty"}`。
- **HTTP `200` + `success:false`（数据库侧失败）**：行校验错误或导入异常（`data_access/insert_data_from_csv.py`）返回 `success:false` 与 `error`：
```json
{
  "success": false,
  "error": "Validation failed:\n...",
  "row_count": 0,
  "table_name": "uploaded_data"
}
```

### POST `/upload-txt/`

上传文档文件（TXT/DOC/DOCX/PDF），提取内容并用 LLM 生成数据注释。

**请求体** — `multipart/form-data`

| 字段 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `file` | File | — | 支持 `.txt`, `.doc`, `.docx`, `.pdf` |
| `table_name` | Form | `"uploaded_data"` | 目标表名 |
| `meta` | Form(string) | `null` | 模型调用选择 JSON，如 `{"model":"glm-5.3-flash","reasoning_effort":"max","style":"Casual","use_images":true}` |

> `file` 大小上限 **20 MB**，超限返回 `413`（见「上传大小限制」）。

**响应** `200`
```json
{
  "status": "success",
  "success": true,
  "message": "Comments were generated and applied to table 'uploaded_data'.",
  "table_name": "uploaded_data",
  "comment_applied": true,
  "extracted_text_length": 2500,
  "preview": "提取的内容前500字..."
}
```

> 当模型未返回有效注释 JSON、或注释未能写入目标表（如表不存在）时，接口仍返回 `200`，但 `success` 为 `false`、`status` 为 `"error"`，并在 `error` 字段给出原因。

---

## 9. 注释管理

> 该节全部接口受 `enable_edit` 控制，设为 `false` 时返回 `403`；启用鉴权时还要求 **admin**（未登录 `401`，非 admin `403`）。

### GET `/api/comment-manage/`

获取所有表的注释管理数据（结构、类型、注释）。

**响应** `200`
```json
{
  "tables": [
    {
      "name": "orders",
      "comment": "订单表",
      "columns": [
        {"name": "id", "type": "INT", "nullable": false, "default": null, "comment": "主键"}
      ]
    }
  ]
}
```

### GET `/api/comment-manage/{table_name}/export-csv`

导出表和列注释为 CSV。

**错误** `404`: 表不存在（`{"detail": "Table '<name>' not found"}`）。`403`: `enable_edit=false` 或非 admin。`401`: 启用鉴权且未登录。

### POST `/api/comment-manage/{table_name}/import-csv`

通过 CSV 导入注释。CSV 需包含 `column_name` 和 `comment` 列。

> CSV 大小上限 **5 MB**，超限返回 `413`（见「上传大小限制」）。

### PUT `/api/comment-manage/{table_name}/table-comment`

更新表注释。

**请求体**
```json
{ "comment": "新的表注释" }
```

### PUT `/api/comment-manage/{table_name}/column/{column_name}/comment`

更新列注释。

**请求体**
```json
{ "comment": "新的列注释" }
```

---

## 10. 通用错误响应

```json
{ "error": "Internal server error", "detail": "..." }
```

| 状态码 | 含义 |
|--------|------|
| 400 | 请求参数错误（如 sys-knowledge PUT 未提供任何字段、上传非 CSV/空文件）；JSON `POST/PUT/PATCH` 缺少 `{meta, data}` 信封也返回 400（`code` 为 `envelope_required`，见文首说明；唯一豁免为 `/api/doc-workspace/save/*`）；对需要持久化会话的接口（`/api/think/stream/`、`/api/action/stream/`、`/api/act/stream/`、`/api/observe/stream/`、`/api/generate-and-execute/stream/`、`/api/plain-chat/stream/`、`/api/exe-sql/`、`/api/generate-document/stream/`、`/api/generate-document/generate-yaml-outline/`、`/api/generate-document/finalize/`），信封 `data` 缺少非空 `session_id` 时返回 400（`code` 为 `session_id_required`） |
| 401 | 需要登录。由中间件拦截的编辑类接口返回 `{"error": "Authentication required", "code": "unauthorized"}`（`allow_guest=false` 时游客被中间件拦截则为 `code: login_required`）；走依赖注入的会话列表 / Web 历史等接口返回 `{"detail": "Authentication required"}`（无 `code` 字段） |
| 403 | 无权限或功能被禁用：`enable_edit=false` 时数据/知识管理接口；或 `enable_auth=true` 时非 admin 访问编辑类接口（`code: forbidden`） |
| 404 | 资源不存在 |
| 409 | 资源冲突（如键已存在）|
| 413 | 上传文件超过大小上限（见「文件上传」的「上传大小限制」） |
| 429 | LLM token 限额达到上限（`enable_llm_token_limit` 开启时，仅对调用 LLM 的接口；按调用方近 24h 用量判定，响应体 `{"error": "...", "code": "llm_token_limit"}`） |
| 500 | 服务器内部错误 |
| 502 | 代理连接后端失败（仅 front.py）；或主后端调用 authserver 失败 |
| 503 | 只读数据库未配置（`mysql_readonly` 缺失时 `/api/exe-sql/`）；或鉴权服务未配置/不可达（用户管理聚合） |

---

## 11. 认证与用户

> 整体设计见 [`auth.md`](auth.md)。本节只列端点与访问控制。

认证由**独立的 authserver**（默认 `:9001`）提供：浏览器只访问主后端，网关（nginx / front.py）把 `/auth/*` 反代到主后端，主后端再透明转发给 authserver（前端不直连 authserver）。
它用私钥签发 **RS256** JWT，主后端只持公钥（`GET /auth/.well-known/jwks.json`）本地验签。
**敏感信息**（用户名/邮箱/口令哈希/角色/状态）只在 authserver 的鉴权库；
**一般信息**（显示名/性别/生日/描述）在主后端系统库 `user_profile`，用 **uid** 关联。

### 令牌模型

- `access_token`：JWT，默认 **15 分钟**，放 `localStorage`，每次请求带 `Authorization: Bearer <access_token>`。
- `refresh_token`：不透明串，默认 **7 天**，放 `localStorage`，用于换新 access（**轮换**，旧 refresh 即刻失效）。
- 停用/改密会 `token_version+1` 并吊销 refresh；主后端对**编辑类**请求做吊销校验（缓存 45s）。（角色不可更改，见下。）

### 公开认证端点（`/auth/*`，由 authserver 处理）

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/auth/register` | 自助注册（role=user，注册即登录）。`{username,email,password}`；启用邮箱验证时需加 `email_code` |
| POST | `/auth/email/verification-code` | 发送注册验证码。`{email,username?}`（仅 `email_verification.enabled=true` 时存在，否则 `404`）。返回 `{sent,verification_required,expires_in}` |
| GET | `/auth/email/unsubscribe` | 退订：`?email=&token=`（邮件内签名链接）→ 邮箱入黑名单，返回确认页 |
| GET | `/auth/email/status` | 邮箱验证能力发现：`{email_verification:{enabled,code_ttl_seconds}}`（供后端 `/api/config` 转述给前端） |
| POST | `/auth/password/forgot` | 请求邮箱找回密码验证码。`{email}`（仅 `email_verification.enabled=true` 时存在，否则 `404`）。**恒返回** `{sent,expires_in}`，不区分邮箱是否存在（防枚举） |
| POST | `/auth/password/reset` | 用验证码重置密码。`{email,code,new_password}`（同一开关）。成功改密并使该账号**全部会话失效**（`token_version+1` + 吊销 refresh），**不签发令牌**，前端回到 `/login` |
| POST | `/auth/login` | 登录。`{username(或 email),password}` |
| POST | `/auth/refresh` | 刷新。`{refresh_token}` → 新 access + 新 refresh |
| POST | `/auth/logout` | 登出。`{refresh_token}` |
| GET | `/auth/me` | 当前用户（需 Bearer） |
| POST | `/auth/change-password` | 自助改密（需 Bearer）。`{old_password,new_password}` |
| GET | `/auth/.well-known/jwks.json` | 公钥集 |
| GET | `/health` | 健康检查 |

> **邮箱注册验证**（可选，`email_verification.enabled`）：为 `false` 时注册与改造前**完全一致**（不校验 `email_code`、不查黑名单），上述 `/auth/email/*` 除 `status` 外均 `404`。开启后取码按**每邮箱 + 每 IP** 限流，发信失败由 `on_smtp_error` 决定回退关闭（`allow`，当日该邮箱免验）或拒绝（`block`，`502`）。详细流程见 [`auth.md`](auth.md) §6。
> **邮箱找回密码**（同一开关 `email_verification.enabled`）：为 `false` 时 `/auth/password/forgot` 与 `/auth/password/reset` 均 `404`。`forgot` 恒返回通用结果（防枚举，且**忽略** `on_smtp_error`，失败只记日志）；`reset` 对“无码/过期/码错/账号不存在或停用”一律返回同一 `400`。重置码复用注册验证码的 TTL/位数/限流/错误次数上限，写入同一 `email_verification` 表（`purpose="reset"`），**不写 `bypass`**。

登录/注册/刷新返回：

```json
{
  "access_token": "eyJ...",
  "refresh_token": "xxxxx",
  "token_type": "Bearer",
  "expires_in": 900,
  "user": {"uid": "...", "username": "alice", "email": "a@x.com", "role": "user", "must_change_password": 0}
}
```

错误：`401`（用户名或口令错误 / token 无效）、`403`（账号被停用）、`409`（用户名或邮箱已存在）、`429`（登录失败过多被锁定）、`400`（口令过短）。

### 本人资料（主后端，需登录）

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/profile/` | 返回本人 `user_profile`（不存在则懒创建空行），并附带本人 token 用量字段 `total_tokens`（累计）/`last_24h_tokens`（近 24 小时滚动，见下） |
| PUT | `/api/profile/` | 更新 `display_name`/`description`/`gender`/`birthday`/`avatar`（信封内 `data`）；**不含** `token_limit`（用户不能自行改限额） |

> `total_tokens`/`last_24h_tokens` 是**只读聚合字段**，取自系统库 `llm_log`（按 `uid` 汇总 `total_tokens`；`last_24h_tokens` 为滚动窗口，取当前时刻**往前 24 小时**的记录，非自然日、不按 00:00 归零），不写入 `user_profile`。
> 另附 `token_limit`（本人**存储的**限额，可为 `null`＝未设置）与 `token_limit_effective`（**实际生效**的限额：本人 `token_limit` 已设置则用它，否则取 config `llm_token_limit_default`；`0`＝不限）。本人仅可**查看**。
> 对应的库列 `user_profile.token_limit`（`INT NULL`；`NULL`＝用 config 默认，`0`＝不限），由迁移自动补建。

### 用户管理（主后端，需 **admin**；聚合 authserver + `user_profile`）

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/admin/users/?query=&role=&limit=` | 列出用户（身份字段 + profile 字段 + token 用量合并） |
| GET | `/api/admin/users/{uid}` | 单用户详情（同上合并） |
| POST | `/api/admin/users/` | 建用户（身份字段透传 authserver；profile 字段本地写） |
| PATCH | `/api/admin/users/{uid}` | 改用户（身份字段→authserver；profile 字段→本地） |
| DELETE | `/api/admin/users/{uid}` | 删用户（同时删本地 profile） |
| POST | `/api/admin/users/{uid}/password` | 重置口令（标记首登改密） |
| POST | `/api/admin/users/{uid}/status` | 启停（`active`/`disabled`） |

> 非 admin 访问上述任一接口返回 `403`（`code: forbidden`），未登录返回 `401`（`code: unauthorized`）。
>
> 列表与详情响应额外并入每个用户的 token 用量字段 `total_tokens`（累计）/`last_24h_tokens`（近 24 小时滚动窗口），来自系统库 `llm_log` 按 `uid` 汇总；`llm_log` 不可用时为 0。一次性批量查询，无 N+1。
> 另并入限额字段 `token_limit`（该用户**存储**的限额，可为 `null`＝未设置）与 `token_limit_effective`（**实际生效**限额：`token_limit` 为 `null` 时取 config `llm_token_limit_default`；`0`＝不限）。`POST`/`PATCH` 可写 `token_limit`（整数 `>=0`，`0`＝不限；`PATCH` 传 `null`＝不改动）。
> 列表响应另含顶层 `guest` 字段（`{"total_tokens","last_24h_tokens"}`），为所有游客（`uid=NULL`）匿名会话的合并用量，供页面顶部汇总展示；游客无 uid，故不进入 `users` 数组。
>
> **约束**：用户身份（`role`）在创建时固定，**不可切换**（无改角色接口；`PATCH` 不接受 `role`）；admin **不能删除自己**（`DELETE` 自己的 `uid` 返回 `403`），也**不能停用自己**（`POST .../status` 把自己设为 `disabled` 返回 `403`）。

### 邮箱黑名单（authserver `/auth/internal/*`，需 service token 或 admin JWT）

存于 authserver 鉴权库 `email_blacklist`；主后端未单独聚合，管理端可直接调用本组端点（与 `email_verification` 是否启用无关）。

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/auth/internal/email-blacklist?query=&limit=` | 列出黑名单 |
| POST | `/auth/internal/email-blacklist` | 添加。`{email, reason?}`（`reason` 缺省 `admin`），幂等 |
| DELETE | `/auth/internal/email-blacklist/{email}` | 移除 |

> 退订链接（`GET /auth/email/unsubscribe`）与管理员添加写入同一张表；写入会记 `admin_audit`。

### 访问控制小结

| 能力 | 匿名 | user | admin |
|------|:----:|:----:|:-----:|
| Chat / Agent 流 / 只读查数 | ✅ | ✅ | ✅ |
| 会话列表 / Web 历史（`/api/sessions/`、`/api/web-access-logs/`，按 `uid` 归属） | ❌ 401 | 仅自己 | 全部 |
| 单会话历史 / Files（`/api/session/*/history`、`/api/session/*/generated-files`，按 `session_id` 读取，不要求登录） | 仅 `uid=NULL` 的游客会话（`allow_guest=false` 时 `401`） | 仅自己 | 全部 |
| 本人资料 `/api/profile/` | ❌ | ✅ | ✅ |
| 编辑类（db-overview、删表、导出、注释、上传、`/api/sys-knowledge/*`、`/api/admin/*`） | ❌ | ❌ | ✅ |

> **`allow_guest=false`（强制登录）**：上表「匿名」列的能力全部变为需要登录——chat/查询/上传一律返回
> `401`（`code: login_required`），仅 `/api/config`、`/api/models/` 以及文档工作区**按精确文件名读取**接口
> `/api/doc-workspace/file/*`（与 `GET /tmp_imgs/{filename}` 一致，不鉴权但不可枚举）
> 保持公开；前端守卫会把未登录用户重定向到 `/login`。

> 编辑类接口的前缀清单（`utils/auth.py` 的 `_EDIT_PATH_PREFIXES`）由中间件统一强制 admin；
> 与 `enable_edit` 配置总开关叠加（两者都为真才放行）。
>
> **`enable_auth=false`（guest 模式）**：不启用任何登录。会话列表/历史/Web 历史/生成文件接口
> （`/api/sessions/`、`/api/session/*/history`、`/api/session/*`、`/api/web-access-logs/`）
> 回退为改造前的单用户行为——请求以 guest（`uid=NULL`）身份放行、可读写全部无主会话（否则历史会被写入却无法读取）；
> `/api/profile/`、`/api/admin/*` 不可用（401）；`/auth/*` 属于独立的 authserver，主后端在 guest 模式下不再消费它，但 authserver 进程本身不受该开关控制（要彻底停用需不启动 authserver）；
> 编辑类**不再**要求 admin，仅由 `enable_edit` 控制。