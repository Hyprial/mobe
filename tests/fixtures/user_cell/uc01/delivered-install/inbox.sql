BEGIN TRANSACTION;
CREATE TABLE actor_submission_receipts (
                correlation_id TEXT PRIMARY KEY,
                command_digest TEXT NOT NULL,
                message_id TEXT NOT NULL,
                accepted INTEGER NOT NULL,
                queued INTEGER NOT NULL,
                code TEXT,
                custody_mailbox TEXT,
                recorded_at_ms INTEGER NOT NULL
            );
INSERT INTO "actor_submission_receipts" VALUES('inbox:submit:840fd6a2d60a48308273b46b30be57d5','sha256:ea6a1e417241959e82db3c003db26456b7bfbbe79c30f1f4fb54a764e61809a6','062db912-4250-5507-bb99-894a8f652d65',1,0,NULL,NULL,1800000000000);
INSERT INTO "actor_submission_receipts" VALUES('inbox:submit:0e29f4d5bbfb49faace692dbbf8e13ab','sha256:8dc078b3a49687efe9da9243bfea8bb55f538d75ba98b99d4002499b8e6d13d5','8051c145-b351-52ed-9955-1aae3457504f',1,0,NULL,NULL,1800000000000);
CREATE TABLE alarm_throttle (
                conversation_id TEXT NOT NULL,
                reason TEXT NOT NULL,
                window_start_ms INTEGER NOT NULL,
                claimed_at_ms INTEGER NOT NULL,
                PRIMARY KEY (conversation_id, reason, window_start_ms)
            );
CREATE TABLE body_release (
               source TEXT NOT NULL,
               position INTEGER NOT NULL,
               payload_sha256 TEXT NOT NULL,
               ref TEXT NOT NULL,
               retention_ms INTEGER NOT NULL,
               granted_at_ms INTEGER NOT NULL,
               PRIMARY KEY (source, position)
           );
INSERT INTO "body_release" VALUES('inbox',1,'8e07d073ddaecac8bac081407a9424c27245af5a288a673fc7819cba7c54ee40','rec1 8034d681-05ca-49e6-a285-fcfccc7dedab cells/conversation/c.tniseaddfibunzqg35vynsufni/rec-node-1/000000.jsonl inbox:1:8e07d073ddaecac8bac081407a9424c27245af5a288a673fc7819cba7c54ee40',604800000,1800000000000);
INSERT INTO "body_release" VALUES('inbox',2,'a71422bc7d9099c4eb24069dab2d88227e47d4a824fa2bfec10e385f18fbc6ce','rec1 8034d681-05ca-49e6-a285-fcfccc7dedab cells/conversation/c.xum442gi64qr5fa6ambb7ds3ue/rec-node-1/000000.jsonl inbox:2:a71422bc7d9099c4eb24069dab2d88227e47d4a824fa2bfec10e385f18fbc6ce',604800000,1800000000000);
INSERT INTO "body_release" VALUES('sender_copies',1,'8e07d073ddaecac8bac081407a9424c27245af5a288a673fc7819cba7c54ee40','rec1 8034d681-05ca-49e6-a285-fcfccc7dedab cells/conversation/c.tniseaddfibunzqg35vynsufni/rec-node-1/000000.jsonl sender_copies:1:8e07d073ddaecac8bac081407a9424c27245af5a288a673fc7819cba7c54ee40',604800000,1800000000000);
INSERT INTO "body_release" VALUES('sender_copies',2,'a71422bc7d9099c4eb24069dab2d88227e47d4a824fa2bfec10e385f18fbc6ce','rec1 8034d681-05ca-49e6-a285-fcfccc7dedab cells/conversation/c.xum442gi64qr5fa6ambb7ds3ue/rec-node-1/000000.jsonl sender_copies:2:a71422bc7d9099c4eb24069dab2d88227e47d4a824fa2bfec10e385f18fbc6ce',604800000,1800000000000);
CREATE TABLE custody (
                message_id TEXT PRIMARY KEY,
                mailbox_node TEXT NOT NULL,
                conversation_id TEXT NOT NULL,
                sender TEXT NOT NULL,
                recipient TEXT NOT NULL,
                payload BLOB NOT NULL,
                intent TEXT NOT NULL,
                lifecycle TEXT NOT NULL,
                idempotency_key TEXT,
                created_at_ms INTEGER NOT NULL,
                accepted_at_ms INTEGER NOT NULL,
                message_expires_at_ms INTEGER,
                expires_at_ms INTEGER NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_ms INTEGER NOT NULL,
                summary TEXT
            , thread_id TEXT, conversation_cell_id TEXT, message_class TEXT);
