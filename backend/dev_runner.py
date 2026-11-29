"""Development supervisor that restarts the gateway when source files change.

The development compose service runs this instead of ``inlumen_api.py``. It
starts ``python inlumen_api.py`` in WATCH_ROOT, polls the ``.py``, ``.ini`` and
``.sh`` files under it every WATCH_INTERVAL_SECONDS seconds, and restarts the
child when a modification time or size changes. It exits when the child exits.
"""
import os
import signal
import subprocess
import sys
import time
from pathlib import Path


WATCH_ROOT = Path(os.getenv("WATCH_ROOT", "/usr/inlumen")).resolve()
WATCH_EXTENSIONS = {".py", ".ini", ".sh"}
IGNORED_DIRS = {"__pycache__", "downloads", "state", ".pytest_cache"}
POLL_INTERVAL_SECONDS = float(os.getenv("WATCH_INTERVAL_SECONDS", "1.0"))


def iter_watched_files():
    """Yield the watched files under WATCH_ROOT, skipping IGNORED_DIRS and ``.inlumen_*`` dirs."""
    for root, dirnames, filenames in os.walk(WATCH_ROOT):
        dirnames[:] = [
            dirname
            for dirname in dirnames
            if dirname not in IGNORED_DIRS and not dirname.startswith(".inlumen_")
        ]
        root_path = Path(root)
        if any(part in IGNORED_DIRS for part in root_path.relative_to(WATCH_ROOT).parts):
            continue
        for filename in filenames:
            path = root_path / filename
            if path.suffix not in WATCH_EXTENSIONS:
                continue
            yield path


def build_signature():
    """Return a sorted tuple of (relative path, mtime in ns, size in bytes) per watched file."""
    signature = []
    for path in sorted(iter_watched_files()):
        stat = path.stat()
        signature.append((str(path.relative_to(WATCH_ROOT)), stat.st_mtime_ns, stat.st_size))
    return tuple(signature)


def stop_process(process):
    """Send SIGTERM, wait up to 10 s, then kill; does nothing if the child already exited."""
    if process is None or process.poll() is not None:
        return

    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def start_process():
    """Start ``python inlumen_api.py`` in WATCH_ROOT and return the Popen object."""
    print("[dev_runner.py] Starting inLUMEN gateway API...", flush=True)
    return subprocess.Popen(
        ["python", "inlumen_api.py"],
        cwd=WATCH_ROOT,
    )


def main():
    """Run the watch loop; return the child's exit code when it stops by itself.

    SIGINT and SIGTERM stop the child and exit with code 0.
    """
    process = start_process()
    last_signature = build_signature()

    def handle_shutdown(signum, _frame):
        print(f"[dev_runner.py] Received signal {signum}, stopping...", flush=True)
        stop_process(process)
        sys.exit(0)

    signal.signal(signal.SIGINT, handle_shutdown)
    signal.signal(signal.SIGTERM, handle_shutdown)

    while True:
        if process.poll() is not None:
            return process.returncode

        current_signature = build_signature()
        if current_signature != last_signature:
            print("[dev_runner.py] Source change detected, restarting services...", flush=True)
            stop_process(process)
            last_signature = current_signature
            process = start_process()

        time.sleep(POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    raise SystemExit(main())
