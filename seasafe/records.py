"""Append-only JSONL event records with a rebuildable SQLite index."""

from __future__ import annotations

from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from enum import Enum
import json
import os
from pathlib import Path
import sqlite3
import threading
from typing import Any, Mapping
from uuid import uuid4


class EventLogCorruptionError(ValueError):
    """Raised when the source JSONL log contains an incomplete or invalid row."""


def _json_value(value: Any) -> Any:
    """Convert supported Python values into strict JSON-compatible values."""
    if hasattr(value, "to_dict") and callable(value.to_dict):
        return _json_value(value.to_dict())
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Path):
        return value.as_posix()
    if is_dataclass(value) and not isinstance(value, type):
        return _json_value(asdict(value))
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise TypeError(f"unsupported event value: {type(value).__name__}")


class EventStore:
    """Persist each event to JSONL first, then index it in SQLite.

    The JSONL file is the source of truth. SQLite can be rebuilt at any time
    with :meth:`rebuild_index`; one EventStore instance should own a root while
    a run is active.
    """

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.events_path = self.root / "events.jsonl"
        self.index_path = self.root / "index.sqlite3"
        self.events_path.touch(exist_ok=True)
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(
            self.index_path,
            timeout=30,
            check_same_thread=False,
        )
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute("PRAGMA synchronous=FULL")
        try:
            self._create_schema()
            self.rebuild_index()
        except BaseException:
            self._connection.close()
            raise

    def _create_schema(self) -> None:
        with self._connection:
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id TEXT NOT NULL UNIQUE,
                    run_id TEXT NOT NULL,
                    pair_id TEXT,
                    event_type TEXT NOT NULL,
                    timestamp_utc TEXT NOT NULL,
                    event_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_events_run_sequence
                    ON events(run_id, sequence);
                CREATE INDEX IF NOT EXISTS idx_events_pair_sequence
                    ON events(pair_id, sequence);
                CREATE INDEX IF NOT EXISTS idx_events_type_sequence
                    ON events(event_type, sequence);
                """
            )

    def append(
        self,
        run_id: str,
        event_type: str,
        data: Any,
        *,
        pair_id: str | None = None,
    ) -> dict[str, Any]:
        """Append one durable event and update the local SQLite index."""
        if not run_id or not run_id.strip():
            raise ValueError("run_id must be a non-empty string")
        if not event_type or not event_type.strip():
            raise ValueError("event_type must be a non-empty string")

        event = {
            "event_id": uuid4().hex,
            "timestamp_utc": datetime.now(timezone.utc)
            .isoformat(timespec="microseconds")
            .replace("+00:00", "Z"),
            "run_id": run_id,
            "pair_id": pair_id,
            "event_type": event_type,
            "data": _json_value(data),
        }
        encoded = json.dumps(
            event,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )

        with self._lock:
            with self.events_path.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(encoded)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())

            with self._connection:
                self._insert_event(event, encoded)
        return event

    def _insert_event(self, event: Mapping[str, Any], encoded: str) -> None:
        self._connection.execute(
            """
            INSERT INTO events (
                event_id, run_id, pair_id, event_type, timestamp_utc, event_json
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                event["event_id"],
                event["run_id"],
                event.get("pair_id"),
                event["event_type"],
                event["timestamp_utc"],
                encoded,
            ),
        )

    def rebuild_index(self) -> int:
        """Recreate the SQLite index from every complete JSONL line.

        A partial trailing line is preserved and reported as corruption rather
        than silently dropped, so an interrupted write remains inspectable.
        """
        with self._lock:
            try:
                with self._connection:
                    self._connection.execute("DELETE FROM events")
                    with self.events_path.open("r", encoding="utf-8") as stream:
                        for line_number, line in enumerate(stream, start=1):
                            if not line.endswith("\n"):
                                raise EventLogCorruptionError(
                                    f"incomplete JSONL record at line {line_number}"
                                )
                            try:
                                event = json.loads(line)
                                self._validate_event(event, line_number)
                            except (json.JSONDecodeError, TypeError, KeyError) as exc:
                                raise EventLogCorruptionError(
                                    f"invalid JSONL record at line {line_number}: {exc}"
                                ) from exc
                            self._insert_event(event, line.strip())
                    count = self._connection.execute(
                        "SELECT COUNT(*) FROM events"
                    ).fetchone()[0]
            except sqlite3.IntegrityError as exc:
                raise EventLogCorruptionError(
                    f"duplicate or invalid event identity in {self.events_path}: {exc}"
                ) from exc
        return int(count)

    @staticmethod
    def _validate_event(event: Any, line_number: int) -> None:
        required = {
            "event_id",
            "timestamp_utc",
            "run_id",
            "pair_id",
            "event_type",
            "data",
        }
        if not isinstance(event, dict) or not required.issubset(event):
            missing = required.difference(event if isinstance(event, dict) else ())
            raise TypeError(f"missing event fields {sorted(missing)}")
        for field in ("event_id", "run_id", "event_type", "timestamp_utc"):
            if not isinstance(event[field], str) or not event[field]:
                raise TypeError(f"{field} must be a non-empty string")
        if event["pair_id"] is not None and not isinstance(event["pair_id"], str):
            raise TypeError("pair_id must be a string or null")
        try:
            json.dumps(event["data"], allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise TypeError("data is not strict JSON") from exc

    def events_for_run(self, run_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT event_json FROM events WHERE run_id = ? ORDER BY sequence",
                (run_id,),
            ).fetchall()
        return [json.loads(row["event_json"]) for row in rows]

    def events_for_pair(self, pair_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT event_json FROM events WHERE pair_id = ? ORDER BY sequence",
                (pair_id,),
            ).fetchall()
        return [json.loads(row["event_json"]) for row in rows]

    def contains_run(self, run_id: str) -> bool:
        with self._lock:
            row = self._connection.execute(
                "SELECT 1 FROM events WHERE run_id = ? LIMIT 1", (run_id,)
            ).fetchone()
        return row is not None

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def __enter__(self) -> "EventStore":
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()


__all__ = ["EventLogCorruptionError", "EventStore"]
