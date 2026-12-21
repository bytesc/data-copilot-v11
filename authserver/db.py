"""Auth database engine and schema (sensitive identity data only)."""

import re

import pymysql
from sqlalchemy import (
    CHAR,
    Column,
    DateTime,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
)
from sqlalchemy.dialects.mysql import TINYINT
from sqlalchemy.engine.url import make_url

from auth_config import config


def _ensure_database(dsn):
    """Create the auth database on first run when it is absent.

    The database is a deployment prerequisite; creating it here avoids the
    confusing ``Unknown database`` startup crash. Connection is attempted
    directly first so an account WITHOUT ``CREATE DATABASE`` privilege still
    works when the database already exists (MySQL checks the privilege before
    the IF NOT EXISTS short-circuit).
    """
    url = make_url(dsn)
    database = url.database
    if not database:
        raise RuntimeError("auth_mysql must include a database name")
    if not re.fullmatch(r"[A-Za-z0-9_]+", database):
        raise RuntimeError(f"Unsafe database name in auth_mysql: {database!r}")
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
    print(f"[authserver] created auth database '{database}'", flush=True)


_ensure_database(config["auth_mysql"])

engine = create_engine(
    config["auth_mysql"],
    pool_size=10,
    max_overflow=10,
    pool_pre_ping=True,
    pool_recycle=3600,
)

metadata = MetaData()

# uid is the shared logical key across databases (auth DB <-> system DB). It is
# generated here and referenced by user_profile.uid in the system database;
# there is deliberately no cross-database foreign key or join.
auth_user = Table(
    "auth_user", metadata,
    Column("uid", CHAR(36), primary_key=True, comment="全局用户ID(UUID)"),
    Column("username", String(64), nullable=False, unique=True, comment="用户名"),
    Column("email", String(255), nullable=False, unique=True, comment="邮箱"),
    Column("password_hash", String(255), nullable=False, comment="argon2id口令哈希"),
    Column("role", String(16), nullable=False, default="user", comment="admin/user"),
    Column("status", String(16), nullable=False, default="active", comment="active/disabled"),
    Column("token_version", Integer, nullable=False, default=1, comment="令牌版本(吊销用)"),
    Column("must_change_password", TINYINT, nullable=False, default=0, comment="强制改密"),
    Column("pw_changed_at", DateTime, comment="最近改密时间"),
    Column("created_at", DateTime, comment="创建时间"),
    Column("updated_at", DateTime, comment="更新时间"),
)

refresh_token = Table(
    "refresh_token", metadata,
    Column("jti", CHAR(36), primary_key=True, comment="刷新令牌ID"),
    Column("uid", CHAR(36), nullable=False, comment="所属用户"),
    Column("token_hash", CHAR(64), nullable=False, comment="sha256(token)"),
    Column("expires_at", DateTime, nullable=False, comment="过期时间"),
    Column("revoked", TINYINT, nullable=False, default=0, comment="是否已吊销"),
    Column("created_at", DateTime, comment="创建时间"),
)

admin_audit = Table(
    "admin_audit", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("actor_uid", CHAR(36), comment="操作者uid"),
    Column("action", String(64), comment="动作"),
    Column("target_uid", CHAR(36), comment="目标用户uid"),
    Column("detail", Text, comment="详情(JSON)"),
    Column("created_at", DateTime, comment="时间"),
)

# Email verification codes for self-service registration. Only the sha256 of the
# code is stored. A row with ``bypass`` set means the SMTP send failed while the
# ``on_smtp_error: allow`` policy was in effect: registration may then proceed
# without a code until the row expires (the "fall back to disabled" behaviour).
email_verification = Table(
    "email_verification", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True, comment="自增ID"),
    Column("email", String(255), nullable=False, index=True, comment="目标邮箱"),
    Column("purpose", String(16), nullable=False, default="register", comment="用途"),
    Column("code_hash", CHAR(64), nullable=False, comment="sha256(验证码)"),
    Column("expires_at", DateTime, nullable=False, comment="过期时间"),
    Column("attempts", Integer, nullable=False, default=0, comment="错误尝试次数"),
    Column("consumed", TINYINT, nullable=False, default=0, comment="是否已核销"),
    Column("bypass", TINYINT, nullable=False, default=0, comment="发信失败回退标记"),
    Column("created_at", DateTime, comment="创建时间"),
)

# Emails that must not receive verification mail (self-service unsubscribe or an
# administrator block). Registration and code sending refuse blacklisted rows.
email_blacklist = Table(
    "email_blacklist", metadata,
    Column("email", String(255), primary_key=True, comment="被屏蔽邮箱"),
    Column("reason", String(64), comment="原因(unsubscribe/admin)"),
    Column("created_at", DateTime, comment="加入时间"),
)


def create_tables():
    metadata.create_all(engine)
