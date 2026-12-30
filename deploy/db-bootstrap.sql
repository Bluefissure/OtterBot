-- Run once from an authenticated postgres psql session, in the application database.
\set ON_ERROR_STOP on
BEGIN;
DO $$ BEGIN
  IF current_user <> 'postgres' OR current_database() <> 'otterbot' OR
     (SELECT version_num FROM public.alembic_version) IS DISTINCT FROM '0018' THEN
    RAISE EXCEPTION 'Expected postgres on otterbot at 0018';
  END IF;
END $$;
CREATE ROLE otter_admin LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE ob_push_publisher LOGIN CONNECTION LIMIT 1;
CREATE ROLE ob_push_worker LOGIN CONNECTION LIMIT 4;
CREATE ROLE ob_push_test LOGIN CONNECTION LIMIT 1;
GRANT CONNECT ON DATABASE otterbot TO otter_admin, ob_push_publisher, ob_push_worker, ob_push_test;
GRANT USAGE ON SCHEMA public TO otter_admin, ob_push_publisher, ob_push_worker, ob_push_test;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO otter_admin;
GRANT SELECT ON ALL SEQUENCES IN SCHEMA public TO otter_admin;
GRANT otter_migrator TO otter_admin WITH INHERIT FALSE, SET TRUE;
GRANT CREATE ON SCHEMA public TO otter_admin WITH GRANT OPTION;
GRANT SELECT, UPDATE ON public.alembic_version TO otter_admin WITH GRANT OPTION;
GRANT TRIGGER ON public.hunt_history TO otter_admin WITH GRANT OPTION;
GRANT SELECT ON public.worlds, public.territories, public.monsters, public.hunt_history TO ob_push_worker;
GRANT SELECT ON public.web_sessions TO ob_push_worker, ob_push_test;
GRANT SELECT, DELETE ON public.push_subscriptions TO ob_push_worker, ob_push_test;
GRANT UPDATE(recent) ON public.push_subscriptions TO ob_push_worker;
COMMIT;
