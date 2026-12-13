CREATE TABLE agents (
    actor TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    machine TEXT NOT NULL,
    uri TEXT NOT NULL UNIQUE,
    entity_token TEXT NOT NULL UNIQUE,
    cwd TEXT,
    config TEXT,
    provider TEXT,
    model TEXT,
    capabilities TEXT NOT NULL DEFAULT '{}',
    harness_args TEXT NOT NULL DEFAULT '{}',
    preferred_harness TEXT,
    last_harness TEXT,
    last_session_id TEXT,
    last_active_at_ms INTEGER,
    created_at_ms INTEGER NOT NULL
, hosted_by TEXT DEFAULT NULL CHECK (hosted_by IN ('transfer-receive', 'host-invite')), agent_id TEXT DEFAULT NULL, display_name TEXT DEFAULT NULL);
INSERT INTO "agents" VALUES('mobe-user','z2-owner@example.test','z2-node','agent:z2-owner@example.test:z2-node:a.hho4425euizihop7465qfgtq7u','224af3ba54704165b1fee53c9a633548',NULL,NULL,NULL,NULL,'{"template": "user"}','{}',NULL,NULL,NULL,NULL,1796728587104,NULL,'a.hho4425euizihop7465qfgtq7u',NULL);