CREATE TABLE dedup (
                dedup_key TEXT PRIMARY KEY,
                message_id TEXT NOT NULL,
                expires_at_ms INTEGER NOT NULL
            );
INSERT INTO "dedup" VALUES('msgid:062db912-4250-5507-bb99-894a8f652d65','062db912-4250-5507-bb99-894a8f652d65',1800086400000);
INSERT INTO "dedup" VALUES('idempotency:key-control:agent:op:node-1:beta:0','062db912-4250-5507-bb99-894a8f652d65',1800086400000);
INSERT INTO "dedup" VALUES('msgid:8051c145-b351-52ed-9955-1aae3457504f','8051c145-b351-52ed-9955-1aae3457504f',1800086400000);
INSERT INTO "dedup" VALUES('idempotency:key-uc01-delivered:user:op:0','8051c145-b351-52ed-9955-1aae3457504f',1800086400000);
CREATE TABLE delivery_status (
                message_id TEXT PRIMARY KEY,
                sender TEXT NOT NULL,
                recipient TEXT NOT NULL,
                state TEXT NOT NULL,
                holder TEXT NOT NULL,
                reason TEXT NOT NULL,
                conversation_id TEXT NOT NULL DEFAULT '',
                idempotency_key TEXT,
                recorded_at_ms INTEGER NOT NULL,
                purge_after_ms INTEGER NOT NULL
            );
INSERT INTO "delivery_status" VALUES('062db912-4250-5507-bb99-894a8f652d65','agent:op:node-1:alpha','agent:op:node-1:beta','fetched','node-1','ACK_RECEIVED','conv-control','key-control:agent:op:node-1:beta:0',1800000000000,1800604800000);
INSERT INTO "delivery_status" VALUES('8051c145-b351-52ed-9955-1aae3457504f','agent:op:node-1:alpha','user:op','fetched','node-1','ACK_RECEIVED','conv-uc01-delivered','key-uc01-delivered:user:op:0',1800000000000,1800604800000);
CREATE TABLE dlq (
                dlq_id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id TEXT NOT NULL,
                owner TEXT NOT NULL,
                payload BLOB NOT NULL,
                reason TEXT NOT NULL,
                failed_at_ms INTEGER NOT NULL
            );
CREATE TABLE harness_failure_attempts (
                message_id TEXT NOT NULL,
                cycle INTEGER NOT NULL,
                attempt INTEGER NOT NULL,
                failure_code TEXT NOT NULL,
                permanent INTEGER NOT NULL,
                failed_at_ms INTEGER NOT NULL,
                PRIMARY KEY(message_id, cycle, attempt)
            );
CREATE TABLE harness_failure_settlements (
                message_id TEXT PRIMARY KEY,
                recipient TEXT NOT NULL,
                cycle INTEGER NOT NULL,
                failure_code TEXT NOT NULL,
                attempts INTEGER NOT NULL,
                max_attempts INTEGER NOT NULL,
                next_attempt_ms INTEGER,
                terminal INTEGER NOT NULL,
                permanent INTEGER NOT NULL,
                terminal_reason TEXT,
                first_failed_at_ms INTEGER NOT NULL,
                updated_at_ms INTEGER NOT NULL,
                terminal_at_ms INTEGER
            );
