import json
import traceback
from typing import List, Optional, Dict, Any

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from agent.tools.base_knowledge.get_base_knowledge import BRIEF_INFO, ACTION_GUIDE
from agent.tools.tools_def import llm
from data_access.observe_log import log_observe_session
from data_access.session_log import record_session_operation
from utils.front_utils import history_to_text
from utils.prompt_guard import UNTRUSTED_DATA_NOTICE
from utils.blackboard import blackboard_section, blackboard_input_images_from_history
from utils.context_trim import prepare_trimmed_context, save_session_step, parse_json_raw, parse_json, stream_with_context_retry
from utils.get_config import config_data
from utils.perf_log import perf_api

router = APIRouter()

ENABLE_MCP = config_data.get('enable_mcp', True)
ENABLE_BASE_KNOWLEDGE = config_data.get('enable_base_knowledge', True)
ENABLE_WEB_SEARCH = config_data.get('enable_web_search', True)
ENABLE_FETCH_URL = config_data.get('enable_fetch_url', True)

VALID_ACTIONS = [
    "explore_schema", "explore_functions",
    "generate_and_execute",
    "ask_question", "ask_choice",
    "summary_and_pause", "attempt_completion",
    "generate_document",
    "select_images",
]
if ENABLE_BASE_KNOWLEDGE:
    VALID_ACTIONS.append("explore_base_knowledge")
if ENABLE_WEB_SEARCH:
    VALID_ACTIONS.append("web_search")
if ENABLE_FETCH_URL:
    VALID_ACTIONS.append("fetch_webpage")
if ENABLE_MCP:
    VALID_ACTIONS.extend(["explore_mcp", "exe_mcp"])


class ActionInput(BaseModel):
    question: str
    session_id: Optional[str] = None
    conversation_history: Optional[List[dict]] = None


_ACTION_DESCRIPTIONS = {
    "explore_schema": """- explore_schema: {"action": "explore_schema", "keyword": "..."}
  Explore the database schema and structure. Optional keyword hints the LLM to focus on specific tables/columns. Running it writes/overwrites the DB region of the blackboard; re-run it when the user's data requirements change. Not used to query data, you should use `generate_and_execute` to exe_sql.""",
    "explore_functions": """- explore_functions: {"action": "explore_functions", "keyword": "..."}
  Explore the available function catalog. Optional keyword hints the LLM to focus on relevant functions. Running it writes/overwrites the FUNC region of the blackboard; re-run it when the user's requirements change. Use `explore_functions` for more available functions. Then use `generate_and_execute` action to call.""",
    "generate_and_execute": """- generate_and_execute: {"action": "generate_and_execute", "research_guide": "..."}
  Decide to execute code that calls functions. The function names are read from the FUNC region of the blackboard (selected by `explore_functions`); do NOT include a "funcs" field. The actual code will be generated in the next phase. Do NOT include any code or "code" field in the JSON output.
  research_guide: Optional natural language description of what data to search for and what images/charts to generate. Include details like chart types, data sources, labels, colors, and axis sorting. This guides the code generation phase to produce the correct visualizations. Use this when the task requires specific charts or images. If the user only asks to view, observe, or describe an existing image, do NOT regenerate it; use `select_images` with the exact existing filename instead.""",
    "ask_question": """- ask_question: {"action": "ask_question", "text": "Your question or short reply for the user here..."}
  Ask the user a question, or send a short polite reply when no data work is needed. Use it when you need information from the user, or to respond to a greeting, thanks, or chit-chat.""",
    "ask_choice": """- ask_choice: {"action": "ask_choice", "text": "Your question here...", "choices": ["option1", "option2"]}
  Give user some choices to choice only one of them.""",
    "summary_and_pause": """- summary_and_pause: {"action": "summary_and_pause", "text": "Your progress summary here..."}
  Output some text and stop the pipeline.""",
    "attempt_completion": """- attempt_completion: {"action": "attempt_completion", "text": "Your final results here..."}
  Output some text and stop the pipeline in case of completion.""",
    "generate_document": """- generate_document: {"action": "generate_document", "title": "report_title"}
  Generate a complete business summary document based on the full conversation history. The title specifies the document title. The document is always saved as .md, with .docx and .pdf generated on a best-effort basis. Use this when the user asks to generate a report or document.""",
    "select_images": """- select_images: {"action": "select_images", "images": [{"path": "xxx.png", "reason": "..."}]}
  Overwrite the SELECTED IMAGES region with images the LLM should keep seeing. Each item needs `path` (a local tmp_imgs filename or http(s) image URL) and a one-sentence `reason`, chosen only from images appearing in this conversation (current RECENT_GENERATED_IMAGES region, earlier `generate_and_execute` results, attachments, or context URLs); never invent paths. The RECENT_GENERATED_IMAGES region only keeps the latest execution's images, so earlier images remain selectable even if absent from it (extract the filename from markdown URLs like `.../tmp_imgs/xxx.png`). When the user asks to view/observe/describe an image, select it this cycle and describe it next cycle. Re-run when the selection changes; skip if the region already has the same paths. Batch with explore actions only, never with user-interaction actions.""",
}

