#!/bin/bash
set -e

cd /app

# Read the database URL through the application's config loader so the readiness
# probe waits on exactly the database the app uses. config/config.yaml is the
# single source of truth; there are no environment overrides.
echo "Reading database config (config/config.yaml)..."
# Print only host:port/database. The full DSN contains the password and must
# never be echoed (it would leak into `docker compose logs backend`).
DB_TARGET=$(python -c "
from config.get_config import config_data
from sqlalchemy.engine import make_url
url = make_url(config_data['mysql'])
print('{}:{}/{}'.format(url.host, url.port, url.database))
")

echo "Waiting for MySQL to be ready: $DB_TARGET"
# Self-contained wait loop: it retries the connection internally and only exits on
# success, so no outer `until` loop is needed. stderr is intentionally NOT discarded
# (the previous `2>/dev/null` hid a genuine startup error, e.g. an unreadable/invalid
# config, turning it into an endless silent wait). A real error now surfaces in the
# logs and fails the container fast; transient "DB not up yet" is absorbed here.
python -c "
import time
import sqlalchemy
from sqlalchemy import text
from config.get_config import config_data
url = config_data['mysql']
while True:
    try:
        engine = sqlalchemy.create_engine(url)
        with engine.connect() as conn:
            conn.execute(text('SELECT 1'))
        break
    except Exception:
        time.sleep(2)
"

echo "Starting backend..."

# 确保静态文件目录存在。目录名在代码中硬编码为 tmp_imgs（config.yaml 不支持配置）。
mkdir -p /app/tmp_imgs

cd /app
python main.py
