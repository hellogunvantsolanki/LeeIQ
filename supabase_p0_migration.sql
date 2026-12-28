-- LeeIQ P0 Security & Anti-Cheat Migration (Supabase SQL Editor)
-- Idempotent migration aligned strictly to the live LeeIQ tables:
--   public.user_profiles, public.user_solves, public.user_submissions, public.interview_sessions
-- Authoritative backend writes use SUPABASE_SERVICE_ROLE_KEY (FastAPI).
-- anon / authenticated clients have ZERO direct INSERT/UPDATE/DELETE privileges on scoring or solve tables.
-- Note: Master full schema & RLS hardening live in backend/supabase_rls_hardening.sql.

-- 1. PUBLIC.USER_SOLVES (Atomic Deduplication Keyed by (user_id, mode, problem_id))
-- AI problem IDs start at 100001; practice, interview, and real_world catalogs each start at 1.
CREATE TABLE IF NOT EXISTS public.user_solves (
  user_id UUID NOT NULL,
  mode TEXT NOT NULL DEFAULT 'practice',
  problem_id BIGINT NOT NULL,
  best_points INTEGER NOT NULL DEFAULT 0,
  best_grade TEXT NOT NULL DEFAULT 'Refactor',
  solved_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (user_id, mode, problem_id)
);

ALTER TABLE IF EXISTS public.user_solves ADD COLUMN IF NOT EXISTS mode TEXT NOT NULL DEFAULT 'practice';
ALTER TABLE IF EXISTS public.user_solves ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW();

-- Safely upgrade legacy PRIMARY KEY (user_id, problem_id) -> (user_id, mode, problem_id)
DO $$
DECLARE
  pk_name TEXT;
  pk_cols TEXT[];
BEGIN
  SELECT c.conname, array_agg(a.attname::text ORDER BY k.ord)
  INTO pk_name, pk_cols
  FROM pg_constraint c
  JOIN unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord) ON true
  JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.attnum
  WHERE c.conrelid = 'public.user_solves'::regclass
    AND c.contype = 'p'
  GROUP BY c.conname;

  IF pk_name IS NOT NULL AND pk_cols IS DISTINCT FROM ARRAY['user_id', 'mode', 'problem_id'] THEN
    EXECUTE format('ALTER TABLE public.user_solves DROP CONSTRAINT %I;', pk_name);
    ALTER TABLE public.user_solves ADD PRIMARY KEY (user_id, mode, problem_id);
  END IF;
END;
$$;

CREATE INDEX IF NOT EXISTS idx_user_solves_user_id
  ON public.user_solves (user_id);

CREATE UNIQUE INDEX IF NOT EXISTS idx_user_solves_user_mode_problem
  ON public.user_solves (user_id, mode, problem_id);

ALTER TABLE IF EXISTS public.user_solves ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.user_solves FROM anon, authenticated;
GRANT SELECT ON TABLE public.user_solves TO authenticated;

DROP POLICY IF EXISTS "Users can read own solves" ON public.user_solves;
DROP POLICY IF EXISTS "Users can insert own solves" ON public.user_solves;
DROP POLICY IF EXISTS "Users can update own solves" ON public.user_solves;
DROP POLICY IF EXISTS "Users can delete own solves" ON public.user_solves;
DROP POLICY IF EXISTS "Users manage own solves" ON public.user_solves;

CREATE POLICY "Users can read own solves"
  ON public.user_solves
  FOR SELECT
  TO authenticated
  USING ((SELECT auth.uid()) = user_id);

-- 2. PUBLIC.USER_PROFILES (Server-Managed Scoring & Streak Columns)
ALTER TABLE IF EXISTS public.user_profiles ADD COLUMN IF NOT EXISTS max_streak INTEGER NOT NULL DEFAULT 0;
ALTER TABLE IF EXISTS public.user_profiles ADD COLUMN IF NOT EXISTS last_streak_date DATE;

CREATE OR REPLACE FUNCTION public.lintiq_block_protected_profile_writes()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
BEGIN
  IF (
    COALESCE(current_setting('request.jwt.claim.role', true), '') = 'service_role'
    OR COALESCE(current_setting('role', true), '') = 'service_role'
    OR current_user IN ('service_role', 'postgres', 'supabase_admin')
  ) THEN
    RETURN NEW;
  END IF;
  IF (
    NEW.score IS DISTINCT FROM OLD.score
    OR NEW.streak IS DISTINCT FROM OLD.streak
    OR NEW.max_streak IS DISTINCT FROM OLD.max_streak
    OR NEW.solves IS DISTINCT FROM OLD.solves
    OR NEW.tier IS DISTINCT FROM OLD.tier
  ) THEN
    RAISE EXCEPTION 'Forbidden: scoring columns are server-managed only';
  END IF;
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_lintiq_protect_profile_columns ON public.user_profiles;
CREATE TRIGGER trg_lintiq_protect_profile_columns
  BEFORE UPDATE ON public.user_profiles
  FOR EACH ROW
  EXECUTE FUNCTION public.lintiq_block_protected_profile_writes();

ALTER TABLE IF EXISTS public.user_profiles ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.user_profiles FROM anon, authenticated;
GRANT SELECT ON TABLE public.user_profiles TO anon, authenticated;

DROP POLICY IF EXISTS "Users can insert own profile" ON public.user_profiles;
DROP POLICY IF EXISTS "Users can update own profile" ON public.user_profiles;
DROP POLICY IF EXISTS "Users can delete own profile" ON public.user_profiles;
DROP POLICY IF EXISTS "Public read access for leaderboard" ON public.user_profiles;

CREATE POLICY "Public read access for leaderboard"
  ON public.user_profiles
  FOR SELECT
  TO anon, authenticated
  USING (true);

-- 3. PUBLIC.USER_SUBMISSIONS (Authoritative Read-Own Audit Log)
ALTER TABLE IF EXISTS public.user_submissions ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.user_submissions FROM anon, authenticated;
GRANT SELECT ON TABLE public.user_submissions TO authenticated;

DROP POLICY IF EXISTS "Users can read own submissions" ON public.user_submissions;
DROP POLICY IF EXISTS "Users can insert own submissions" ON public.user_submissions;
DROP POLICY IF EXISTS "Users can update own submissions" ON public.user_submissions;
DROP POLICY IF EXISTS "Users can delete own submissions" ON public.user_submissions;

CREATE POLICY "Users can read own submissions"
  ON public.user_submissions
  FOR SELECT
  TO authenticated
  USING ((SELECT auth.uid()) = user_id);

-- 4. PUBLIC.INTERVIEW_SESSIONS (Server-Enforced Timed Mode Clocks)
ALTER TABLE IF EXISTS public.interview_sessions ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.interview_sessions FROM anon, authenticated;
GRANT SELECT ON TABLE public.interview_sessions TO authenticated;

DROP POLICY IF EXISTS "Users can read own interview sessions" ON public.interview_sessions;
DROP POLICY IF EXISTS "Users manage own interview sessions" ON public.interview_sessions;

CREATE POLICY "Users can read own interview sessions"
  ON public.interview_sessions
  FOR SELECT
  TO authenticated
  USING ((SELECT auth.uid()) = user_id);
