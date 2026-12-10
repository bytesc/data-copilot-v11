import asyncio
from pydantic import BaseModel
from fastapi import APIRouter, HTTPException, Request, Depends, Query
from sqlalchemy import insert, select, update, delete
from data_access.sys_db_conn import sys_engine
from data_access.base_knowledge_db import base_knowledge
from data_access.db_query_guide_db import db_query_guide
from data_access.guide_db import guide
from data_access.brief_info_db import brief_info
from utils.get_config import config_data


def _require_edit_enabled():
    if not config_data.get('enable_edit', True):
        raise HTTPException(status_code=403, detail="Editing is disabled by configuration")


def _ensure_key_unique(conn, table, key, exclude_id):
    """Reject an update that would duplicate another row's key (409, not 500).

    ``create`` already returns 409 for an existing key, so the column is meant
    to be unique; without this guard the UPDATE hits the DB unique constraint
    and surfaces as an unhandled 500.
    """
    existing = conn.execute(
        select(table).where(table.c.key == key, table.c.id != exclude_id)
    ).fetchone()
    if existing:
        raise HTTPException(status_code=409, detail=f"Key '{key}' already exists")


router = APIRouter(dependencies=[Depends(_require_edit_enabled)])


class KnowledgeEntry(BaseModel):
    key: str
    value: str


class KnowledgeUpdate(BaseModel):
    key: str | None = None
    value: str | None = None


class GuideEntry(BaseModel):
    type: str
    key: str
    value: str


class GuideUpdate(BaseModel):
    type: str | None = None
    key: str | None = None
    value: str | None = None


# ---- base_knowledge CRUD ----

@router.get("/api/sys-knowledge/base-knowledge/")
def list_base_knowledge():
    with sys_engine.connect() as conn:
        rows = conn.execute(select(base_knowledge).order_by(base_knowledge.c.id)).fetchall()
    return [{"id": r.id, "key": r.key, "value": r.value} for r in rows]


