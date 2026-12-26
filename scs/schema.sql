-- Student system of Music center（SSMC）資料庫結構 v6（v2：管理員角色；v3：練團室租借、交接事項；v4：老師顏色、學生「休」；v5：繳費沖銷、公休豁免；v6：體驗課、資料移植）
-- 時間一律存本地時間字串：日期 'YYYY-MM-DD'，時間戳 'YYYY-MM-DD HH:MM:SS'

CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id              INTEGER PRIMARY KEY,
    username        TEXT NOT NULL UNIQUE,
    display_name    TEXT NOT NULL,
    password_hash   TEXT NOT NULL,
    role            TEXT NOT NULL CHECK (role IN ('admin', 'manager', 'staff')),  -- admin = 最高管理員
    is_active       INTEGER NOT NULL DEFAULT 1,
    failed_logins   INTEGER NOT NULL DEFAULT 0,
    locked_until    TEXT,
    created_at      TEXT NOT NULL
);
-- 最高管理員只能有一個
CREATE UNIQUE INDEX IF NOT EXISTS ux_single_admin ON users(role) WHERE role = 'admin';

CREATE TABLE IF NOT EXISTS instruments (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL UNIQUE,
    required_tag  TEXT            -- 教室需具備的設備標籤，例如 piano；NULL 表示任何教室皆可
);

CREATE TABLE IF NOT EXISTS course_types (
    id            INTEGER PRIMARY KEY,
    instrument_id INTEGER NOT NULL REFERENCES instruments(id),
    level         INTEGER NOT NULL CHECK (level BETWEEN 1 AND 3),
    is_active     INTEGER NOT NULL DEFAULT 1,
    UNIQUE (instrument_id, level)
);

CREATE TABLE IF NOT EXISTS rooms (
    id              INTEGER PRIMARY KEY,
    name            TEXT NOT NULL UNIQUE,
    equipment_tags  TEXT NOT NULL DEFAULT '',   -- 逗號分隔，例如 'piano,amp'
    is_active       INTEGER NOT NULL DEFAULT 1,
    kind            TEXT NOT NULL DEFAULT 'lesson' CHECK (kind IN ('lesson', 'band'))  -- band = 練團室（可租借）
);

CREATE TABLE IF NOT EXISTS teachers (
    id           INTEGER PRIMARY KEY,
    name         TEXT NOT NULL,
    phone        TEXT NOT NULL DEFAULT '',
    contact      TEXT NOT NULL DEFAULT '',
    hourly_rate  INTEGER,
    note         TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL,
    archived_at  TEXT,
    archived_by  INTEGER REFERENCES users(id),
    archive_reason TEXT,
    color        TEXT             -- 日曆方塊外框顏色 #RRGGBB；NULL = 依編號自動配色
);

CREATE TABLE IF NOT EXISTS teacher_courses (
    teacher_id     INTEGER NOT NULL REFERENCES teachers(id),
    course_type_id INTEGER NOT NULL REFERENCES course_types(id),
    PRIMARY KEY (teacher_id, course_type_id)
);

CREATE TABLE IF NOT EXISTS students (
    id           INTEGER PRIMARY KEY,
    name         TEXT NOT NULL,
    birthday     TEXT,
    phone        TEXT NOT NULL DEFAULT '',
    contact      TEXT NOT NULL DEFAULT '',
    guardian     TEXT NOT NULL DEFAULT '',
    note         TEXT NOT NULL DEFAULT '',
    gender       TEXT,                                -- v8：M 男 / F 女 / O 其他
    student_type TEXT NOT NULL DEFAULT 'general',     -- v8：general 一般學生 / club 社團學生 / adult 社會人士
    club_name    TEXT NOT NULL DEFAULT '',            -- v8：社團學生的社團名稱
    created_at   TEXT NOT NULL,
    created_by   INTEGER NOT NULL REFERENCES users(id),
    archived_at  TEXT,
    archived_by  INTEGER REFERENCES users(id),
    archive_reason TEXT,
    on_leave_at     TEXT,         -- 「休」：長期不來上課但保留資料；之後的報表不列出
    on_leave_by     INTEGER REFERENCES users(id),
    on_leave_reason TEXT
);
CREATE INDEX IF NOT EXISTS ix_students_name ON students(name);
CREATE INDEX IF NOT EXISTS ix_students_phone ON students(phone);

-- 學生報名某課程、指定老師
CREATE TABLE IF NOT EXISTS enrollments (
    id             INTEGER PRIMARY KEY,
    student_id     INTEGER NOT NULL REFERENCES students(id),
    course_type_id INTEGER NOT NULL REFERENCES course_types(id),
    teacher_id     INTEGER NOT NULL REFERENCES teachers(id),
    is_active      INTEGER NOT NULL DEFAULT 1,
    created_at     TEXT NOT NULL
);

