"""Idempotent schema-migration helpers for the system database.

``metadata.create_all`` only creates missing tables; it never alters an existing
one. These helpers add a missing column (or normalize an existing column's type)
and drop a legacy column, so new columns such as the per-row owner ``uid`` land
on already-deployed databases too.

The helpers reuse the SQLAlchemy engine's connection pool (via
``exec_driver_sql``) instead of opening a fresh raw ``pymysql`` connection for
every call, so they share the configured pool/charset and do not add one-off
connections at startup. A missing engine, or any failure, is a warning and never
fatal. The table/column identifiers are internal constants (never user input);
they are still backtick-quoted for consistency.
"""

from utils.sql_safety import normalize_column_type


def _quote_ident(name) -> str:
    return "`" + str(name).replace("`", "``") + "`"


def _column_exists(conn, table_name, column_name) -> bool:
    row = conn.exec_driver_sql(
        f"SHOW COLUMNS FROM {_quote_ident(table_name)} "
        f"LIKE '{column_name}'"
    ).fetchone()
    return row is not None


def ensure_column(engine, table_name, column_name, column_def):
    """Add ``column_name`` (or normalize its type) on ``table_name`` if needed."""
    if engine is None:
        return
    try:
        with engine.connect() as conn:
            row = conn.exec_driver_sql(
                f"SHOW COLUMNS FROM {_quote_ident(table_name)} "
                f"LIKE '{column_name}'"
            ).fetchone()
            if row is None:
                conn.exec_driver_sql(
                    f"ALTER TABLE {_quote_ident(table_name)} "
                    f"ADD COLUMN {_quote_ident(column_name)} {column_def}"
                )
            else:
                current_type = normalize_column_type(row[1])
                target_type = normalize_column_type(column_def.split()[0])
                if current_type != target_type:
                    conn.exec_driver_sql(
                        f"ALTER TABLE {_quote_ident(table_name)} "
                        f"MODIFY COLUMN {_quote_ident(column_name)} {column_def}"
                    )
            conn.commit()
    except Exception as e:
        print(
            f"[WARNING] Failed to ensure column '{column_name}' on table "
            f"'{table_name}': {e}"
        )


def drop_column_if_exists(engine, table_name, column_name):
    """Drop a legacy column when it is still present. No-op otherwise."""
    if engine is None:
        return
    try:
        with engine.connect() as conn:
            if _column_exists(conn, table_name, column_name):
                conn.exec_driver_sql(
                    f"ALTER TABLE {_quote_ident(table_name)} "
                    f"DROP COLUMN {_quote_ident(column_name)}"
                )
            conn.commit()
    except Exception as e:
        print(
            f"[WARNING] Failed to drop column '{column_name}' on table "
            f"'{table_name}': {e}"
        )


def ensure_unique_index(engine, table_name, index_name, columns):
    """Create a UNIQUE index when absent, so a plain INSERT can rely on it.

    ``metadata.create_all`` never ALTERs an existing table, so adding a new
    uniqueness guarantee (e.g. one session row per ``session_id``) needs an
    explicit migration. ``columns`` is a single column name or a list; the index
    name is passed explicitly so a fresh and an already-deployed database end up
    with the *same* index name. Best-effort: creating the index fails when
    existing rows already violate it (or the engine is too old for the key
    length); that is reported as a warning and startup continues.
    """
    if engine is None:
        return
    if isinstance(columns, str):
        columns = [columns]
    try:
        with engine.connect() as conn:
            row = conn.exec_driver_sql(
                f"SHOW INDEX FROM {_quote_ident(table_name)} "
                f"WHERE Key_name = '{index_name}'"
            ).fetchone()
            if row is not None:
                return
            cols = ", ".join(_quote_ident(c) for c in columns)
            conn.exec_driver_sql(
                f"CREATE UNIQUE INDEX {_quote_ident(index_name)} "
                f"ON {_quote_ident(table_name)} ({cols})"
            )
            conn.commit()
    except Exception as e:
        print(
            f"[WARNING] Failed to ensure unique index '{index_name}' on table "
            f"'{table_name}': {e}"
        )