CREATE TABLE inbox (
                arrival_id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id TEXT NOT NULL UNIQUE,
                conversation_id TEXT NOT NULL,
                sender TEXT NOT NULL,
                recipient TEXT NOT NULL,
                payload BLOB NOT NULL,
                intent TEXT NOT NULL,
                lifecycle TEXT NOT NULL,
                idempotency_key TEXT,
                created_at_ms INTEGER NOT NULL,
                received_at_ms INTEGER NOT NULL,
                message_expires_at_ms INTEGER,
                expires_at_ms INTEGER,
                consumed INTEGER NOT NULL DEFAULT 0,
                acknowledged_at_ms INTEGER,
                fetched_at_ms INTEGER,
                origin_node TEXT,
                summary TEXT,
                arrival_ordinal INTEGER
            , thread_id TEXT, conversation_cell_id TEXT, message_class TEXT, body_class TEXT, body_ref TEXT, body_dropped_at_ms INTEGER, body_payload_sha256 TEXT, body_text_sha256 TEXT, body_retention_ms INTEGER);
INSERT INTO "inbox" VALUES(1,'062db912-4250-5507-bb99-894a8f652d65','conv-control','agent:op:node-1:alpha','agent:op:node-1:beta',X'7B226D657373616765223A22626F647920636F6E74726F6C205C7532363033222C22746F706963223A6E756C6C2C226F726967696E223A7B22766961223A2273657373696F6E227D7D','request','durable_service','key-control:agent:op:node-1:beta:0',1800000000000,1800000000000,NULL,1800043200000,0,NULL,NULL,'node-1','summary control',1,'t.47nplt5mtg77g5or2mq7j3vy3m',NULL,NULL,'interaction','rec1 8034d681-05ca-49e6-a285-fcfccc7dedab cells/conversation/c.tniseaddfibunzqg35vynsufni/rec-node-1/000000.jsonl inbox:1:8e07d073ddaecac8bac081407a9424c27245af5a288a673fc7819cba7c54ee40',NULL,'8e07d073ddaecac8bac081407a9424c27245af5a288a673fc7819cba7c54ee40',NULL,604800000);
INSERT INTO "inbox" VALUES(2,'8051c145-b351-52ed-9955-1aae3457504f','conv-uc01-delivered','agent:op:node-1:alpha','user:op',X'7B226D657373616765223A22626F647920756330312D64656C697665726564205C7532363033222C22746F706963223A6E756C6C2C226F726967696E223A7B22766961223A2273657373696F6E227D7D','request','durable_service','key-uc01-delivered:user:op:0',1800000000000,1800000000000,NULL,1800043200000,1,1800000000000,1800000000000,'node-1','summary uc01-delivered',2,'t.dwlgypurtezqv3znfjwut7ng3m',NULL,NULL,'interaction','rec1 8034d681-05ca-49e6-a285-fcfccc7dedab cells/conversation/c.xum442gi64qr5fa6ambb7ds3ue/rec-node-1/000000.jsonl inbox:2:a71422bc7d9099c4eb24069dab2d88227e47d4a824fa2bfec10e385f18fbc6ce',NULL,'a71422bc7d9099c4eb24069dab2d88227e47d4a824fa2bfec10e385f18fbc6ce',NULL,604800000);
CREATE TABLE inbox_arrival_sequence (
                   singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                   ordinal INTEGER NOT NULL
               );
INSERT INTO "inbox_arrival_sequence" VALUES(1,2);
CREATE TABLE member_deliveries (
                seq INTEGER PRIMARY KEY, actor TEXT NOT NULL, member TEXT NOT NULL,
                delivery_id TEXT NOT NULL, launch_id TEXT NOT NULL, batch_cursor TEXT,
                state TEXT NOT NULL CHECK(state IN ('unknown', 'confirmed', 'retry_authorized')),
                attempt INTEGER NOT NULL CHECK(attempt > 0), turn_id TEXT,
                UNIQUE(actor, member, delivery_id)
            );
CREATE TABLE member_delivery_items (
                delivery_seq INTEGER NOT NULL REFERENCES member_deliveries(seq), position INTEGER NOT NULL,
                message_id TEXT PRIMARY KEY NOT NULL, recipient TEXT NOT NULL, source TEXT NOT NULL,
                ordinal INTEGER NOT NULL, UNIQUE(delivery_seq, position)
            );
