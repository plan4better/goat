CREATE OR REPLACE FUNCTION customer.goat_job_grants(role_name text DEFAULT 'goat_job')
RETURNS void
LANGUAGE plpgsql
AS $$
    -- What tools jobs may touch, granted to the group role their logins act
    -- as (goat_job): every table, sequence and function of the app schema
    -- and DuckLake's catalog, except the sign-in column of connection, the
    -- sealed job grants and the functions revoked from PUBLIC; nothing of the
    -- assistant's schema. Run by the schemas' owner, at migration and at
    -- every processes start, so every table of the app schema, including one
    -- a later migration adds, is granted by the next run: a new table holding
    -- secrets must be added to the REVOKE list below. Idempotent; does
    -- nothing while the role does not exist. Concurrent runs take turns on
    -- an advisory lock, since concurrent GRANTs on one object can fail with
    -- "tuple concurrently updated".
    --
    -- The install rewrites only qualified `customer.` names, so the app
    -- schema is the one this function lives in. DuckLake's catalog schema is
    -- DUCKLAKE_CATALOG_SCHEMA's default, skipped while it does not exist.
    DECLARE
        app_schema text;
        lake_schema CONSTANT text := 'ducklake';
        connection_columns text;
        fn record;
    BEGIN
        PERFORM pg_advisory_xact_lock(hashtext('customer.goat_job_grants'));
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = role_name) THEN
            RETURN;
        END IF;

        SELECT n.nspname INTO app_schema
        FROM pg_proc p
        JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE p.oid = 'customer.goat_job_grants(text)'::regprocedure;

        EXECUTE format('GRANT USAGE ON SCHEMA %I TO %I', app_schema, role_name);
        EXECUTE format(
            'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA %I TO %I',
            app_schema, role_name
        );
        EXECUTE format(
            'GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA %I TO %I',
            app_schema, role_name
        );
        -- Functions revoked from PUBLIC stay revoked for jobs.
        FOR fn IN
            SELECT p.oid::regprocedure AS signature,
                   p.proname IN ('ai_credits_left', 'charge_ai_answer') AS kept_back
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

        -- Taken back: the sealed grants entirely, and connection to the
        -- column level (revoking the table also revokes its columns).
        EXECUTE format(
            'REVOKE ALL ON %s FROM %I',
            'customer.connection_job_grant'::regclass, role_name
        );
        EXECUTE format(
            'REVOKE ALL ON %s FROM %I', 'customer.connection'::regclass, role_name
        );
        SELECT string_agg(quote_ident(a.attname), ', ' ORDER BY a.attnum)
        INTO connection_columns
        FROM pg_attribute a
        WHERE a.attrelid = 'customer.connection'::regclass
          AND a.attnum > 0
          AND NOT a.attisdropped
          AND a.attname <> 'secret_encrypted';
        EXECUTE format(
            'GRANT SELECT (%1$s), INSERT (%1$s), UPDATE (%1$s) ON %2$s TO %3$I',
            connection_columns, 'customer.connection'::regclass, role_name
        );
        EXECUTE format(
            'GRANT EXECUTE ON FUNCTION %s TO %I',
            'customer.connection_child(uuid, text, text, text)'::regprocedure,
            role_name
        );

        IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = lake_schema) THEN
            EXECUTE format(
                'GRANT USAGE, CREATE ON SCHEMA %I TO %I', lake_schema, role_name
            );
            EXECUTE format(
                'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA %I TO %I',
                lake_schema, role_name
            );
            EXECUTE format(
                'GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA %I TO %I',
                lake_schema, role_name
            );
            -- Tables DuckLake creates while the owner writes (inlined data
            -- and deletes) stay writable for jobs.
            EXECUTE format(
                'ALTER DEFAULT PRIVILEGES IN SCHEMA %I '
                'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO %I',
                lake_schema, role_name
            );
        END IF;
    END;
$$;
