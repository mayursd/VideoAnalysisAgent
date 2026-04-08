CREATE TABLE IF NOT EXISTS property (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  address TEXT NOT NULL,
  email_id TEXT NOT NULL,
  agency_id TEXT,
  source TEXT DEFAULT 'property_video_management',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS visit (
  id TEXT PRIMARY KEY,
  property_id TEXT NOT NULL,
  visit_date TEXT,
  agency_name TEXT,
  inspector_name TEXT,
  video_url TEXT,
  video_hash TEXT,
  status TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  processed_at TEXT,
  FOREIGN KEY (property_id) REFERENCES property(id)
);

CREATE TABLE IF NOT EXISTS report (
  id TEXT PRIMARY KEY,
  visit_id TEXT NOT NULL,
  overall_score INTEGER,
  rooms_checked TEXT,
  condition_per_room TEXT,
  summary_text TEXT,
  full_report_text TEXT,
  pdf_path TEXT,
  raw_gemini_json TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (visit_id) REFERENCES visit(id)
);

CREATE TABLE IF NOT EXISTS alert (
  id TEXT PRIMARY KEY,
  visit_id TEXT NOT NULL,
  severity TEXT NOT NULL,
  location TEXT,
  description TEXT NOT NULL,
  recommended_action TEXT,
  timeframe TEXT,
  resolved INTEGER NOT NULL DEFAULT 0,
  resolved_at TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (visit_id) REFERENCES visit(id)
);

CREATE TABLE IF NOT EXISTS token_log (
  id TEXT PRIMARY KEY,
  visit_id TEXT,
  provider TEXT NOT NULL,
  model TEXT,
  tokens_in INTEGER NOT NULL DEFAULT 0,
  tokens_out INTEGER NOT NULL DEFAULT 0,
  cache_read_tokens INTEGER NOT NULL DEFAULT 0,
  cache_write_tokens INTEGER NOT NULL DEFAULT 0,
  cost_usd REAL NOT NULL DEFAULT 0,
  cost_source TEXT NOT NULL DEFAULT 'estimated',
  job_type TEXT NOT NULL,
  called_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
