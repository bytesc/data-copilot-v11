-- Query/business database bootstrap (standalone querydb container).
-- Database name MUST match config/config.yaml's `mysql` / `mysql_readonly`:
--   mysql / mysql_readonly -> singapore_land_2
--
-- Read-only user: used by the backend exe_sql for SELECT/SHOW.
-- Grants are scoped to the business DB so the account can show tables/views there.
-- The password must match mysql_readonly in config/config.yaml.

CREATE USER IF NOT EXISTS 'readonly'@'%' IDENTIFIED BY '123456';

-- Business database (empty container; import your own data into it).
CREATE DATABASE IF NOT EXISTS singapore_land_2 DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
GRANT SELECT, SHOW VIEW ON singapore_land_2.* TO 'readonly'@'%';
FLUSH PRIVILEGES;
