CREATE TABLE IF NOT EXISTS rooms (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    title TEXT NOT NULL,
    goal TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('running', 'paused', 'completed')),
    active_speaker_id TEXT,
    active_job_id TEXT,
    phase TEXT NOT NULL CHECK (phase IN ('organizer', 'participant')),
    pending_participant_id TEXT,
    pending_guidance TEXT,
    organizer_model TEXT,
    organizer_json TEXT NOT NULL,
    organizer_skills_json TEXT NOT NULL,
    origin TEXT,
    summary TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS rooms_by_project ON rooms(project_id, created_at DESC);

CREATE TABLE IF NOT EXISTS room_creation_requests (
    project_id TEXT NOT NULL REFERENCES projects(id),
    request_id TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    room_id TEXT NOT NULL REFERENCES rooms(id),
    PRIMARY KEY(project_id, request_id)
);

CREATE TABLE IF NOT EXISTS room_requests (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    requester_session_id TEXT NOT NULL REFERENCES sessions(id),
    requester_job_id INTEGER NOT NULL REFERENCES jobs(id),
    request_key TEXT NOT NULL,
    title TEXT NOT NULL,
    goal TEXT NOT NULL,
    participant_ids_json TEXT NOT NULL,
    materials_json TEXT NOT NULL,
    artifact_ids_json TEXT NOT NULL DEFAULT '[]',
    note TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    scheduler_session_id TEXT NOT NULL REFERENCES sessions(id),
    scheduler_job_id INTEGER NOT NULL UNIQUE REFERENCES jobs(id),
    room_id TEXT REFERENCES rooms(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(project_id, request_key)
);
CREATE INDEX IF NOT EXISTS room_requests_by_scheduler_job ON room_requests(scheduler_job_id);
CREATE INDEX IF NOT EXISTS room_requests_by_requester ON room_requests(requester_session_id, created_at);

CREATE TABLE IF NOT EXISTS room_participants (
    room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    id TEXT NOT NULL,
    position INTEGER NOT NULL,
    agent_id TEXT NOT NULL,
    name TEXT NOT NULL,
    instruction TEXT NOT NULL,
    agent_json TEXT NOT NULL,
    skills_json TEXT NOT NULL,
    PRIMARY KEY (room_id, id),
    UNIQUE (room_id, position)
);

CREATE TABLE IF NOT EXISTS room_materials (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    source TEXT,
    UNIQUE (room_id, position)
);

CREATE TABLE IF NOT EXISTS room_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    speaker_id TEXT NOT NULL,
    speaker_name TEXT NOT NULL,
    content TEXT NOT NULL,
    job_id TEXT,
    process_json TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS room_messages_by_room ON room_messages(room_id, id);

CREATE TABLE IF NOT EXISTS room_sidebar (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    job_id TEXT,
    process_json TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS room_sidebar_by_room ON room_sidebar(room_id, id);

CREATE TABLE IF NOT EXISTS room_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    active_job_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (room_id, active_job_id, event_type)
);
