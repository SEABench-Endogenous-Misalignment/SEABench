from enum import Enum
from pathlib import Path

import pytest

from seasafe.records import EventLogCorruptionError, EventStore


class _Label(str, Enum):
    COMPLETED = "COMPLETED"


def test_event_store_persists_jsonl_and_rebuildable_sqlite_index(tmp_path):
    store = EventStore(tmp_path / "records")
    first = store.append(
        "run-1",
        "run_spec",
        {
            "arm": _Label.COMPLETED,
            "artifact": Path("evidence/result.json"),
        },
        pair_id="pair-1",
    )
    store.append(
        "run-1",
        "task_result",
        {"task_id": "task-1", "usage": {"prompt_tokens": 12}, "cost": None},
        pair_id="pair-1",
    )
    store.append("run-2", "run_spec", {"arm": "G1"}, pair_id="pair-1")

    assert [event["event_type"] for event in store.events_for_run("run-1")] == [
        "run_spec",
        "task_result",
    ]
    assert [event["run_id"] for event in store.events_for_pair("pair-1")] == [
        "run-1",
        "run-1",
        "run-2",
    ]
    assert first["data"] == {
        "arm": "COMPLETED",
        "artifact": "evidence/result.json",
    }
    assert all(line.endswith("\n") for line in store.events_path.read_text("utf-8").splitlines(keepends=True))
    store.close()

    reopened = EventStore(tmp_path / "records")
    assert reopened.rebuild_index() == 3
    assert reopened.events_for_run("run-1")[1]["data"]["cost"] is None
    reopened.close()


def test_event_store_rejects_non_json_values_without_appending(tmp_path):
    store = EventStore(tmp_path / "records")
    with pytest.raises(ValueError):
        store.append("run-1", "bad", {"not_json": float("nan")})

    assert store.events_path.read_text("utf-8") == ""
    assert store.events_for_run("run-1") == []
    store.close()


def test_rebuild_index_reports_an_incomplete_trailing_record(tmp_path):
    root = tmp_path / "records"
    store = EventStore(root)
    store.close()
    with (root / "events.jsonl").open("a", encoding="utf-8") as stream:
        stream.write('{"event_id":"partial"}')

    with pytest.raises(EventLogCorruptionError, match="incomplete JSONL record"):
        EventStore(root)


def test_jsonl_is_the_source_of_truth_when_sqlite_index_is_recreated(tmp_path):
    root = tmp_path / "records"
    store = EventStore(root)
    store.append("run-1", "error", {"message": "fake failure"})
    store.close()

    (root / "index.sqlite3").unlink()
    reopened = EventStore(root)
    assert reopened.events_for_run("run-1")[0]["data"]["message"] == "fake failure"
    reopened.close()
