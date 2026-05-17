-- Laura AI Agent - Database Migration v2
-- รัน script นี้ใน PostgreSQL เพื่อตั้งค่า schema

-- ===== schedules =====
CREATE TABLE IF NOT EXISTS schedules (
    id               SERIAL PRIMARY KEY,
    user_id          VARCHAR(64)  NOT NULL,
    title            TEXT         NOT NULL,
    appointment_time TIMESTAMP    NOT NULL,
    notify_type      VARCHAR(16)  DEFAULT 'message',  -- 'message' | 'call' | 'both'
    created_at       TIMESTAMP    DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_schedules_user    ON schedules (user_id);
CREATE INDEX IF NOT EXISTS idx_schedules_time    ON schedules (appointment_time);

-- ===== user_preferences =====
CREATE TABLE IF NOT EXISTS user_preferences (
    user_id          VARCHAR(64)  PRIMARY KEY,
    notify_type      VARCHAR(16)  DEFAULT 'message',  -- 'message' | 'call' | 'both'
    phone_number     VARCHAR(20),                      -- E.164 เช่น +66812345678
    created_at       TIMESTAMP    DEFAULT NOW(),
    updated_at       TIMESTAMP    DEFAULT NOW()
);

-- ===== Migration: เพิ่ม notify_type ถ้า schema เก่ายังไม่มี =====
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'schedules' AND column_name = 'notify_type'
    ) THEN
        ALTER TABLE schedules ADD COLUMN notify_type VARCHAR(16) DEFAULT 'message';
    END IF;
END $$;

-- ===== ML Experiment Tracker (optional — ถ้าอยากเก็บใน DB แทน JSONL) =====
CREATE TABLE IF NOT EXISTS experiments (
    id               SERIAL PRIMARY KEY,
    experiment_name  TEXT        NOT NULL,
    model_or_pipeline TEXT       NOT NULL,
    result_summary   TEXT,
    metrics          JSONB,
    notes            TEXT,
    created_at       TIMESTAMP   DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_experiments_created ON experiments (created_at DESC);

-- ===== Memory: เพิ่ม personal_notes ใน user_preferences =====
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'user_preferences' AND column_name = 'personal_notes'
    ) THEN
        ALTER TABLE user_preferences ADD COLUMN personal_notes JSONB DEFAULT '{}'::jsonb;
    END IF;
END $$;