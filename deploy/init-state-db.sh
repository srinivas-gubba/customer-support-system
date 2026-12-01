#!/bin/sh
set -eu
psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" --set=ON_ERROR_STOP=1 \
  --set=state_password="$SUPPORT_STATE_PASSWORD" <<'SQL'
CREATE ROLE support_state LOGIN PASSWORD :'state_password';
CREATE DATABASE support_state OWNER support_state;
REVOKE CONNECT ON DATABASE support FROM PUBLIC;
SQL
