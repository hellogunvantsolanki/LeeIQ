-- LeeIQ Shared AI Problem Pool RPC & Security Hardening (Supabase SQL Editor)
-- Idempotent migration. Safe to re-run repeatedly.
-- Also synced into backend/supabase_rls_hardening.sql (master schema).

-- 1. Ensure composite B-tree index supports fast anti-join filtering by (category, difficulty, language, id)
CREATE INDEX IF NOT EXISTS idx_ai_problems_cat_diff_lang_id
  ON public.ai_problems (category, difficulty, language, id);

-- 2. Lock down public.ai_problems so hidden test_cases & hint cannot be scraped via the anon key.
--    All reads/writes go strictly through FastAPI using SUPABASE_SERVICE_ROLE_KEY.
ALTER TABLE IF EXISTS public.ai_problems ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.ai_problems FROM anon, authenticated;
DROP POLICY IF EXISTS "Public read access for ai_problems" ON public.ai_problems;

-- 3. Atomic unseen AI problem claim RPC (per-user advisory lock + B-tree anti-join, NO ORDER BY RANDOM())
CREATE OR REPLACE FUNCTION public.get_next_unseen_ai_problem(
  p_user_id UUID,
  p_category TEXT DEFAULT NULL,
  p_difficulty TEXT DEFAULT NULL,
  p_language TEXT DEFAULT NULL
)
RETURNS SETOF public.ai_problems
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
  v_cat TEXT;
  v_diff TEXT;
  v_lang TEXT;
  v_problem public.ai_problems%ROWTYPE;
BEGIN
  IF p_user_id IS NULL THEN
    RETURN;
  END IF;

  -- Normalize NULL, empty string, 'all', 'any', or 'random' (case-insensitive) to wildcard NULL
  v_cat := NULLIF(TRIM(COALESCE(p_category, '')), '');
  IF v_cat IS NOT NULL AND LOWER(v_cat) IN ('all', 'any', 'random') THEN
    v_cat := NULL;
  END IF;

  v_diff := NULLIF(TRIM(COALESCE(p_difficulty, '')), '');
  IF v_diff IS NOT NULL AND LOWER(v_diff) IN ('all', 'any', 'random') THEN
    v_diff := NULL;
  END IF;

  v_lang := NULLIF(TRIM(COALESCE(p_language, '')), '');
  IF v_lang IS NOT NULL AND LOWER(v_lang) IN ('all', 'any', 'random') THEN
    v_lang := NULL;
  END IF;

  -- Per-user transaction advisory lock prevents rapid double-clicks from serving the same bug twice
  -- while keeping different users 100% concurrent.
  PERFORM pg_advisory_xact_lock(hashtext(p_user_id::text));

  SELECT a.*
  INTO v_problem
  FROM public.ai_problems a
  WHERE (v_cat IS NULL OR LOWER(TRIM(a.category)) = LOWER(TRIM(v_cat)))
    AND (v_diff IS NULL OR LOWER(TRIM(a.difficulty)) = LOWER(TRIM(v_diff)))
    AND (v_lang IS NULL OR LOWER(TRIM(a.language)) = LOWER(TRIM(v_lang)))
    AND NOT EXISTS (
      SELECT 1
      FROM public.user_seen_ai_problems s
      WHERE s.user_id = p_user_id
        AND s.problem_id = a.id
    )
  ORDER BY a.id ASC
  LIMIT 1;

  IF FOUND THEN
    INSERT INTO public.user_seen_ai_problems (user_id, problem_id)
    VALUES (p_user_id, v_problem.id)
    ON CONFLICT (user_id, problem_id) DO NOTHING;
    RETURN NEXT v_problem;
  END IF;

  RETURN;
END;
$$;

REVOKE ALL ON FUNCTION public.get_next_unseen_ai_problem(UUID, TEXT, TEXT, TEXT) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.get_next_unseen_ai_problem(UUID, TEXT, TEXT, TEXT) TO service_role;