@router.get("/api/sys-knowledge/base-knowledge/{item_id}")
def get_base_knowledge(item_id: int):
    with sys_engine.connect() as conn:
        row = conn.execute(select(base_knowledge).where(base_knowledge.c.id == item_id)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Not found")
    return {"id": row.id, "key": row.key, "value": row.value}


@router.post("/api/sys-knowledge/base-knowledge/")
def create_base_knowledge(entry: KnowledgeEntry):
    with sys_engine.connect() as conn:
        existing = conn.execute(select(base_knowledge).where(base_knowledge.c.key == entry.key)).fetchone()
        if existing:
            raise HTTPException(status_code=409, detail=f"Key '{entry.key}' already exists")
        result = conn.execute(insert(base_knowledge).values(key=entry.key, value=entry.value))
        conn.commit()
        new_id = result.inserted_primary_key[0]
    return {"id": new_id, "key": entry.key, "value": entry.value}


@router.put("/api/sys-knowledge/base-knowledge/{item_id}")
def update_base_knowledge(item_id: int, entry: KnowledgeUpdate):
    with sys_engine.connect() as conn:
        existing = conn.execute(select(base_knowledge).where(base_knowledge.c.id == item_id)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Not found")
        updates = {}
        if entry.key is not None:
            _ensure_key_unique(conn, base_knowledge, entry.key, item_id)
            updates["key"] = entry.key
        if entry.value is not None:
            updates["value"] = entry.value
        if not updates:
            raise HTTPException(status_code=400, detail="No fields to update")
        conn.execute(update(base_knowledge).where(base_knowledge.c.id == item_id).values(**updates))
        conn.commit()
        row = conn.execute(select(base_knowledge).where(base_knowledge.c.id == item_id)).fetchone()
    return {"id": row.id, "key": row.key, "value": row.value}


@router.delete("/api/sys-knowledge/base-knowledge/{item_id}")
def delete_base_knowledge(item_id: int):
    with sys_engine.connect() as conn:
        existing = conn.execute(select(base_knowledge).where(base_knowledge.c.id == item_id)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Not found")
        conn.execute(delete(base_knowledge).where(base_knowledge.c.id == item_id))
        conn.commit()
    return {"deleted": True, "id": item_id}


# ---- db_query_guide CRUD ----

@router.get("/api/sys-knowledge/db-query-guide/")
def list_db_query_guide():
    with sys_engine.connect() as conn:
        rows = conn.execute(select(db_query_guide).order_by(db_query_guide.c.id)).fetchall()
    return [{"id": r.id, "key": r.key, "value": r.value} for r in rows]


@router.get("/api/sys-knowledge/db-query-guide/{item_id}")
def get_db_query_guide(item_id: int):
    with sys_engine.connect() as conn:
        row = conn.execute(select(db_query_guide).where(db_query_guide.c.id == item_id)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Not found")
    return {"id": row.id, "key": row.key, "value": row.value}


@router.post("/api/sys-knowledge/db-query-guide/")
def create_db_query_guide(entry: KnowledgeEntry):
    with sys_engine.connect() as conn:
        existing = conn.execute(select(db_query_guide).where(db_query_guide.c.key == entry.key)).fetchone()
        if existing:
            raise HTTPException(status_code=409, detail=f"Key '{entry.key}' already exists")
        result = conn.execute(insert(db_query_guide).values(key=entry.key, value=entry.value))
        conn.commit()
        new_id = result.inserted_primary_key[0]
    return {"id": new_id, "key": entry.key, "value": entry.value}


@router.put("/api/sys-knowledge/db-query-guide/{item_id}")
def update_db_query_guide(item_id: int, entry: KnowledgeUpdate):
    with sys_engine.connect() as conn:
        existing = conn.execute(select(db_query_guide).where(db_query_guide.c.id == item_id)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Not found")
        updates = {}
        if entry.key is not None:
            _ensure_key_unique(conn, db_query_guide, entry.key, item_id)
            updates["key"] = entry.key
        if entry.value is not None:
            updates["value"] = entry.value
        if not updates:
            raise HTTPException(status_code=400, detail="No fields to update")
        conn.execute(update(db_query_guide).where(db_query_guide.c.id == item_id).values(**updates))
        conn.commit()
        row = conn.execute(select(db_query_guide).where(db_query_guide.c.id == item_id)).fetchone()
    return {"id": row.id, "key": row.key, "value": row.value}


@router.delete("/api/sys-knowledge/db-query-guide/{item_id}")
def delete_db_query_guide(item_id: int):
    with sys_engine.connect() as conn:
        existing = conn.execute(select(db_query_guide).where(db_query_guide.c.id == item_id)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Not found")
        conn.execute(delete(db_query_guide).where(db_query_guide.c.id == item_id))
        conn.commit()
    return {"deleted": True, "id": item_id}


# ---- guide CRUD (unified: code / think / doc, discriminated by `type`) ----

_GUIDE_TYPES = ("code", "think", "doc", "action", "observe")


def _require_valid_guide_type(guide_type):
    if guide_type not in _GUIDE_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported guide type '{guide_type}'. Allowed: {', '.join(_GUIDE_TYPES)}",
        )


def _ensure_guide_key_unique(conn, guide_type, key, exclude_id):
    """Reject a (type, key) duplicate with 409, mirroring `_ensure_key_unique`."""
    conditions = [guide.c.type == guide_type, guide.c.key == key]
    if exclude_id is not None:
        conditions.append(guide.c.id != exclude_id)
    existing = conn.execute(select(guide).where(*conditions)).fetchone()
    if existing:
        raise HTTPException(status_code=409, detail=f"Key '{key}' already exists for type '{guide_type}'")


@router.get("/api/sys-knowledge/guide/")
def list_guide(guide_type: str | None = Query(None, alias="type")):
    with sys_engine.connect() as conn:
        stmt = select(guide)
        if guide_type is not None:
            _require_valid_guide_type(guide_type)
            stmt = stmt.where(guide.c.type == guide_type)
        rows = conn.execute(stmt.order_by(guide.c.type, guide.c.id)).fetchall()
    return [{"id": r.id, "type": r.type, "key": r.key, "value": r.value} for r in rows]


@router.get("/api/sys-knowledge/guide/{item_id}")
def get_guide(item_id: int):
    with sys_engine.connect() as conn:
        row = conn.execute(select(guide).where(guide.c.id == item_id)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Not found")
    return {"id": row.id, "type": row.type, "key": row.key, "value": row.value}


@router.post("/api/sys-knowledge/guide/")
def create_guide(entry: GuideEntry):
    _require_valid_guide_type(entry.type)
    with sys_engine.connect() as conn:
        _ensure_guide_key_unique(conn, entry.type, entry.key, None)
        result = conn.execute(insert(guide).values(type=entry.type, key=entry.key, value=entry.value))
        conn.commit()
        new_id = result.inserted_primary_key[0]
    return {"id": new_id, "type": entry.type, "key": entry.key, "value": entry.value}


@router.put("/api/sys-knowledge/guide/{item_id}")
def update_guide(item_id: int, entry: GuideUpdate):
    with sys_engine.connect() as conn:
        existing = conn.execute(select(guide).where(guide.c.id == item_id)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Not found")
        updates = {}
        target_type = existing.type
        if entry.type is not None:
            _require_valid_guide_type(entry.type)
            updates["type"] = entry.type
            target_type = entry.type
        if entry.key is not None:
            _ensure_guide_key_unique(conn, target_type, entry.key, item_id)
            updates["key"] = entry.key
        if entry.value is not None:
            updates["value"] = entry.value
        if not updates:
            raise HTTPException(status_code=400, detail="No fields to update")
        conn.execute(update(guide).where(guide.c.id == item_id).values(**updates))
        conn.commit()
        row = conn.execute(select(guide).where(guide.c.id == item_id)).fetchone()
    return {"id": row.id, "type": row.type, "key": row.key, "value": row.value}


@router.delete("/api/sys-knowledge/guide/{item_id}")
def delete_guide(item_id: int):
    with sys_engine.connect() as conn:
        existing = conn.execute(select(guide).where(guide.c.id == item_id)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Not found")
        conn.execute(delete(guide).where(guide.c.id == item_id))
        conn.commit()
    return {"deleted": True, "id": item_id}


# ---- brief_info (edit-only, no create/delete) ----

class BriefInfoUpdate(BaseModel):
    value: str


@router.get("/api/sys-knowledge/brief-info/")
def list_brief_info():
    with sys_engine.connect() as conn:
        rows = conn.execute(select(brief_info).order_by(brief_info.c.attr)).fetchall()
    return [{"attr": r.attr, "value": r.value or ""} for r in rows]


@router.put("/api/sys-knowledge/brief-info/{attr}")
def update_brief_info(attr: str, entry: BriefInfoUpdate):
    with sys_engine.connect() as conn:
        existing = conn.execute(select(brief_info).where(brief_info.c.attr == attr)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail=f"Attribute '{attr}' not found")
        conn.execute(update(brief_info).where(brief_info.c.attr == attr).values(value=entry.value))
        conn.commit()
    return {"attr": attr, "value": entry.value}