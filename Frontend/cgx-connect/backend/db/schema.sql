-- Team CGX — reference relational schema (Postgres / Lakebase). Adapt to Unity Catalog Delta tables if preferred:
--   * replace SERIAL/UUID defaults with GENERATED ALWAYS AS IDENTITY, drop FKs (informational only in UC),
--   * keep `sensor_readings` as a Delta table fed by streaming ingestion (Auto Loader / DLT) and partitioned by date.
-- Every column below is read by backend/db.mjs to build GET /snapshot. Placeholders marked TODO.

CREATE TABLE turbines (
  id TEXT PRIMARY KEY,                -- 'WT-07'
  site TEXT NOT NULL,                 -- ridge / sub-site name
  map_x REAL NOT NULL, map_y REAL NOT NULL,  -- 0-100 schematic coordinates (or derive from lat/lon)
  model TEXT, bearing TEXT, rated_kw INT,
  status TEXT NOT NULL DEFAULT 'operational' CHECK (status IN ('operational','maintenance','offline')),
  last_inspection TIMESTAMPTZ
);

CREATE TABLE sensor_readings (        -- raw SCADA / condition-monitoring stream
  turbine_id TEXT REFERENCES turbines(id),
  ts TIMESTAMPTZ NOT NULL,
  bearing_temp_c REAL, vibration_mm_s REAL, rpm REAL, power_kw REAL, ambient_c REAL, wind_ms REAL,
  PRIMARY KEY (turbine_id, ts)
);

CREATE TABLE predictions (            -- written by the AI model job; latest row per turbine feeds the UI
  id BIGSERIAL PRIMARY KEY,
  turbine_id TEXT REFERENCES turbines(id),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  model_version TEXT NOT NULL,        -- e.g. models:/cgx_bearing_rul/3
  risk_score REAL NOT NULL, anomaly REAL, confidence REAL,
  rul_days REAL, rul_lo REAL, rul_hi REAL, failure_date TIMESTAMPTZ,
  expected_temp_c REAL, residual_c REAL,
  contributions JSONB,                -- [{sensor, share, note}]
  explanation JSONB,                  -- [string]  (why the model thinks so)
  recommended JSONB                   -- [string]
);
CREATE INDEX ON predictions (turbine_id, created_at DESC);

CREATE TABLE maintenance_windows (    -- written by the optimiser job
  id TEXT PRIMARY KEY,
  turbine_id TEXT REFERENCES turbines(id),
  plan_id TEXT NOT NULL,
  start_ts TIMESTAMPTZ, end_ts TIMESTAMPTZ, duration_h REAL,
  wind_ms REAL, condition TEXT, expected_mwh REAL, price_eur_mwh REAL, lost_revenue_eur REAL,
  failure_deadline TIMESTAMPTZ, safety_margin_h REAL, tech_available INT,
  checks JSONB,                       -- [{id,label,ok,detail}]  hard constraints (wind, daylight, margin, crew, parts…)
  eligible BOOL NOT NULL, rank INT,
  clearance TEXT NOT NULL DEFAULT 'pending' CHECK (clearance IN ('pending','confirmed'))  -- never auto-"safe"
);