if ENABLE_BASE_KNOWLEDGE:
    _ACTION_DESCRIPTIONS["explore_base_knowledge"] = """- explore_base_knowledge: {"action": "explore_base_knowledge", "keyword": "..."}
  Explore the base knowledge (business domain knowledge and rules). Optional keyword hints the LLM to focus on specific knowledge entries. Running it writes/overwrites the KNOWLEDGE region of the blackboard; re-run it when the user's requirements or domain context change. Use this to retrieve relevant business context, domain rules, or background knowledge from the knowledge base."""

if ENABLE_WEB_SEARCH:
    _ACTION_DESCRIPTIONS["web_search"] = """- web_search: {"action": "web_search", "query": "search query (required)", "max_results": 10}
  Search the web using DuckDuckGo. `query` is required: omitting it fails the action (there is no context fallback). Use this when the user asks for real-time information, news, facts, or context not available in the local database. Treat web results as supplementary reference to cite with their source; data analysis itself must be based on the local database. Returns a list of results with title, URL, and snippet. Optionally set max_results (default 10, max 50) to control how many results to return."""

if ENABLE_FETCH_URL:
    _ACTION_DESCRIPTIONS["fetch_webpage"] = """- fetch_webpage: {"action": "fetch_webpage", "urls": ["https://example.com/a", "https://example.com/b"], "max_length": 10000}
   Fetch and extract the main text content of one or more webpages IN PARALLEL. Use this after `web_search` to read the full content of promising results. `urls` is REQUIRED (an array of 1-10 URLs from previous search results; a single "url" string is also accepted) — omitting both fails the action, there is no context fallback. max_length controls max characters returned per page (default 10000)."""

if ENABLE_MCP:
    _ACTION_DESCRIPTIONS["explore_mcp"] = """- explore_mcp: {"action": "explore_mcp", "keyword": "..."}
   Explore available tools from all configured MCP (Model Context Protocol) servers. Optional keyword hints the LLM to focus on relevant tools. Running it writes/overwrites the MCP region of the blackboard; re-run it when the user's requirements change. Returns a list of available tools with their server, descriptions and parameter schemas. Use this to discover what capabilities MCP servers offer. Then use `exe_mcp` action to call a specific tool."""
    _ACTION_DESCRIPTIONS["exe_mcp"] = """- exe_mcp: {"action": "exe_mcp", "server": "server_name", "tool": "tool_name", "params": {"key": "value"}}
   Execute one or more tools on MCP servers. Single tool format: use "server", "tool", "params" fields. Multi-tool format: use "tools" array:
   {"action": "exe_mcp", "tools": [{"server": "...", "tool": "...", "params": {...}}, ...]}
   All tools are executed sequentially and results are returned together."""

ACTIONS_BODY = "\n\n".join(_ACTION_DESCRIPTIONS[a] for a in VALID_ACTIONS)


def _action_brief(description: str) -> str:
    """Return an action's name + prose, dropping its JSON output template.

    Think/Observe only need to know which actions exist. The ``{"action": ...}``
    templates are the Action phase's own output format; injecting them into
    Think/Observe lets the model copy the wrong JSON schema instead of the
    required ``{"description", "todo"}`` plan.
    """
    lines = description.split("\n")
    name = lines[0].split(": {", 1)[0].rstrip()
    body = [line.rstrip() for line in lines[1:] if not line.strip().startswith("{")]
    if not body:
        return f"{name}:"
    return "\n".join([f"{name}: {body[0].strip()}"] + body[1:])


