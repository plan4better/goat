CREATE OR REPLACE FUNCTION customer.goat_print_grants(
    role_name text DEFAULT 'goat_print',
    lake_schema text DEFAULT 'ducklake'
)
RETURNS void
LANGUAGE plpgsql
AS $$
    -- What the print worker's database login may touch, granted to the group
    -- role that login is a member of (goat_print). The print worker renders
    -- user-made maps in a headless browser, so its login gets what the
    -- thumbnail task (goatlib.tasks.generate_thumbnails) reads and writes,
    -- and nothing else. Print reports do not use the database.
    --
    -- - Reads: the tables the thumbnail queries read; connection to the
    --   columns named, never the sign-in or its hint (refused even if the
    --   list names them); DuckLake's catalog, for a table layer's preview
    --   rows, including the tables the owner's writes create later.
    -- - Writes: thumbnail_url of a layer, a project and a bundle.
    -- - No other table, no sequence, no CREATE on either schema, and no
    --   function that runs as its owner.
    --
    -- Run by the schemas' owner at every deploy (core's initial_data). It
    -- first takes back everything the role holds in both schemas, so each
    -- run converges on this list: a table the thumbnail queries start to read
    -- gets nothing until it is named here, and core's
    -- tests/authz/test_goat_print_grants.py runs those queries as a member of
    -- the role. A name that does not exist (yet) is skipped with a notice.
    -- Idempotent; does nothing while the role does not exist. It takes the
    -- lock of customer.goat_job_grants: both grant on the same tables, and
    -- concurrent GRANTs on one table can fail with "tuple concurrently
    -- updated".
    DECLARE
        app_schema text;
        g record;
        breach text;
        missing text;
        present_columns text;
        previous_lock_timeout text := current_setting('lock_timeout');
    BEGIN
        -- Before the lock: a deployment without the role never waits on it.
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = role_name) THEN
            RETURN;
        END IF;
        PERFORM set_config('lock_timeout', '60s', true);
        BEGIN
            PERFORM pg_advisory_xact_lock(hashtext('customer.goat_job_grants'));
        EXCEPTION WHEN lock_not_available THEN
            RAISE EXCEPTION 'goat_print_grants: another run held its lock for 60 seconds; run it again'
                USING ERRCODE = 'lock_not_available';
        END;
        PERFORM set_config('lock_timeout', previous_lock_timeout, true);

        SELECT n.nspname INTO app_schema
        FROM pg_proc p
        JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE p.oid = 'customer.goat_print_grants(text, text)'::regprocedure;

        -- Start from nothing (revoking a table also revokes its columns).
        EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA %I FROM %I', app_schema, role_name);
        EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA %I FROM %I', app_schema, role_name);
        EXECUTE format('REVOKE CREATE ON SCHEMA %I FROM %I', app_schema, role_name);
        EXECUTE format(
            'ALTER DEFAULT PRIVILEGES IN SCHEMA %I REVOKE ALL ON TABLES FROM %I',
            app_schema, role_name
        );
        EXECUTE format('GRANT USAGE ON SCHEMA %I TO %I', app_schema, role_name);

        -- Table, privilege, and the columns (NULL: the whole table).
        FOR g IN
            SELECT v.tbl, v.priv, v.cols
            FROM (VALUES
                ('project', 'SELECT', NULL::text[]),
                ('user_project', 'SELECT', NULL),
                ('layer', 'SELECT', NULL),
                ('layer_project', 'SELECT', NULL),
                ('layer_project_group', 'SELECT', NULL),
                ('layer_style', 'SELECT', NULL),
                ('bundle', 'SELECT', NULL),
                ('bundle_layer', 'SELECT', NULL),
                ('connection_layer', 'SELECT', NULL),
                -- A saved connection as the thumbnail page draws its layers
                -- (_LINK_COLUMNS and _LINK_JOINS): the service and the entry
                -- it belongs to.
                ('connection', 'SELECT', ARRAY[
                    'id', 'parent_id', 'kind', 'status', 'name', 'delivery',
                    'allow_public', 'deleted_at']),
                ('layer', 'UPDATE', ARRAY['thumbnail_url']),
                ('project', 'UPDATE', ARRAY['thumbnail_url']),
                ('bundle', 'UPDATE', ARRAY['thumbnail_url'])
            ) AS v(tbl, priv, cols)
        LOOP
            IF (g.tbl = 'connection'
                AND (g.cols IS NULL OR g.cols && ARRAY['secret_encrypted', 'secret_hint']))
               OR g.tbl = 'connection_job_grant' THEN
                RAISE EXCEPTION 'goat_print_grants: % on %.% would reach a sign-in',
                    g.priv, app_schema, g.tbl;
            END IF;
            IF to_regclass(format('%I.%I', app_schema, g.tbl)) IS NULL THEN
                RAISE NOTICE 'goat_print_grants: no table %.% yet', app_schema, g.tbl;
                CONTINUE;
            END IF;
            SELECT string_agg(c, ', ') FILTER (WHERE NOT present),
                   string_agg(quote_ident(c), ', ') FILTER (WHERE present)
            INTO missing, present_columns
            FROM (
                SELECT c, EXISTS (
                    SELECT 1 FROM pg_attribute a
                    WHERE a.attrelid = format('%I.%I', app_schema, g.tbl)::regclass
                      AND a.attname = c AND a.attnum > 0 AND NOT a.attisdropped
                ) AS present
                FROM unnest(g.cols) AS c
            ) AS listed;
            IF missing IS NOT NULL THEN
                RAISE NOTICE 'goat_print_grants: no column % of %.% yet',
                    missing, app_schema, g.tbl;
            END IF;
            IF g.cols IS NOT NULL AND present_columns IS NULL THEN
                CONTINUE;
            END IF;
            EXECUTE format(
                'GRANT %s%s ON %I.%I TO %I',
                g.priv,
                CASE WHEN g.cols IS NULL THEN '' ELSE ' (' || present_columns || ')' END,
                app_schema, g.tbl, role_name
            );
        END LOOP;

        -- DuckLake's catalog, read only: a table layer's preview reads its
        -- rows through a read-only attach. The owner's writes create inlined
        -- tables later, which the default privilege covers.
        IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = lake_schema)
           AND lake_schema <> app_schema THEN
            EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA %I FROM %I', lake_schema, role_name);
            EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA %I FROM %I', lake_schema, role_name);
            EXECUTE format('REVOKE CREATE ON SCHEMA %I FROM %I', lake_schema, role_name);
            EXECUTE format('GRANT USAGE ON SCHEMA %I TO %I', lake_schema, role_name);
            EXECUTE format('GRANT SELECT ON ALL TABLES IN SCHEMA %I TO %I', lake_schema, role_name);
            EXECUTE format(
                'ALTER DEFAULT PRIVILEGES IN SCHEMA %I REVOKE ALL ON TABLES FROM %I',
                lake_schema, role_name
            );
            EXECUTE format(
                'ALTER DEFAULT PRIVILEGES IN SCHEMA %I GRANT SELECT ON TABLES TO %I',
                lake_schema, role_name
            );
        END IF;

        -- What the role can do in the end, through PUBLIC or another
        -- membership too: never read a sign-in or a job grant.
        IF to_regclass(format('%I.connection', app_schema)) IS NOT NULL
           AND (has_column_privilege(role_name, format('%I.connection', app_schema), 'secret_encrypted', 'SELECT')
                OR has_column_privilege(role_name, format('%I.connection', app_schema), 'secret_hint', 'SELECT')) THEN
            RAISE EXCEPTION 'goat_print_grants: % can read the sign-in of %.connection',
                role_name, app_schema;
        END IF;
        IF to_regclass(format('%I.connection_job_grant', app_schema)) IS NOT NULL
           AND has_table_privilege(role_name, format('%I.connection_job_grant', app_schema), 'SELECT') THEN
            RAISE EXCEPTION 'goat_print_grants: % can read %.connection_job_grant',
                role_name, app_schema;
        END IF;
        -- Nor run a function as its owner: the schema's SECURITY DEFINER
        -- functions are revoked from PUBLIC in their own files and granted
        -- to no role here.
        SELECT string_agg(p.oid::regprocedure::text, ', ') INTO breach
        FROM pg_proc p
        WHERE p.pronamespace = app_schema::regnamespace
          AND p.prosecdef
          AND has_function_privilege(role_name, p.oid, 'EXECUTE');
        IF breach IS NOT NULL THEN
            RAISE EXCEPTION 'goat_print_grants: % can execute %', role_name, breach;
        END IF;
    END
$$;

REVOKE ALL ON FUNCTION customer.goat_print_grants(text, text) FROM PUBLIC;
