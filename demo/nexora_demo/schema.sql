PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;

CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    auto_add INTEGER NOT NULL DEFAULT 0 CHECK (auto_add IN (0, 1)),
    created_at TEXT NOT NULL,
    workspace_path TEXT,
    deleted_at TEXT
);

CREATE TABLE IF NOT EXISTS library_agents (
    id TEXT PRIMARY KEY,
    configuration TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_agent_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    configuration TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS combinations (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    agent_ids TEXT NOT NULL,
    members TEXT
);

CREATE TABLE IF NOT EXISTS project_agents (
    project_id TEXT NOT NULL REFERENCES projects(id),
    agent_id TEXT NOT NULL REFERENCES library_agents(id),
    configuration TEXT NOT NULL,
    PRIMARY KEY (project_id, agent_id)
);

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    project_id TEXT NOT NULL DEFAULT 'nexora',
    custom_title TEXT,
    automatic_title TEXT,
    title_job_id INTEGER,
    deleted_at TEXT
);

CREATE TABLE IF NOT EXISTS turns (
    id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    prompt TEXT NOT NULL,
    reply TEXT NOT NULL,
    checkpoint_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    job_id INTEGER,
    visible_prompt INTEGER NOT NULL DEFAULT 1,
    artifact_id TEXT,
    process_json TEXT
);
CREATE INDEX IF NOT EXISTS turns_by_session ON turns(session_id, id);
CREATE INDEX IF NOT EXISTS turns_by_session_created_at ON turns(session_id, created_at);

CREATE TABLE IF NOT EXISTS collaborations (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    starter_session_id TEXT NOT NULL REFERENCES sessions(id),
    orchestrator_session_id TEXT REFERENCES sessions(id),
    title TEXT NOT NULL,
    request TEXT NOT NULL,
    status TEXT NOT NULL,
    stage TEXT NOT NULL,
    summary TEXT,
    created_at TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'preset'
);
CREATE UNIQUE INDEX IF NOT EXISTS active_orchestrator_collaboration
    ON collaborations(project_id)
    WHERE orchestrator_session_id IS NOT NULL AND status IN ('running', 'paused');

CREATE TABLE IF NOT EXISTS bindings (
    collaboration_id TEXT NOT NULL REFERENCES collaborations(id),
    agent_id TEXT NOT NULL,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    PRIMARY KEY (collaboration_id, agent_id)
);

CREATE TABLE IF NOT EXISTS artifacts (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    collaboration_id TEXT REFERENCES collaborations(id),
    agent_id TEXT NOT NULL,
    session_id TEXT REFERENCES sessions(id),
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    content TEXT NOT NULL,
    size INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS document_versions (
    artifact_id TEXT PRIMARY KEY REFERENCES artifacts(id),
    project_id TEXT NOT NULL REFERENCES projects(id),
    document_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    title TEXT NOT NULL,
    type TEXT NOT NULL,
    owner TEXT,
    summary TEXT NOT NULL,
    tags TEXT NOT NULL,
    scope TEXT NOT NULL,
    dependencies TEXT NOT NULL,
    updated_at TEXT,
    source_path TEXT NOT NULL,
    source_digest TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'in_review', 'accepted', 'archived')),
    trust TEXT NOT NULL DEFAULT 'unverified' CHECK (trust IN ('unverified', 'verified')),
    review_note TEXT,
    reviewed_at TEXT,
    UNIQUE (project_id, document_id, version)
);
CREATE INDEX IF NOT EXISTS document_versions_by_source ON document_versions (project_id, source_path);

