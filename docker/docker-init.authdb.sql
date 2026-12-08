-- Auth/identity database bootstrap (standalone authdb container).
-- Database name MUST match authserver/auth_config.yaml's `auth_mysql`:
--   auth_mysql -> data_copilot_v11_land_auth
--
-- Only the database itself is created here; its tables (auth_user /
-- refresh_token / admin_audit) are created by authserver on first startup.

CREATE DATABASE IF NOT EXISTS data_copilot_v11_land_auth DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
