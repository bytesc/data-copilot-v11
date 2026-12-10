# 如何新增可用函数（generate_and_execute）

以下步骤说明如何在 `generate_and_execute` 的代码生成阶段中添加新的可用函数。

## 流程概述

```
Think → Action → Act(generate_and_execute) → Code Generation → Code Execution
```

- **Think / Action 阶段**：LLM 看到的函数信息来自 `BRIEF_INFO`（`agent/tools/base_knowledge/get_base_knowledge.py`）——其中的 "Function Brief" 是一段由代码维护的能力概览（不含具体签名），"Custom Function Brief" 来自 `custom_func_brief.md` / DB。
- **Act 阶段**：`explore_functions` 用 `get_func_catalog_markdown()` 生成函数目录供 LLM 选择函数（该函数定义在 `agent/tools/search_func.py`，在 `agent/act.py` 中调用）；选中的函数写入 blackboard 的 `functions.selected_functions` 区域，并连同 `selected_fields` 一起传给 `agent.py` 中的 `generate_and_execute_stream()`。
- **Code Generation 阶段**：`agent.py` 中的 `get_cot_code_prompt()` 从 blackboard 读取 `functions.selected_functions`，把选中函数的**完整 docstring** 注入 LLM prompt，LLM 生成带 `def func():` 的 Python 代码。
- **Code Execution 阶段**：函数如何变得可调用（无需写 import）见步骤 2c；模块级 import 注入见步骤 5；沙箱机制详见 [docs/code_execution_sandbox.md](code_execution_sandbox.md)。

## 步骤概览

| 步骤 | 文件 | 修改内容 |
|------|------|----------|
| 1 | `agent/tools/tools_def.py`（核心）或 `agent/tools/custom_tools_def.py`（自定义） | 定义 Python 函数（含符合规范的 docstring） |
| 2 | `agent/tools/get_function_info.py` | 导入函数并注册到 `FUNCTION_DICT`（决定函数是否暴露给 LLM 与执行命名空间；自定义函数由 `CUSTOM_FUNC_NAMES` 自动识别） |
| 3 | `agent/tools/search_func.py` | 加入 `_CORE_CATEGORIES` 分类（可选；自定义函数自动进入 `Custom` 分类） |
| 4 | `agent/tools/get_function_info.py` | 添加到 `IMPORTANT_FUNC`（可选） |
| 5 | `agent/agent.py`（可选） | 仅当**生成的代码本身**需要直接使用某模块时，才更新模块级 import 注入（`IMPORTANT_MODULE` / `THIRD_MODULE`），并同步 `policy.py` |

> 注册方法见步骤 2，注册后即可在生成代码中直接调用；步骤 3–5 均为可选。

## 详细步骤

### 1. 定义函数（`agent/tools/tools_def.py` 或 `agent/tools/custom_tools_def.py`）

核心函数定义在 `agent/tools/tools_def.py`；自定义/扩展函数定义在 `agent/tools/custom_tools_def.py`。docstring 必须严格遵循下方格式，因为 LLM 主要通过 docstring 理解函数的签名、用途以及如何调用；同时系统会在多个场景截取 docstring 的前几行（见「函数 docstring 规范」）。

```python
def my_new_function(param1: str, param2: int = 10) -> pd.DataFrame:
    """
    my_new_function(param1: str, param2: int = 10) -> pd.DataFrame:
    对数据执行某种处理操作，返回处理后的 DataFrame。
    Returns the processed DataFrame.

    Args:
    - param1 (str): 参数1的描述。
    - param2 (int, optional): 参数2的描述，默认 10。

    Returns:
    - pd.DataFrame: 处理后的数据。
    returns None in case of error

    Example:
    ```python
        result = my_new_function("some_value", 20)
        # Output(pd.DataFrame):
        #    col1  col2
        # 0    a     1
    ```
    """
    # 实际实现
    df = do_something(param1, param2)
    return df
```

### 2. `agent/tools/get_function_info.py` — 注册函数

**a) 导入函数**（文件顶部）：

```python
from agent.tools.tools_def import my_new_function
```

> 若函数定义在 `custom_tools_def.py`，改为 `from agent.tools.custom_tools_def import my_new_function`。`CUSTOM_FUNC_NAMES` 通过函数对象的 `__module__` 自动识别自定义函数，无需额外登记。

**b) 添加到 `FUNCTION_DICT`**：

```python
FUNCTION_DICT = {
    "exe_sql": exe_sql,
    "load_data": load_data,
    ...
    "my_new_function": my_new_function,   # 新增
}
```

**c) 函数如何变得可调用（无需写 import）**

