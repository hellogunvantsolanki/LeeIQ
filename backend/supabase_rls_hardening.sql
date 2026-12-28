-- LeeIQ Master Supabase Schema & Idempotent RLS Hardening Migration
-- Paste directly into the Supabase SQL Editor. Safe to re-run repeatedly.
-- Guarantees:
--   1. All scores, XP, streaks, max_streak, solves, submissions, and timed interview sessions
--      can ONLY be written by FastAPI (service_role).
--   2. Zero anon or authenticated client INSERT/UPDATE/DELETE access on scoring, solved,
--      submission, or session tables; authenticated users read only their own rows via (SELECT auth.uid()).
--   3. Protected column trigger blocks non-service_role updates to score/streak/max_streak/solves/tier.
--   4. Views run with security_invoker = true and SECURITY DEFINER functions pin search_path.

-- ─── 1. PUBLIC.USER_PROFILES (Scores, Streaks & Rank) ─────────────────────────
CREATE TABLE IF NOT EXISTS public.user_profiles (
  id UUID PRIMARY KEY,
  full_name TEXT NOT NULL DEFAULT '',
  username TEXT,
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

ALTER TABLE IF EXISTS public.user_profiles ADD COLUMN IF NOT EXISTS full_name TEXT NOT NULL DEFAULT '';
ALTER TABLE IF EXISTS public.user_profiles ADD COLUMN IF NOT EXISTS username TEXT;
ALTER TABLE IF EXISTS public.user_profiles ALTER COLUMN username DROP NOT NULL;
ALTER TABLE IF EXISTS public.user_profiles ADD COLUMN IF NOT EXISTS streak INTEGER NOT NULL DEFAULT 0;
ALTER TABLE IF EXISTS public.user_profiles ADD COLUMN IF NOT EXISTS max_streak INTEGER NOT NULL DEFAULT 0;
ALTER TABLE IF EXISTS public.user_profiles ADD COLUMN IF NOT EXISTS last_streak_date DATE;
ALTER TABLE IF EXISTS public.user_profiles ADD COLUMN IF NOT EXISTS score INTEGER NOT NULL DEFAULT 0;
ALTER TABLE IF EXISTS public.user_profiles ADD COLUMN IF NOT EXISTS solves INTEGER NOT NULL DEFAULT 0;
ALTER TABLE IF EXISTS public.user_profiles ADD COLUMN IF NOT EXISTS tier TEXT NOT NULL DEFAULT 'free';
ALTER TABLE IF EXISTS public.user_profiles ADD COLUMN IF NOT EXISTS avatar_url TEXT;
ALTER TABLE IF EXISTS public.user_profiles ADD COLUMN IF NOT EXISTS github_username TEXT NOT NULL DEFAULT '';
ALTER TABLE IF EXISTS public.user_profiles ADD COLUMN IF NOT EXISTS location TEXT NOT NULL DEFAULT '';
ALTER TABLE IF EXISTS public.user_profiles ADD COLUMN IF NOT EXISTS bio TEXT NOT NULL DEFAULT '';
ALTER TABLE IF EXISTS public.user_profiles ADD COLUMN IF NOT EXISTS portfolio_url TEXT NOT NULL DEFAULT '';
ALTER TABLE IF EXISTS public.user_profiles ADD COLUMN IF NOT EXISTS preferred_language TEXT NOT NULL DEFAULT 'python';
ALTER TABLE IF EXISTS public.user_profiles ADD COLUMN IF NOT EXISTS last_active TIMESTAMPTZ NOT NULL DEFAULT NOW();
ALTER TABLE IF EXISTS public.user_profiles ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT NOW();

CREATE INDEX IF NOT EXISTS idx_user_profiles_score ON public.user_profiles (score DESC);

ALTER TABLE IF EXISTS public.user_profiles ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.user_profiles FROM anon, authenticated;
GRANT SELECT ON TABLE public.user_profiles TO anon, authenticated;

DROP POLICY IF EXISTS "Enable insert for authenticated users only" ON public.user_profiles;
DROP POLICY IF EXISTS "Enable update for users based on id" ON public.user_profiles;
DROP POLICY IF EXISTS "Users can insert own profile" ON public.user_profiles;
DROP POLICY IF EXISTS "Users can update own profile" ON public.user_profiles;
DROP POLICY IF EXISTS "Users can delete own profile" ON public.user_profiles;
DROP POLICY IF EXISTS "Allow public read access" ON public.user_profiles;
DROP POLICY IF EXISTS "Public read access for leaderboard" ON public.user_profiles;

CREATE POLICY "Public read access for leaderboard"
  ON public.user_profiles
  FOR SELECT
  TO anon, authenticated
  USING (true);

-- Defense-in-depth trigger: reject non-service_role mutations to protected scoring columns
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

-- ─── 2. PUBLIC.USER_SOLVES (Idempotent Solved Problems Per Mode) ───────────────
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

-- Upgrade legacy PK (user_id, problem_id) -> (user_id, mode, problem_id) safely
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

CREATE OR REPLACE FUNCTION public.lintiq_set_user_solves_updated_at()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
BEGIN
  NEW.updated_at = NOW();
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_lintiq_user_solves_updated_at ON public.user_solves;
CREATE TRIGGER trg_lintiq_user_solves_updated_at
  BEFORE UPDATE ON public.user_solves
  FOR EACH ROW
  EXECUTE FUNCTION public.lintiq_set_user_solves_updated_at();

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

-- ─── 3. PUBLIC.USER_SUBMISSIONS (Authoritative Submission & Timing Audit Log) ───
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

CREATE INDEX IF NOT EXISTS idx_user_submissions_user_id
  ON public.user_submissions (user_id);
CREATE INDEX IF NOT EXISTS idx_user_submissions_user_created
  ON public.user_submissions (user_id, created_at DESC);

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

-- ─── 4. PUBLIC.INTERVIEW_SESSIONS (Server-Enforced Timed Mode Clocks) ───────────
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

CREATE INDEX IF NOT EXISTS idx_interview_sessions_user_id
  ON public.interview_sessions (user_id);
CREATE INDEX IF NOT EXISTS idx_interview_sessions_lookup
  ON public.interview_sessions (user_id, mode, problem_id, status, expires_at DESC);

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

-- ─── 5. PUBLIC.PROBLEM_TRANSLATIONS (Permanent Multi-Language Cache) ────────────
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

ALTER TABLE IF EXISTS public.problem_translations ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.problem_translations FROM anon, authenticated;
GRANT SELECT ON TABLE public.problem_translations TO anon, authenticated;

DROP POLICY IF EXISTS "Public read access for problem_translations" ON public.problem_translations;
CREATE POLICY "Public read access for problem_translations"
  ON public.problem_translations
  FOR SELECT
  TO anon, authenticated
  USING (true);

-- ─── 6. PUBLIC.AI_PROBLEMS & PUBLIC.USER_SEEN_AI_PROBLEMS ──────────────────────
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
CREATE INDEX IF NOT EXISTS idx_ai_problems_cat_diff_lang_id ON public.ai_problems (category, difficulty, language, id);

ALTER TABLE IF EXISTS public.ai_problems ENABLE ROW LEVEL SECURITY;

-- Hidden test_cases & hint must never be readable via the public anon key; FastAPI serves via service_role.
REVOKE ALL ON TABLE public.ai_problems FROM anon, authenticated;
DROP POLICY IF EXISTS "Public read access for ai_problems" ON public.ai_problems;

CREATE TABLE IF NOT EXISTS public.user_seen_ai_problems (
  user_id UUID NOT NULL,
  problem_id BIGINT NOT NULL,
  seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (user_id, problem_id)
);

CREATE INDEX IF NOT EXISTS idx_user_seen_ai_problems_user_id
  ON public.user_seen_ai_problems (user_id);

ALTER TABLE IF EXISTS public.user_seen_ai_problems ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.user_seen_ai_problems FROM anon, authenticated;
GRANT SELECT, INSERT, UPDATE ON TABLE public.user_seen_ai_problems TO authenticated;

DROP POLICY IF EXISTS "Users manage own seen ai problems" ON public.user_seen_ai_problems;
DROP POLICY IF EXISTS "Users can read own seen ai problems" ON public.user_seen_ai_problems;
DROP POLICY IF EXISTS "Users can insert own seen ai problems" ON public.user_seen_ai_problems;
DROP POLICY IF EXISTS "Users can update own seen ai problems" ON public.user_seen_ai_problems;

CREATE POLICY "Users can read own seen ai problems"
  ON public.user_seen_ai_problems
  FOR SELECT
  TO authenticated
  USING ((SELECT auth.uid()) = user_id);

CREATE POLICY "Users can insert own seen ai problems"
  ON public.user_seen_ai_problems
  FOR INSERT
  TO authenticated
  WITH CHECK ((SELECT auth.uid()) = user_id);

CREATE POLICY "Users can update own seen ai problems"
  ON public.user_seen_ai_problems
  FOR UPDATE
  TO authenticated
  USING ((SELECT auth.uid()) = user_id)
  WITH CHECK ((SELECT auth.uid()) = user_id);

-- ─── 7. HARDEN ANY PUBLIC VIEWS WITH `security_invoker = true` ──────────────────
DO $$
DECLARE
  v_rec RECORD;
BEGIN
  FOR v_rec IN
    SELECT c.relname AS view_name
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public'
      AND c.relkind = 'v'
  LOOP
    EXECUTE format('ALTER VIEW public.%I SET (security_invoker = true);', v_rec.view_name);
  END LOOP;
END;
$$;

-- ─── 8. DUMMY TEST CLEANUP & IDEMPOTENT BACKFILL FOR USER_PROFILES ──────────────
DELETE FROM public.user_submissions
WHERE user_id::text LIKE '00000000-0000-0000-0000-%';

DELETE FROM public.user_solves
WHERE user_id::text LIKE '00000000-0000-0000-0000-%';

DELETE FROM public.user_profiles
WHERE id::text LIKE '00000000-0000-0000-0000-%'
   OR LOWER(TRIM(username)) IN ('activitytester', 'consistencytester', 'streaktester');

WITH curated_pair_xp AS (
  SELECT
    user_id,
    mode,
    problem_id,
    MAX(pts) AS pair_xp
  FROM (
    SELECT
      user_id,
      COALESCE(mode, 'practice') AS mode,
      problem_id,
      GREATEST(0, COALESCE(best_points, 0)) AS pts
    FROM public.user_solves
    WHERE COALESCE(mode, 'practice') <> 'ai'
      AND problem_id < 100001
    UNION ALL
    SELECT
      user_id,
      COALESCE(mode, 'practice') AS mode,
      problem_id,
      GREATEST(0, COALESCE(xp_awarded, 0)) AS pts
    FROM public.user_submissions
    WHERE status = 'passed'
      AND COALESCE(mode, 'practice') <> 'ai'
      AND problem_id < 100001
      AND COALESCE(xp_awarded, 0) > 0
  ) raw_pts
  GROUP BY user_id, mode, problem_id
),
ranked_totals AS (
  SELECT
    user_id,
    COALESCE(SUM(pair_xp), 0)::INTEGER AS total_xp,
    COUNT(*)::INTEGER AS total_solved
  FROM curated_pair_xp
  GROUP BY user_id
),
activity_dates AS (
  -- Daily streak activity includes ALL verified passed submissions (INCLUDING unranked mode='ai' with xp_awarded=0)
  SELECT
    user_id,
    MAX((ts AT TIME ZONE 'Asia/Kolkata')::DATE) AS last_ist_date
  FROM (
    SELECT user_id, solved_at AS ts FROM public.user_solves
    UNION ALL
    SELECT user_id, created_at AS ts FROM public.user_submissions WHERE status = 'passed'
  ) all_passes
  GROUP BY user_id
),
ist_active AS (
  SELECT
    COALESCE(rt.user_id, ad.user_id) AS user_id,
    COALESCE(rt.total_xp, 0)::INTEGER AS total_xp,
    COALESCE(rt.total_solved, 0)::INTEGER AS total_solved,
    ad.last_ist_date,
    CASE
      WHEN ad.last_ist_date IN (
        (NOW() AT TIME ZONE 'Asia/Kolkata')::DATE,
        ((NOW() AT TIME ZONE 'Asia/Kolkata')::DATE - 1)
      ) THEN 1
      ELSE 0
    END AS min_active_streak
  FROM activity_dates ad
  FULL OUTER JOIN ranked_totals rt ON rt.user_id = ad.user_id
)
UPDATE public.user_profiles up
SET
  score = GREATEST(COALESCE(up.score, 0), ia.total_xp),
  solves = GREATEST(COALESCE(up.solves, 0), ia.total_solved),
  streak = CASE
    WHEN ia.min_active_streak > 0 THEN GREATEST(COALESCE(up.streak, 0), ia.min_active_streak)
    ELSE COALESCE(up.streak, 0)
  END,
  max_streak = GREATEST(COALESCE(up.max_streak, 0), COALESCE(up.streak, 0), ia.min_active_streak),
  last_streak_date = COALESCE(up.last_streak_date, ia.last_ist_date),
  last_active = NOW()
FROM ist_active ia
WHERE up.id::text = ia.user_id::text
  AND (
    COALESCE(up.score, 0) < ia.total_xp
    OR COALESCE(up.solves, 0) < ia.total_solved
    OR (ia.min_active_streak > 0 AND COALESCE(up.streak, 0) < ia.min_active_streak)
    OR up.last_streak_date IS NULL
  );

-- ─── 9. USERNAME / FULL_NAME BACKFILL & CASE-INSENSITIVE UNIQUE HANDLE INDEX ──
UPDATE public.user_profiles
SET full_name = COALESCE(NULLIF(TRIM(username), ''), 'Engineer')
WHERE COALESCE(TRIM(full_name), '') = '';

-- Clear legacy non-handle username values (e.g., spaces or generic 'Engineer') so legacy
-- profiles fall back cleanly to full_name without breaking handle uniqueness.
UPDATE public.user_profiles
SET username = NULL
WHERE username IS NOT NULL
  AND (
    TRIM(username) = ''
    OR username !~ '^[a-zA-Z0-9_-]{3,20}$'
    OR LOWER(TRIM(username)) = 'engineer'
  );

-- Deduplicate any pre-existing case-insensitive handle collisions (keep highest-score/oldest owner)
WITH ranked_handles AS (
  SELECT
    id,
    ROW_NUMBER() OVER (
      PARTITION BY LOWER(username)
      ORDER BY COALESCE(score, 0) DESC, created_at ASC, id ASC
    ) AS rn
  FROM public.user_profiles
  WHERE username IS NOT NULL
)
UPDATE public.user_profiles up
SET username = NULL
FROM ranked_handles rh
WHERE up.id = rh.id
  AND rh.rn > 1;

CREATE UNIQUE INDEX IF NOT EXISTS idx_user_profiles_username_lower
  ON public.user_profiles (LOWER(username))
  WHERE username IS NOT NULL;

-- ─── 10. PUBLIC.CONTACT_MESSAGES (Support & Bug Report Submissions) ──────────
CREATE TABLE IF NOT EXISTS public.contact_messages (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id UUID REFERENCES auth.users(id) ON DELETE SET NULL,
  name TEXT NOT NULL,
  email TEXT NOT NULL,
  subject TEXT NOT NULL,
  message TEXT NOT NULL CHECK (char_length(message) BETWEEN 1 AND 2000),
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_contact_messages_created_at
  ON public.contact_messages (created_at DESC);

ALTER TABLE IF EXISTS public.contact_messages ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.contact_messages FROM anon, authenticated;
GRANT INSERT ON TABLE public.contact_messages TO anon, authenticated;

DROP POLICY IF EXISTS "Allow contact form submissions" ON public.contact_messages;
CREATE POLICY "Allow contact form submissions"
  ON public.contact_messages
  FOR INSERT
  TO anon, authenticated
  WITH CHECK (
    (user_id IS NULL OR user_id = (SELECT auth.uid()))
    AND char_length(TRIM(name)) BETWEEN 1 AND 120
    AND char_length(TRIM(email)) BETWEEN 3 AND 254
    AND char_length(TRIM(subject)) BETWEEN 1 AND 200
    AND char_length(TRIM(message)) BETWEEN 1 AND 2000
  );

-- ─── 11. SHARED AI PROBLEM POOL ATOMIC RPC ──────────────────────────────────────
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