# Reference-only action list for Think/Observe: names + prose, no JSON schemas.
ACTIONS_BRIEF = "\n\n".join(_action_brief(_ACTION_DESCRIPTIONS[a]) for a in VALID_ACTIONS)

_GROUP_1_ACTIONS = ["explore_schema", "explore_functions", "select_images"]
if ENABLE_BASE_KNOWLEDGE:
    _GROUP_1_ACTIONS.append("explore_base_knowledge")
if ENABLE_MCP:
    _GROUP_1_ACTIONS.append("explore_mcp")

_GROUP_2_ACTIONS = ["ask_question", "ask_choice"]

# Single-action-only actions. ``summary_and_pause`` / ``attempt_completion`` end
# the cycle like any other terminal action, so they live here (not in Group 2):
# they must be output as a lone ``{"action": ...}`` and never inside an
# ``actions`` array.
_OTHER_ACTIONS = ["generate_and_execute", "generate_document",
                  "summary_and_pause", "attempt_completion"]
if ENABLE_WEB_SEARCH:
    _OTHER_ACTIONS.append("web_search")
if ENABLE_FETCH_URL:
    _OTHER_ACTIONS.append("fetch_webpage")
if ENABLE_MCP:
    _OTHER_ACTIONS.append("exe_mcp")

ACTIONS = f"""
{ACTIONS_BODY}

MULTI-ACTION SUPPORT:
You can output MULTIPLE actions in one cycle by using an "actions" array instead of a single "action". Example:
{{"actions": [{{"action": "explore_schema"}}, {{"action": "explore_functions"}}]}}

GROUPING RULES:
- Group 1 (Explore & Image Selection, batchable): {', '.join(_GROUP_1_ACTIONS)}. These can be batched together.
- Group 2 (User Asking, batchable): {', '.join(_GROUP_2_ACTIONS)}. These two may be batched together.
- Group 1 and Group 2 CANNOT be mixed in the same "actions" array. In particular, NEVER output `select_images` together with `ask_question` or `ask_choice`.
- Single-action only ({', '.join(_OTHER_ACTIONS)}): each of these must be output as ONE action, i.e. `{{"action": "..."}}`. NEVER put any of them inside an "actions" array, with or without other actions. In particular, `summary_and_pause` and `attempt_completion` end the cycle and must always be output alone, never batched with `ask_question`/`ask_choice` or anything else.
- Correct: {{"actions": [{{"action": "explore_schema"}}, {{"action": "select_images", "images": [...]}}]}}
- Correct: {{"actions": [{{"action": "ask_question", "text": "..."}}, {{"action": "ask_choice", "text": "..."}}]}}
- Correct: {{"action": "attempt_completion", "text": "..."}}
- Correct: {{"action": "summary_and_pause", "text": "..."}}
- INVALID: {{"actions": [{{"action": "ask_question", "text": "..."}}, {{"action": "attempt_completion", "text": "..."}}]}}  (ending action batched with an asking action)
- INVALID: {{"actions": [{{"action": "select_images", "images": [...]}}, {{"action": "ask_question", "text": "..."}}]}}
- INVALID: {{"actions": [{{"action": "generate_and_execute", "research_guide": "..."}}, {{"action": "explore_schema"}}]}}  (single-action-only action inside a batch)
"""

