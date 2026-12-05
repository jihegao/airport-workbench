"""Durable workspace data for the airport modeling assistant."""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from secrets import token_hex, token_urlsafe
from typing import Literal

from app.model import StrictModel
from app.simulation.airport import AirportExperiment, AirportModel, AirportResult, AirportScenario
from app.simulation.airport_batch import AirportBatchResult, AirportBatchSettings

AirportRole = Literal["model_development", "experiment_analysis"]


class AirportRun(StrictModel):
    id: str
    created_at: datetime
    scenario: AirportScenario
    result: AirportResult


class AirportBatchRecord(AirportBatchResult):
    id: str
    created_at: datetime


class AirportMessage(StrictModel):
    id: str
    role: Literal["user", "assistant"]
    text: str


class AirportConversation(StrictModel):
    id: str
    title: str
    updated_at: datetime
    archived_at: datetime | None


def _legacy_conversation_id(workspace_id: str, role: AirportRole) -> str:
    return f"airport_{workspace_id}_{role}"


def _conversation(row: sqlite3.Row) -> AirportConversation:
    return AirportConversation(
        id=row["id"], title=row["title"] or "新对话",
        updated_at=row["updated_at"], archived_at=row["archived_at"],
    )


def _digest(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def model_revision(model: AirportModel) -> str:
    return _digest(model.model_dump_json())


class ModelConflict(ValueError):
    """The model changed since the caller loaded it."""


class AirportStore:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = path
        self.locks: dict[str, asyncio.Lock] = {}
        self.conversation_locks: dict[tuple[str, AirportRole], asyncio.Lock] = {}
        with self._database() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS workspaces (
                    id TEXT PRIMARY KEY,
                    model TEXT NOT NULL,
                    experiment TEXT NOT NULL,
                    current_run_id TEXT
                );
                CREATE TABLE IF NOT EXISTS credentials (
                    digest TEXT PRIMARY KEY,
                    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
                    role TEXT NOT NULL,
                    UNIQUE(workspace_id, role)
                );
                CREATE TABLE IF NOT EXISTS runs (
                    sequence INTEGER PRIMARY KEY,
                    id TEXT NOT NULL UNIQUE,
                    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
                    record TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS runs_by_workspace ON runs(workspace_id, sequence);
                CREATE TABLE IF NOT EXISTS batches (
                    sequence INTEGER PRIMARY KEY,
                    id TEXT NOT NULL UNIQUE,
                    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
                    record TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS batches_by_workspace ON batches(workspace_id, sequence);
                CREATE TABLE IF NOT EXISTS batch_settings (
                    workspace_id TEXT PRIMARY KEY REFERENCES workspaces(id),
                    settings TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS batch_samples (
                    batch_id TEXT NOT NULL REFERENCES batches(id),
                    sample_index INTEGER NOT NULL CHECK (sample_index BETWEEN 1 AND 1000),
                    result TEXT NOT NULL,
                    PRIMARY KEY (batch_id, sample_index)
                );
                CREATE TABLE IF NOT EXISTS conversation (
                    sequence INTEGER PRIMARY KEY,
                    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
                    assistant_role TEXT NOT NULL,
                    id TEXT NOT NULL,
                    message_role TEXT NOT NULL,
                    text TEXT NOT NULL,
                    conversation_id TEXT,
                    UNIQUE(workspace_id, assistant_role, id)
                );
                CREATE TABLE IF NOT EXISTS assistant_conversations (
                    id TEXT PRIMARY KEY,
                    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
                    assistant_role TEXT NOT NULL,
                    title TEXT,
                    updated_at TEXT NOT NULL,
                    archived_at TEXT,
                    selected INTEGER NOT NULL DEFAULT 0
                );
                CREATE UNIQUE INDEX IF NOT EXISTS selected_conversation_by_assistant
                    ON assistant_conversations(workspace_id, assistant_role) WHERE selected = 1;
            """)
            self._migrate_conversations(db)

    @staticmethod
    def _migrate_conversations(db: sqlite3.Connection) -> None:
        db.execute("BEGIN IMMEDIATE")
        if "conversation_id" not in {column["name"] for column in db.execute("PRAGMA table_info(conversation)")}:
            db.execute("ALTER TABLE conversation ADD COLUMN conversation_id TEXT")
        db.execute("""
            INSERT INTO assistant_conversations (id, workspace_id, assistant_role, title, updated_at, selected)
            SELECT DISTINCT 'airport_' || message.workspace_id || '_' || message.assistant_role,
                   message.workspace_id, message.assistant_role, '原有对话', ?, NOT EXISTS (
                       SELECT 1 FROM assistant_conversations AS current
                       WHERE current.workspace_id = message.workspace_id
                       AND current.assistant_role = message.assistant_role AND current.selected = 1
                   )
            FROM conversation AS message WHERE message.conversation_id IS NULL
            ON CONFLICT(id) DO NOTHING
        """, (datetime.now(timezone.utc).isoformat(timespec="microseconds"),))
        db.execute("""
            UPDATE conversation SET conversation_id = 'airport_' || workspace_id || '_' || assistant_role
            WHERE conversation_id IS NULL
        """)
        db.execute("""
            CREATE INDEX IF NOT EXISTS messages_by_conversation
            ON conversation(conversation_id, sequence)
        """)

    def workspace_lock(self, workspace_id: str) -> asyncio.Lock:
        return self.locks.setdefault(workspace_id, asyncio.Lock())

    def assistant_lock(self, workspace_id: str, role: AirportRole) -> asyncio.Lock:
        return self.conversation_locks.setdefault((workspace_id, role), asyncio.Lock())

    @contextmanager
    def _database(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            yield db

    def create(self, model: AirportModel, experiment: AirportExperiment) -> dict[AirportRole, str]:
        workspace_id = token_urlsafe(18)
        tokens: dict[AirportRole, str] = {
            "model_development": token_urlsafe(32),
            "experiment_analysis": token_urlsafe(32),
        }
        with self._database() as db:
            db.execute(
                "INSERT INTO workspaces (id, model, experiment) VALUES (?, ?, ?)",
                (workspace_id, model.model_dump_json(), experiment.model_dump_json()),
            )
            db.executemany(
                "INSERT INTO credentials (digest, workspace_id, role) VALUES (?, ?, ?)",
                [(_digest(token), workspace_id, role) for role, token in tokens.items()],
            )
        return tokens

    def lookup(self, token: str) -> tuple[str, AirportRole] | None:
        with self._database() as db:
            row = db.execute(
                "SELECT workspace_id, role FROM credentials WHERE digest = ?", (_digest(token),),
            ).fetchone()
        return (row["workspace_id"], row["role"]) if row is not None else None

    def settings(self, workspace_id: str) -> tuple[AirportModel, AirportExperiment, str | None]:
        with self._database() as db:
            row = db.execute("SELECT * FROM workspaces WHERE id = ?", (workspace_id,)).fetchone()
        return (
            AirportModel.model_validate_json(row["model"]),
            AirportExperiment.model_validate_json(row["experiment"]),
            row["current_run_id"],
        )

    def save_model(self, workspace_id: str, model: AirportModel, revision: str | None = None) -> None:
        with self._database() as db:
            if revision is not None:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT model FROM workspaces WHERE id = ?", (workspace_id,)).fetchone()
                if model_revision(AirportModel.model_validate_json(row["model"])) != revision:
                    raise ModelConflict("模型已更新，请重新读取后再应用修改。")
            db.execute(
                "UPDATE workspaces SET model = ?, current_run_id = NULL WHERE id = ?",
                (model.model_dump_json(), workspace_id),
            )

    def experiment_settings(self, workspace_id: str) -> AirportBatchSettings:
        with self._database() as db:
            row = db.execute("SELECT settings FROM batch_settings WHERE workspace_id = ?", (workspace_id,)).fetchone()
            if row:
                return AirportBatchSettings.model_validate_json(row["settings"])
            latest = db.execute(
                "SELECT record FROM batches WHERE workspace_id = ? ORDER BY sequence DESC LIMIT 1",
                (workspace_id,),
            ).fetchone()
        return (
            AirportBatchRecord.model_validate_json(latest["record"]).settings
            if latest else AirportBatchSettings()
        )

    @staticmethod
    def _write_experiment_settings(db: sqlite3.Connection, workspace_id: str, settings: AirportBatchSettings) -> None:
        db.execute(
            """INSERT INTO batch_settings (workspace_id, settings) VALUES (?, ?)
               ON CONFLICT(workspace_id) DO UPDATE SET settings = excluded.settings""",
            (workspace_id, settings.model_dump_json()),
        )

    def save_experiment_settings(self, workspace_id: str, settings: AirportBatchSettings) -> None:
        with self._database() as db:
            self._write_experiment_settings(db, workspace_id, settings)

    def record_run(
        self, workspace_id: str, model: AirportModel, experiment: AirportExperiment,
        scenario: AirportScenario, result: AirportResult,
    ) -> AirportRun:
        run = AirportRun(
            id=token_urlsafe(16), created_at=datetime.now(timezone.utc), scenario=scenario, result=result,
        )
        with self._database() as db:
            db.execute(
                "INSERT INTO runs (id, workspace_id, record) VALUES (?, ?, ?)",
                (run.id, workspace_id, run.model_dump_json()),
            )
            db.execute("UPDATE workspaces SET experiment = ? WHERE id = ?", (experiment.model_dump_json(), workspace_id))
            self._mark_current_run(db, workspace_id, model, run.id)
        return run

    @staticmethod
    def _mark_current_run(db: sqlite3.Connection, workspace_id: str, model: AirportModel, run_id: str) -> None:
        saved = db.execute("SELECT model FROM workspaces WHERE id = ?", (workspace_id,)).fetchone()
        # Old snapshots may omit fields that now have schema defaults.
        if AirportModel.model_validate_json(saved["model"]) == model:
            db.execute("UPDATE workspaces SET current_run_id = ? WHERE id = ?", (run_id, workspace_id))

    def runs(self, workspace_id: str) -> list[AirportRun]:
        with self._database() as db:
            records = db.execute(
                "SELECT record FROM runs WHERE workspace_id = ? ORDER BY sequence", (workspace_id,),
            ).fetchall()
        return [AirportRun.model_validate_json(row["record"]) for row in records]

    def run(self, workspace_id: str, run_id: str) -> AirportRun | None:
        with self._database() as db:
            row = db.execute(
                "SELECT record FROM runs WHERE workspace_id = ? AND id = ?", (workspace_id, run_id),
            ).fetchone()
        return AirportRun.model_validate_json(row["record"]) if row else None

    def record_batch(
        self, workspace_id: str, model: AirportModel, batch: AirportBatchResult,
        traces: list[AirportResult],
    ) -> AirportBatchRecord:
        record = AirportBatchRecord(
            id=token_urlsafe(16), created_at=datetime.now(timezone.utc), **batch.model_dump(),
        )
        with self._database() as db:
            db.execute(
                "INSERT INTO batches (id, workspace_id, record) VALUES (?, ?, ?)",
                (record.id, workspace_id, record.model_dump_json()),
            )
            if record.settings.record_replay:
                db.executemany(
                    "INSERT INTO batch_samples (batch_id, sample_index, result) VALUES (?, ?, ?)",
                    (
                        (record.id, sample.index, trace.model_dump_json())
                        for sample, trace in zip(record.samples, traces, strict=True)
                    ),
                )
            self._mark_current_run(db, workspace_id, model, record.id)
            self._write_experiment_settings(db, workspace_id, record.settings)
        return record

    def batches(self, workspace_id: str) -> list[AirportBatchRecord]:
        with self._database() as db:
            rows = db.execute(
                "SELECT record FROM batches WHERE workspace_id = ? ORDER BY sequence", (workspace_id,),
            ).fetchall()
        return [AirportBatchRecord.model_validate_json(row["record"]) for row in rows]

    def batch(self, workspace_id: str, batch_id: str) -> AirportBatchRecord | None:
        with self._database() as db:
            row = db.execute(
                "SELECT record FROM batches WHERE workspace_id = ? AND id = ?",
                (workspace_id, batch_id),
            ).fetchone()
        return AirportBatchRecord.model_validate_json(row["record"]) if row else None

    def batch_sample(self, workspace_id: str, batch_id: str, sample_index: int) -> AirportResult | None:
        with self._database() as db:
            row = db.execute(
                """SELECT batch_samples.result FROM batch_samples
                   JOIN batches ON batches.id = batch_samples.batch_id
                   WHERE batches.workspace_id = ? AND batches.id = ? AND batch_samples.sample_index = ?""",
                (workspace_id, batch_id, sample_index),
            ).fetchone()
        return AirportResult.model_validate_json(row["result"]) if row else None

    def delete_history(self, workspace_id: str, run_id: str) -> bool:
        with self._database() as db:
            db.execute(
                """DELETE FROM batch_samples WHERE batch_id IN (
                       SELECT id FROM batches WHERE id = ? AND workspace_id = ?
                   )""",
                (run_id, workspace_id),
            )
            batch = db.execute("DELETE FROM batches WHERE id = ? AND workspace_id = ?", (run_id, workspace_id))
            run = db.execute("DELETE FROM runs WHERE id = ? AND workspace_id = ?", (run_id, workspace_id))
            if not (batch.rowcount or run.rowcount):
                return False
            db.execute(
                "UPDATE workspaces SET current_run_id = NULL WHERE id = ? AND current_run_id = ?",
                (workspace_id, run_id),
            )
        return True

    @staticmethod
    def _select_conversation(
        db: sqlite3.Connection, workspace_id: str, role: AirportRole, conversation_id: str,
    ) -> AirportConversation:
        scope = (workspace_id, role)
        db.execute(
            "UPDATE assistant_conversations SET selected = 0 WHERE workspace_id = ? AND assistant_role = ? AND selected = 1",
            scope,
        )
        row = db.execute("""
            UPDATE assistant_conversations SET selected = 1
            WHERE workspace_id = ? AND assistant_role = ? AND id = ?
            RETURNING id, title, updated_at, archived_at
        """, (*scope, conversation_id)).fetchone()
        if row is None:
            raise LookupError("当前助手没有这条会话。")
        return _conversation(row)

    @classmethod
    def _insert_conversation(
        cls, db: sqlite3.Connection, workspace_id: str, role: AirportRole, conversation_id: str,
    ) -> AirportConversation:
        db.execute("""
            INSERT INTO assistant_conversations (id, workspace_id, assistant_role, updated_at)
            VALUES (?, ?, ?, ?)
        """, (conversation_id, workspace_id, role, datetime.now(timezone.utc).isoformat(timespec="microseconds")))
        return cls._select_conversation(db, workspace_id, role, conversation_id)

    def current_conversation(self, workspace_id: str, role: AirportRole) -> AirportConversation:
        with self._database() as db:
            row = db.execute("""
                SELECT * FROM assistant_conversations
                WHERE workspace_id = ? AND assistant_role = ? AND selected = 1
            """, (workspace_id, role)).fetchone()
            if row is not None:
                return _conversation(row)
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT * FROM assistant_conversations
                WHERE workspace_id = ? AND assistant_role = ? AND selected = 1
            """, (workspace_id, role)).fetchone()
            return _conversation(row) if row is not None else self._insert_conversation(
                db, workspace_id, role, _legacy_conversation_id(workspace_id, role),
            )

    def list_conversations(self, workspace_id: str, role: AirportRole) -> list[AirportConversation]:
        with self._database() as db:
            rows = db.execute("""
                SELECT * FROM assistant_conversations WHERE workspace_id = ? AND assistant_role = ?
                ORDER BY archived_at IS NOT NULL, updated_at DESC, rowid DESC
            """, (workspace_id, role)).fetchall()
        return [_conversation(row) for row in rows]

    def has_conversation(self, workspace_id: str, role: AirportRole, conversation_id: str) -> bool:
        with self._database() as db:
            row = db.execute("""
                SELECT 1 FROM assistant_conversations WHERE workspace_id = ? AND assistant_role = ? AND id = ?
            """, (workspace_id, role, conversation_id)).fetchone()
        return row is not None

    def new_conversation(self, workspace_id: str, role: AirportRole) -> AirportConversation:
        with self._database() as db:
            return self._insert_conversation(db, workspace_id, role, f"airport_{token_hex(18)}")

    def select_conversation(
        self, workspace_id: str, role: AirportRole, conversation_id: str,
    ) -> AirportConversation:
        with self._database() as db:
            return self._select_conversation(db, workspace_id, role, conversation_id)

    def archive_conversation(
        self, workspace_id: str, role: AirportRole, conversation_id: str,
    ) -> AirportConversation:
        with self._database() as db:
            changed = db.execute("""
                UPDATE assistant_conversations SET archived_at = ?, selected = 0
                WHERE workspace_id = ? AND assistant_role = ? AND id = ? AND selected = 1 AND archived_at IS NULL
            """, (datetime.now(timezone.utc).isoformat(), workspace_id, role, conversation_id))
            if not changed.rowcount:
                raise LookupError("只能归档当前未归档的会话。")
            next_conversation = db.execute("""
                SELECT id FROM assistant_conversations
                WHERE workspace_id = ? AND assistant_role = ? AND archived_at IS NULL
                ORDER BY updated_at DESC, rowid DESC LIMIT 1
            """, (workspace_id, role)).fetchone()
            if next_conversation is not None:
                return self._select_conversation(db, workspace_id, role, next_conversation["id"])
            return self._insert_conversation(db, workspace_id, role, f"airport_{token_hex(18)}")

    def messages(self, workspace_id: str, role: AirportRole, conversation_id: str) -> list[AirportMessage]:
        with self._database() as db:
            rows = db.execute("""
                SELECT id, message_role AS role, text FROM conversation
                WHERE workspace_id = ? AND assistant_role = ? AND conversation_id = ? ORDER BY sequence
            """, (workspace_id, role, conversation_id)).fetchall()
        return [AirportMessage.model_validate(dict(row)) for row in rows]

    def append_message(
        self, workspace_id: str, role: AirportRole, conversation_id: str, message: AirportMessage,
    ) -> None:
        with self._database() as db:
            title = " ".join(message.text.split())[:48] if message.role == "user" else None
            db.execute("""
                UPDATE assistant_conversations SET updated_at = ?, title = COALESCE(title, ?)
                WHERE workspace_id = ? AND assistant_role = ? AND id = ?
            """, (datetime.now(timezone.utc).isoformat(timespec="microseconds"), title or None, workspace_id, role, conversation_id))
            db.execute("""
                INSERT INTO conversation (workspace_id, assistant_role, conversation_id, id, message_role, text)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (workspace_id, role, conversation_id, message.id, message.role, message.text))
