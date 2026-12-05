-- Privileges of a database role of the assistant's own. Not needed when the
-- assistant connects as GOAT's database owner, as the Docker Compose bundle,
-- the Helm chart and Plan4Better's clusters do.
--
-- Run as the database owner, the role that runs core's migration (alembic
-- upgrade head) and initial_data, after both, with goat_assistant replaced by
-- the role's name: the default privileges below apply to what that role
-- creates later. Check the result with `python -m assistant.dbcheck` in the
-- assistant's environment.
-- Keep the table list equal to assistant.dbcheck.CUSTOMER_READS and the
-- functions granted by name to CREDIT_FUNCTIONS (a test does).

GRANT USAGE ON SCHEMA assistant TO goat_assistant;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA assistant TO goat_assistant;
-- Tables later migrations add, created by the owner who runs this file.
ALTER DEFAULT PRIVILEGES IN SCHEMA assistant
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO goat_assistant;

-- customer.can and the other authz functions are plain SQL functions: they
-- read these tables with the caller's privileges.
GRANT USAGE ON SCHEMA customer TO goat_assistant;
GRANT SELECT ON
  customer.bundle, customer.bundle_layer, customer.connection, customer.folder,
  customer.layer, customer.layer_project, customer.organization,
  customer.permission, customer.project, customer.resource,
  customer.resource_grant, customer.resource_permission, customer.role,
  customer.role_permission, customer.space, customer.team, customer.template,
  customer."user", customer.user_role, customer.user_team
  TO goat_assistant;
-- EXECUTE on every function of the schema is deliberate: authz functions that
-- later migrations add need no change to this file.
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA customer TO goat_assistant;
-- initial_data replaces core's customer functions in place (CREATE OR REPLACE)
-- on every deploy, which keeps their grants, and its REVOKE from PUBLIC
-- leaves the role's EXECUTE alone. The authz functions are executable by
-- everyone; the AI credit functions are SECURITY DEFINER and not executable
-- by PUBLIC, so the role needs EXECUTE on them. The default privileges give
-- it to functions core adds later, or re-creates after a drop (a function
-- dropped loses its grants).
ALTER DEFAULT PRIVILEGES IN SCHEMA customer
  GRANT EXECUTE ON FUNCTIONS TO goat_assistant;
-- Named as well, so the file fails when it runs before initial_data installed
-- them. A role set up with an earlier version of this file runs it again once:
-- until then GOAT AI answers are neither checked nor charged
-- (python -m assistant.dbcheck reports it).
GRANT EXECUTE ON FUNCTION
  customer.ai_credits_left(uuid),
  customer.charge_ai_answer(uuid, uuid, uuid, integer, jsonb)
  TO goat_assistant;
