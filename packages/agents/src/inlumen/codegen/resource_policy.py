"""CPU and memory profiles for pipeline execution, and admission of runs to a host.

The module chooses a resource profile for a generated pipeline bundle, computes how
much of the Docker host may be given to pipeline runs, and queues runs until their
allocation fits (``RESOURCE_ADMISSION``, one instance per process). The codegen
service uses it in ``codegen/app/deployment_validation.py`` and ``codegen/app/main.py``;
``sandbox.py`` uses the ``standard`` profile for the node sandbox.

Settings read from the environment (each must be a positive integer, otherwise
``ValueError`` is raised when it is read): ``CODEGEN_EXECUTION_CPU_BUDGET``,
``CODEGEN_EXECUTION_MEMORY_GIB``, ``CODEGEN_ML_CPU_THREADS`` and
``CODEGEN_EXECUTION_MAX_ACTIVE_RUNS``.
"""

from __future__ import annotations

import json
import math
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

GIB = 1024**3
MIB = 1024**2


@dataclass(frozen=True)
class ResourceProfile:
    """A named CPU and memory request for one pipeline run (``cpu`` in cores)."""

    name: str
    cpu: int
    memory_bytes: int
    description: str


RESOURCE_PROFILES = {
    "lightweight": ResourceProfile(
        name="lightweight",
        cpu=1,
        memory_bytes=1 * GIB,
        description="Lightweight Python pipeline",
    ),
    "standard": ResourceProfile(
        name="standard",
        cpu=2,
        memory_bytes=2 * GIB,
        description="Standard data-processing pipeline",
    ),
    "ml_cpu": ResourceProfile(
        name="ml_cpu",
        cpu=4,
        memory_bytes=4 * GIB,
        description="CPU model inference pipeline",
    ),
}

_ML_RESOURCE_CLASSES = {"gpu_preferred", "heavy_cpu_or_gpu"}
_STANDARD_RESOURCE_CLASSES = {"lightweight_cpu"}
_ML_REQUIREMENT_MARKERS = (
    "torch",
    "tensorflow",
    "transformers",
    "faster-whisper",
    "ctranslate2",
    "onnxruntime",
)
_STANDARD_REQUIREMENT_MARKERS = (
    "numpy",
    "pandas",
    "polars",
    "pyarrow",
    "scikit-learn",
    "scipy",
)