_DECISION_RULES = [
    "If the plan is complete or no further actions are needed, choose attempt_completion — unless the user asked to generate or produce a report/document file (then choose generate_document), or the request is just a greeting, thanks, or chit-chat that expects no substantive content (then choose ask_question or ask_choice with a polite reply; see the empty-todo rule below).",
    "If the plan has an empty todo list, choose the action by the user's intent: use attempt_completion when the user expects content back as the final answer inside the conversation (e.g., an in-chat summary, conclusion, or report of results already in the conversation); if the user asks to generate or produce a report/document file, use generate_document instead of attempt_completion; use ask_question (or ask_choice) with a polite response only when the request is just a greeting, thanks, or chit-chat that expects no substantive content.",
    "If you need to ask the user something, choose ask_question or ask_choice.",
    "If you want to pause and show progress, choose summary_and_pause.",
    "`summary_and_pause` and `attempt_completion` are single-action only: never place them inside an \"actions\" array. Which actions may be batched is defined by the GROUPING RULES above; never mix Group 1 and Group 2.",
    "`generate_and_execute` is the major action to solve complex problems.",
    "`explore_schema` returns all relevant data structure and schema in the database at a time based on previous context. DO NOT try to perform two explore_schema with the same consecutively.",
    "`explore_functions` returns all relevant available python function catalog at a time based on previous context. DO NOT try to perform two explore_functions with the same consecutively.",
    "When you have multiple actions that are independent and belong to the same group, use the \"actions\" array to output them together. This is more efficient than executing them one by one. For example, if you need to explore both schema and functions, output both in one cycle.",
    "`select_images` overwrites the SELECTED IMAGES region with images from this conversation; earlier images stay valid even if absent from the current RECENT_GENERATED_IMAGES region. Re-run it only when the selection actually changes.",
    "If the user asks to look at, observe, describe, or inspect an image, you MUST use `select_images` with the exact image filename in the current cycle and must NOT use `generate_and_execute` or any user-interaction action in the same cycle. Do not answer from text memory and do not claim to have viewed an image that has not been selected. When the user refers to an image by order or description, use the exact filename from the conversation; never substitute a regenerated or different image.",
    "After selecting an image for review, the next cycle should describe what you actually see in the image (layout, labels, legend, readability, issues) instead of repeating an earlier text-only analysis. Then use ask_question/ask_choice to ask for the next adjustment, or attempt_completion/summary_and_pause to finish.",
    "Regenerating an existing image is only allowed when the user explicitly asks to regenerate, modify, or improve it. A request to view, observe, or describe an existing image is NOT a regeneration request.",
    "Do not repeat an analysis that is already in the conversation. If you have already answered and are waiting for the user to choose next steps, use `ask_question` or `ask_choice`; if the task is finished, use `attempt_completion` or `summary_and_pause`. Never loop on the same action sequence.",
    "Each `explore_*` action writes/overwrites its region of the blackboard, and the blackboard is the source of truth for later code generation. When the user's requirements change (new scope, new tables, new analysis, or a correction), re-run the affected `explore_*` actions instead of relying on stale blackboard data.",
]
if ENABLE_BASE_KNOWLEDGE:
    _DECISION_RULES.append("`explore_base_knowledge` searches the business domain knowledge base with an optional keyword. Use it to retrieve relevant business rules, domain context, or background knowledge. DO NOT perform two explore_base_knowledge consecutively.")
if ENABLE_WEB_SEARCH:
    _DECISION_RULES.append("`web_search` searches the web for external facts, news, and reference information. Use it when the user asks about current events, news, facts, or context not available in the local database; treat results as supplementary reference with sources noted, while data analysis stays based on the local database.")
if ENABLE_FETCH_URL:
    _DECISION_RULES.append("`fetch_webpage` fetches one or more URLs in parallel and returns their extracted main text. Pass multiple URLs via the `urls` array to read several pages at once; only fetch URLs that came from a previous search result.")
if ENABLE_MCP:
    _DECISION_RULES.append("`explore_mcp` connects to an external MCP server to discover available tools. Use it when you need capabilities not available in the local system (e.g., send emails, query external APIs, access specialized services). First `explore_mcp` to see what's available, then `exe_mcp` to call a specific tool.")
    _DECISION_RULES.append("`exe_mcp` calls a specific tool on an MCP server. Use it after `explore_mcp` has shown you the available tools. The `server` field must match the server name used in `explore_mcp`.")

DECISION_RULES_STR = "\n".join(f"{i+1}. {r}" for i, r in enumerate(_DECISION_RULES))


