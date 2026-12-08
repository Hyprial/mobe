BEGIN TRANSACTION;
CREATE TABLE feed_cursor (source TEXT PRIMARY KEY, position INTEGER NOT NULL);
INSERT INTO "feed_cursor" VALUES('inbox',2);
INSERT INTO "feed_cursor" VALUES('sender_copies',2);
CREATE TABLE records (
                       source TEXT NOT NULL,
                       position INTEGER NOT NULL,
                       payload_sha256 TEXT NOT NULL,
                       status TEXT NOT NULL,
                       cell_id TEXT,
                       ref TEXT,
                       updated_at_ms INTEGER NOT NULL,
                       PRIMARY KEY (source, position, payload_sha256)
                   );
INSERT INTO "records" VALUES('inbox',1,'8e07d073ddaecac8bac081407a9424c27245af5a288a673fc7819cba7c54ee40','granted','c.tniseaddfibunzqg35vynsufni','rec1 8034d681-05ca-49e6-a285-fcfccc7dedab cells/conversation/c.tniseaddfibunzqg35vynsufni/rec-node-1/000000.jsonl inbox:1:8e07d073ddaecac8bac081407a9424c27245af5a288a673fc7819cba7c54ee40',1800000000000);
INSERT INTO "records" VALUES('inbox',2,'a71422bc7d9099c4eb24069dab2d88227e47d4a824fa2bfec10e385f18fbc6ce','granted','c.xum442gi64qr5fa6ambb7ds3ue','rec1 8034d681-05ca-49e6-a285-fcfccc7dedab cells/conversation/c.xum442gi64qr5fa6ambb7ds3ue/rec-node-1/000000.jsonl inbox:2:a71422bc7d9099c4eb24069dab2d88227e47d4a824fa2bfec10e385f18fbc6ce',1800000000000);
INSERT INTO "records" VALUES('sender_copies',1,'8e07d073ddaecac8bac081407a9424c27245af5a288a673fc7819cba7c54ee40','granted','c.tniseaddfibunzqg35vynsufni','rec1 8034d681-05ca-49e6-a285-fcfccc7dedab cells/conversation/c.tniseaddfibunzqg35vynsufni/rec-node-1/000000.jsonl sender_copies:1:8e07d073ddaecac8bac081407a9424c27245af5a288a673fc7819cba7c54ee40',1800000000000);
INSERT INTO "records" VALUES('sender_copies',2,'a71422bc7d9099c4eb24069dab2d88227e47d4a824fa2bfec10e385f18fbc6ce','granted','c.xum442gi64qr5fa6ambb7ds3ue','rec1 8034d681-05ca-49e6-a285-fcfccc7dedab cells/conversation/c.xum442gi64qr5fa6ambb7ds3ue/rec-node-1/000000.jsonl sender_copies:2:a71422bc7d9099c4eb24069dab2d88227e47d4a824fa2bfec10e385f18fbc6ce',1800000000000);
CREATE TABLE segments (cell_id TEXT PRIMARY KEY, seq INTEGER NOT NULL);
INSERT INTO "segments" VALUES('c.tniseaddfibunzqg35vynsufni',0);
INSERT INTO "segments" VALUES('c.xum442gi64qr5fa6ambb7ds3ue',0);
CREATE INDEX records_pending ON records(updated_at_ms) WHERE status = 'recorded';
COMMIT;
