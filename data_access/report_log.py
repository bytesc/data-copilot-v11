from datetime import datetime
from sqlalchemy import (
    Table, Column, Integer, String, Text, DateTime, MetaData, insert, select, desc, func
)
from sqlalchemy.dialects.mysql import LONGTEXT
import json

from data_access.sys_db_conn import sys_engine
from config.get_config import config_data
from utils.db_schema import ensure_column
from utils.request_context import get_current_uid

metadata = MetaData()

report_generation_log = Table(
    "report_generation_log", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("session_id", String(255), nullable=False, comment="会话ID"),
    Column("uid", String(36), index=True, comment="所属用户uid(游客/旧数据为NULL)"),
    Column("file_name", String(512), comment="生成的文件名"),
    Column("chat_history", LONGTEXT, comment="输入的聊天历史(JSON)"),
    Column("outline", LONGTEXT, comment="生成的大纲"),
    Column("full_text", LONGTEXT, comment="生成的全文"),
    Column("created_at", DateTime, comment="记录时间"),
)


def create_report_log_table():
    metadata.create_all(sys_engine)
    ensure_column(sys_engine, "report_generation_log", "uid", "VARCHAR(36) COMMENT 'owner uid' AFTER session_id")


def record_report_generation(session_id, file_name, chat_history="", outline="", full_text=""):
    if not session_id:
        return
    try:
        with sys_engine.connect() as conn:
            conn.execute(
                insert(report_generation_log).values(
                    session_id=session_id,
                    uid=get_current_uid(),
                    file_name=file_name,
                    chat_history=chat_history,
                    outline=outline,
                    full_text=full_text,
                    created_at=datetime.now(),
                )
            )
            conn.commit()
    except Exception as e:
        print(f"记录报告生成日志失败: {e}")


def get_generated_file_counts(session_ids):
    """Return a mapping of session_id -> number of generated report files."""
    session_ids = [s for s in (session_ids or []) if s]
    if not session_ids:
        return {}
    try:
        with sys_engine.connect() as conn:
            result = conn.execute(
                select(
                    report_generation_log.c.session_id,
                    func.count().label("cnt"),
                )
                .where(report_generation_log.c.session_id.in_(session_ids))
                .group_by(report_generation_log.c.session_id)
            ).fetchall()
        return {row.session_id: row.cnt for row in result}
    except Exception as e:
        print(f"统计生成文件数量失败: {e}")
        return {}


def get_generated_files(session_id):
    try:
        static_url = config_data["static_path"].rstrip("/")
        static_folder = "tmp_imgs"
        with sys_engine.connect() as conn:
            result = conn.execute(
                select(report_generation_log)
                .where(report_generation_log.c.session_id == session_id)
                .order_by(report_generation_log.c.created_at)
            ).fetchall()

        files = []
        for row in result:
            rd = dict(row._mapping)
            title = "Document"
            try:
                outline = json.loads(rd.get("outline") or "{}")
                title = outline.get("title", "Document")
            except (json.JSONDecodeError, TypeError):
                pass

            file_name = rd.get("file_name") or ""
            files.append({
                "id": rd.get("id"),
                "title": title,
                "downloadUrlMd": f"{static_url}/{static_folder}/{file_name}.md" if file_name else "",
                "downloadUrlDocx": f"{static_url}/{static_folder}/{file_name}.docx" if file_name else "",
                "downloadUrlPdf": f"{static_url}/{static_folder}/{file_name}.pdf" if file_name else "",
                "createdAt": rd.get("created_at").isoformat() if rd.get("created_at") else "",
            })

        return files
    except Exception as e:
        print(f"查询生成文件列表失败: {e}")
        return []