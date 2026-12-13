CREATE TABLE IF NOT EXISTS writing_works (
    project_id TEXT PRIMARY KEY REFERENCES projects(id),
    title TEXT NOT NULL,
    premise TEXT NOT NULL,
    outline TEXT NOT NULL,
    canon TEXT NOT NULL,
    revision INTEGER NOT NULL,
    plan_job_id TEXT REFERENCES studio_jobs(id)
);

CREATE TABLE IF NOT EXISTS writing_scenes (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES writing_works(project_id),
    chapter TEXT NOT NULL,
    title TEXT NOT NULL,
    brief TEXT NOT NULL,
    position INTEGER NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    job_id TEXT REFERENCES studio_jobs(id),
    approved_id TEXT REFERENCES writing_drafts(id),
    UNIQUE(project_id, position)
);

CREATE TABLE IF NOT EXISTS writing_drafts (
    id TEXT PRIMARY KEY,
    scene_id TEXT NOT NULL REFERENCES writing_scenes(id),
    version INTEGER NOT NULL,
    content TEXT NOT NULL,
    inputs TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(scene_id, version)
);

CREATE TABLE IF NOT EXISTS writing_rooms (
    id TEXT PRIMARY KEY REFERENCES rooms(id),
    scene_id TEXT NOT NULL REFERENCES writing_scenes(id),
    kind TEXT NOT NULL CHECK (kind IN ('review', 'rehearsal')),
    draft_id TEXT REFERENCES writing_drafts(id),
    inputs TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS writing_rooms_by_scene ON writing_rooms(scene_id, kind);
