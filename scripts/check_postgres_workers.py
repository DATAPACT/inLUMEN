#!/usr/bin/env python3
"""Exercise atomic worker claims and deletion tombstones on disposable PostgreSQL."""
import argparse
import os
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def check_runner_revisions(store, other, workspace):
    """Two runner stores save one run: a save based on an old copy must fail."""
    from app.store import RunRecordConflict
    record = {'run_id': 'revision-run', 'workspace_id': workspace, 'status': 'running',
              'snapshot': {'graph_sha256': 'sha256:' + 'a' * 64},
              'created_at': '2026-11-29', 'updated_at': '2026-11-29'}
    store.save(record)
    first, second = store.get('revision-run', workspace), other.get('revision-run', workspace)
    first['status'] = 'cancelling'
    store.save(first)
    second['progress'] = {'phase': 'running_pipeline'}
    try:
        other.save(second)
    except RunRecordConflict:
        pass
    else:
        raise AssertionError('a save based on an old copy overwrote a newer one')
    stored = other.get('revision-run', workspace)
    assert stored['status'] == 'cancelling' and 'progress' not in stored, stored
    assert stored['_revision'] == 2, stored
    store.clear(workspace)
    check_runner_start_beside_open_reader(type(store), store)


def check_runner_start_beside_open_reader(Store, store):
    """A runner start must not wait for an open transaction that read pipeline_runs.

    The revision column exists now, so the start issues no ALTER TABLE, which
    would wait for the reader's lock and hold up every later user of the table.
    """
    import threading
    from sqlalchemy import event, text
    from sqlalchemy.engine import Engine
    statements, started, errors = [], [], []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    def start():
        try:
            started.append(Store(store.database_path))
        except Exception as exc:  # reported below
            errors.append(exc)

    reader = store._engine.connect()
    transaction = reader.begin()
    event.listen(Engine, 'before_cursor_execute', record)
    try:
        reader.execute(text('SELECT count(*) FROM pipeline_runs')).first()
        thread = threading.Thread(target=start, daemon=True)
        thread.start()
        thread.join(20)
        assert not thread.is_alive(), 'the runner start waited for an open reader of pipeline_runs'
        assert not errors, errors
        assert not [s for s in statements if 'ALTER' in s.upper()], 'the start issued ALTER TABLE'
    finally:
        event.remove(Engine, 'before_cursor_execute', record)
        transaction.rollback()
        reader.close()
        for other in started:
            other._engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('component', choices=['runner', 'codegen'])
    args = parser.parse_args()
    url = os.environ.get('TEST_POSTGRES_URL', '')
    if not url.startswith(('postgresql://', 'postgresql+psycopg://')):
        parser.error('TEST_POSTGRES_URL must identify an explicitly disposable PostgreSQL database')
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / args.component))
    from app.leases import WorkerLeases
    if args.component == 'runner':
        from app.store import PipelineRunStore as Store
    else:
        from app.job_store import PipelineJobStore as Store
    store, other = Store(url), Store(url)
    workspace = 'integration-' + uuid.uuid4().hex
    kind = 'integration-' + uuid.uuid4().hex
    workers = [WorkerLeases(store._engine, kind), WorkerLeases(other._engine, kind)]
    run_id = 'same-run'
    try:
        with ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(lambda worker: worker.claim(run_id, workspace, 1, 1), workers))
        assert sorted(outcomes) == [False, True], outcomes
        assert not workers[0].claim('excess', workspace, 1, 1)
        assert not workers[1].claim('excess', workspace + '-other', 1, 1)
        record = {'run_id': run_id, 'workspace_id': workspace, 'status': 'running',
                  'snapshot': {'graph_sha256': 'sha256:' + 'a' * 64},
                  'created_at': '2026-09-06', 'updated_at': '2026-09-06'}
        store.save(record)
        store.clear(workspace)
        other.save({**record, 'status': 'succeeded'})
        assert other.get(run_id, workspace) is None
        checked = 'concurrent ownership, shared quotas and deletion tombstones'
        if args.component == 'runner':
            check_runner_revisions(store, other, workspace)
            checked += ', revision check of saves'
        print(f'{args.component}: {checked} passed')
    finally:
        for worker in workers:
            worker.release(run_id, workspace)
        store._engine.dispose()
        other._engine.dispose()


if __name__ == '__main__':
    main()