生成代码不 import 工具函数（沙箱 AST 策略 `agent/tools/copilot/utils/sandbox/policy.py` 拒绝生成代码 `import agent.*`），而是由执行命名空间直接提供：

- 沙箱路径（默认，`enable_code_sandbox: true`）：`agent/tools/copilot/utils/sandbox/runner.py` 的 `_build_namespace()` 执行 `namespace.update(FUNCTION_DICT)` 后再 `exec(code, namespace)`，把 `FUNCTION_DICT` 中全部函数连同 `pd / np / plt / ...` 预绑定为全局名；
- 非沙箱回退（`enable_code_sandbox: false`）：`agent/tools/copilot/utils/code_executor.py` 通过 `from agent.tools.tools_def import *` 与 `from agent.tools.custom_tools_def import *` 把核心工具、自定义工具与库放进模块 globals 再 `exec`。

因此**只要注册进 `FUNCTION_DICT`，函数就会在生成代码中可用，无需在任何地方写 import**。

`FUNCTION_IMPORT` 仅记录各函数的 import 路径，**当前不参与注入**（`get_cot_code_prompt()` 返回的该列表未被使用），可按需随 `FUNCTION_DICT` 一并维护以保持一致。

### 3. `agent/tools/search_func.py` — 注册分类（可选）

核心函数的分类定义在 `_CORE_CATEGORIES`，将函数加入对应列表即可在函数目录中按分类显示：

```python
_CORE_CATEGORIES = {
    "Database": ["exe_sql"],
    "Data Loading": ["load_data"],
    "Data Analysis": ["explain_data"],
    "Visualization": ["get_save_image_path"],
    "MCP": ["exe_mcp"],
    # 新增分类：例如 "My Category": ["my_new_function"]
}
```

> 定义在 `custom_tools_def.py` 的函数无需在此登记：`_get_func_categories()` 会把 `CUSTOM_FUNC_NAMES`（由函数 `__module__` 推导）中未出现在核心分类里的函数自动归入 `Custom` 分类。既不在核心分类、又非自定义的核心函数会归入 `Other` 分类。分类列表中不在 `FUNCTION_DICT` 里的名字会被跳过、不留空标题（如 `exe_mcp` 仅在 `enable_mcp=true` 时才出现在目录中）。此 `Custom` 分类的函数集合与 `/api/tools/custom-functions` 接口返回的列表一致（该接口只列出 `CUSTOM_FUNC_NAMES` 中的函数）。

### 4. `agent/tools/get_function_info.py` — 设为重要函数（可选）

如果该函数应在每次代码生成时默认可用，添加到 `IMPORTANT_FUNC`（`get_function_info.py`）：

```python
IMPORTANT_FUNC = ["load_data", "get_save_image_path", "my_new_function"]
```

> `IMPORTANT_FUNC` 中的函数始终被包含在 `function_set` 中，即使 LLM 没有明确选择它们。

### 5. `agent/agent.py` — 模块级 import 注入（通常无需修改）

新函数**自身的依赖**（例如它内部 `import requests`、`import scipy`）由定义它的模块（`tools_def.py` / `custom_tools_def.py`）顶部的 import 承担，**不需要**改 `agent.py`。

只有当**生成的代码（LLM 写的代码）本身需要直接使用某个模块**时，才需要改两处：

- **a)** 在 `agent/agent.py` 中把 import 行加入 `IMPORTANT_MODULE`（标准库，缺省仅 `import math`）或 `THIRD_MODULE`（第三方及常用库）；系统会把这两组 import 行注入生成代码。
- **b)** 把该模块的根名（如 `scipy`）加入 `agent/tools/copilot/utils/sandbox/policy.py` 的 `ALLOWED_MODULE_ROOTS`。注入发生在沙箱校验之前（代码注入 → `execute_in_sandbox` → `policy.validate`），只改 `agent.py` 而不改 `policy.py`，注入的 `import X` 会被判为 `policy_violation` 而**拒绝执行**；`agent.py` 的启动 drift 检查只打印警告，不会兜底。

> 网络类模块（`requests`、`urllib`、`socket` 等）对生成代码是**禁止**的；生成代码需要联网时应通过自定义函数封装。

## 自定义函数的资源访问方式（LLM / 数据 / 网页）

自定义函数运行在沙箱子进程里，访问外部资源主要涉及 LLM、数据库、网络三类，另有受限的本地文件读写。下面给出各自的推荐写法（导入路径与 `agent/tools/custom_tools_def.py`、`agent/tools/map/` 等现有代码一致，可直接照抄）：

