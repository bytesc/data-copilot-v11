# 如何新增可用函数（generate_and_execute）

以下步骤说明如何在 `generate_and_execute` 的代码生成阶段中添加新的可用函数。

## custom function 怎么访问 LLM / 数据 / 网页（必读）

custom function 运行在沙箱子进程里，访问外部资源只有三条通道。下面给出各自可照抄的写法（均来自 `agent/tools/custom_tools_def.py` 的现有代码）：

**1) LLM — 只能用 `get_llm_dynamic()` 代理调。** 子进程没有 key，调用会被自动转发回父进程：

```python
from agent.utils.llm_access.LLM import get_llm_dynamic
from utils.context_trim import call_with_context_retry

llm = get_llm_dynamic()                      # 模块级代理

def ask_llm(question: str) -> str:
    """
    ask_llm(question: str) -> str:
    把问题交给当前模型，返回回复文本。

    Args:
    - question (str): 提问内容。

    Returns:
    - str: 模型回复文本。
    """
    return call_with_context_retry(lambda level: question, llm).content
```

> 也可直接 `llm.chat.completions.create(model=..., messages=[...], extra_body=get_extra_body(...))`，见 `agent/tools/copilot/utils/call_llm_test.py` 的 `call_llm`。

**2) 数据 — 用注入的 engine（只读），SQL 随便写：**

```python
import pandas as pd
from .tools_def import read_only_engine     # 沙箱内只有只读账号

def query_data(sql: str) -> pd.DataFrame:
    """
    query_data(sql: str) -> pd.DataFrame:
    用只读账号执行 SELECT/SHOW，返回 DataFrame。

    Args:
    - sql (str): 只读 SQL。

    Returns:
    - pd.DataFrame: 查询结果。
    """
    return pd.read_sql(sql, read_only_engine)
```

**3) 网页 — `requests` 随便用，但域名必须在 `config/sandbox.yaml` 的 `allow_hosts` 里：**

