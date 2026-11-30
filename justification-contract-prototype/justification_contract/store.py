"""SQLite event records and materialised state for ONE local trust domain.

No database file, Python object, or CLI credential is a security boundary against
someone who controls the process or filesystem. See docs/THREAT_MODEL.md.
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import sqlite3
import threading
from typing import Iterator

SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS basis(
 key TEXT PRIMARY KEY, kind TEXT NOT NULL, validity TEXT NOT NULL,
 description TEXT NOT NULL, changed_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS verifiers(
 version TEXT PRIMARY KEY, secret BLOB NOT NULL, statements TEXT NOT NULL,
 basis_key TEXT NOT NULL REFERENCES basis(key));
CREATE TABLE IF NOT EXISTS claims(
 key TEXT PRIMARY KEY, claim_id TEXT NOT NULL, revision INTEGER NOT NULL,
 data TEXT NOT NULL, evidence_ref TEXT UNIQUE,
 UNIQUE(claim_id, revision));
CREATE TABLE IF NOT EXISTS claim_validity(
 key TEXT PRIMARY KEY REFERENCES claims(key), own_status TEXT NOT NULL,
 effective_status TEXT NOT NULL, reason TEXT NOT NULL, changed_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS policies(version TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS policy_bindings(
 action TEXT NOT NULL, target TEXT NOT NULL, version TEXT NOT NULL REFERENCES policies(version),
 PRIMARY KEY(action,target));
CREATE TABLE IF NOT EXISTS acl(
 executor TEXT NOT NULL, action TEXT NOT NULL, target TEXT NOT NULL,
 PRIMARY KEY(executor,action,target));
CREATE TABLE IF NOT EXISTS permits(
 id TEXT PRIMARY KEY, data TEXT NOT NULL, status TEXT NOT NULL,
 reason TEXT NOT NULL, changed_at REAL NOT NULL,
 authority_owner TEXT NOT NULL, operation_id TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS permit_operation_index ON permits(authority_owner,operation_id);
CREATE TABLE IF NOT EXISTS edges(
 upstream TEXT NOT NULL, downstream TEXT NOT NULL,
 PRIMARY KEY(upstream,downstream));
CREATE INDEX IF NOT EXISTS downstream_index ON edges(downstream);
CREATE TABLE IF NOT EXISTS resources(
 target TEXT PRIMARY KEY, version INTEGER NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS operations(
 executor TEXT NOT NULL, operation_id TEXT NOT NULL, idempotency_key TEXT NOT NULL,
 fingerprint TEXT NOT NULL, request TEXT NOT NULL, receipt TEXT NOT NULL,
 acknowledged INTEGER NOT NULL, committed_at REAL NOT NULL,
 PRIMARY KEY(executor,idempotency_key), UNIQUE(executor,operation_id));
CREATE TABLE IF NOT EXISTS events(
 sequence INTEGER PRIMARY KEY AUTOINCREMENT, occurred_at REAL NOT NULL,
 kind TEXT NOT NULL, entity TEXT NOT NULL, data TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS immutable_permit_binding BEFORE UPDATE OF data,authority_owner,operation_id ON permits
 BEGIN SELECT RAISE(ABORT,'permit bindings are immutable'); END;
CREATE TRIGGER IF NOT EXISTS immutable_claim_update BEFORE UPDATE ON claims
 BEGIN SELECT RAISE(ABORT,'claim revisions are immutable'); END;
CREATE TRIGGER IF NOT EXISTS immutable_claim_delete BEFORE DELETE ON claims
 BEGIN SELECT RAISE(ABORT,'claim revisions are immutable'); END;
CREATE TRIGGER IF NOT EXISTS immutable_policy_update BEFORE UPDATE ON policies
 BEGIN SELECT RAISE(ABORT,'policy versions are immutable'); END;
CREATE TRIGGER IF NOT EXISTS immutable_policy_delete BEFORE DELETE ON policies
 BEGIN SELECT RAISE(ABORT,'policy versions are immutable'); END;
CREATE TRIGGER IF NOT EXISTS append_only_events_update BEFORE UPDATE ON events
 BEGIN SELECT RAISE(ABORT,'audit events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS append_only_events_delete BEFORE DELETE ON events
 BEGIN SELECT RAISE(ABORT,'audit events are append-only'); END;
"""