CREATE TABLE plans (                  -- one per alert
  id TEXT PRIMARY KEY, turbine_id TEXT REFERENCES turbines(id),
  kind TEXT CHECK (kind IN ('yellow','red')),
  approval TEXT NOT NULL DEFAULT 'pending' CHECK (approval IN ('pending','approved','rejected')),
  selected_window_id TEXT, decided_by TEXT, decided_at TIMESTAMPTZ, reject_reason TEXT,
  phase TEXT NOT NULL, created_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE technicians (
  id TEXT PRIMARY KEY, user_email TEXT UNIQUE,   -- links the signed-in user to a technician record
  name TEXT, base TEXT, map_x REAL, map_y REAL,
  status TEXT CHECK (status IN ('available','busy','off_shift')), on_call BOOL,
  transport TEXT, speed_kmh INT, skills TEXT[], certs TEXT[], equipment TEXT[],
  rating REAL, phone TEXT, workload_h REAL, unavailable_days INT[]
);

CREATE TABLE assignments (
  id TEXT PRIMARY KEY, turbine_id TEXT REFERENCES turbines(id), tech_id TEXT REFERENCES technicians(id),
  plan_id TEXT REFERENCES plans(id), window_id TEXT,
  kind TEXT CHECK (kind IN ('planned','emergency')),
  status TEXT NOT NULL, eta_min INT, action TEXT,
  decline_reason TEXT, completion_notes TEXT, findings TEXT,
  offered_at TIMESTAMPTZ, accepted_at TIMESTAMPTZ
);
CREATE TABLE assignment_history (assignment_id TEXT REFERENCES assignments(id), status TEXT, ts TIMESTAMPTZ DEFAULT now(), actor TEXT);
CREATE TABLE clearance_confirmations (assignment_id TEXT REFERENCES assignments(id), item_index INT, confirmed BOOL, confirmed_by TEXT, ts TIMESTAMPTZ DEFAULT now(), PRIMARY KEY (assignment_id, item_index));
CREATE TABLE safety_checklist_items (idx INT PRIMARY KEY, text TEXT NOT NULL);  -- the checklist shown to technicians

CREATE TABLE engine_events (          -- the audit trail / "Engine activity" feed (timeline steps 1-13)
  id TEXT PRIMARY KEY, ts TIMESTAMPTZ DEFAULT now(), step INT, title TEXT, status TEXT CHECK (status IN ('done','active','warning','failed')),
  explanation TEXT, details JSONB, turbine_id TEXT, actor TEXT
);

CREATE TABLE calls (id TEXT PRIMARY KEY, turbine_id TEXT, status TEXT, candidate_idx INT, started_at TIMESTAMPTZ);   -- emergency dial-out
CREATE TABLE call_attempts (call_id TEXT REFERENCES calls(id), seq INT, tech_id TEXT, outcome TEXT, PRIMARY KEY (call_id, seq));
CREATE TABLE call_lines (call_id TEXT REFERENCES calls(id), seq INT, who TEXT, text TEXT, ts TIMESTAMPTZ, PRIMARY KEY (call_id, seq));

CREATE TABLE notifications (id TEXT PRIMARY KEY, ts TIMESTAMPTZ DEFAULT now(), roles TEXT[], severity TEXT, title TEXT, body TEXT, link TEXT);
CREATE TABLE notification_reads (notification_id TEXT REFERENCES notifications(id), user_email TEXT, PRIMARY KEY (notification_id, user_email));

CREATE TABLE jobs (                   -- financial view of each intervention
  id TEXT PRIMARY KEY, turbine_id TEXT, kind TEXT, status TEXT CHECK (status IN ('open','completed')),
  planned_cost_eur REAL, lost_revenue_eur REAL, reactive_cost_avoided_eur REAL, label TEXT, completed_at TIMESTAMPTZ
);
CREATE TABLE finance_monthly (month TEXT, planned REAL, reactive REAL, lost REAL, avoided REAL, kind TEXT CHECK (kind IN ('realized','projected')), PRIMARY KEY (month, kind));
CREATE TABLE finance_assumptions (key TEXT PRIMARY KEY, value REAL);  -- reactiveFailureCost, plannedJobCost, emergencyJobCost, programCost
CREATE TABLE incidents (id TEXT PRIMARY KEY, turbine_id TEXT, date TIMESTAMPTZ, severity TEXT, summary TEXT, resolved BOOL);
CREATE TABLE maintenance_history (id TEXT PRIMARY KEY, turbine_id TEXT, date TIMESTAMPTZ, type TEXT, action TEXT, duration_h REAL, tech TEXT, cost_eur REAL, outcome TEXT);
CREATE TABLE chat_messages (id BIGSERIAL PRIMARY KEY, user_email TEXT, role TEXT, turbine_id TEXT, question TEXT, answer TEXT, ts TIMESTAMPTZ DEFAULT now());
