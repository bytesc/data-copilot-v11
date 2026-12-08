from datetime import datetime
from sqlalchemy import (
    Table, Column, Integer, String, DateTime, MetaData, insert
)
from sqlalchemy.dialects.mysql import LONGTEXT

from data_access.sys_db_conn import sys_engine
from utils.request_context import get_current_uid
from utils.db_schema import ensure_column

metadata = MetaData()

session_operation_log = Table(
    "session_operation_log", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("session_id", String(255), nullable=False, comment="会话ID"),
    Column("uid", String(36), index=True, comment="所属用户uid(游客/旧数据为NULL)"),
    Column("api_endpoint", String(255), nullable=False, comment="调用的API接口"),
    Column("question", LONGTEXT, comment="用户输入的问题"),
    Column("ans", LONGTEXT, comment="返回的结果"),
    Column("code", LONGTEXT, comment="生成的代码"),
    Column("result_type", String(50), comment="success/error"),
    Column("msg", String(512), comment="result description"),
    Column("prompt_length", Integer, comment="prompt长度"),
    Column("created_at", DateTime, comment="记录时间"),
)


def create_session_log_table():
    metadata.create_all(sys_engine)
    ensure_column(sys_engine, "session_operation_log", "uid", "VARCHAR(36) COMMENT 'owner uid' AFTER session_id")
    ensure_column(sys_engine, "session_operation_log", "question", "LONGTEXT COMMENT 'question'")
    ensure_column(sys_engine, "session_operation_log", "ans", "LONGTEXT COMMENT 'ans'")
    ensure_column(sys_engine, "session_operation_log", "code", "LONGTEXT COMMENT 'code'")


def record_session_operation(
    session_id,
    api_endpoint,
    question,
    ans="",
    code="",
    result_type="",
    msg="",
    prompt_length=0,
):
    if not session_id:
        return
    # ``msg`` maps to a VARCHAR(512) column. Callers may pass an unbounded
    # string (e.g. a search keyword or a document title), and an oversized value
    # makes the INSERT raise, which would silently drop the whole log row. Cap it
    # here so every caller is covered without each having to truncate.
    msg = "" if msg is None else str(msg)
    msg = msg[:500]
    try:
        with sys_engine.connect() as conn:
            conn.execute(
                insert(session_operation_log).values(
                    session_id=session_id,
                    uid=get_current_uid(),
                    api_endpoint=api_endpoint,
                    question=question,
                    ans=ans,
                    code=code,
                    result_type=result_type,
                    msg=msg,
                    prompt_length=prompt_length,
                    created_at=datetime.now(),
                )
            )
            conn.commit()
    except Exception as e:
        print(f"记录session操作日志失败: {e}")