CREATE TABLE member_turn_completions (
                sequence INTEGER PRIMARY KEY,
                actor TEXT NOT NULL, member TEXT NOT NULL, launch_id TEXT NOT NULL,
                report_id TEXT NOT NULL, event_id TEXT NOT NULL UNIQUE,
                turn_number INTEGER NOT NULL, at_ms INTEGER NOT NULL, started_at_ms INTEGER,
                phase TEXT NOT NULL, delivery_id TEXT NOT NULL,
                acknowledged INTEGER NOT NULL DEFAULT 0,
                UNIQUE(actor, member, launch_id, report_id),
                UNIQUE(actor, member, launch_id, turn_number)
            );
CREATE TABLE outbox (
                message_id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL,
                sender TEXT NOT NULL,
                recipient TEXT NOT NULL,
                payload BLOB NOT NULL,
                intent TEXT NOT NULL,
                lifecycle TEXT NOT NULL,
                idempotency_key TEXT,
                created_at_ms INTEGER NOT NULL,
                message_expires_at_ms INTEGER,
                expires_at_ms INTEGER NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_ms INTEGER NOT NULL,
                last_error TEXT,
                retry_started_at_ms INTEGER,
                confirmation_started_at_ms INTEGER,
                confirmation_attempts INTEGER NOT NULL DEFAULT 0,
                confirmation_reason TEXT,
                summary TEXT
            , thread_id TEXT, conversation_cell_id TEXT, message_class TEXT);
CREATE TABLE progress_events (
                message_id TEXT PRIMARY KEY,
                delivery_id TEXT NOT NULL,
                conversation_id TEXT NOT NULL,
                sender TEXT NOT NULL,
                recipient TEXT NOT NULL,
                payload BLOB NOT NULL,
                intent TEXT NOT NULL,
                lifecycle TEXT NOT NULL,
                idempotency_key TEXT,
                created_at_ms INTEGER NOT NULL,
                expires_at_ms INTEGER NOT NULL
            );
CREATE TABLE reply_reminder_receipts (event_id TEXT PRIMARY KEY NOT NULL);
CREATE TABLE sender_copies (
                message_id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL,
                sender TEXT NOT NULL,
                recipient TEXT NOT NULL,
                payload BLOB NOT NULL,
                intent TEXT NOT NULL,
                lifecycle TEXT NOT NULL,
                idempotency_key TEXT,
                created_at_ms INTEGER NOT NULL,
                message_expires_at_ms INTEGER
            , thread_id TEXT, conversation_cell_id TEXT, message_class TEXT, body_class TEXT, body_ref TEXT, body_dropped_at_ms INTEGER, body_payload_sha256 TEXT, body_text_sha256 TEXT, body_retention_ms INTEGER, body_settled_at_ms INTEGER);
INSERT INTO "sender_copies" VALUES('062db912-4250-5507-bb99-894a8f652d65','conv-control','agent:op:node-1:alpha','agent:op:node-1:beta',X'7B226D657373616765223A22626F647920636F6E74726F6C205C7532363033222C22746F706963223A6E756C6C2C226F726967696E223A7B22766961223A2273657373696F6E227D7D','request','durable_service','key-control:agent:op:node-1:beta:0',1800000000000,NULL,'t.47nplt5mtg77g5or2mq7j3vy3m',NULL,NULL,'interaction','rec1 8034d681-05ca-49e6-a285-fcfccc7dedab cells/conversation/c.tniseaddfibunzqg35vynsufni/rec-node-1/000000.jsonl sender_copies:1:8e07d073ddaecac8bac081407a9424c27245af5a288a673fc7819cba7c54ee40',NULL,'8e07d073ddaecac8bac081407a9424c27245af5a288a673fc7819cba7c54ee40',NULL,604800000,NULL);
INSERT INTO "sender_copies" VALUES('8051c145-b351-52ed-9955-1aae3457504f','conv-uc01-delivered','agent:op:node-1:alpha','user:op',X'7B226D657373616765223A22626F647920756330312D64656C697665726564205C7532363033222C22746F706963223A6E756C6C2C226F726967696E223A7B22766961223A2273657373696F6E227D7D','request','durable_service','key-uc01-delivered:user:op:0',1800000000000,NULL,'t.dwlgypurtezqv3znfjwut7ng3m',NULL,NULL,'interaction','rec1 8034d681-05ca-49e6-a285-fcfccc7dedab cells/conversation/c.xum442gi64qr5fa6ambb7ds3ue/rec-node-1/000000.jsonl sender_copies:2:a71422bc7d9099c4eb24069dab2d88227e47d4a824fa2bfec10e385f18fbc6ce',NULL,'a71422bc7d9099c4eb24069dab2d88227e47d4a824fa2bfec10e385f18fbc6ce',NULL,604800000,NULL);
CREATE TABLE system_notice_acks (
                message_id TEXT PRIMARY KEY, recipient TEXT NOT NULL,
                acked_at_ms INTEGER NOT NULL);
