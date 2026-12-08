import contextvars
import os
import threading

from openai import OpenAI
from utils.get_config import config_data
from .get_api import get_api_key_from_file

# 默认 key 文件名：模型未配置 key_file 时使用该文件
DEFAULT_KEY_FILE = "api_key_openai.txt"
# key 文件所在目录（相对项目根目录）
KEY_FILE_DIR = os.path.join("agent", "utils", "llm_access")


def _normalize_reasoning_effort(value):
    """把配置中的 reasoning_effort 统一成去重后的字符串列表。"""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    options = []
    for item in value:
        text = str(item).strip()
        if text and text not in options:
            options.append(text)
    return options


def _normalize_style_temperature(value):
    """把 {样式名: 温度} 字典标准化为按配置顺序排列的字典。"""
    if not isinstance(value, dict):
        return {}
    styles = {}
    for name, temp in value.items():
        label = str(name).strip()
        if not label:
            continue
        try:
            styles[label] = float(temp)
        except (TypeError, ValueError):
            continue
    return styles


def _normalize_bool(value):
    """把配置中的布尔开关标准化为 True/False。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _build_model_configs():
    models = config_data.get("llm_models") or []
    built = []
    for i, m in enumerate(models):
        built.append({
            "id": str(m.get("id") or m.get("name") or f"model_{i}"),
            "name": m.get("name") or m.get("model") or f"Model {i + 1}",
            "model": m.get("model") or "",
            "url": m.get("url") or "",
            "key_file": m.get("key_file") or DEFAULT_KEY_FILE,
            "reasoning_effort": _normalize_reasoning_effort(m.get("reasoning_effort")),
            "style_temperature": _normalize_style_temperature(m.get("style_temperature")),
            "supports_images": _normalize_bool(m.get("supports_images", False)),
            "extra_params": m.get("extra_params") or {},
        })
    return built


MODEL_CONFIGS = _build_model_configs()

_lock = threading.Lock()
_DEFAULT_MODEL_ID = MODEL_CONFIGS[0]["id"] if MODEL_CONFIGS else None
_DEFAULT_REASONING_EFFORT = (
    MODEL_CONFIGS[0]["reasoning_effort"][0]
    if MODEL_CONFIGS and MODEL_CONFIGS[0]["reasoning_effort"]
    else ""
)

# 选择状态按请求隔离（来自前端每次请求携带的参数），后端不做持久化，
# 避免多个用户选择不同模型时互相覆盖。
_current_model_id_var = contextvars.ContextVar(
    "llm_current_model_id", default=_DEFAULT_MODEL_ID
)
_current_reasoning_effort_var = contextvars.ContextVar(
    "llm_current_reasoning_effort", default=_DEFAULT_REASONING_EFFORT
)
# Style 默认 Default（空字符串，不额外上传 temperature）
_current_style_var = contextvars.ContextVar("llm_current_style", default="")
# 是否随请求上传 blackboard 图片；None 表示按模型能力取默认值
_current_use_images_var = contextvars.ContextVar("llm_current_use_images", default=None)
# 当前请求的会话 ID（可能为空）；由 HTTP 中间件从请求体写入，供 LLM 调用日志读取。
_current_session_id_var = contextvars.ContextVar("llm_current_session_id", default="")
# 当前 LLM 调用所属阶段（think/action/act/observe/generate-document/...），由 HTTP
# 中间件按请求路径写入；供多模态图片降采样策略判断是否处于 observe 阶段。
_current_phase_var = contextvars.ContextVar("llm_current_phase", default="")
_clients = {}


def _default_use_images(cfg):
    return bool(cfg and cfg.get("supports_images"))


def apply_request_selection(model_id=None, reasoning_effort=None, style=None, use_images=None):
    """按前端本次请求携带的值设置上下文，不写入全局共享状态。

    None 表示请求未携带该字段，此时使用模型默认值；空字符串表示 Default。
    """
    cfg = get_model_config(model_id) if model_id else None
    if cfg is None:
        cfg = MODEL_CONFIGS[0] if MODEL_CONFIGS else None
    if cfg is None:
        _current_model_id_var.set(None)
        _current_reasoning_effort_var.set("")
        _current_style_var.set("")
        _current_use_images_var.set(False)
        return
    _current_model_id_var.set(cfg["id"])

    if reasoning_effort is None:
        effort = _default_reasoning_effort(cfg)
    elif reasoning_effort == "" or reasoning_effort in cfg["reasoning_effort"]:
        effort = reasoning_effort
    else:
        effort = _default_reasoning_effort(cfg)
    _current_reasoning_effort_var.set(effort)

    if style is None or style == "" or style in cfg["style_temperature"]:
        current_style = style or ""
    else:
        current_style = ""
    _current_style_var.set(current_style)

    if use_images is None:
        use_images_value = _default_use_images(cfg)
    else:
        use_images_value = _normalize_bool(use_images) and cfg["supports_images"]
    _current_use_images_var.set(use_images_value)


def _default_reasoning_effort(cfg):
    options = cfg.get("reasoning_effort") or []
    return options[0] if options else ""


def list_model_configs():
    """供前端展示的模型列表（不暴露 key 文件、上游 url 等敏感信息）"""
    current_id = get_current_model_id()
    current_effort = get_current_reasoning_effort()
    current_style = get_current_style()
    return [
        {
            "id": m["id"],
            "name": m["name"],
            "model": m["model"],
            "reasoning_effort_options": list(m["reasoning_effort"]),
            "reasoning_effort_selected": current_effort if m["id"] == current_id else "",
            "style_options": list(m["style_temperature"].keys()),
            "style_selected": current_style if m["id"] == current_id else "",
            "supports_images": bool(m["supports_images"]),
        }
        for m in MODEL_CONFIGS
    ]


def get_model_config(model_id=None):
    """获取指定 id（默认当前）模型的完整配置；未指定或指定第一个模型时返回默认（第一个）模型"""
    if model_id is None:
        target = get_current_model_id()
    else:
        target = str(model_id)
        if target == "":
            target = MODEL_CONFIGS[0]["id"] if MODEL_CONFIGS else None
    for m in MODEL_CONFIGS:
        if m["id"] == target:
            return m
    return None


def model_supports_images(model_id=None):
    """当前（或指定）模型是否支持图片多模态输入。"""
    cfg = get_model_config(model_id)
    return bool(cfg and cfg.get("supports_images"))


def get_current_model_id():
    return _current_model_id_var.get()


def get_current_reasoning_effort():
    """当前 Depth 值；空字符串表示 Default（不上传该参数）"""
    return _current_reasoning_effort_var.get()


def get_current_style():
    """当前 Style 名称；空字符串表示 Default（不上传 temperature）"""
    return _current_style_var.get()


def get_current_use_images():
    """本次请求是否上传 blackboard 图片；未显式设置时按当前模型能力决定。"""
    value = _current_use_images_var.get()
    if value is None:
        return model_supports_images()
    return bool(value)


def set_current_session_id(session_id):
    """记录本次请求的会话 ID，供 LLM 调用日志使用（可为空）。"""
    _current_session_id_var.set(session_id or "")


def get_current_session_id():
    """当前请求的会话 ID；无会话时返回 None。"""
    return _current_session_id_var.get() or None


def set_current_phase(phase):
    """记录本次请求所属的 LLM 阶段（如 think/action/act/observe）；可为空。"""
    _current_phase_var.set(phase or "")


def get_current_phase():
    """当前请求所属的 LLM 阶段；未知时为空字符串。"""
    return _current_phase_var.get()


def get_extra_body(model_id=None):
    """合并本次请求的 extra_body：先放页面选择，再用 extra_params 覆盖。

    Depth -> reasoning_effort；Style -> temperature。
    Default（空字符串）不会写入对应字段。extra_params 中同名字段优先级更高。
    """
    cfg = get_model_config(model_id)
    if cfg is None:
        return {}
    body = {}
    is_current = model_id is None or str(model_id) == get_current_model_id()
    effort = get_current_reasoning_effort() if is_current else ""
    if effort and effort in cfg["reasoning_effort"]:
        body["reasoning_effort"] = effort
    style = get_current_style() if is_current else ""
    if style and style in cfg["style_temperature"]:
        body["temperature"] = cfg["style_temperature"][style]
    body.update(cfg.get("extra_params") or {})
    return body


def _get_client(model_id=None):
    cfg = get_model_config(model_id)
    if cfg is None:
        raise ValueError("No LLM model configured")
    cid = cfg["id"]
    client = _clients.get(cid)
    if client is None:
        with _lock:
            # Double-checked locking: another thread may have created the
            # client while we were waiting for the lock.
            client = _clients.get(cid)
            if client is None:
                key_path = os.path.join(KEY_FILE_DIR, cfg["key_file"])
                client = OpenAI(api_key=get_api_key_from_file(key_path), base_url=cfg["url"])
                _clients[cid] = client
    return client


def get_llm(model_id=None):
    """返回指定（默认当前）模型的 OpenAI client"""
    return _get_client(model_id)


class DynamicLLM:
    """代理对象：始终委托给当前选中模型的 OpenAI client，实现运行时无缝切换模型。

    Resolution reads the per-request model selection from the contextvar and
    then goes through the per-model-id client cache. It must NOT cache the
    resolved client on ``self``: ``llm`` is a process-wide singleton, so an
    instance attribute would be shared across concurrent requests and one
    request could return another request's client (wrong base_url / api_key).
    """

    def _resolve(self):
        cfg = get_model_config()
        if cfg is None:
            raise ValueError("No LLM model configured")
        return _get_client(cfg["id"])

    def __getattr__(self, name):
        # Only forward real client access; keep private attribute lookups from
        # recursing into the proxy.
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._resolve(), name)


def get_llm_dynamic():
    """返回可动态切换模型的 llm 代理，替代各处固定的 get_llm()"""
    return DynamicLLM()
