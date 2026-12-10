import json
from sqlalchemy import select, insert
from data_access.sys_db_conn import sys_engine
from data_access.guide_db import guide
from agent.tools.tools_def import llm
from utils.context_trim import call_with_context_retry, cap_text
from utils.perf_log import perf_context

_GUIDE_TYPE = "think"


def set_think_guide(text=""):
    if not text or not text.strip():
        return {"success": False, "error": "Empty input text"}

    existing_knowledge = _get_existing_knowledge()
    existing_text = "\n\n".join(f"### {k}\n{v}" for k, v in existing_knowledge.items()) if existing_knowledge else "*(None)*"

    def build_prompt(level):
        return f"""You are a knowledge extraction expert. Extract structured knowledge from the user's input text.

## Existing Think Knowledge
{cap_text(existing_text, level)}

## Input Text
{cap_text(text.strip(), level)}

## Instructions
1. Analyze the input text and extract key knowledge points.
2. Each key should be a short descriptive label, each value the knowledge content.
3. Output ONLY a valid JSON object (no markdown code block).
4. If the text provides no new useful knowledge, output an empty JSON object: {{}}.

Example:
```json
{{"analysis_approach": "Use time series decomposition to analyze trends", "key_metrics": ["revenue", "growth_rate"]}}
```
"""

    try:
        with perf_context("sys-knowledge/set_think_guide"):
            response = call_with_context_retry(build_prompt, llm)
        raw = response.content.strip()
    except Exception as e:
        print(f"[WARNING] Failed to call LLM for set_think_guide: {e}")
        return {"success": False, "error": f"LLM call failed: {e}"}

    knowledge = _parse_knowledge_json(raw)
    if not knowledge:
        return {"success": False, "error": "Failed to parse knowledge JSON", "raw": raw[:500]}

    try:
        saved = _save_knowledge(knowledge)
        return {"success": True, "saved": saved, "count": len(knowledge)}
    except Exception as e:
        print(f"[WARNING] Failed to save think_guide: {e}")
        return {"success": False, "error": f"DB save failed: {e}"}


def _get_existing_knowledge():
    try:
        with sys_engine.connect() as conn:
            result = conn.execute(select(guide).where(guide.c.type == _GUIDE_TYPE))
            rows = result.fetchall()
            return {row.key: row.value for row in rows}
    except Exception as e:
        print(f"[WARNING] Failed to read existing think_guide: {e}")
        return {}


def _parse_knowledge_json(raw):
    from utils.json_parse import parse_json
    result = parse_json(raw)
    return result if isinstance(result, dict) else {}


def _save_knowledge(knowledge):
    with sys_engine.connect() as conn:
        trans = conn.begin()
        try:
            for key, value in knowledge.items():
                existing = conn.execute(
                    select(guide).where(guide.c.type == _GUIDE_TYPE, guide.c.key == key)
                ).fetchone()
                if existing:
                    conn.execute(
                        guide.update().where(guide.c.id == existing.id).values(value=str(value))
                    )
                else:
                    conn.execute(
                        insert(guide).values(type=_GUIDE_TYPE, key=key, value=str(value))
                    )
            trans.commit()
            return list(knowledge.keys())
        except Exception:
            trans.rollback()
            raise