CREATE TABLE IF NOT EXISTS document_reviews (
    id INTEGER PRIMARY KEY,
    artifact_id TEXT NOT NULL REFERENCES document_versions(artifact_id),
    status TEXT,
    trust TEXT,
    note TEXT NOT NULL,
    reviewed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS handoffs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    collaboration_id TEXT NOT NULL REFERENCES collaborations(id),
    source_session_id TEXT NOT NULL REFERENCES sessions(id),
    source_agent_id TEXT NOT NULL,
    target_agent_id TEXT NOT NULL,
    target_session_id TEXT REFERENCES sessions(id),
    artifact_id TEXT REFERENCES artifacts(id),
    stage TEXT NOT NULL,
    status TEXT NOT NULL,
    reason TEXT NOT NULL,
    error TEXT,
    created_at TEXT NOT NULL,
    source_job_id INTEGER,
    todo_id TEXT,
    requested_session_id TEXT REFERENCES sessions(id),
    new_session INTEGER NOT NULL DEFAULT 0,
    dispatch_key TEXT,
    input_file_paths_json TEXT NOT NULL DEFAULT '[]',
    reference_session_id TEXT,
    reference_turn_ids_json TEXT NOT NULL DEFAULT '[]',
    dispatch_reflection TEXT
);

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    collaboration_id TEXT REFERENCES collaborations(id),
    handoff_id TEXT UNIQUE REFERENCES handoffs(id),
    report_handoff_id TEXT REFERENCES handoffs(id),
    adjustment_handoff_id TEXT REFERENCES handoffs(id),
    interrupts_job_id INTEGER REFERENCES jobs(id),
    artifact_id TEXT REFERENCES artifacts(id),
    stage TEXT NOT NULL,
    prompt TEXT NOT NULL,
    visible_prompt INTEGER NOT NULL CHECK (visible_prompt IN (0, 1)),
    report_failure INTEGER NOT NULL DEFAULT 0,
    queue_position INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    error TEXT,
    created_at TEXT NOT NULL,
    interrupted_reply_json TEXT,
    model_selection_json TEXT
);
CREATE INDEX IF NOT EXISTS jobs_by_status ON jobs(status, id);
CREATE INDEX IF NOT EXISTS jobs_by_session ON jobs(session_id, id);
CREATE INDEX IF NOT EXISTS handoffs_by_project ON handoffs(project_id, status);

CREATE TABLE IF NOT EXISTS session_tool_results (
    id TEXT PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    tool_name TEXT NOT NULL,
    arguments_json TEXT NOT NULL,
    content TEXT NOT NULL,
    characters INTEGER NOT NULL,
    status TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS session_tool_results_by_job ON session_tool_results(job_id);

CREATE TABLE IF NOT EXISTS session_read_reflections (
    id TEXT PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS session_read_reflections_by_job ON session_read_reflections(job_id);

CREATE TABLE IF NOT EXISTS chat_attachments (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    job_id INTEGER REFERENCES jobs(id),
    filename TEXT NOT NULL,
    mime_type TEXT NOT NULL CHECK (mime_type IN ('image/png', 'image/jpeg', 'image/webp')),
    size INTEGER NOT NULL CHECK (size > 0 AND size <= 5242880),
    width INTEGER NOT NULL CHECK (width > 0),
    height INTEGER NOT NULL CHECK (height > 0),
    job_position INTEGER,
    created_at TEXT NOT NULL,
    CHECK (
        (job_id IS NULL AND job_position IS NULL)
        OR (job_id IS NOT NULL AND job_position >= 0)
    )
);
CREATE INDEX IF NOT EXISTS chat_attachments_by_session_job
    ON chat_attachments(session_id, job_id, job_position, id);
CREATE UNIQUE INDEX IF NOT EXISTS chat_attachments_job_position
    ON chat_attachments(job_id, job_position)
    WHERE job_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS library_drafts (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    kind TEXT NOT NULL CHECK (kind IN ('create_agent', 'update_agent', 'create_combination')),
    target_agent_id TEXT,
    title TEXT NOT NULL,
    payload TEXT NOT NULL,
    before TEXT,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'applied', 'discarded')),
    created_at TEXT NOT NULL,
    finalized_at TEXT
);
CREATE INDEX IF NOT EXISTS library_drafts_by_session_job
    ON library_drafts(session_id, job_id, status);
CREATE INDEX IF NOT EXISTS library_drafts_by_status
    ON library_drafts(status, id);

CREATE TABLE IF NOT EXISTS orchestrator_plans (
    session_id TEXT PRIMARY KEY REFERENCES sessions(id),
    revision INTEGER NOT NULL CHECK (revision >= 0),
    items_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS file_changes (
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    path TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('added', 'modified', 'deleted')),
    additions INTEGER NOT NULL DEFAULT 0,
    deletions INTEGER NOT NULL DEFAULT 0,
    binary INTEGER NOT NULL DEFAULT 0 CHECK (binary IN (0, 1)),
    patch TEXT NOT NULL DEFAULT '',
    truncated INTEGER NOT NULL DEFAULT 0 CHECK (truncated IN (0, 1)),
    position INTEGER NOT NULL,
    PRIMARY KEY (job_id, position)
);
CREATE INDEX IF NOT EXISTS file_changes_by_job_path ON file_changes(job_id, path);
