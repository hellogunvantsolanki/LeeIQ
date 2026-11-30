-- LintIQ Production Supabase Schema & RLS Hardening (Idempotent)
-- Paste directly into the Supabase SQL Editor. Safe to re-run repeatedly.
-- Guarantees:
--   1. All scores, XP, streaks, solves, submissions, and timed interview sessions can ONLY be written by FastAPI (service_role).
--   2. Zero anon or authenticated client INSERT/UPDATE/DELETE access on scoring, solved, submission, or session tables.
--   3. Protected column trigger blocks client updates to score/xp/streak/solves/rank/tier even if profile edits are ever enabled.

-- ─── 1. USER_PROFILES (Scores, Streaks & Rank) ─────────────────────────────────
CREATE TABLE IF NOT EXISTS public.user_profiles (
  id UUID PRIMARY KEY,
  username TEXT NOT NULL DEFAULT 'Engineer',
  streak INTEGER NOT NULL DEFAULT 0,
  max_streak INTEGER NOT NULL DEFAULT 0,
  last_streak_date DATE,
  score INTEGER NOT NULL DEFAULT 0,
  solves INTEGER NOT NULL DEFAULT 0,
  tier TEXT NOT NULL DEFAULT 'free',
  avatar_url TEXT,
  last_active TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE public.user_profiles ADD COLUMN IF NOT EXISTS max_streak INTEGER NOT NULL DEFAULT 0;
ALTER TABLE public.user_profiles ADD COLUMN IF NOT EXISTS last_streak_date DATE;
ALTER TABLE public.user_profiles ADD COLUMN IF NOT EXISTS avatar_url TEXT;

CREATE INDEX IF NOT EXISTS idx_user_profiles_score ON public.user_profiles (score DESC);

ALTER TABLE public.user_profiles ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Enable insert for authenticated users only" ON public.user_profiles;
DROP POLICY IF EXISTS "Enable update for users based on id" ON public.user_profiles;
DROP POLICY IF EXISTS "Users can insert own profile" ON public.user_profiles;
DROP POLICY IF EXISTS "Users can update own profile" ON public.user_profiles;
DROP POLICY IF EXISTS "Allow public read access" ON public.user_profiles;
DROP POLICY IF EXISTS "Public read access for leaderboard" ON public.user_profiles;

CREATE POLICY "Public read access for leaderboard"
  ON public.user_profiles
  FOR SELECT
  TO anon, authenticated
  USING (true);

REVOKE INSERT, UPDATE, DELETE ON public.user_profiles FROM anon, authenticated;
GRANT SELECT ON public.user_profiles TO anon, authenticated;

-- Defense-in-depth trigger: reject non-service_role attempts to alter protected scoring columns
CREATE OR REPLACE FUNCTION public.lintiq_block_protected_profile_writes()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
AS $$
BEGIN
  IF COALESCE(current_setting('request.jwt.claim.role', true), '') = 'service_role' THEN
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

-- ─── 2. USER_SOLVES (Idempotent Solved Problems Per Mode) ──────────────────────
CREATE TABLE IF NOT EXISTS public.user_solves (
  user_id UUID NOT NULL,
  mode TEXT NOT NULL DEFAULT 'practice',
  problem_id BIGINT NOT NULL,
  best_points INTEGER NOT NULL DEFAULT 0,
  best_grade TEXT NOT NULL DEFAULT 'Refactor',
  solved_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (user_id, problem_id)
);

ALTER TABLE public.user_solves ADD COLUMN IF NOT EXISTS mode TEXT NOT NULL DEFAULT 'practice';
CREATE UNIQUE INDEX IF NOT EXISTS idx_user_solves_user_mode_problem
  ON public.user_solves (user_id, mode, problem_id);

ALTER TABLE public.user_solves ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Users can read own solves" ON public.user_solves;
DROP POLICY IF EXISTS "Users can insert own solves" ON public.user_solves;
DROP POLICY IF EXISTS "Users can update own solves" ON public.user_solves;
DROP POLICY IF EXISTS "Users manage own solves" ON public.user_solves;

CREATE POLICY "Users can read own solves"
  ON public.user_solves
  FOR SELECT
  TO authenticated
  USING (auth.uid() = user_id);

REVOKE INSERT, UPDATE, DELETE ON public.user_solves FROM anon, authenticated;
GRANT SELECT ON public.user_solves TO authenticated;

-- ─── 3. USER_SUBMISSIONS (Authoritative Submission & Timing Audit Log) ──────────
CREATE TABLE IF NOT EXISTS public.user_submissions (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id UUID NOT NULL,
  mode TEXT NOT NULL DEFAULT 'practice',
  problem_id BIGINT NOT NULL,
  problem_title TEXT NOT NULL DEFAULT '',
  difficulty TEXT NOT NULL DEFAULT 'Medium',
  language TEXT NOT NULL DEFAULT 'python',
  status TEXT NOT NULL CHECK (status IN ('passed', 'failed', 'rejected', 'timed_out')),
  elapsed_seconds INTEGER NOT NULL DEFAULT 0,
  xp_awarded INTEGER NOT NULL DEFAULT 0,
  patch_grade TEXT,
  session_id UUID,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_user_submissions_user_created
  ON public.user_submissions (user_id, created_at DESC);

ALTER TABLE public.user_submissions ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Users can read own submissions" ON public.user_submissions;
DROP POLICY IF EXISTS "Users can insert own submissions" ON public.user_submissions;

CREATE POLICY "Users can read own submissions"
  ON public.user_submissions
  FOR SELECT
  TO authenticated
  USING (auth.uid() = user_id);

REVOKE INSERT, UPDATE, DELETE ON public.user_submissions FROM anon, authenticated;
GRANT SELECT ON public.user_submissions TO authenticated;

-- ─── 4. INTERVIEW_SESSIONS (Server-Enforced Timed Mode Clocks) ──────────────────
CREATE TABLE IF NOT EXISTS public.interview_sessions (
  id UUID PRIMARY KEY,
  user_id UUID NOT NULL,
  mode TEXT NOT NULL DEFAULT 'interview',
  problem_id BIGINT NOT NULL,
  started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  expires_at TIMESTAMPTZ NOT NULL,
  submitted_at TIMESTAMPTZ,
  elapsed_seconds INTEGER,
  status TEXT NOT NULL CHECK (status IN ('active', 'completed', 'expired')) DEFAULT 'active'
);

CREATE INDEX IF NOT EXISTS idx_interview_sessions_lookup
  ON public.interview_sessions (user_id, mode, problem_id, status, expires_at DESC);

ALTER TABLE public.interview_sessions ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Users can read own interview sessions" ON public.interview_sessions;
DROP POLICY IF EXISTS "Users manage own interview sessions" ON public.interview_sessions;

CREATE POLICY "Users can read own interview sessions"
  ON public.interview_sessions
  FOR SELECT
  TO authenticated
  USING (auth.uid() = user_id);

REVOKE INSERT, UPDATE, DELETE ON public.interview_sessions FROM anon, authenticated;
GRANT SELECT ON public.interview_sessions TO authenticated;

-- ─── 5. PROBLEM_TRANSLATIONS (Permanent Multi-Language Cache) ───────────────────
CREATE TABLE IF NOT EXISTS public.problem_translations (
  mode TEXT NOT NULL,
  problem_id INTEGER NOT NULL,
  language TEXT NOT NULL,
  buggy_code TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (mode, problem_id, language)
);

CREATE INDEX IF NOT EXISTS idx_problem_translations_lookup
  ON public.problem_translations (mode, problem_id, language);

ALTER TABLE public.problem_translations ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Public read access for problem_translations" ON public.problem_translations;
CREATE POLICY "Public read access for problem_translations"
  ON public.problem_translations
  FOR SELECT
  TO anon, authenticated
  USING (true);

REVOKE INSERT, UPDATE, DELETE ON public.problem_translations FROM anon, authenticated;
GRANT SELECT ON public.problem_translations TO anon, authenticated;

-- ─── 6. AI_PROBLEMS & USER_SEEN_AI_PROBLEMS ─────────────────────────────────────
CREATE TABLE IF NOT EXISTS public.ai_problems (
  id BIGINT GENERATED BY DEFAULT AS IDENTITY (START WITH 100001) PRIMARY KEY,
  title TEXT NOT NULL,
  description TEXT NOT NULL,
  difficulty TEXT NOT NULL DEFAULT 'Medium',
  category TEXT NOT NULL DEFAULT 'Algorithms',
  tags JSONB NOT NULL DEFAULT '[]'::jsonb,
  language TEXT NOT NULL DEFAULT 'python',
  buggy_code TEXT NOT NULL,
  test_cases JSONB NOT NULL DEFAULT '[]'::jsonb,
  hint TEXT NOT NULL DEFAULT 'Inspect edge cases and loop bounds.',
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_ai_problems_cat_diff ON public.ai_problems (category, difficulty);

ALTER TABLE public.ai_problems ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Public read access for ai_problems" ON public.ai_problems;
CREATE POLICY "Public read access for ai_problems"
  ON public.ai_problems
  FOR SELECT
  TO anon, authenticated
  USING (true);

REVOKE INSERT, UPDATE, DELETE ON public.ai_problems FROM anon, authenticated;
GRANT SELECT ON public.ai_problems TO anon, authenticated;

CREATE TABLE IF NOT EXISTS public.user_seen_ai_problems (
  user_id UUID NOT NULL,
  problem_id BIGINT NOT NULL,
  seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (user_id, problem_id)
);

ALTER TABLE public.user_seen_ai_problems ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Users manage own seen ai problems" ON public.user_seen_ai_problems;
CREATE POLICY "Users manage own seen ai problems"
  ON public.user_seen_ai_problems
  FOR ALL
  TO authenticated
  USING (auth.uid() = user_id)
  WITH CHECK (auth.uid() = user_id);