**1) LLM —— 用 `get_llm_dynamic()` 代理调用。** 子进程不持有 API key，调用会被自动转发回父进程（由父进程执行真实请求）：

```python
from agent.utils.llm_access.LLM import get_llm_dynamic
from utils.context_trim import call_with_context_retry

llm = get_llm_dynamic()                      # 模块级代理

def ask_llm(question: str) -> str:
    """
    ask_llm(question: str) -> str:
    把问题交给当前模型，返回回复文本。
    Returns the model reply as text.

    Args:
    - question (str): 提问内容。

    Returns:
    - str: 模型回复文本。
    """
    return call_with_context_retry(lambda level: question, llm).content
```

> 也可直接 `llm.chat.completions.create(model=..., messages=[...], extra_body=get_extra_body(...))`，见 `agent/tools/copilot/utils/call_llm_test.py` 的 `call_llm`。

**2) 数据 —— 用只读引擎 `read_only_engine`。** 只读 SQL 直接编写即可（已配置 `mysql_readonly` 时，写操作由只读账号拒绝；未配置时回退特权引擎、不保证只读，见下方说明）：

```python
import pandas as pd
from .tools_def import read_only_engine     # 已配置 mysql_readonly 时为只读账号，否则回退特权引擎

def query_data(sql: str) -> pd.DataFrame:
    """
    query_data(sql: str) -> pd.DataFrame:
    用只读账号执行 SELECT/SHOW，返回 DataFrame。
    Returns the query result as a DataFrame.

    Args:
    - sql (str): 只读 SQL。

    Returns:
    - pd.DataFrame: 查询结果。
    """
    with read_only_engine.connect() as conn:
        result = conn.exec_driver_sql(sql)
        return pd.DataFrame(result.fetchall(), columns=list(result.keys()))
```

> 用 `conn.exec_driver_sql(sql)` 而不是 `pd.read_sql(sql, engine)`：SQL 文本里的 `:xxx`（如 JSON 内容）会被误当绑定参数而报错（同 `read_db.execute_select`）。

> 前提是已配置 `mysql_readonly`：此时 `read_only_engine` 是只读账号，与 `exe_sql` 共用同一只读引擎及查询超时设置。未配置时 `read_only_engine` 回退为特权引擎 `engine`（见 `agent/tools/tools_def.py`），写操作不会失败，不能当作只读使用；而 `exe_sql` 依赖的 `read_engine` 此时为 `None`，会直接抛出明确的 `RuntimeError`（见 `agent/tools/copilot/utils/read_db.py`）。二者行为不同。

**3) 网页 —— 用 `requests`，但目标域名必须在 `config/sandbox.yaml` 的 `allow_hosts` 里：**

```python
import requests

def fetch_api(url: str) -> dict:
    """
    fetch_api(url: str) -> dict:
    请求外部接口并返回 JSON。
    Returns the response JSON as a dict.

    Args:
    - url (str): 完整 URL。

    Returns:
    - dict: 响应 JSON。
    """
    return requests.get(url, timeout=30).json()
```

```yaml
# config/sandbox.yaml
network:
  allow_hosts:
    - "api.example.com"     # ← 你的新域名（其子域后缀一并放行）
  allow_ports: [80, 443, 3306]
```

> 沙箱网络白名单只对**沙箱内**代码生效（生成代码与自定义函数）；`web_search` / `fetch_webpage` 作为 action 在主进程运行，不受此限制。机制细节（LLM 代理 / key 不进子进程、只读库、网络与文件白名单）见 [docs/code_execution_sandbox.md](code_execution_sandbox.md)。

## 函数 docstring 规范

系统在多个场景会**截取 docstring 的前几行**（不按完整 docstring 使用），因此前几行必须按规范填写：

| 场景 | 代码位置 | 截取方式 | 用途 |
|------|----------|----------|------|
| 函数目录（供 LLM 选函数） | `search_func.py` 的 `get_func_catalog_markdown` → `_get_func_desc` | `splitlines()[1:4]` | `explore_functions` 阶段给 LLM 的函数目录（签名 + 描述 + 第 3 个内容行） |
| 选中函数展示 | `search_func.py` 的 `get_func_docs_for` → `_get_func_desc` | `splitlines()[1:4]` | 选中函数的回显 / 前端展示 |
| 代码生成 | `agent.py` 的 `get_cot_code_prompt` | **完整 docstring** | 代码生成 prompt 中注入选中函数的完整 docstring |
| API 列表 | `get_function_info.py` 的 `FUNCTION_DESCRIPTION` | `splitlines()[1:4]` | `/api/tools/custom-functions` 的 `description` 字段 |

