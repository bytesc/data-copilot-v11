"""Idempotent column migration helper for the system database.

``metadata.create_all`` only creates missing tables; it never alters an existing
one. This helper adds a missing column (or normalizes an existing column's type)
so new columns such as the per-row owner ``uid`` land on already-deployed
databases too. Failures are warnings, never fatal.
"""

import pymysql

from utils.sql_safety import normalize_column_type


def ensure_column(engine, table_name, column_name, column_def):
    if engine is None:
        return
    url = engine.url
    try:
        conn = pymysql.connect(
            host=url.host, port=url.port, user=url.username,
            password=url.password, database=url.database,
        )
        cursor = conn.cursor()
        cursor.execute(f"SHOW COLUMNS FROM {table_name} LIKE '{column_name}'")
        row = cursor.fetchone()
        if not row:
            cursor.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_def}")
        else:
            current_type = normalize_column_type(row[1])
            target_type = normalize_column_type(column_def.split()[0])
            if current_type != target_type:
                cursor.execute(
                    f"ALTER TABLE {table_name} MODIFY COLUMN {column_name} {column_def}"
                )
        conn.commit()
        conn.close()
    except Exception as e:
        print(
            f"[WARNING] Failed to ensure column '{column_name}' on table "
            f"'{table_name}': {e}"
        )
