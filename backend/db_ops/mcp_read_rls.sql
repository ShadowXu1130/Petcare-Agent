-- Opt-in setup. Run as the schema owner after migrations, before enabling MCP RLS.
BEGIN;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'petcare_mcp_reader') THEN
        CREATE ROLE petcare_mcp_reader NOLOGIN NOSUPERUSER NOBYPASSRLS NOINHERIT;
    END IF;
    IF EXISTS (
        SELECT FROM pg_roles
        WHERE rolname = 'petcare_mcp_reader'
          AND (rolsuper OR rolbypassrls OR rolcanlogin)
    ) THEN
        RAISE EXCEPTION 'petcare_mcp_reader must be a restricted no-login role';
    END IF;
END
$$;

GRANT USAGE ON SCHEMA public TO petcare_mcp_reader;
GRANT SELECT ON public.pets, public.care_events, public.knowledge_documents,
    public.knowledge_chunks TO petcare_mcp_reader;

DO $$
DECLARE
    target text;
BEGIN
    FOREACH target IN ARRAY ARRAY['pets', 'care_events', 'knowledge_documents', 'knowledge_chunks']
    LOOP
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', target);
        EXECUTE format('DROP POLICY IF EXISTS petcare_mcp_select ON public.%I', target);
        EXECUTE format('DROP POLICY IF EXISTS petcare_mcp_household ON public.%I', target);
        EXECUTE format(
            'CREATE POLICY petcare_mcp_select ON public.%I FOR SELECT TO petcare_mcp_reader USING (true)',
            target
        );
        EXECUTE format(
            'CREATE POLICY petcare_mcp_household ON public.%I AS RESTRICTIVE FOR ALL TO petcare_mcp_reader ' ||
            'USING (household_id = nullif(current_setting(''petcare.mcp_household_id'', true), '''')) ' ||
            'WITH CHECK (false)',
            target
        );
    END LOOP;
END
$$;

COMMIT;