> 说明：
> - docstring 以换行开头，故 `splitlines()` 的第 0 项是空行，`[1:4]` 取到的是「第 1 个内容行（签名）+ 第 2 个内容行（描述）+ 第 3 个内容行」，共 3 行。
> - `get_func_summary_for_agent`（`search_func.py`，用 `splitlines()[3]`）当前**没有任何调用方**，其"函数摘要表 / Purpose 列"不是活跃渲染路径；若将来启用，第 3 个内容行会作为 Purpose。
> - `FUNCTION_DESCRIPTION` 曾被 `get_function_prompt` 用于"LLM 选函数"，但该入口当前无调用方（唯一调用点 `agent.py` 的 `get_function_info()` 用 `use_all_functions=True`）；现在的选函数走上面的"函数目录"。
> - `get_function_info(brief=True)` 用 `splitlines()[:3]`（空行 + 签名 + 描述），是可选分支，默认未启用。

以 `exe_sql` 为例（它没有额外的补充行，故第 3 个内容行就是 Returns 行）：

```
line 0: (空行)                                          ← docstring 以换行开头
line 1: exe_sql(sql: str) -> pd.DataFrame:            ← 第 1 个内容行，函数签名
line 2: Execute the sql query string. Must be used...  ← 第 2 个内容行，功能描述
line 3: Returns the query results in pandas DataFrame. ← 第 3 个内容行，会原样进入函数目录
```

> 第 3 个内容行会被"函数目录"原样使用，因此应写一句能独立成立的关键说明。现有函数（`exe_sql`、`load_data`、`explain_data` 等）都把它写成 `Returns ...` 一行。

### 完整格式

```python
def function_name(param1: Type1, param2: Type2 = default) -> ReturnType:
    """
    function_name(param1: Type1, param2: Type2 = default) -> ReturnType:
    一句话功能描述。
    Returns one-line summary of the result.

    Args:
    - param1 (Type1): 参数描述。
    - param2 (Type2, optional): 参数描述，默认值。

    Returns:
    - ReturnType: 返回值描述。
    returns None in case of error

    Example:
    ```python
        result = function_name(arg1, arg2)
        # Output(Type):
        # 示例输出
    ```
    """
    # 实现代码
    return result
```

**关键要求：**

- 第 1 个内容行必须是函数签名（含参数类型和返回类型）。
- 第 2 个内容行是一句话功能描述。
- 第 3 个内容行会被函数目录原样使用，写一句关键说明（推荐写成 `Returns ...`）。
- 必须包含 `Args`、`Returns`、`Example` 段落。
- 返回值类型标注要准确，LLM 据此决定如何调用。
- `returns None in case of error` 只是建议约定，并非强制：例如 `exe_sql` 采用抛异常风格，docstring 中明确说明出错时不返回 None。各函数按实际行为如实书写即可。

## 相关文件索引

| 文件 | 用途 |
|------|------|
| `agent/tools/tools_def.py` | 核心函数定义实现 |
| `agent/tools/custom_tools_def.py` | 自定义函数定义实现（`CUSTOM_FUNC_NAMES` 的来源） |
| `agent/tools/get_function_info.py` | 函数注册表（`FUNCTION_DICT`、`FUNCTION_IMPORT`、`IMPORTANT_FUNC`、`CUSTOM_FUNC_NAMES`、`FUNCTION_DESCRIPTION`） |
| `agent/tools/search_func.py` | 函数目录和搜索（`_CORE_CATEGORIES`、`get_func_catalog_markdown`、`_get_func_desc`、`get_func_summary_for_agent`） |
| `agent/agent.py` | 代码生成 prompt 构建（`get_cot_code_prompt`）、执行入口（`generate_and_execute_stream`）与模块级 import 注入（`IMPORTANT_MODULE` / `THIRD_MODULE`） |
| `agent/act.py` | 动作分发；`generate_and_execute` 路由到 `_act_generate_and_execute`，`explore_functions` 生成函数目录 |
| `agent/tools/copilot/utils/code_executor.py` | 代码执行（沙箱 / 主进程回退） |
| `agent/tools/copilot/utils/sandbox/runner.py` | 沙箱子进程：构建白名单命名空间并 `exec` 生成代码 |
| `agent/tools/copilot/utils/sandbox/policy.py` | 生成代码 AST 白名单（`ALLOWED_MODULE_ROOTS` / `BLOCKED_MODULE_ROOTS`） |
| `agent/tools/copilot/utils/code_insert.py` | 在 `func` 内注入导入行（注入内容为 `agent/agent.py` 的 `IMPORTANT_MODULE` / `THIRD_MODULE`） |
