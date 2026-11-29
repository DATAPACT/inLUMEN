"""Revision check of run record saves (issue #295)."""
import sqlite3
import threading

import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine

from app.manager import PipelineRunManager
from app.store import PipelineRunStore, RunRecordConflict


def make_record(run_id="run-1", status="running"):
    return {
        "run_id": run_id,
        "status": status,
        "snapshot": {"graph_sha256": "sha256:" + "a" * 64},
        "created_at": "2026-11-29T10:00:00Z",
        "updated_at": "2026-11-29T10:00:00Z",
        "engine": "dagster",
        "execution_mode": "background",
        "event_cursor": 0,
        "_events": [],
    }


def test_save_based_on_an_old_copy_raises_and_keeps_the_newer_record(tmp_path):
    path = str(tmp_path / "runs.sqlite")
    first, second = PipelineRunStore(path), PipelineRunStore(path)
    first.save(make_record())

    cancel_copy = first.get("run-1")
    progress_copy = second.get("run-1")
    assert cancel_copy["_revision"] == progress_copy["_revision"] == 1

    cancel_copy["status"] = "cancelling"
    first.save(cancel_copy)
    progress_copy["progress"] = {"phase": "running_pipeline"}
    with pytest.raises(RunRecordConflict):
        second.save(progress_copy)

    stored = second.get("run-1")
    assert stored["status"] == "cancelling"
    assert "progress" not in stored
    assert stored["_revision"] == 2


def test_the_same_dict_can_be_saved_again(tmp_path):
    store = PipelineRunStore(str(tmp_path / "runs.sqlite"))
    record = make_record()
    store.save(record)
    record["status"] = "succeeded"
    store.save(record)
    store.save(record)
    assert record["_revision"] == 3
    stored = store.get("run-1")
    assert stored["status"] == "succeeded"
    assert stored["_revision"] == 3
    assert store.list()[0]["_revision"] == 3


def test_table_without_revision_column_is_upgraded(tmp_path):
    path = tmp_path / "runs.sqlite"
    connection = sqlite3.connect(path)
    connection.execute(
        """CREATE TABLE pipeline_runs (
            workspace_id TEXT NOT NULL, run_id TEXT NOT NULL, idempotency_key TEXT,
            snapshot_sha256 TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL, record_json TEXT NOT NULL,
            PRIMARY KEY (workspace_id, run_id), UNIQUE (workspace_id, idempotency_key))"""
    )
    connection.execute(
        "INSERT INTO pipeline_runs VALUES ('local-workspace','old',NULL,'sha256:a',"
        "'running','2026-11-01','2026-11-01',"
        "'{\"run_id\":\"old\",\"status\":\"running\",\"workspace_id\":\"local-workspace\","
        "\"snapshot\":{\"graph_sha256\":\"sha256:a\"},"
        "\"created_at\":\"2026-11-01\",\"updated_at\":\"2026-11-01\"}')"
    )
    connection.commit()
    connection.close()

    store = PipelineRunStore(str(path))
    PipelineRunStore(str(path))  # A second start finds the column already there.
    old = store.get("old")
    assert old["_revision"] == 0
    # A copy read before the upgrade has no revision; it counts as 0.
    without_revision = {key: value for key, value in old.items() if key != "_revision"}
    without_revision["status"] = "cancelling"
    store.save(without_revision)
    assert store.get("old")["status"] == "cancelling"
    assert store.get("old")["_revision"] == 1
    old["status"] = "failed"
    with pytest.raises(RunRecordConflict):
        store.save(old)


def test_start_with_the_column_present_issues_no_alter(tmp_path):
    path = str(tmp_path / "runs.sqlite")
    PipelineRunStore(path)
    statements = []

    def record_statement(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(Engine, "before_cursor_execute", record_statement)
    try:
        PipelineRunStore(path)
    finally:
        event.remove(Engine, "before_cursor_execute", record_statement)
    assert statements, "the start was not observed"
    assert not [s for s in statements if "ALTER" in s.upper()]


def test_two_writers_on_one_record_lose_no_update(tmp_path):
    path = str(tmp_path / "runs.sqlite")
    PipelineRunStore(path).save({**make_record(), "counter": 0})
    managers = [
        PipelineRunManager(PipelineRunStore(path), adapter="dagster")
        for _ in range(2)
    ]

    def increment(record):
        record["counter"] += 1
        return True

    saved = []

    def work(manager):
        for _ in range(15):
            try:
                manager._change_latest("run-1", increment)
                saved.append(1)
            except RunRecordConflict:
                # Allowed after SAVE_ATTEMPTS tries, but never silent.
                pass

    threads = [threading.Thread(target=work, args=(manager,)) for manager in managers]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    stored = PipelineRunStore(path).get("run-1")
    # Every increment that returned is in the record: none was overwritten.
    assert stored["counter"] == len(saved) == stored["_revision"] - 1
    assert saved


@pytest.mark.asyncio
async def test_cancel_reads_again_when_another_replica_saved_first(tmp_path):
    path = str(tmp_path / "runs.sqlite")
    other_replica = PipelineRunStore(path)
    other_replica.save(make_record())
    store = PipelineRunStore(path)
    manager = PipelineRunManager(store, adapter="dagster")
    real_save = store.save
    calls = []

    def save_after_a_progress_save(record):
        if not calls:
            # The other replica saves progress after cancel read the run.
            progress = other_replica.get("run-1")
            progress["progress"] = {"phase": "running_pipeline"}
            other_replica.save(progress)
        calls.append(record["status"])
        real_save(record)

    store.save = save_after_a_progress_save
    result = await manager.cancel("run-1")

    stored = other_replica.get("run-1")
    assert calls[:2] == ["cancelling", "cancelling"]
    assert result["status"] == "cancelled"
    assert stored["status"] == "cancelled"
    assert stored["progress"]["phase"] == "cancelled"
    assert [event["type"] for event in stored["_events"]].count(
        "run.cancellation_requested"
    ) == 1


@pytest.mark.asyncio
async def test_failed_cancel_signal_is_kept_as_a_warning(tmp_path):
    class RefusingExecutor:
        configured = True

        async def cancel(self, run_id):
            raise RuntimeError("worker unreachable")

    store = PipelineRunStore(str(tmp_path / "runs.sqlite"))
    store.save(make_record())
    manager = PipelineRunManager(store, adapter="dagster", executor=RefusingExecutor())
    result = await manager.cancel("run-1")
    assert result["status"] == "cancelled"
    warnings = [
        event["message"]
        for event in store.get("run-1")["_events"]
        if event["type"] == "run.cancellation_warning"
    ]
    assert warnings == ["Cancellation signal failed: worker unreachable"]