-- 每一筆繳費：N 期 = 4N 堂，到期日 = 繳費日 + 30N 天（含當日）。
-- 體驗課與資料移植的 periods 固定填 1（舊版 CHECK 限制），以 kind 區分；資料移植的堂數與到期日由最高管理員輸入
CREATE TABLE IF NOT EXISTS payments (
    id               INTEGER PRIMARY KEY,
    enrollment_id    INTEGER NOT NULL REFERENCES enrollments(id),
    paid_on          TEXT NOT NULL,
    periods          INTEGER NOT NULL CHECK (periods BETWEEN 1 AND 6),
    lessons_total    INTEGER NOT NULL,
    base_valid_until TEXT NOT NULL,
    amount           INTEGER NOT NULL DEFAULT 0,
    received_by      INTEGER NOT NULL REFERENCES users(id),
    created_at       TEXT NOT NULL,
    expired_logged   INTEGER NOT NULL DEFAULT 0,  -- 已寫入「到期作廢」摘要
    voided_at        TEXT,                        -- 沖銷（輸入錯誤）：不再計入堂數，紀錄保留
    voided_by        INTEGER REFERENCES users(id),
    void_reason      TEXT,
    kind             TEXT NOT NULL DEFAULT 'periods',  -- periods 一般（以期計）／trial 體驗課 1 堂／migration 資料移植
    note             TEXT,                             -- 資料移植的說明
    refunded_at      TEXT                              -- v9：退款核准時間；剩下的堂數不能再用
);

-- 退款申請（v9）：已繳費的報名要取消時申請，只有最高管理員能核准
CREATE TABLE IF NOT EXISTS refund_requests (
    id               INTEGER PRIMARY KEY,
    payment_id       INTEGER NOT NULL REFERENCES payments(id),
    amount           INTEGER NOT NULL CHECK (amount >= 0),
    reason           TEXT NOT NULL,
    close_enrollment INTEGER NOT NULL DEFAULT 1,       -- 核准後一併刪除報名
    status           TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected')),
    requested_by     INTEGER NOT NULL REFERENCES users(id),
    requested_at     TEXT NOT NULL,
    decided_by       INTEGER REFERENCES users(id),
    decided_at       TEXT,
    decision_note    TEXT
);

-- 到期日延長（v1.1.0 起任何原因皆可申請，每次 7 天，需管理員以上核准；leave_request_id 為舊資料）
CREATE TABLE IF NOT EXISTS payment_extensions (
    id               INTEGER PRIMARY KEY,
    payment_id       INTEGER NOT NULL REFERENCES payments(id),
    leave_request_id INTEGER REFERENCES leave_requests(id),
    days             INTEGER NOT NULL CHECK (days > 0),
    reason           TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected')),
    requested_by     INTEGER NOT NULL REFERENCES users(id),
    requested_at     TEXT NOT NULL,
    decided_by       INTEGER REFERENCES users(id),
    decided_at       TEXT,
    decision_note    TEXT
);