def _build_action_prompt(
        question: str,
        conversation_history: Optional[List[dict]],
        session_id: str = "",
        level: int = 0,
) -> str:
    trimmed = prepare_trimmed_context(session_id, conversation_history, level=level)
    if conversation_history:
        context = history_to_text(trimmed)
    else:
        # No history (a direct API caller may omit it): fall back to the current
        # question so the decision is not made on an empty "(no context)",
        # matching the Think/Act phases.
        context = question
    blackboard_text = blackboard_section(conversation_history, level=level)

    return f"""{UNTRUSTED_DATA_NOTICE}

You are an action decision maker. Given the current context, decide the next action(s) to execute.

{ACTION_GUIDE}

## Context:
{context if context else '(no context)'}
{blackboard_text}

## System Info
{BRIEF_INFO}

The system is working in Think → Action → Act → Observe cycles. You takes the `Action` part.

⚠️ LANGUAGE — READ THIS FIRST: Before generating any output, check the user's language from the conversation history (the original question and the most recent user messages). All the prose you write MUST be in the EXACT SAME language as the user: the "text" of ask_question / ask_choice / summary_and_pause / attempt_completion, the "choices" array of ask_choice, the "research_guide" of generate_and_execute, and the "title" of generate_document. If the user asked in Chinese, you MUST write this prose in Chinese. If the user asked in English, you MUST write this prose in English. This is NOT a suggestion — it is a HARD REQUIREMENT. The context, database information, and knowledge base may contain mixed languages — they are for factual content ONLY. Their language must NEVER leak into the prose you write. JSON structural keys, action names, table names, field names, and data values quoted from the database stay in their original form and MUST NOT be translated. VIOLATING THIS RULE IS A CRITICAL ERROR.

Output ONLY a valid JSON object on a single line (no md block). Choose from:

{ACTIONS}

Decision Rules:
{DECISION_RULES_STR}

"""


@perf_api("/api/action/stream/")
def _event_stream_action(
        question: str,
        session_id: str,
        conversation_history: Optional[List[dict]],
        request_json: str = "",
):
    """Action phase wrapper: turn unexpected errors into a terminal error event.

    Without this guard an unhandled exception closes the SSE stream mid-flight
    and skips the history update, so the caller sees no state change and retries
    the same phase forever. Emitting a fatal error event lets the client stop.
    """
    try:
        yield from _event_stream_action_impl(
            question, session_id, conversation_history, request_json,
        )
    except Exception as e:
        traceback.print_exc()
        message = f"Internal error during `action`: {e}"
        yield f"data: {json.dumps({'phase': 'action', 'type': 'error', 'content': message, 'fatal': True}, ensure_ascii=False)}\n\n"
        try:
            record_session_operation(
                session_id, "/api/action/stream/", request_json,
                ans="", result_type="error", msg=message[:500],
            )
        except Exception:
            traceback.print_exc()


def _event_stream_action_impl(
        question: str,
        session_id: str,
        conversation_history: Optional[List[dict]],
        request_json: str = "",
):
    prompt = _build_action_prompt(
        question, conversation_history, session_id,
    )
    images = blackboard_input_images_from_history(conversation_history)

    log_observe_session(session_id, question=question, status="active")

    error_msg = ""
    for i in range(2):
        if i > 0:
            yield f"data: {json.dumps({'phase': 'action', 'type': 'msg', 'content': 'Parsing failed, re-deciding next action...'}, ensure_ascii=False)}\n\n"
        else:
            yield f"data: {json.dumps({'phase': 'action', 'type': 'msg', 'content': 'Deciding next action...'}, ensure_ascii=False)}\n\n"

        raw = ""
        for chunk, reasoning in stream_with_context_retry(
            lambda lvl: _build_action_prompt(question, conversation_history, session_id, level=lvl) + error_msg,
            llm, images=images,
        ):
            if chunk:
                raw += chunk
                yield f"data: {json.dumps({'phase': 'action', 'type': 'chunk', 'content': chunk}, ensure_ascii=False)}\n\n"
            if reasoning:
                yield f"data: {json.dumps({'phase': 'action', 'type': 'reasoning_chunk', 'content': reasoning}, ensure_ascii=False)}\n\n"

        action_result = _parse_action_json(raw)
        action = action_result.get("action")
        actions = action_result.get("actions")
        if action or actions:
            yield f"data: {json.dumps({'phase': 'action', 'type': 'done', 'content': raw, 'action_result': action_result}, ensure_ascii=False)}\n\n"

            action_label = action or f"multi({len(actions)} actions)"
            record_session_operation(
                session_id, "/api/action/stream/",
                request_json, str(action_result), "",
                "success", f"Decided action: {action_label}",
                prompt_length=len(prompt)
            )
            history = save_session_step(session_id, conversation_history, [{"role": "assistant", "type": "action_decision", "content": parse_json_raw(raw)}])
            if history:
                yield f"data: {json.dumps({'type': 'history', 'history': history}, ensure_ascii=False)}\n\n"
            return

        error_msg = f"\n\nPrevious attempt failed: {action_result.get('error', 'invalid JSON')}. Output ONLY a single-line JSON object with a valid action field. No markdown code blocks, no extra text, no line breaks.\n"

    record_session_operation(
        session_id, "/api/action/stream/",
        request_json, str(action_result), "",
        "error", action_result.get("error", "Unknown error"),
        prompt_length=len(prompt)
    )
    error_content = action_result.get("error", "unknown")
    # No action decision was produced this cycle. Mark the error fatal so the
    # client stops instead of falling back to the previous cycle's decision and
    # replaying it.
    yield f"data: {json.dumps({'phase': 'action', 'type': 'error', 'content': f'Action failed: {error_content}', 'fatal': True}, ensure_ascii=False)}\n\n"