def _positive_setting(name: str, default: int) -> int:
    value = os.environ.get(name, str(default))
    try:
        parsed = int(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be a positive integer") from exc
    if parsed <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return parsed


def _requirements_text(project_root: Path) -> str:
    path = project_root / "requirements.txt"
    return path.read_text(encoding="utf-8").lower() if path.is_file() else ""


def _model_requirements(project_root: Path) -> list[dict[str, Any]]:
    path = project_root / "model-requirements.json"
    if not path.is_file():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(payload, dict):
        return []
    return [item for item in payload.get("models") or [] if isinstance(item, dict)]


def select_resource_profile(project_root: Path) -> tuple[ResourceProfile, str]:
    """Select a platform-owned profile from reviewed bundle metadata.

    Returns the profile and a short reason. Rules, in order:
    ``model-requirements.json`` lists models and one of them has a GPU or heavy
    ``resource_class``, or no class, gives ``ml_cpu``; a ``lightweight_cpu`` model gives
    ``standard``; otherwise ``requirements.txt`` is searched (substring, lower case) for
    model frameworks such as ``torch`` (``ml_cpu``), then for data libraries such as
    ``pandas`` (``standard``); otherwise ``lightweight``. Missing or unreadable files
    count as empty.
    """
    models = _model_requirements(project_root)
    resource_classes = {
        str(model.get("resource_class") or "").strip().lower()
        for model in models
    }
    if models and (
        resource_classes & _ML_RESOURCE_CLASSES
        or not resource_classes
        or "" in resource_classes
    ):
        return RESOURCE_PROFILES["ml_cpu"], "reviewed local model requirements"
    if resource_classes & _STANDARD_RESOURCE_CLASSES:
        return RESOURCE_PROFILES["standard"], "lightweight local model requirements"

    requirements = _requirements_text(project_root)
    if any(marker in requirements for marker in _ML_REQUIREMENT_MARKERS):
        return RESOURCE_PROFILES["ml_cpu"], "CPU model framework dependencies"
    if any(marker in requirements for marker in _STANDARD_REQUIREMENT_MARKERS):
        return RESOURCE_PROFILES["standard"], "data-processing dependencies"
    return RESOURCE_PROFILES["lightweight"], "lightweight runtime dependencies"


def host_allocatable_resources(docker_info: dict[str, Any]) -> dict[str, int]:
    """Compute the CPU and memory that pipeline runs may use on this Docker host.

    ``docker_info`` is the result of Docker's ``info()`` (``NCPU``, ``MemTotal`` in
    bytes). A share of the host is held back: the larger of 2 cores and 20 % of the
    cores (rounded up), and the larger of 2 GiB and 30 % of the memory, but always
    leaving at least 1 core and 512 MiB to runs. The remainder is further capped by ``CODEGEN_EXECUTION_CPU_BUDGET``
    and ``CODEGEN_EXECUTION_MEMORY_GIB`` when they are set. The result holds the host
    totals, the reserved amounts and ``allocatable_cpu`` / ``allocatable_memory_bytes``.
    """
    total_cpu = max(int(docker_info.get("NCPU") or 1), 1)
    total_memory = max(int(docker_info.get("MemTotal") or GIB), 512 * MIB)
    reserved_cpu = min(
        max(total_cpu - 1, 0),
        max(2, math.ceil(total_cpu * 0.20)),
    )
    reserved_memory = min(
        max(total_memory - 512 * MIB, 0),
        max(2 * GIB, math.ceil(total_memory * 0.30)),
    )
    automatic_cpu = max(total_cpu - reserved_cpu, 1)
    automatic_memory = max(total_memory - reserved_memory, 512 * MIB)
    cpu_budget = min(
        automatic_cpu,
        _positive_setting("CODEGEN_EXECUTION_CPU_BUDGET", automatic_cpu),
    )
    memory_budget = min(
        automatic_memory,
        _positive_setting("CODEGEN_EXECUTION_MEMORY_GIB", max(1, total_memory // GIB)) * GIB,
    )
    return {
        "host_cpu": total_cpu,
        "host_memory_bytes": total_memory,
        "reserved_cpu": reserved_cpu,
        "reserved_memory_bytes": reserved_memory,
        "allocatable_cpu": cpu_budget,
        "allocatable_memory_bytes": memory_budget,
    }


def profile_allocation(
    profile: ResourceProfile,
    capacity: dict[str, int],
    *,
    reason: str,
) -> dict[str, Any]:
    """Build the allocation for one run from a profile and the host capacity.

    The ``ml_cpu`` profile takes its core count from ``CODEGEN_ML_CPU_THREADS`` when
    set. CPU and memory are capped by the allocatable capacity, but never go below
    1 core and 512 MiB. The returned dict also carries every key of ``capacity``,
    which ``ResourceAdmissionController.acquire`` needs.
    """
    requested_cpu = (
        _positive_setting("CODEGEN_ML_CPU_THREADS", profile.cpu)
        if profile.name == "ml_cpu" else profile.cpu
    )
    cpu = min(requested_cpu, capacity["allocatable_cpu"])
    memory_bytes = min(
        profile.memory_bytes,
        capacity["allocatable_memory_bytes"],
    )
    return {
        "profile": profile.name,
        "description": profile.description,
        "reason": reason,
        "cpu": max(cpu, 1),
        "memory_bytes": max(memory_bytes, 512 * MIB),
        **capacity,
    }


class ResourceAdmissionController:
    """FIFO admission control for one execution-worker process.

    Runs wait in arrival order; only the run at the head of the queue may start, and
    only when its CPU and memory fit next to the active runs and fewer than
    ``max_active_runs`` runs are active. ``max_active_runs`` defaults to
    ``CODEGEN_EXECUTION_MAX_ACTIVE_RUNS`` (10000 when unset). State is kept in memory
    and is thread-safe; it is not shared between processes.
    """

    def __init__(self, *, max_active_runs: int | None = None) -> None:
        self.max_active_runs = (
            max_active_runs if max_active_runs is not None else
            _positive_setting("CODEGEN_EXECUTION_MAX_ACTIVE_RUNS", 10000)
        )
        if self.max_active_runs <= 0:
            raise ValueError("max_active_runs must be positive")
        self._condition = threading.Condition(threading.RLock())
        self._active: dict[str, dict[str, Any]] = {}
        self._waiting: list[str] = []
        self._capacity: dict[str, int] | None = None

    def observe_capacity(self, capacity: dict[str, int]) -> None:
        """Remember the host budget so snapshots report real concurrency."""
        with self._condition:
            self._capacity = dict(capacity)

    def has_capacity(self) -> bool:
        """Return whether a host capacity has been recorded with ``observe_capacity``."""
        with self._condition:
            return self._capacity is not None

    def _effective_max_active_runs(self) -> int:
        """Configured cap, bounded by how many smallest-profile runs fit."""
        if self._capacity is None:
            return self.max_active_runs
        smallest = RESOURCE_PROFILES["lightweight"]
        fitting = min(
            int(self._capacity["allocatable_cpu"]) // smallest.cpu,
            int(self._capacity["allocatable_memory_bytes"]) // smallest.memory_bytes,
        )
        return min(self.max_active_runs, max(fitting, 1))

    def enqueue(self, execution_id: str) -> None:
        """Register arrival before a worker thread or bundle preparation starts."""
        with self._condition:
            if execution_id not in self._active and execution_id not in self._waiting:
                self._waiting.append(execution_id)

    def snapshot(self, execution_id: str | None = None) -> dict[str, Any]:
        """Expose counts and only the caller's position, never other run IDs."""
        with self._condition:
            return {
                "active_runs": len(self._active),
                "queued_runs": len(self._waiting),
                "max_active_runs": self._effective_max_active_runs(),
                "queue_position": self._waiting.index(execution_id) + 1
                if execution_id in self._waiting else None,
            }

    def acquire(
        self,
        execution_id: str,
        allocation: dict[str, Any],
        *,
        deadline: float,
        cancelled: Callable[[], bool],
        on_wait: Callable[[dict[str, int]], None],
    ) -> dict[str, Any] | None:
        """Block until the run is admitted; return a copy of its allocation, or None.

        ``allocation`` must hold ``cpu``, ``memory_bytes``, ``allocatable_cpu`` and
        ``allocatable_memory_bytes`` (as returned by ``profile_allocation``).
        ``deadline`` is a ``time.monotonic()`` value. Returns None, and leaves the
        queue, when ``cancelled()`` is true or the deadline has passed. While waiting,
        ``on_wait`` is called (outside the lock) with the free CPU and memory, the
        queue position and the active run count, about once per second or after each
        ``release``. Calling it for a run that is already active returns its stored
        allocation. The caller must call ``release`` when the run ends.
        """
        self.enqueue(execution_id)
        with self._condition:
            if execution_id in self._active:
                return dict(self._active[execution_id])

        while True:
            if cancelled() or time.monotonic() >= deadline:
                self._remove_waiter(execution_id)
                return None
            with self._condition:
                used_cpu = sum(int(item["cpu"]) for item in self._active.values())
                used_memory = sum(
                    int(item["memory_bytes"]) for item in self._active.values()
                )
                available = {
                    "cpu": max(int(allocation["allocatable_cpu"]) - used_cpu, 0),
                    "memory_bytes": max(
                        int(allocation["allocatable_memory_bytes"]) - used_memory,
                        0,
                    ),
                    "queue_position": self._waiting.index(execution_id) + 1,
                    "active_runs": len(self._active),
                }
                is_next = self._waiting[0] == execution_id
                fits = (
                    len(self._active) < self.max_active_runs
                    and int(allocation["cpu"]) <= available["cpu"]
                    and int(allocation["memory_bytes"]) <= available["memory_bytes"]
                )
                if is_next and fits:
                    self._waiting.pop(0)
                    self._active[execution_id] = dict(allocation)
                    return dict(allocation)
            on_wait(available)
            with self._condition:
                self._condition.wait(timeout=min(max(deadline - time.monotonic(), 0), 1))

    def release(self, execution_id: str) -> None:
        """Remove the run from the active set or the queue and wake waiting runs.

        Safe to call more than once and for unknown IDs.
        """
        with self._condition:
            self._active.pop(execution_id, None)
            if execution_id in self._waiting:
                self._waiting.remove(execution_id)
            self._condition.notify_all()

    def _remove_waiter(self, execution_id: str) -> None:
        with self._condition:
            if execution_id in self._waiting:
                self._waiting.remove(execution_id)
            self._condition.notify_all()


# Process-wide controller shared by the codegen service's execution paths.
RESOURCE_ADMISSION = ResourceAdmissionController()
