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
    --   triggers on the written tables read as the caller. Never the sign-in
    --   column of connection, the sealed job grants, any other table, or the
    --   assistant's schema.
    -- - Writes: the named tables, to the column where a table carries
    --   ownership, placement or sign-in state. No authorization, identity or
    --   billing table. On connection: new entries without a parent or a
    --   sign-in (project import), and only the status columns of existing
    --   ones, never url, owner, parent, sign-in kind, config or delivery.
    -- - Nothing to plant code with: no CREATE on any schema, no TRIGGER, no
    --   TRUNCATE, no setval. A job owns nothing, so no trigger, default,
    --   policy or function of its own runs when geoapi, core or a
    --   maintenance task writes or reads after it. Its DuckLake attach turns
    --   data inlining off (DATA_INLINING_ROW_LIMIT 0), so its writes never
    --   create catalog tables; it writes the catalog's tables and the inlined
    --   tables the owner's writes created, and only reads ducklake_metadata
    --   (a stored inlining limit would beat its attach option).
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
    -- DUCKLAKE_CATALOG_SCHEMA's default, skipped while it does not exist.
    DECLARE
        app_schema text;
        lake_schema CONSTANT text := 'ducklake';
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
        connection_columns text;
        fn record;
        creatable text;
    BEGIN
        PERFORM pg_advisory_xact_lock(hashtext('customer.goat_job_grants'));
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

        -- The write set: table, privilege, and the columns (NULL: the whole
        -- table). Each written table is also read.
        FOR w IN
            SELECT v.tbl, v.priv, v.cols
            FROM (VALUES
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
                ('connection_layer', 'INSERT', ARRAY[
                    'layer_id', 'connection_id', 'resource', 'legend_urls', 'styles',
                    'state', 'refresh_status', 'updated_at']),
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
        END LOOP;

        -- connection is read to the column: every column but the sign-in.
        SELECT string_agg(quote_ident(a.attname), ', ' ORDER BY a.attnum)
        INTO connection_columns
        FROM pg_attribute a
        WHERE a.attrelid = 'customer.connection'::regclass
          AND a.attnum > 0
          AND NOT a.attisdropped
          AND a.attname <> 'secret_encrypted';
        EXECUTE format(
            'GRANT SELECT (%s) ON %s TO %I',
            connection_columns, 'customer.connection'::regclass, role_name
        );

        -- nextval for the serial ids of the written tables; no setval.
        EXECUTE format(
            'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA %I TO %I',
            app_schema, role_name
        );

        -- Functions running as the caller (customer.can and its helpers);
        -- a function running as its owner only by name. The billing ones
        -- (ai_credits_left, charge_ai_answer) are revoked from PUBLIC too.
        FOR fn IN
            SELECT p.oid::regprocedure AS signature,
                   p.prosecdef AND p.proname NOT IN ('connection_child') AS kept_back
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
                    'REVOKE INSERT, UPDATE, DELETE ON %I.ducklake_metadata FROM %I',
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

        -- CREATE reaching the role through PUBLIC (a public schema from
        -- before PostgreSQL 15) cannot be taken back per role: say so.
        SELECT string_agg(quote_ident(nspname), ', ') INTO creatable
        FROM pg_namespace
        WHERE has_schema_privilege(role_name, oid, 'CREATE');
        IF creatable IS NOT NULL THEN
            RAISE WARNING 'goat_job_grants: % can create objects in schema %; '
                'revoke CREATE there from PUBLIC', role_name, creatable;
        END IF;
    END;
$$;
