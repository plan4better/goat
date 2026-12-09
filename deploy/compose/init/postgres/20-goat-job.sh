#!/bin/sh
# goat_job_admin: the login processes creates each tools job's own database
# login with (a member of goat_job, a role processes creates itself on its
# first start, so that this login holds ADMIN on it) and drops once the job's
# limit has passed. It needs CREATEROLE and nothing else.
#
# Runs on the first start (empty data directory) after 10-goat.sh, and again
# through setup.sh on an existing install. Idempotent: the role is created
# when missing, and its password always follows JOB_ROLE_ADMIN_PASSWORD.
# Reads POSTGRES_USER and POSTGRES_DB as the image's own init does, so it also
# runs against another server with PGHOST and PGPASSWORD set.
set -eu

if [ -z "${JOB_ROLE_ADMIN_PASSWORD:-}" ]; then
  echo "20-goat-job.sh: JOB_ROLE_ADMIN_PASSWORD is not set" >&2
  exit 1
fi

# psql reads the password from the environment (\getenv, psql 15 or later),
# so it is never on a command line.
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
\getenv admin_pw JOB_ROLE_ADMIN_PASSWORD
SELECT 'CREATE ROLE goat_job_admin LOGIN CREATEROLE'
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'goat_job_admin') \gexec
ALTER ROLE goat_job_admin LOGIN CREATEROLE PASSWORD :'admin_pw';

-- A job login may connect to GOAT's database; the other databases on this
-- server (Windmill's, Keycloak's) are their owners' alone. PUBLIC's CONNECT
-- is what every role has, so it is taken back there; their owners keep it.
SELECT format('REVOKE CONNECT ON DATABASE %I FROM PUBLIC', datname)
FROM pg_database WHERE datname IN ('windmill', 'keycloak') \gexec
SQL