-- 課堂。status：scheduled 已排定 / completed 已完成 / absent 缺席(扣堂) / leave 請假 / cancelled 取消
CREATE TABLE IF NOT EXISTS lessons (
    id             INTEGER PRIMARY KEY,
    enrollment_id  INTEGER NOT NULL REFERENCES enrollments(id),
    payment_id     INTEGER NOT NULL REFERENCES payments(id),
    teacher_id     INTEGER NOT NULL REFERENCES teachers(id),
    room_id        INTEGER NOT NULL REFERENCES rooms(id),
    lesson_date    TEXT NOT NULL,
    start_time     TEXT NOT NULL,   -- 'HH:30'
    status         TEXT NOT NULL DEFAULT 'scheduled'
                   CHECK (status IN ('scheduled','completed','absent','leave','cancelled')),
    makeup_of      INTEGER REFERENCES lessons(id),
    status_note    TEXT,
    created_by     INTEGER NOT NULL REFERENCES users(id),
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_lessons_date ON lessons(lesson_date, start_time);
CREATE INDEX IF NOT EXISTS ix_lessons_payment ON lessons(payment_id);
CREATE INDEX IF NOT EXISTS ix_lessons_makeup ON lessons(makeup_of) WHERE makeup_of IS NOT NULL;
-- v1.1.4（效能）：學生摘要、月報按學生／報名查繳費與課堂
CREATE INDEX IF NOT EXISTS ix_enrollments_student ON enrollments(student_id);
CREATE INDEX IF NOT EXISTS ix_payments_enrollment ON payments(enrollment_id);
CREATE INDEX IF NOT EXISTS ix_lessons_enrollment ON lessons(enrollment_id);
CREATE INDEX IF NOT EXISTS ix_extensions_payment ON payment_extensions(payment_id, status);

-- 簽到：每次勾選一筆，記錄登記人（需求 6e）
CREATE TABLE IF NOT EXISTS attendance (
    id          INTEGER PRIMARY KEY,
    lesson_id   INTEGER NOT NULL REFERENCES lessons(id),
    party       TEXT NOT NULL CHECK (party IN ('student','teacher')),
    checked_at  TEXT NOT NULL,
    checked_by  INTEGER NOT NULL REFERENCES users(id),
    device      TEXT NOT NULL,
    revoked_at  TEXT,
    revoked_by  INTEGER REFERENCES users(id),
    revoke_reason TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_attendance_active
    ON attendance(lesson_id, party) WHERE revoked_at IS NULL;

CREATE TABLE IF NOT EXISTS leave_requests (
    id             INTEGER PRIMARY KEY,
    lesson_id      INTEGER NOT NULL REFERENCES lessons(id),
    party          TEXT NOT NULL CHECK (party IN ('student','teacher')),
    leave_type     TEXT NOT NULL,
    notify_method  TEXT NOT NULL,
    reason         TEXT NOT NULL,
    is_in_advance  INTEGER NOT NULL,
    created_by     INTEGER NOT NULL REFERENCES users(id),
    created_at     TEXT NOT NULL
);

-- 異動後「已通知學生／老師」確認清單（系統不自動發送訊息）
CREATE TABLE IF NOT EXISTS notifications (
    id           INTEGER PRIMARY KEY,
    lesson_id    INTEGER NOT NULL REFERENCES lessons(id),
    target       TEXT NOT NULL CHECK (target IN ('student','teacher')),
    message      TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    notified_at  TEXT,
    notified_by  INTEGER REFERENCES users(id)
);

-- 每日 21:00 核對簽核
CREATE TABLE IF NOT EXISTS daily_reviews (
    review_date  TEXT PRIMARY KEY,
    reviewed_by  INTEGER NOT NULL REFERENCES users(id),
    reviewed_at  TEXT NOT NULL,
    is_late      INTEGER NOT NULL DEFAULT 0,
    late_reason  TEXT,
    exempt_reason TEXT            -- 公休／停電等豁免：當天未上的課一併取消
);

-- 練團室租借（v3）。一次租 hours 個連續時段（每段 1 小時，從 30 分開始）
CREATE TABLE IF NOT EXISTS rentals (
    id             INTEGER PRIMARY KEY,
    room_id        INTEGER NOT NULL REFERENCES rooms(id),
    rental_date    TEXT NOT NULL,
    start_time     TEXT NOT NULL,
    hours          INTEGER NOT NULL CHECK (hours BETWEEN 1 AND 12),
    renter_name    TEXT NOT NULL,
    renter_phone   TEXT NOT NULL,
    note           TEXT NOT NULL DEFAULT '',
    status         TEXT NOT NULL DEFAULT 'booked' CHECK (status IN ('booked', 'cancelled')),
    attended       INTEGER,            -- NULL 尚未確認 / 1 有來練 / 0 沒來
    attended_at    TEXT,
    attended_by    INTEGER REFERENCES users(id),
    cancel_reason  TEXT,
    created_by     INTEGER NOT NULL REFERENCES users(id),
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_rentals_date ON rentals(rental_date, start_time);

-- 交接事項（v3）：職員之間留言、待辦，可標記完成
CREATE TABLE IF NOT EXISTS handover_notes (
    id          INTEGER PRIMARY KEY,
    content     TEXT NOT NULL,
    created_by  INTEGER NOT NULL REFERENCES users(id),
    created_at  TEXT NOT NULL,
    done_at     TEXT,
    done_by     INTEGER REFERENCES users(id),
    deleted_at  TEXT,
    deleted_by  INTEGER REFERENCES users(id),
    category    TEXT NOT NULL DEFAULT 'other',      -- v7：分類（handover.CATEGORIES）
    assignee_id INTEGER REFERENCES users(id)        -- v7：指定由誰處理（NULL = 不指定）
);

-- 稽核日誌：只增不改，hash chain 防竄改。summary 非 NULL 者列入月度摘要頁
CREATE TABLE IF NOT EXISTS audit_logs (
    id          INTEGER PRIMARY KEY,
    ts          TEXT NOT NULL,
    user_id     INTEGER,
    action      TEXT NOT NULL,
    entity      TEXT,
    entity_id   INTEGER,
    before_json TEXT,
    after_json  TEXT,
    summary     TEXT,
    prev_hash   TEXT NOT NULL,
    hash        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_audit_ts ON audit_logs(ts);

CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_logs
BEGIN SELECT RAISE(ABORT, 'audit_logs is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_logs
BEGIN SELECT RAISE(ABORT, 'audit_logs is append-only'); END;
