import re

import pymysql
from sqlalchemy import create_engine
from sqlalchemy.engine.url import make_url

from config.get_config import config_data

# Optional engine: the main process always configures ``mysql_sys``, but the LLM
# code sandbox subprocess imports this module (via utils.context_trim ->
# data_access.observe_log) without ever querying the system database. Its rendered
# config therefore omits ``mysql_sys`` on purpose, so no privileged system-
# database engine exists inside the sandbox process. When the key is absent the
# engine is None; every caller that actually uses it runs only in the main process.
_mysql_sys_url = config_data.get('mysql_sys')


def _ensure_system_database(dsn):
    """Create the system database on first run when it is absent.

    Mirrors authserver.db: connect to the target DB first (so an account without
    ``CREATE DATABASE`` privilege still works when the DB already exists), and
    only create it on MySQL error 1049 (unknown database).
    """
    url = make_url(dsn)
    database = url.database
    if not database or not re.fullmatch(r"[A-Za-z0-9_]+", database):
        return
    params = {
        "host": url.host,
        "port": url.port or 3306,
        "user": url.username,
        "password": url.password,
        "charset": "utf8mb4",
    }
    try:
        conn = pymysql.connect(database=database, **params)
        conn.close()
        return
    except pymysql.err.OperationalError as exc:
        if not exc.args or exc.args[0] != 1049:  # 1049 = unknown database
            raise
    conn = pymysql.connect(**params)
    try:
        cursor = conn.cursor()
        cursor.execute(
            f"CREATE DATABASE IF NOT EXISTS `{database}` "
            "DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
        )
        conn.commit()
        cursor.close()
    finally:
        conn.close()
    print(f"[sys-db] created system database '{database}'", flush=True)


if _mysql_sys_url:
    try:
        _ensure_system_database(_mysql_sys_url)
    except Exception as exc:  # never block import; the engine still surfaces errors
        print(f"[WARNING] could not ensure system database exists: {exc}", flush=True)

sys_engine = (
    create_engine(
        _mysql_sys_url,
        pool_size=20,
        max_overflow=20,
        pool_pre_ping=True,
        pool_recycle=3600,
    )
    if _mysql_sys_url
    else None
)
