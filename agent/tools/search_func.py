from typing import Optional, List

from .get_function_info import FUNCTION_DICT, CUSTOM_FUNC_NAMES

_CORE_CATEGORIES = {
    "Database": ["exe_sql"],
    "Data Loading": ["load_data"],
    "Data Analysis": ["explain_data"],
    "Visualization": ["get_save_image_path"],
    "MCP": ["exe_mcp"],
}


def _get_func_categories():
    """Group the live ``FUNCTION_DICT`` into categories for the explore catalog.

    Categories are derived from ``FUNCTION_DICT`` instead of a frozen list so the
    catalog can never drift from the real function set: a function that is
    disabled (e.g. the web_search helpers, commented out of the catalogue) is
    skipped rather than leaving an empty heading, custom functions (defined in
    ``custom_tools_def``) are grouped under "Custom", and any remaining function
    is listed under "Other" instead of being silently omitted.
    """
    categorized = set()
    result = {}
    for category, names in _CORE_CATEGORIES.items():
        present = [n for n in names if n in FUNCTION_DICT]
        if present:
            result[category] = present
        categorized.update(names)

    custom = sorted(n for n in CUSTOM_FUNC_NAMES if n in FUNCTION_DICT)
    if custom:
        result["Custom"] = custom
        categorized.update(custom)

    others = sorted(n for n in FUNCTION_DICT if n not in categorized)
    if others:
        result["Other"] = others

    return result


def _get_func_desc(func) -> str:
    return '\n'.join(func.__doc__.splitlines()[1:4])


def get_func_catalog_markdown() -> str:
    lines = ["## Available Functions", ""]
    lines.append("These functions are available for use in generated code. ")
    lines.append("")

    for category, func_names in _get_func_categories().items():
        lines.append(f"### {category}")
        lines.append("")
        for fname in func_names:
            func = FUNCTION_DICT.get(fname)
            if not func:
                continue
            lines.append(f"#### `{fname}`")
            lines.append("")
            lines.append(_get_func_desc(func))
            lines.append("")
        lines.append("")

    return "\n".join(lines)


def get_func_summary_for_agent() -> str:
    lines = ["## Function Summary", ""]
    lines.append("| Function | Category | Purpose |")
    lines.append("|----------|----------|---------|")

    for category, func_names in _get_func_categories().items():
        for fname in func_names:
            func = FUNCTION_DICT.get(fname)
            if not func:
                continue
            doc_lines = func.__doc__.splitlines()
            purpose = doc_lines[3].strip() if len(doc_lines) > 3 else ''
            if len(purpose) > 80:
                purpose = purpose[:77] + '...'
            lines.append(f"| `{fname}` | {category} | {purpose} |")

    return "\n".join(lines)


def get_func_docs_for(fnames: List[str]) -> str:
    lines = ["## Selected Functions", ""]
    for fname in fnames:
        func = FUNCTION_DICT.get(fname)
        if not func:
            continue
        lines.append(f"#### `{fname}`")
        lines.append("")
        lines.append(_get_func_desc(func))
        lines.append("")
    return "\n".join(lines)


def search_func_by_keyword(keyword: str) -> str:
    kw_lower = keyword.lower()
    keywords = [k for k in kw_lower.split(",") if k]
    results = []

    for fname, func in FUNCTION_DICT.items():
        search_text = (fname + ' ' + (func.__doc__ or '')).lower()
        if any(k in search_text for k in keywords):
            results.append(fname)

    if not results:
        return f"*(No functions found matching keyword: `{keyword}`)*"

    lines = [f"## Function Search Results for: `{keyword}`", ""]
    for fname in results:
        func = FUNCTION_DICT.get(fname)
        if not func:
            continue
        lines.append(f"### `{fname}`")
        lines.append("")
        lines.append(_get_func_desc(func))
        lines.append("")

    return "\n".join(lines)