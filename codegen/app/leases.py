"""Database-backed worker ownership and atomic admission for background work.

The runner (pipeline runs) and the code generation service (generation jobs)
use it so that several replicas sharing one database agree on which worker owns
a job and on the per-workspace and global limits. Lease times are wall-clock
seconds (``time.time()``), so the clocks of all hosts must agree.

Source file. The copies in runner/app/leases.py and codegen/app/leases.py are
written by scripts/sync_shared.py; edit this file and run the script.
"""
import threading
import time
import uuid
from contextlib import contextmanager

from sqlalchemy import text


class WorkerLeases:
    """Leases of one job kind in the shared ``worker_leases`` table.

    A lease is named ``<kind>:<workspace_id>:<run_id>`` and expires ``ttl``
    seconds after it was claimed or last renewed. Each instance has a random
    owner id, so leases are owned by a process, not by a host. The owner must
    renew a lease well before ``ttl`` runs out; a lease that has expired can be
    claimed by any other worker.
    """

    def __init__(self, engine, kind: str, ttl: int = 60):
        self.engine, self.kind, self.ttl = engine, kind, ttl
        self.owner = uuid.uuid4().hex
        self.lock = threading.RLock()
        with engine.begin() as connection:
            connection.execute(text("""CREATE TABLE IF NOT EXISTS worker_leases (
                name TEXT PRIMARY KEY, kind TEXT NOT NULL, workspace_id TEXT NOT NULL,
                owner TEXT NOT NULL, expires_at DOUBLE PRECISION NOT NULL
            )"""))

    @contextmanager
    def transaction(self):
        """Open a write transaction that admits one claim at a time.

        The thread lock serializes claims in this process. Across processes,
        PostgreSQL takes a transaction-scoped advisory lock and SQLite takes its
        write lock, so that the count of active leases and the insert in
        ``claim`` cannot interleave with another claim.
        """
        with self.lock, self.engine.begin() as connection:
            if self.engine.dialect.name == 'postgresql':
                connection.execute(text("SELECT pg_advisory_xact_lock(1749926001)"))
            else:
                connection.execute(text("BEGIN IMMEDIATE"))
            yield connection

    def claim(self, run_id: str, workspace_id: str, limit: int = 100000, global_limit: int = 100000) -> bool:
        """Take the lease for a job if it is free and the limits allow it.

        ``limit`` is the largest number of unexpired leases of this kind in the
        workspace, ``global_limit`` the largest number over all workspaces.
        Returns True when this instance now holds the lease, including when it
        held it already; False when another owner holds an unexpired lease or a
        limit is reached. An expired lease of another owner is taken over.
        """
        now = time.time()
        name = f'{self.kind}:{workspace_id}:{run_id}'
        with self.transaction() as connection:
            existing = connection.execute(text('SELECT owner, expires_at FROM worker_leases WHERE name=:name'), {'name': name}).first()
            if existing and existing[1] > now:
                return existing[0] == self.owner
            active = connection.execute(text('SELECT workspace_id FROM worker_leases WHERE kind=:kind AND expires_at>:now'), {'kind': self.kind, 'now': now}).fetchall()
            if len(active) >= global_limit or sum(row[0] == workspace_id for row in active) >= limit:
                return False
            connection.execute(text('''INSERT INTO worker_leases (name,kind,workspace_id,owner,expires_at)
                VALUES (:name,:kind,:workspace,:owner,:expiry)
                ON CONFLICT(name) DO UPDATE SET owner=excluded.owner, expires_at=excluded.expires_at'''),
                {'name': name, 'kind': self.kind, 'workspace': workspace_id, 'owner': self.owner, 'expiry': now + self.ttl})
            return True

    def renew(self, run_id: str, workspace_id: str) -> bool:
        """Extend this instance's lease by ``ttl`` seconds.

        Returns False when the lease has expired or belongs to another owner;
        the caller must then stop working on the job, because another worker
        may have claimed it.
        """
        with self.engine.begin() as connection:
            result = connection.execute(text('UPDATE worker_leases SET expires_at=:expiry WHERE name=:name AND owner=:owner AND expires_at>:now'),
                {'expiry': time.time() + self.ttl, 'now': time.time(), 'name': f'{self.kind}:{workspace_id}:{run_id}', 'owner': self.owner})
            return result.rowcount == 1

    def release(self, run_id: str, workspace_id: str) -> None:
        """Delete the lease if this instance owns it; otherwise do nothing."""
        with self.engine.begin() as connection:
            connection.execute(text('DELETE FROM worker_leases WHERE name=:name AND owner=:owner'),
                {'name': f'{self.kind}:{workspace_id}:{run_id}', 'owner': self.owner})

    def active(self, run_id: str, workspace_id: str) -> bool:
        """Return True when any owner holds an unexpired lease for the job."""
        with self.engine.connect() as connection:
            return connection.execute(text('SELECT 1 FROM worker_leases WHERE name=:name AND expires_at>:now'),
                {'name': f'{self.kind}:{workspace_id}:{run_id}', 'now': time.time()}).first() is not None


@contextmanager
def durable_write(engine):
    """Serialize deletion tombstones and callbacks across database clients.

    The job stores of the runner and of the code generation service write job
    records and deletion markers inside this transaction, so that a worker
    cannot save a job again after "clear" has deleted it. It uses a different
    advisory lock from ``WorkerLeases.transaction``.
    """
    with engine.begin() as connection:
        if engine.dialect.name == 'postgresql':
            connection.execute(text('SELECT pg_advisory_xact_lock(1749926002)'))
        else:
            connection.execute(text('BEGIN IMMEDIATE'))
        yield connection