```python
import requests

def fetch_api(url: str) -> dict:
    """
    fetch_api(url: str) -> dict:
    请求外部接口并返回 JSON。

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

> 机制细节（LLM 代理 / key 不进子进程、只读库、网络与文件白名单）见 [docs/code_execution_sandbox.md](code_execution_sandbox.md)。

## 流程概述

```
Think → Action → Act(generate_and_execute) → Code Generation → Code Execution
```

- **Think / Action** 阶段：`get_func_summary_for_agent()`（`agent/tools/search_func.py`）只被 `agent/act.py` import 但从未调用，其结果也未注入任何 prompt（死导入/死变量）；LLM 实际看到的函数目录来自 `explore_functions` act 提示词中的 `get_func_catalog_markdown()`（`agent/act.py`），以及 `BRIEF_INFO` 中硬编码的 Function Brief（`agent/tools/base_knowledge/get_base_knowledge.py`）。
- **Act 阶段**：`act.py` 将 `selected_fields` 传递给 `agent.py` 中的 `generate_and_execute_stream()`；选中的函数通过 blackboard 的 `functions.selected_functions` 区域传递，由 `get_cot_code_prompt()` 读取（`agent/agent.py`）。
- **Code Generation 阶段**：`agent.py` 中的 `get_cot_code_prompt()` 将选中函数的完整 docstring 注入 LLM prompt，LLM 生成带 `def func():` 的 Python 代码。
- **Code Execution 阶段**：`code_executor.py` 默认把代码交给一次性沙箱子进程执行（`enable_code_sandbox=true`，真正的 `exec` 在 `agent/tools/copilot/utils/sandbox/runner.py` 的白名单命名空间中进行）；设为 `false` 时才回退到主进程内直接 `exec`（`_execute_in_process`）。两条路径下，`code_insert.py` 都只注入**模块级** import（`IMPORTANT_MODULE` / `THIRD_MODULE`，见 `agent/agent.py`）。**工具函数本身不靠 import 注入**——执行命名空间已预绑定全部 `FUNCTION_DICT` 函数，生成代码直接调用函数名即可（见 [docs/code_execution_sandbox.md](code_execution_sandbox.md)）。

## 步骤概览

| 步骤 | 文件 | 修改内容 |
|------|------|----------|
| 1 | `agent/tools/tools_def.py`（核心）或 `agent/tools/custom_tools_def.py`（自定义） | 定义 Python 函数（含 docstring） |
| 2 | `agent/tools/get_function_info.py` | 注册到 `FUNCTION_DICT`（决定函数是否暴露给 LLM 与执行命名空间；自定义函数由 `CUSTOM_FUNC_NAMES` 自动识别）。`FUNCTION_IMPORT` 目前**不再参与代码注入**，登记它无实际效果（见下方说明） |
| 3 | `agent/tools/search_func.py` | 加入 `_CORE_CATEGORIES` 分类（可选；自定义函数自动进入 `Custom` 分类） |
| 4 | `agent/tools/get_function_info.py` | 添加到 `IMPORTANT_FUNC`（可选） |
| 5 | `agent/agent.py` | 检查是否需要更新 prompt 或模块级 import 注入（`IMPORTANT_MODULE` / `THIRD_MODULE`） |

## 详细步骤

### 1. 定义函数（`agent/tools/tools_def.py` 或 `agent/tools/custom_tools_def.py`）

核心函数定义在 `agent/tools/tools_def.py`；自定义/扩展函数定义在 `agent/tools/custom_tools_def.py`。docstring 必须严格遵循以下格式，因为 LLM 通过 docstring 理解函数签名和用途：

```python
def my_new_function(param1: str, param2: int = 10) -> pd.DataFrame:
    """
    my_new_function(param1: str, param2: int = 10) -> pd.DataFrame:
    对数据执行某种处理操作，返回处理后的 DataFrame。
    返回 None 表示出错。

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

**关键要求：**
- docstring 第一行必须是函数签名（含参数类型和返回类型）。
- 第二行是功能描述。
- 必须包含 `Args`、`Returns`、`Example` 段落。
- 返回值类型标注要准确，LLM 据此决定如何调用。
- "返回 None 表示出错"（`returns None in case of error`）只是建议约定，**并非强制**：例如 `exe_sql`（`agent/tools/tools_def.py`）采用抛异常风格，docstring 中明确说明出错时不返回 None。各函数按实际行为如实书写即可；上述截取规则只依赖前几行的位置（签名/描述/Returns），不依赖 None 约定。

### docstring 前三行的特殊作用

系统在多个场景下会截取 docstring 前几行，**不按完整 docstring 使用**，因此前三行必须正确填写：

| 场景 | 代码位置 | 截取方式 | 用途 |
|------|----------|----------|------|
| 函数选择（`FUNCTION_DESCRIPTION`） | `get_function_info.py` 的 `FUNCTION_DESCRIPTION` | `splitlines()[1:4]`（docstring 以空行开头，故为签名行 + 描述行 + Returns 行） | LLM 选择函数时的简短描述 |
| 函数目录（`get_func_catalog_markdown` / `_get_func_desc`） | `search_func.py` 的 `_get_func_desc` | `splitlines()[1:4]`（同上） | 展示给 LLM 的函数目录 |
| 函数摘要表（`Purpose` 列） | `search_func.py` 的 `get_func_summary_for_agent` | `splitlines()[3]`（第 4 行，即 Returns 描述行） | Think/Action 阶段函数摘要表的 Purpose 列 |
| 代码生成（brief 模式） | `get_function_info.py` 的 `get_function_info` | `splitlines()[:3]`（第 1~3 行，即空行 + 签名行 + 描述行） | 代码生成 prompt 中的函数简介。brief 模式当前未被调用：唯一的外部调用是 `agent/agent.py` 的 `get_function_info(question, llm, use_all_functions=True)`（brief 默认 False），代码生成实际注入的是完整 docstring |

以 `exe_sql` 为例，其 docstring 各行的使用情况：

```
line 0: (空行)                                          ← 因 docstring 以空行开头，[:3] 时会一并展示
line 1: exe_sql(sql: str) -> pd.DataFrame:            ← [1:4] 和 [:3] 时展示，作为函数签名
line 2: Execute the sql query string. Must be used...  ← [1:4] 和 [:3] 时展示，功能描述
line 3: Returns the query results in pandas DataFrame. ← [1:4] 时展示；splitlines()[3] 时作为 Purpose 列
```

> **注意：** `doc_lines[3]`（第 4 行）是 Returns 描述行，因此摘要表的 `Purpose` 列 **并非为空**，而是显示该行内容。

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

**c) `FUNCTION_IMPORT`（当前不再用于注入，登记无实际效果）**

`FUNCTION_IMPORT` 历史上用于把 `from agent.tools... import ...` 注入到 LLM 生成的代码中。**该注入已移除**：生成的代码不再接受工具 import（沙箱 AST 策略 `agent/tools/copilot/utils/sandbox/policy.py` 明确拒绝 `import agent.*`），函数可用性改由**执行命名空间**提供：

- 沙箱路径（默认，`enable_code_sandbox: true`）：`agent/tools/copilot/utils/sandbox/runner.py` 的 `_build_namespace()` 执行 `namespace.update(FUNCTION_DICT)` 后再 `exec(code, namespace)`，把 `FUNCTION_DICT` 中全部函数连同 `pd / np / plt / ...` 预绑定为全局名；
- 非沙箱回退（`enable_code_sandbox: false`）：`agent/tools/copilot/utils/code_executor.py` 通过 `from agent.tools.tools_def import *` 把核心工具与库放进模块 globals 再 `exec`（注意该回退只带出 `tools_def` 里的核心函数，不含 `custom_tools_def` 的自定义函数）。

因此**只要把函数注册进 `FUNCTION_DICT`（步骤 b），它就会在生成代码中可用，无需在任何地方写 import**。`FUNCTION_IMPORT` 可以照旧维护以保持一致，但它当前是死代码，不参与注入。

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

> 定义在 `custom_tools_def.py` 的函数无需在此登记：`_get_func_categories()` 会把 `CUSTOM_FUNC_NAMES`（由函数 `__module__` 推导）中未出现在核心分类里的函数自动归入 `Custom` 分类。分类列表中不在 `FUNCTION_DICT` 里的名字会被跳过、不留空标题（如 `exe_mcp` 仅在 `enable_mcp=true` 时才出现在目录中）。该分类与 `/api/tools/custom-functions` 接口（只列出 `CUSTOM_FUNC_NAMES` 中的函数）一致。

### 4. `agent/tools/get_function_info.py` — 设为重要函数（可选）

如果该函数应在每次代码生成时默认可用，添加到 `IMPORTANT_FUNC`（`get_function_info.py`）：

```python
IMPORTANT_FUNC = ["load_data", "get_save_image_path", "my_new_function"]
```

> `IMPORTANT_FUNC` 中的函数始终被包含在 `function_set` 中，即使 LLM 没有明确选择它们。

### 5. `agent/agent.py` — 检查 prompt 和模块级 import 注入

通常不需要修改 `agent.py`，但以下情况需要检查：

- **函数依赖第三方库**：如果新函数使用了 `tools_def.py` 之外的第三方模块，需要在 `agent/agent.py` 中将 import 语句添加到 `IMPORTANT_MODULE` 或 `THIRD_MODULE`，确保生成代码时自动注入（仅模块级 import；工具函数名由执行命名空间提供，无需在此登记）。
- **函数需要数据库上下文**：如果函数涉及数据库查询，检查 `agent/agent.py` 中 `get_cot_code_prompt()` 的数据库上下文注入逻辑。

## 函数定义的完整格式规范

```python
def function_name(param1: Type1, param2: Type2 = default) -> ReturnType:
    """
    function_name(param1: Type1, param2: Type2 = default) -> ReturnType:
    一句话功能描述。
    补充说明（可选）。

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