def _extract_images(item: dict):
    """Read `images` without losing an explicit empty list (used to clear the region)."""
    if "images" in item:
        return item.get("images")
    return item.get("selected_images")


def _parse_action_json(raw: str) -> dict:
    result = parse_json(raw)
    if result is None:
        return {"action": None, "error": f"Failed to parse JSON: {raw.strip()[:200]}"}
    if not isinstance(result, dict):
        return {"action": None, "error": f"Action JSON is not an object: {raw.strip()[:200]}"}

    actions_list = result.get("actions")
    if actions_list is not None and isinstance(actions_list, list):
        action_names = []
        for item in actions_list:
            if not isinstance(item, dict):
                return {"action": None, "error": "Each item in the actions list must be an object", "raw": result}
            act = item.get("action", "")
            if act not in VALID_ACTIONS:
                return {"action": None, "error": f"Unknown action in actions list: {act}", "raw": result}
            action_names.append(act)
        # A multi-action array is only valid when every item belongs to the same
        # batchable group: all Group 1 (explore_*/select_images) or all Group 2
        # (ask_question/ask_choice). Any single-action-only action (e.g.
        # generate_and_execute / summary_and_pause / attempt_completion) is
        # rejected here, so the parser matches the prompt's grouping rules
        # instead of silently accepting an invalid batch. A one-item array is
        # tolerated as a common model quirk.
        if len(action_names) > 1:
            all_group_1 = all(act in _GROUP_1_ACTIONS for act in action_names)
            all_group_2 = all(act in _GROUP_2_ACTIONS for act in action_names)
            if not (all_group_1 or all_group_2):
                return {
                    "action": None,
                    "error": "Invalid action batch: an \"actions\" array may only contain multiple Group 1 actions (explore_*/select_images) or multiple Group 2 actions (ask_question/ask_choice). All other actions must be output alone as a single \"action\".",
                    "raw": result,
                }
        return _build_multi_action_result(actions_list)

    action = result.get("action", "")
    if action not in VALID_ACTIONS:
        return {"action": None, "error": f"Unknown action: {action}", "raw": result}

    return {
        "action": action,
        "keyword": result.get("keyword"),
        "text": result.get("text"),
        "choices": result.get("choices"),
        "research_guide": result.get("research_guide"),
        "title": result.get("title"),
        "query": result.get("query"),
        "max_results": result.get("max_results"),
        "url": result.get("url"),
        "urls": result.get("urls"),
        "max_length": result.get("max_length"),
        "server": result.get("server"),
        "tool": result.get("tool"),
        "params": result.get("params"),
        "tools": result.get("tools"),
        "images": _extract_images(result),
    }


def _build_multi_action_result(actions_list: list) -> dict:
    return {
        "actions": [
            {
                "action": item.get("action"),
                "keyword": item.get("keyword"),
                "text": item.get("text"),
                "choices": item.get("choices"),
                "research_guide": item.get("research_guide"),
                "title": item.get("title"),
                "query": item.get("query"),
                "max_results": item.get("max_results"),
                "url": item.get("url"),
                "urls": item.get("urls"),
                "max_length": item.get("max_length"),
                "server": item.get("server"),
                "tool": item.get("tool"),
                "params": item.get("params"),
                "tools": item.get("tools"),
                "images": _extract_images(item),
            }
            for item in actions_list
        ],
    }


@router.post("/api/action/stream/")
async def action_stream_api(request: Request, user_input: ActionInput):
    return StreamingResponse(
        _event_stream_action(
            user_input.question,
            user_input.session_id or "",
            user_input.conversation_history,
            user_input.model_dump_json(),
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        }
    )
