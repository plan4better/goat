CREATE OR REPLACE FUNCTION customer.connection_child(
    parent_input uuid,
    kind_input text,
    url_input text,
    protocol_input text DEFAULT NULL
)
RETURNS uuid
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
    -- Privilege gate for jobs, on purpose: SECURITY DEFINER because jobs may
    -- not write `parent_id` (a child row inserted directly would skip the
    -- host check below and carry the parent's sign-in to another host), so
    -- this function is the only way a job creates a child. It runs as the
    -- schema's owner and treats every argument as hostile: the address,
    -- kind and protocol are checked, the parent must be a live OGC entry,
    -- and nothing is built into dynamic SQL. Every name in the body is
    -- qualified; the pinned `search_path` leaves the data schema out because
    -- the install rewrites only the literal `customer.`. PUBLIC may not
    -- execute it (core runs it as its owner, jobs through their grant);
    -- apps/assistant/sql/grants.sql grants EXECUTE on every function of the
    -- schema to the assistant's role, so the checks in the body are the
    -- durable defence.
    --
    -- The child of an OGC service entry for one service kind: the existing
    -- one, else a new row created here, in the caller's transaction (core's
    -- layer create, or a tools job's layer_import before it writes the
    -- layer). A child copies the parent's owner, space, folder and delivery,
    -- starts with status unknown and never holds a sign-in: every reader
    -- resolves that through the parent. The protocol a Features child reads
    -- with (wfs or ogcapi_features) goes in its config.
    --
    -- The parent's sign-in reaches only its own host and the hosts its
    -- offers name, so an address on any other host is refused, also when a
    -- child of that kind exists. Scheme and port are not compared: the host
    -- alone decides (spec 7.2).
    --
    -- The first pass reads without locking, so finding an existing child
    -- never blocks edits of the parent. Only the create path locks the parent
    -- row, checks again and inserts; the unique index on (parent_id, kind)
    -- backs that up, and a concurrent creator's row is returned instead.
    DECLARE
        parent record;
        child_id uuid;
        locked boolean;
        host_pattern CONSTANT text :=
            '^[a-z][a-z0-9+.-]*://(?:[^@/?#]*@)?(\[[^]]+\]|[^:/?#]+)';
        wanted text;
    BEGIN
        -- WHATWG parsers read a backslash as a slash, so the host a browser
        -- or client reaches could differ from the one matched here.
        IF url_input IS NULL
           OR strpos(url_input, chr(92)) > 0
           OR url_input ~ '\s'
           OR url_input ~ '[\x01-\x1f\x7f]' THEN
            RAISE EXCEPTION 'connection_child: the address is not on the server of %',
                parent_input
                USING ERRCODE = 'invalid_parameter_value';
        END IF;
        wanted := substring(lower(url_input) FROM host_pattern);
        IF protocol_input IS NOT NULL
           AND protocol_input NOT IN ('wfs', 'ogcapi_features') THEN
            RAISE EXCEPTION 'connection_child: % is not a protocol of a Features offer',
                protocol_input
                USING ERRCODE = 'invalid_parameter_value';
        END IF;
        IF kind_input IS NULL OR kind_input NOT IN (
            'wms', 'wmts', 'wfs', 'ogcapi_tiles', 'vector_tiles', 'xyz', 'cog'
        ) THEN
            RAISE EXCEPTION 'connection_child: % is not a service kind of an OGC service entry',
                kind_input
                USING ERRCODE = 'invalid_parameter_value';
        END IF;

        FOREACH locked IN ARRAY ARRAY[false, true] LOOP
            IF locked THEN
                SELECT c.url, c.config, c.name, c.kind, c.delivery, c.user_id,
                       c.space_id, c.folder_id, c.deleted_at
                INTO parent
                FROM customer.connection c
                WHERE c.id = parent_input AND c.parent_id IS NULL
                FOR UPDATE;
            ELSE
                SELECT c.url, c.config, c.name, c.kind, c.delivery, c.user_id,
                       c.space_id, c.folder_id, c.deleted_at
                INTO parent
                FROM customer.connection c
                WHERE c.id = parent_input AND c.parent_id IS NULL;
            END IF;
            IF NOT FOUND OR parent.kind IS DISTINCT FROM 'ogc' THEN
                RAISE EXCEPTION 'connection_child: % is not an OGC service entry',
                    parent_input
                    USING ERRCODE = 'invalid_parameter_value';
            END IF;
            IF parent.deleted_at IS NOT NULL THEN
                RAISE EXCEPTION 'connection_child: % is in the trash', parent_input
                    USING ERRCODE = 'invalid_parameter_value';
            END IF;
            IF wanted IS NULL OR (
                wanted IS DISTINCT FROM substring(lower(parent.url) FROM host_pattern)
                AND NOT EXISTS (
                    SELECT 1
                    FROM jsonb_array_elements(
                        CASE WHEN jsonb_typeof(parent.config -> 'offers') = 'array'
                             THEN parent.config -> 'offers'
                             ELSE '[]'::jsonb END
                    ) AS offer
                    WHERE substring(lower(offer ->> 'url') FROM host_pattern) = wanted
                )
            ) THEN
                RAISE EXCEPTION 'connection_child: the address is not on the server of %',
                    parent_input
                    USING ERRCODE = 'invalid_parameter_value';
            END IF;

            SELECT c.id INTO child_id
            FROM customer.connection c
            WHERE c.parent_id = parent_input AND c.kind = kind_input;
            IF FOUND THEN
                RETURN child_id;
            END IF;
        END LOOP;

        BEGIN
            INSERT INTO customer.connection (
                name, kind, url, config, delivery, status, user_id, space_id,
                folder_id, parent_id, updated_at
            )
            VALUES (
                parent.name,
                kind_input,
                url_input,
                CASE WHEN protocol_input IS NULL THEN '{}'::jsonb
                     ELSE jsonb_build_object('protocol', protocol_input) END,
                parent.delivery,
                'unknown',
                parent.user_id,
                parent.space_id,
                parent.folder_id,
                parent_input,
                now()
            )
            RETURNING id INTO child_id;
        EXCEPTION WHEN unique_violation THEN
            SELECT c.id INTO child_id
            FROM customer.connection c
            WHERE c.parent_id = parent_input AND c.kind = kind_input;
            -- A unique violation on another key (the id, say) finds no
            -- concurrent child: say so rather than return nothing.
            IF NOT FOUND THEN
                RAISE EXCEPTION 'connection_child: the % child of % could not be created',
                    kind_input, parent_input
                    USING ERRCODE = 'unique_violation';
            END IF;
        END;
        RETURN child_id;
    END;
$$;

REVOKE ALL ON FUNCTION customer.connection_child(uuid, text, text, text) FROM PUBLIC;

DO $$
BEGIN
    -- Jobs log in as members of goat_job. The role exists only where
    -- processes created it; goat_job_grants() grants the same once it does.
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'goat_job') THEN
        GRANT EXECUTE ON FUNCTION customer.connection_child(uuid, text, text, text)
            TO goat_job;
    END IF;
END
$$;
