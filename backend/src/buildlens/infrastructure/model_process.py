"""Shared limits for the supervised local-model workers."""

from multiprocessing.process import BaseProcess


def resident_bytes(process: BaseProcess | None) -> int | None:
    """Resident memory of a worker, or None when it cannot be measured (callers must refuse)."""
    if process is None or process.pid is None:
        return None
    try:
        import psutil

        return int(psutil.Process(process.pid).memory_info().rss)
    except Exception:
        return None


def stop_process(process: BaseProcess | None) -> None:
    """End a worker, escalating to a kill when it does not stop within a second."""
    if process is None or not process.is_alive():
        return
    process.terminate()
    process.join(timeout=1)
    if process.is_alive():
        process.kill()
        process.join(timeout=1)
