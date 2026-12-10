from sqlalchemy import Table, Column, Text, MetaData, Integer
from sqlalchemy.dialects.mysql import LONGTEXT

from data_access.sys_db_conn import sys_engine

metadata = MetaData()

# Unified guide table: one row per guide entry, discriminated by ``type``.
# ``type`` is one of ``code`` (generate_and_execute), ``think`` (think),
# ``action`` (action), ``observe`` (observe) and ``doc`` (generate_document).
# Each injection point reads only its own type, so a single table replaces the
# former code_guide / graph_code_guide / think_guide / doc_guide tables.
guide = Table(
    "guide", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True, comment="主键"),
    Column("type", Text, nullable=False, comment="指南类型: code/think/doc/action/observe"),
    Column("key", Text, nullable=False, comment="指南键"),
    Column("value", LONGTEXT, comment="指南值"),
)


def create_guide_table():
    metadata.create_all(sys_engine)