# Evidence storage, permit holds and dependency-resolution cache tables.
EVIDENCE_SCHEMA = """
CREATE TABLE IF NOT EXISTS permit_holds(
 permit_id TEXT NOT NULL REFERENCES permits(id), kind TEXT NOT NULL,
 hold_id TEXT NOT NULL, reason TEXT NOT NULL, created_at REAL NOT NULL,
 PRIMARY KEY(permit_id,kind,hold_id),
 CHECK(kind IN ('operator_hold','evidence_reassessment','policy_hold')));
CREATE TABLE IF NOT EXISTS evidence_records(
 evidence_ref TEXT PRIMARY KEY, claim_key TEXT UNIQUE NOT NULL REFERENCES claims(key),
 report_json TEXT NOT NULL, signature TEXT NOT NULL, algorithm TEXT NOT NULL,
 content_json TEXT, content_digest TEXT, procedure_version TEXT NOT NULL,
 content_bound INTEGER NOT NULL, recorded_at REAL NOT NULL);
CREATE TRIGGER IF NOT EXISTS evidence_records_immutable_update BEFORE UPDATE ON evidence_records
 BEGIN SELECT RAISE(ABORT,'evidence records are immutable'); END;
CREATE TRIGGER IF NOT EXISTS evidence_records_immutable_delete BEFORE DELETE ON evidence_records
 BEGIN SELECT RAISE(ABORT,'evidence records are immutable'); END;
CREATE TABLE IF NOT EXISTS counter_links(
 id TEXT PRIMARY KEY, target_key TEXT NOT NULL REFERENCES claims(key),
 counter_key TEXT NOT NULL REFERENCES claims(key), reason TEXT NOT NULL,
 registered_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS counter_target_index ON counter_links(target_key);
CREATE INDEX IF NOT EXISTS counter_source_index ON counter_links(counter_key);
CREATE TABLE IF NOT EXISTS counter_link_status(
 id TEXT PRIMARY KEY REFERENCES counter_links(id), active INTEGER NOT NULL,
 reason TEXT NOT NULL, changed_at REAL NOT NULL);
CREATE TRIGGER IF NOT EXISTS counter_links_immutable_update BEFORE UPDATE ON counter_links
 BEGIN SELECT RAISE(ABORT,'counter-evidence links are immutable'); END;
CREATE TRIGGER IF NOT EXISTS counter_links_immutable_delete BEFORE DELETE ON counter_links
 BEGIN SELECT RAISE(ABORT,'counter-evidence links are immutable'); END;
CREATE TABLE IF NOT EXISTS resolution_cache(
 key TEXT PRIMARY KEY, epoch INTEGER NOT NULL, state TEXT NOT NULL);
INSERT OR IGNORE INTO metadata VALUES('evidence_epoch','0');
CREATE TRIGGER IF NOT EXISTS epoch_basis_insert AFTER INSERT ON basis
 BEGIN UPDATE metadata SET value=CAST(value AS INTEGER)+1 WHERE key='evidence_epoch'; END;
CREATE TRIGGER IF NOT EXISTS epoch_basis_update AFTER UPDATE ON basis
 BEGIN UPDATE metadata SET value=CAST(value AS INTEGER)+1 WHERE key='evidence_epoch'; END;
CREATE TRIGGER IF NOT EXISTS epoch_claim_insert AFTER INSERT ON claims
 BEGIN UPDATE metadata SET value=CAST(value AS INTEGER)+1 WHERE key='evidence_epoch'; END;
CREATE TRIGGER IF NOT EXISTS epoch_claim_own_update AFTER UPDATE OF own_status ON claim_validity
 BEGIN UPDATE metadata SET value=CAST(value AS INTEGER)+1 WHERE key='evidence_epoch'; END;
CREATE TRIGGER IF NOT EXISTS epoch_counter_insert AFTER INSERT ON counter_link_status
 BEGIN UPDATE metadata SET value=CAST(value AS INTEGER)+1 WHERE key='evidence_epoch'; END;
CREATE TRIGGER IF NOT EXISTS epoch_counter_update AFTER UPDATE ON counter_link_status
 BEGIN UPDATE metadata SET value=CAST(value AS INTEGER)+1 WHERE key='evidence_epoch'; END;
"""


class Store:
    def __init__(self, path: str | Path = ":memory:") -> None:
        self.path = str(path)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False,
                                  timeout=10.0)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA busy_timeout=10000")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.db.executescript(EVIDENCE_SCHEMA)
        with self.transaction():
            # A missing schema marker must never release a suspended permit.
            # Preserve such suspensions as explicit operator holds.
            schema = self.db.execute("SELECT value FROM metadata WHERE key='schema_revision'").fetchone()
            if not schema:
                self.db.execute("""INSERT OR IGNORE INTO permit_holds
                    SELECT id,'operator_hold','operator',
                    'suspension requires explicit operator approval',changed_at
                    FROM permits WHERE status='suspended'""")
                self.db.execute("INSERT INTO metadata VALUES('schema_revision','2')")
            elif schema[0] != '2':
                raise ValueError("Unsupported database schema revision")

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield self.db
            except BaseException:
                self.db.rollback()
                raise
            else:
                self.db.commit()

    def close(self) -> None:
        with self.lock:
            self.db.close()