CREATE TABLE system_notices (
                message_id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL,
                sender TEXT NOT NULL,
                recipient TEXT NOT NULL,
                payload BLOB NOT NULL,
                intent TEXT NOT NULL,
                lifecycle TEXT NOT NULL,
                idempotency_key TEXT,
                created_at_ms INTEGER NOT NULL,
                summary TEXT,
                arrival_ordinal INTEGER,
                fetched_at_ms INTEGER
            , received_at_ms INTEGER);
CREATE INDEX outbox_due ON outbox(next_attempt_ms, created_at_ms);
CREATE INDEX sender_copies_history
                ON sender_copies(conversation_id, sender, created_at_ms, message_id);
CREATE INDEX sender_copies_operation_key
                ON sender_copies(sender, idempotency_key);
CREATE INDEX inbox_fifo ON inbox(recipient, consumed, arrival_id);
CREATE INDEX harness_failure_due
                ON harness_failure_settlements(terminal, next_attempt_ms);
CREATE INDEX dedup_expiry ON dedup(expires_at_ms);
CREATE INDEX custody_due ON custody(next_attempt_ms, accepted_at_ms);
CREATE INDEX system_notices_recipient
                ON system_notices(recipient, created_at_ms);
CREATE INDEX progress_events_recipient
                ON progress_events(recipient, delivery_id, created_at_ms);
CREATE INDEX member_deliveries_page ON member_deliveries(actor, seq);
CREATE INDEX member_deliveries_member_page ON member_deliveries(actor, member, seq);
CREATE INDEX pending_member_turns_by_sequence
                ON member_turn_completions(sequence) WHERE acknowledged = 0;
CREATE INDEX system_notices_fifo ON system_notices(recipient, arrival_ordinal);
CREATE INDEX inbox_expiry ON inbox(consumed, expires_at_ms);
CREATE INDEX inbox_body_due ON inbox(acknowledged_at_ms + body_retention_ms) WHERE body_dropped_at_ms IS NULL AND body_payload_sha256 IS NOT NULL;
CREATE INDEX sender_copies_body_due ON sender_copies(body_settled_at_ms + body_retention_ms) WHERE body_dropped_at_ms IS NULL AND body_payload_sha256 IS NOT NULL;
CREATE INDEX sender_copies_body_unsettled ON sender_copies(body_settled_at_ms) WHERE body_payload_sha256 IS NOT NULL AND body_settled_at_ms IS NULL;
CREATE INDEX inbox_body_unclassified ON inbox(acknowledged_at_ms) WHERE body_class IS NULL AND body_dropped_at_ms IS NULL AND acknowledged_at_ms IS NOT NULL;
CREATE INDEX sender_copies_body_unclassified ON sender_copies(created_at_ms) WHERE body_class IS NULL AND body_dropped_at_ms IS NULL;
CREATE INDEX sender_copies_system_due ON sender_copies(body_settled_at_ms) WHERE body_class = 'system' AND body_dropped_at_ms IS NULL;
CREATE INDEX delivery_status_sender
                ON delivery_status(sender, recorded_at_ms);
CREATE INDEX delivery_status_purge
                ON delivery_status(purge_after_ms);
CREATE INDEX system_notice_acks_acked_at
                ON system_notice_acks(acked_at_ms);
DELETE FROM "sqlite_sequence";
INSERT INTO "sqlite_sequence" VALUES('inbox',2);
COMMIT;
