CREATE OR REPLACE FUNCTION customer.goat_job_grants(role_name text DEFAULT 'goat_job')
RETURNS void
LANGUAGE plpgsql
AS $$
    -- What tools jobs may touch, granted to the group role their logins act
    -- as (goat_job). The grants hold against a subverted job: one that runs
    -- code of its own choosing with its login (spec 18.5). So a job gets
    -- what goatlib's tools measurably read and write, and nothing a more
    -- privileged role could later run:
    --
    -- - Reads: the tables tools read, and the tables customer.can() and the
    --   triggers on the written tables read as the caller; connection to the
    --   columns named; project_public to project_id and config only (a
    --   refresh holds before a column a published snapshot uses is dropped);
    --   USAGE on the schema PostGIS lives in, for its functions and types.
    --   Never the sign-in or its hint, nor a public project's password
    --   (refused even if a list names them), the sealed job grants, any other
    --   table, or the assistant's schema.
    -- - Writes: the named tables, to the column where a table carries
    --   ownership, placement or sign-in state. No authorization, identity or
    --   billing table. On connection: new entries without a parent or a
    --   sign-in (project import), and only the status columns of existing
    --   ones, never url, owner, parent, sign-in kind, config or delivery.
    -- - Nothing to plant code with: no CREATE on any schema, no TRIGGER, no
    --   TRUNCATE, no setval, no sequence of a table it does not insert
    --   into. A job owns nothing, so no trigger, default,
    --   policy or function of its own runs when geoapi, core or a
    --   maintenance task writes or reads after it. Its DuckLake attach turns
    --   data inlining off (DATA_INLINING_ROW_LIMIT 0), so its writes never
    --   create catalog tables; it writes the catalog's tables and the inlined
    --   tables the owner's writes created. Of ducklake_metadata it only
    --   inserts a table's parquet_row_group_size, or sets that row's value
    --   again (a layer written in Hilbert order keeps its own row group
    --   size), never a catalog-wide option such as the data path or the
    --   inlining limit (a stored inlining limit would beat its attach
    --   option), and deletes no row.
    -- - Guards on what jobs may write, as constraint triggers that act only
    --   when the session's login holds the role's privileges or the session
    --   acts as the role (never for a superuser): no OGC entry and no offers
    --   on connection (an entry's
    --   offers decide where its sign-in may go, so only the server writes
    --   them), only relative paths without `..` into the path columns of
    --   DuckLake's catalog (no file outside the lake is read, written or
    --   deleted for a job's catalog rows), and in ducklake_metadata only a
    --   table's parquet_row_group_size, a row count no larger than the
    --   catalog's own.
    -- - It ends by checking what the role can do in the end, PUBLIC
    --   included, and fails rather than warns: CREATE on a schema, a delete
    --   in ducklake_metadata, setval on a sequence, the sign-in columns, a
    --   public project's password, a function kept back, a guard trigger
    --   missing or disabled.
    --
    -- Run by the schemas' owner, at migration and at every processes start.
    -- It first takes back everything the role holds in both schemas, so each
    -- run converges on this list. A new table or column gets nothing until it
    -- is named here; a name that does not exist (yet) is skipped with a
    -- notice, and core's authz test fails on a name no table has. Idempotent;
    -- does nothing while the role does not exist. Concurrent runs take turns
    -- on an advisory lock, since concurrent GRANTs on one object can fail
    -- with "tuple concurrently updated".
    --
    -- The install rewrites only qualified `customer.` names, so the app
    -- schema is the one this function lives in. DuckLake's catalog schema is
    -- the setting goat.ducklake_catalog_schema when the caller sets it
    -- (processes passes DUCKLAKE_CATALOG_SCHEMA, tests their scratch
    -- catalog), else that setting's default; skipped while it does not exist.
    DECLARE
        app_schema text;
        postgis_schema text;
        lake_schema CONSTANT text := COALESCE(
            NULLIF(current_setting('goat.ducklake_catalog_schema', true), ''),
            'ducklake'
        );
        -- Read, not written: what customer.can() and the triggers on written
        -- tables read as the caller, and what tools read.
        read_only CONSTANT text[] := ARRAY[
            'organization', 'permission', 'resource', 'resource_grant',
            'resource_permission', 'role', 'role_permission', 'space', 'team',
            'template', 'uploaded_asset', 'user', 'user_role', 'user_team'
        ];
        w record;
        missing text;
        present_columns text;
        seq record;
        fn record;
        target record;
        breach text;
        previous_lock_timeout text := current_setting('lock_timeout');
    BEGIN
        PERFORM set_config('lock_timeout', '60s', true);
        BEGIN
            PERFORM pg_advisory_xact_lock(hashtext('customer.goat_job_grants'));
        EXCEPTION WHEN lock_not_available THEN
            RAISE EXCEPTION 'goat_job_grants: another run held its lock for 60 seconds; run it again'
                USING ERRCODE = 'lock_not_available';
        END;
        PERFORM set_config('lock_timeout', previous_lock_timeout, true);
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = role_name) THEN
            RETURN;
        END IF;

        SELECT n.nspname INTO app_schema
        FROM pg_proc p
        JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE p.oid = 'customer.goat_job_grants(text)'::regprocedure;

        -- Start from nothing (revoking a table also revokes its columns).
        EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA %I FROM %I', app_schema, role_name);
        EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA %I FROM %I', app_schema, role_name);
        EXECUTE format('REVOKE CREATE ON SCHEMA %I FROM %I', app_schema, role_name);
        EXECUTE format('GRANT USAGE ON SCHEMA %I TO %I', app_schema, role_name);

        -- The schema PostGIS lives in (usually public): USAGE only, so jobs
        -- find ST_* functions and the geometry type by name where a
        -- deployment takes it away from PUBLIC. Its functions keep PUBLIC's
        -- EXECUTE, and the role gets nothing else there.
        SELECT n.nspname INTO postgis_schema
        FROM pg_extension e
        JOIN pg_namespace n ON n.oid = e.extnamespace
        WHERE e.extname = 'postgis';
        IF postgis_schema IS NOT NULL AND postgis_schema <> app_schema THEN
            EXECUTE format('GRANT USAGE ON SCHEMA %I TO %I', postgis_schema, role_name);
        END IF;

        -- The write set: table, privilege, and the columns (NULL: the whole
        -- table). Each written table is also read, except connection, which
        -- is read to the column listed here.
        FOR w IN
            SELECT v.tbl, v.priv, v.cols
            FROM (VALUES
                -- What jobs read of connection: the entry resolution of
                -- connections/source.py (COALESCE(parent_id, id)), project
                -- import and export, customer.can() and a refresh's outcome.
                -- Never the sign-in or its hint.
                ('connection', 'SELECT', ARRAY[
                    'id', 'name', 'kind', 'url', 'config', 'delivery', 'auth_kind',
                    'status', 'status_detail', 'checked_at', 'failing_since',
                    'reached_at', 'user_id', 'space_id', 'folder_id', 'parent_id',
                    'deleted_at', 'restricted', 'gallery_id', 'created_at',
                    'updated_at']),
                -- Published snapshots, for the columns a refresh would drop
                -- (goatlib.connections.columns_in_use). Never the password.
                ('project_public', 'SELECT', ARRAY['project_id', 'config']),
                ('layer', 'INSERT', NULL::text[]),
                ('layer', 'UPDATE', ARRAY[
                    'name', 'description', 'tags', 'type', 'feature_layer_type',
                    'feature_layer_geometry_type', 'extent', 'size', 'data_type',
                    'url', 'field_config', 'other_properties', 'updated_at']),
                ('layer', 'DELETE', NULL),
                ('layer_project', 'INSERT', NULL),
                ('layer_project', 'UPDATE', ARRAY[
                    'layer_id', 'name', 'order', 'shareable', 'other_properties',
                    'active_style_id', 'updated_at']),
                ('layer_project_group', 'INSERT', NULL),
                ('layer_project_group', 'UPDATE', ARRAY['order']),
                ('layer_project_group', 'DELETE', NULL),
                ('layer_style', 'INSERT', NULL),
                ('layer_style_revision', 'INSERT', NULL),
                ('layer_serial_counter', 'INSERT', NULL),
                ('layer_serial_counter', 'UPDATE', ARRAY['last_value', 'updated_at']),
                ('project', 'INSERT', NULL),
                ('project', 'UPDATE', ARRAY[
                    'layer_order', 'builder_config', 'custom_basemaps', 'updated_at']),
                ('user_project', 'INSERT', NULL),
                ('folder', 'INSERT', NULL),
                ('workflow', 'INSERT', NULL),
                ('workflow', 'UPDATE', ARRAY['config', 'updated_at']),
                ('report_layout', 'INSERT', NULL),
                ('bundle', 'INSERT', NULL),
                ('bundle', 'UPDATE', ARRAY[
                    'status', 'dataset_metadata', 'layers_revision', 'updated_at']),
                ('bundle', 'DELETE', NULL),
                ('bundle_artifact', 'INSERT', NULL),
                ('bundle_artifact', 'UPDATE', ARRAY[
                    'build_status', 'job_id', 'storage_path', 'size', 'revision',
                    'properties', 'updated_at']),
                ('bundle_dependency', 'UPDATE', ARRAY['built_revision']),
                ('bundle_layer', 'INSERT', NULL),
                -- A project import's own entries: no parent, no sign-in.
                ('connection', 'INSERT', ARRAY[
                    'id', 'name', 'kind', 'url', 'config', 'delivery', 'auth_kind',
                    'status', 'user_id', 'space_id', 'folder_id', 'updated_at']),
                -- A refresh's outcome (finish_run), never the address or owner.
                ('connection', 'UPDATE', ARRAY[
                    'status', 'status_detail', 'checked_at', 'failing_since',
                    'reached_at']),
                -- A new copy's schedule (Import as new layer keeps the old
                -- layer's), never the schedule of an existing one.
                ('connection_layer', 'INSERT', ARRAY[
                    'layer_id', 'connection_id', 'resource', 'legend_urls', 'styles',
                    'state', 'refresh_status', 'updated_at', 'schedule_freq',
                    'schedule_time', 'schedule_weekday', 'schedule_monthday',
                    'schedule_tz']),
                ('connection_layer', 'UPDATE', ARRAY[
                    'refresh_status', 'failure_count', 'last_refresh_at',
                    'last_success_at', 'next_refresh_at', 'review', 'source_version',
                    'waive_check']),
                ('connection_refresh_run', 'INSERT', NULL),
                ('connection_refresh_run', 'UPDATE', ARRAY[
                    'finished_at', 'outcome', 'reason', 'message', 'rows', 'bytes',
                    'pages', 'capped'])
            ) AS v(tbl, priv, cols)
            UNION ALL
            SELECT t, 'SELECT', NULL FROM unnest(read_only) AS t
        LOOP
            -- The sign-in never reaches a job, whatever a list here says.
            IF w.cols && ARRAY['secret_encrypted', 'secret_hint']
               OR (w.tbl = 'connection' AND w.cols IS NULL)
               OR w.tbl = 'connection_job_grant' THEN
                RAISE EXCEPTION 'goat_job_grants: % on %.% would reach a sign-in',
                    w.priv, app_schema, w.tbl;
            END IF;
            -- A public project's password never reaches a job either.
            IF w.tbl = 'project_public'
               AND (w.cols IS NULL OR w.cols && ARRAY['password']) THEN
                RAISE EXCEPTION 'goat_job_grants: % on %.% would reach a public project''s password',
                    w.priv, app_schema, w.tbl;
            END IF;
            -- Only processes records the jobs that may start jobs, and for whom.
            IF w.tbl = 'child_job_parent' THEN
                RAISE EXCEPTION 'goat_job_grants: % on %.% would let a job start jobs for any user',
                    w.priv, app_schema, w.tbl;
            END IF;
            -- 0028 runs this function as it is now, also on a fresh database
            -- whose schema is still at 0028: a name a later revision adds
            -- is skipped there (core's authz test checks every name exists).
            IF to_regclass(format('%I.%I', app_schema, w.tbl)) IS NULL THEN
                RAISE NOTICE 'goat_job_grants: no table %.% yet', app_schema, w.tbl;
                CONTINUE;
            END IF;
            SELECT string_agg(c, ', ') FILTER (WHERE NOT present),
                   string_agg(quote_ident(c), ', ') FILTER (WHERE present)
            INTO missing, present_columns
            FROM (
                SELECT c, EXISTS (
                    SELECT 1 FROM pg_attribute a
                    WHERE a.attrelid = format('%I.%I', app_schema, w.tbl)::regclass
                      AND a.attname = c AND a.attnum > 0 AND NOT a.attisdropped
                ) AS present
                FROM unnest(w.cols) AS c
            ) AS listed;
            IF missing IS NOT NULL THEN
                RAISE NOTICE 'goat_job_grants: no column % of %.% yet',
                    missing, app_schema, w.tbl;
            END IF;
            IF w.cols IS NOT NULL AND present_columns IS NULL THEN
                CONTINUE;
            END IF;
            EXECUTE format(
                'GRANT %s%s ON %I.%I TO %I',
                w.priv,
                CASE WHEN w.cols IS NULL THEN '' ELSE ' (' || present_columns || ')' END,
                app_schema, w.tbl, role_name
            );
            IF w.tbl <> 'connection' AND w.priv <> 'SELECT' THEN
                EXECUTE format('GRANT SELECT ON %I.%I TO %I', app_schema, w.tbl, role_name);
            END IF;
            -- nextval for the serial and identity ids of a table jobs insert
            -- into, and of no other table; no setval.
            IF w.priv = 'INSERT' THEN
                FOR seq IN
                    SELECT s.oid::regclass AS name
                    FROM pg_depend d
                    JOIN pg_class s ON s.oid = d.objid AND s.relkind = 'S'
                    WHERE d.classid = 'pg_class'::regclass
                      AND d.refclassid = 'pg_class'::regclass
                      AND d.refobjid = format('%I.%I', app_schema, w.tbl)::regclass
                      AND d.deptype IN ('a', 'i')
                LOOP
                    EXECUTE format('GRANT USAGE, SELECT ON SEQUENCE %s TO %I', seq.name, role_name);
                END LOOP;
            END IF;
        END LOOP;

        -- The guard on connection: a job's login writes no OGC entry and no
        -- offers (it may still update the status of one).
        EXECUTE 'CREATE OR REPLACE FUNCTION ' || quote_ident(app_schema) || $q$.connection_job_guard()
            RETURNS trigger
            LANGUAGE plpgsql
            SET search_path = pg_catalog, pg_temp
            AS $g$
            BEGIN
                -- A job: its login holds the role's privileges (inherited
                -- membership), or the session acts as the role. Not a
                -- superuser, not an admin holding ADMIN only, not a role
                -- granted the group WITH INHERIT FALSE that did not SET it.
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = TG_ARGV[0])
                   OR (SELECT rolsuper FROM pg_roles WHERE rolname = session_user)
                   OR NOT (pg_has_role(session_user, TG_ARGV[0], 'USAGE')
                           OR pg_has_role(current_user, TG_ARGV[0], 'USAGE')) THEN
                    RETURN NULL;
                END IF;
                IF (TG_OP = 'INSERT' AND (NEW.kind = 'ogc' OR NEW.config ? 'offers'))
                   OR (TG_OP = 'UPDATE' AND (
                        (NEW.kind = 'ogc' AND NEW.kind IS DISTINCT FROM OLD.kind)
                        OR (NEW.config ? 'offers'
                            AND NEW.config IS DISTINCT FROM OLD.config))) THEN
                    RAISE EXCEPTION 'a job may not write an OGC entry: offers are written by the server'
                        USING ERRCODE = 'insufficient_privilege';
                END IF;
                RETURN NULL;
            END
            $g$
        $q$;

        -- The guard on DuckLake's catalog paths.
        EXECUTE 'CREATE OR REPLACE FUNCTION ' || quote_ident(app_schema) || $q$.goat_job_path_guard()
            RETURNS trigger
            LANGUAGE plpgsql
            SET search_path = pg_catalog, pg_temp
            AS $g$
            BEGIN
                -- A job: its login holds the role's privileges (inherited
                -- membership), or the session acts as the role. Not a
                -- superuser, not an admin holding ADMIN only, not a role
                -- granted the group WITH INHERIT FALSE that did not SET it.
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = TG_ARGV[0])
                   OR (SELECT rolsuper FROM pg_roles WHERE rolname = session_user)
                   OR NOT (pg_has_role(session_user, TG_ARGV[0], 'USAGE')
                           OR pg_has_role(current_user, TG_ARGV[0], 'USAGE')) THEN
                    RETURN NULL;
                END IF;
                -- Snapshot bookkeeping on a row whose path stays as it was
                -- passes, whatever older rows hold.
                IF TG_OP = 'UPDATE'
                   AND NEW.path IS NOT DISTINCT FROM OLD.path
                   AND NEW.path_is_relative IS NOT DISTINCT FROM OLD.path_is_relative THEN
                    RETURN NULL;
                END IF;
                IF NEW.path_is_relative IS NOT TRUE
                   OR NEW.path IS NULL
                   OR NEW.path ~ '^/|^[A-Za-z][A-Za-z0-9+.-]*:'
                   OR NEW.path ~ '(^|/)[.][.](/|$)'
                   OR strpos(NEW.path, chr(92)) > 0 THEN
                    RAISE EXCEPTION 'a job may write only relative paths inside the lake into %',
                        TG_TABLE_NAME
                        USING ERRCODE = 'insufficient_privilege';
                END IF;
                RETURN NULL;
            END
            $g$
        $q$;

        -- The guard on DuckLake's options: a job stores only a table's row
        -- group size, a row count no larger than the catalog's own (DuckLake's
        -- default, 122880, while the catalog stores none). DuckLake inserts
        -- the row the first time and updates its value when the option is
        -- set again for the same table, so an update keeps key, scope and
        -- table, and changes the value only.
        EXECUTE 'CREATE OR REPLACE FUNCTION ' || quote_ident(app_schema) || $q$.goat_job_metadata_guard()
            RETURNS trigger
            LANGUAGE plpgsql
            SET search_path = pg_catalog, pg_temp
            AS $g$
            DECLARE
                catalog_size text;
            BEGIN
                -- A job: its login holds the role's privileges (inherited
                -- membership), or the session acts as the role. Not a
                -- superuser, not an admin holding ADMIN only, not a role
                -- granted the group WITH INHERIT FALSE that did not SET it.
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = TG_ARGV[0])
                   OR (SELECT rolsuper FROM pg_roles WHERE rolname = session_user)
                   OR NOT (pg_has_role(session_user, TG_ARGV[0], 'USAGE')
                           OR pg_has_role(current_user, TG_ARGV[0], 'USAGE')) THEN
                    RETURN NULL;
                END IF;
                EXECUTE format(
                    'SELECT value FROM %I.%I WHERE key = $1 AND scope IS NULL LIMIT 1',
                    TG_TABLE_SCHEMA, TG_TABLE_NAME
                ) INTO catalog_size USING 'parquet_row_group_size';
                IF catalog_size IS NULL OR catalog_size !~ '^[1-9][0-9]{0,8}$' THEN
                    catalog_size := '122880';
                END IF;
                -- Two checks: the cast runs only on a value already known to
                -- be a row count.
                IF NEW.key IS DISTINCT FROM 'parquet_row_group_size'
                   OR NEW.scope IS DISTINCT FROM 'table'
                   OR NEW.scope_id IS NULL
                   OR NEW.value IS NULL
                   OR NEW.value !~ '^[1-9][0-9]{0,8}$'
                   OR (TG_OP = 'UPDATE' AND (
                        NEW.key IS DISTINCT FROM OLD.key
                        OR NEW.scope IS DISTINCT FROM OLD.scope
                        OR NEW.scope_id IS DISTINCT FROM OLD.scope_id)) THEN
                    RAISE EXCEPTION 'a job may store only a table''s parquet_row_group_size, '
                        'at most %, in %', catalog_size, TG_TABLE_NAME
                        USING ERRCODE = 'insufficient_privilege';
                END IF;
                IF NEW.value::bigint > catalog_size::bigint THEN
                    RAISE EXCEPTION 'a job may store only a table''s parquet_row_group_size, '
                        'at most %, in %', catalog_size, TG_TABLE_NAME
                        USING ERRCODE = 'insufficient_privilege';
                END IF;
                RETURN NULL;
            END
            $g$
        $q$;

        -- The counting triggers' functions run as their owner and are
        -- revoked from PUBLIC in their own files; taken back here too, so a
        -- run before those files are reinstalled passes the checks below.
        IF to_regprocedure(format('%I.log_storage_usage()', app_schema)) IS NOT NULL THEN
            EXECUTE format('REVOKE ALL ON FUNCTION %I.log_storage_usage() FROM PUBLIC', app_schema);
        END IF;
        IF to_regprocedure(format('%I.log_project_count()', app_schema)) IS NOT NULL THEN
            EXECUTE format('REVOKE ALL ON FUNCTION %I.log_project_count() FROM PUBLIC', app_schema);
        END IF;

        -- Functions running as the caller (customer.can and its helpers);
        -- a function running as its owner only by name (connection_child).
        -- The billing functions are kept back by name as well, on purpose:
        -- they must stay out of reach even if one stops being SECURITY
        -- DEFINER (they are revoked from PUBLIC too); so are this function
        -- and the print role's grants (goat_print_grants).
        FOR fn IN
            SELECT p.oid::regprocedure AS signature,
                   (p.prosecdef AND p.proname <> 'connection_child')
                   OR p.proname IN ('ai_credits_left', 'charge_ai_answer', 'goat_job_grants',
                              'goat_print_grants') AS kept_back
            FROM pg_proc p
            JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname = app_schema
        LOOP
            EXECUTE format(
                CASE WHEN fn.kept_back
                     THEN 'REVOKE EXECUTE ON ROUTINE %s FROM %I'
                     ELSE 'GRANT EXECUTE ON ROUTINE %s TO %I' END,
                fn.signature, role_name
            );
        END LOOP;

        IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = lake_schema) THEN
            EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA %I FROM %I', lake_schema, role_name);
            EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA %I FROM %I', lake_schema, role_name);
            EXECUTE format('REVOKE CREATE ON SCHEMA %I FROM %I', lake_schema, role_name);
            EXECUTE format('GRANT USAGE ON SCHEMA %I TO %I', lake_schema, role_name);
            EXECUTE format(
                'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA %I TO %I',
                lake_schema, role_name
            );
            IF to_regclass(format('%I.ducklake_metadata', lake_schema)) IS NOT NULL THEN
                EXECUTE format(
                    'REVOKE DELETE ON %I.ducklake_metadata FROM %I',
                    lake_schema, role_name
                );
            END IF;
            EXECUTE format(
                'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA %I TO %I',
                lake_schema, role_name
            );
            -- Inlined tables the owner's DuckLake writes create later stay
            -- writable for jobs.
            EXECUTE format(
                'ALTER DEFAULT PRIVILEGES IN SCHEMA %I '
                'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO %I',
                lake_schema, role_name
            );
        END IF;

        -- The guard triggers: on connection, on ducklake_metadata, and on
        -- every catalog table with a path (the job's rows stay inside the
        -- lake; DuckLake's own writes are relative, measured). A trigger already in place as wanted is
        -- left alone, so a start takes no lock on those tables; otherwise
        -- the DDL waits a few seconds at most (installing waits for writers,
        -- replacing also for readers such as a long DuckLake read) and fails
        -- naming the table.
        FOR target IN
            SELECT * FROM (
                SELECT app_schema AS nsp, 'connection'::text AS tbl,
                       'connection_job_guard'::text AS trg
                WHERE to_regclass(format('%I.connection', app_schema)) IS NOT NULL
                UNION ALL
                SELECT lake_schema, 'ducklake_metadata', 'goat_job_metadata_guard'
                WHERE to_regclass(format('%I.ducklake_metadata', lake_schema)) IS NOT NULL
                UNION ALL
                SELECT lake_schema, c.relname::text, 'goat_job_path_guard'
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = lake_schema
                WHERE c.relkind = 'r'
                  AND EXISTS (SELECT 1 FROM pg_attribute a
                              WHERE a.attrelid = c.oid AND a.attname = 'path'
                                AND NOT a.attisdropped)
                  AND EXISTS (SELECT 1 FROM pg_attribute a
                              WHERE a.attrelid = c.oid AND a.attname = 'path_is_relative'
                                AND NOT a.attisdropped)
            ) AS targets
            WHERE NOT EXISTS (
                SELECT 1 FROM pg_trigger t
                WHERE t.tgrelid = format('%I.%I', targets.nsp, targets.tbl)::regclass
                  AND t.tgname = targets.trg
                  AND t.tgfoid = format('%I.%I()', app_schema, targets.trg)::regprocedure
                  AND t.tgtype = 21  -- AFTER, FOR EACH ROW, INSERT OR UPDATE
                  AND t.tgconstraint <> 0
                  AND t.tgenabled IN ('O', 'A')
                  AND t.tgnargs = 1
                  AND t.tgargs = convert_to(role_name, 'UTF8') || '\x00'::bytea
            )
        LOOP
            PERFORM set_config('lock_timeout', '5s', true);
            BEGIN
                EXECUTE format(
                    'DROP TRIGGER IF EXISTS %I ON %I.%I', target.trg, target.nsp, target.tbl
                );
                EXECUTE format(
                    'CREATE CONSTRAINT TRIGGER %I AFTER INSERT OR UPDATE ON %I.%I '
                    'FOR EACH ROW EXECUTE FUNCTION %I.%I(%L)',
                    target.trg, target.nsp, target.tbl, app_schema, target.trg, role_name
                );
            EXCEPTION WHEN lock_not_available THEN
                RAISE EXCEPTION 'goat_job_grants: %.% stayed locked for 5 seconds, so its % '
                    'could not be installed; run it again', target.nsp, target.tbl, target.trg
                    USING ERRCODE = 'lock_not_available';
            END;
            PERFORM set_config('lock_timeout', previous_lock_timeout, true);
        END LOOP;

        -- What the role can do in the end, through PUBLIC as well. CREATE
        -- through PUBLIC (a public schema from before PostgreSQL 15) cannot
        -- be taken back per role, so the run fails and says where.
        SELECT string_agg(quote_ident(nspname), ', ') INTO breach
        FROM pg_namespace
        WHERE nspname NOT LIKE 'pg\_temp\_%'
          AND nspname NOT LIKE 'pg\_toast\_temp\_%'
          AND oid IS DISTINCT FROM pg_my_temp_schema()
          AND has_schema_privilege(role_name, oid, 'CREATE');
        IF breach IS NOT NULL THEN
            RAISE EXCEPTION 'goat_job_grants: % can create objects in schema %; '
                'revoke CREATE there from PUBLIC', role_name, breach;
        END IF;
        IF to_regclass(format('%I.ducklake_metadata', lake_schema)) IS NOT NULL
           AND has_table_privilege(
               role_name, format('%I.ducklake_metadata', lake_schema),
               'DELETE') THEN
            RAISE EXCEPTION 'goat_job_grants: % can delete from %.ducklake_metadata',
                role_name, lake_schema;
        END IF;
        SELECT string_agg(c.oid::regclass::text, ', ') INTO breach
        FROM pg_class c
        WHERE CASE WHEN c.relkind = 'S'
                   THEN has_sequence_privilege(role_name, c.oid, 'UPDATE')
                   ELSE false END;
        IF breach IS NOT NULL THEN
            RAISE EXCEPTION 'goat_job_grants: % can set the sequences %', role_name, breach;
        END IF;
        SELECT string_agg(a.attname, ', ') INTO breach
        FROM pg_attribute a
        WHERE a.attrelid = format('%I.connection', app_schema)::regclass
          AND a.attname IN ('secret_encrypted', 'secret_hint')
          AND NOT a.attisdropped
          AND has_column_privilege(role_name, a.attrelid, a.attnum, 'SELECT');
        IF breach IS NOT NULL
           OR has_table_privilege(
               role_name, format('%I.connection_job_grant', app_schema),
               'SELECT, INSERT, UPDATE, DELETE')
           -- Column-level grants are invisible to has_table_privilege.
           OR has_any_column_privilege(
               role_name, format('%I.connection_job_grant', app_schema),
               'SELECT, INSERT, UPDATE') THEN
            RAISE EXCEPTION 'goat_job_grants: % can read the sign-in (%)',
                role_name, COALESCE(breach, 'connection_job_grant');
        END IF;
        -- to_regclass, not ::regclass: a schema without project_public
        -- (goatlib's scratch schemas) has nothing to check.
        IF EXISTS (
               SELECT 1 FROM pg_attribute a
               WHERE a.attrelid = to_regclass(format('%I.project_public', app_schema))
                 AND a.attname = 'password'
                 AND NOT a.attisdropped
                 AND has_column_privilege(role_name, a.attrelid, a.attnum, 'SELECT')
           ) THEN
            RAISE EXCEPTION 'goat_job_grants: % can read a public project''s password (project_public.password)',
                role_name;
        END IF;
        IF to_regclass(format('%I.child_job_parent', app_schema)) IS NOT NULL
           AND (has_table_privilege(
                    role_name, format('%I.child_job_parent', app_schema),
                    'SELECT, INSERT, UPDATE, DELETE')
                OR has_any_column_privilege(
                    role_name, format('%I.child_job_parent', app_schema),
                    'SELECT, INSERT, UPDATE')) THEN
            RAISE EXCEPTION 'goat_job_grants: % can reach the recorded parent jobs (child_job_parent)',
                role_name;
        END IF;
        SELECT string_agg(p.oid::regprocedure::text, ', ') INTO breach
        FROM pg_proc p
        WHERE p.pronamespace = app_schema::regnamespace
          AND ((p.prosecdef AND p.proname <> 'connection_child')
               OR p.proname IN ('ai_credits_left', 'charge_ai_answer', 'goat_job_grants',
                              'goat_print_grants'))
          AND has_function_privilege(role_name, p.oid, 'EXECUTE');
        IF breach IS NOT NULL THEN
            RAISE EXCEPTION 'goat_job_grants: % can execute %', role_name, breach;
        END IF;
        -- The guards are in place: on connection, and on ducklake_metadata
        -- and every catalog table with a path while the lake exists.
        SELECT string_agg(format('%s on %I.%I', targets.trg, targets.nsp, targets.tbl), ', ')
        INTO breach
        FROM (
            SELECT app_schema AS nsp, 'connection'::text AS tbl,
                   'connection_job_guard'::text AS trg
            WHERE to_regclass(format('%I.connection', app_schema)) IS NOT NULL
            UNION ALL
            SELECT lake_schema, 'ducklake_metadata', 'goat_job_metadata_guard'
            WHERE to_regclass(format('%I.ducklake_metadata', lake_schema)) IS NOT NULL
            UNION ALL
            SELECT lake_schema, c.relname::text, 'goat_job_path_guard'
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = lake_schema
            WHERE c.relkind = 'r'
              AND EXISTS (SELECT 1 FROM pg_attribute a
                          WHERE a.attrelid = c.oid AND a.attname = 'path'
                            AND NOT a.attisdropped)
              AND EXISTS (SELECT 1 FROM pg_attribute a
                          WHERE a.attrelid = c.oid AND a.attname = 'path_is_relative'
                            AND NOT a.attisdropped)
        ) AS targets
        WHERE NOT EXISTS (
            SELECT 1 FROM pg_trigger t
            WHERE t.tgrelid = format('%I.%I', targets.nsp, targets.tbl)::regclass
              AND t.tgname = targets.trg
              AND t.tgfoid = format('%I.%I()', app_schema, targets.trg)::regprocedure
              AND t.tgtype = 21
              AND t.tgconstraint <> 0
              AND t.tgenabled IN ('O', 'A')
              AND t.tgnargs = 1
              AND t.tgargs = convert_to(role_name, 'UTF8') || '\x00'::bytea
        );
        IF breach IS NOT NULL THEN
            RAISE EXCEPTION 'goat_job_grants: guard missing: %', breach;
        END IF;
    END;
$$;

-- The schemas' owner runs it (migration, processes at start); nobody else.
REVOKE ALL ON FUNCTION customer.goat_job_grants(text) FROM PUBLIC;