以上为推荐格式；其中 "returns None in case of error" 是建议约定而非强制（如 `exe_sql` 采用抛异常风格，出错时不返回 None，docstring 如实描述即可）。

## 相关文件索引

| 文件 | 用途 |
|------|------|
| `agent/tools/tools_def.py` | 核心函数定义实现 |
| `agent/tools/custom_tools_def.py` | 自定义函数定义实现（`CUSTOM_FUNC_NAMES` 的来源） |
| `agent/tools/get_function_info.py` | 函数注册表（`FUNCTION_DICT`、`FUNCTION_IMPORT`、`IMPORTANT_FUNC`、`CUSTOM_FUNC_NAMES`） |
| `agent/tools/search_func.py` | 函数目录和搜索（`_CORE_CATEGORIES`、`get_func_summary_for_agent`） |
| `agent/agent.py` | 代码生成 prompt 构建（`get_cot_code_prompt`）和执行入口（`generate_and_execute_stream`） |
| `agent/act.py` | 动作分发，`generate_and_execute` 路由到 `_act_generate_and_execute` |
| `agent/tools/copilot/utils/code_executor.py` | 代码执行（`exec()`） |
| `agent/tools/copilot/utils/code_insert.py` | 模块级 import 注入（`IMPORTANT_MODULE` / `THIRD_MODULE`） |