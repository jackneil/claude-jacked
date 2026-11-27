"""The memory report of the service process.

``GET /api/admin/debug/memory`` sends this report (see
``jacked.api.routes.debug``). It holds sizes, counts, type names and
file:line locations. It never holds a value of the process.

- ``process``: the resident bytes and the private bytes, as the operating
  system counts them. Windows gives them through ``GetProcessMemoryInfo``
  (``WorkingSetSize`` and ``PrivateUsage``). macOS gives them through
  ``proc_pid_rusage`` (``ri_resident_size`` and ``ri_phys_footprint``).
  Linux gives them in ``/proc/self/status`` (``VmRSS``) and
  ``/proc/self/smaps_rollup`` (``Private_Clean`` plus ``Private_Dirty``).
  A value that the system does not give is null. It is never an estimate.
  ``error`` names the type of a failure, also when only one value is null.
- ``python``: ``sys.getallocatedblocks()`` and the counts of the garbage
  collector.
- ``tracing``: the tracemalloc state. While tracing is on, it holds the
  traced bytes, the private bytes that tracemalloc does not see (the C heap
  of the extension modules), and the lines whose allocations grew most
  since the baseline. Each location is relative to its import root (the
  package or the site-packages folder), so no home folder is in the answer.
  ``owner`` says who started tracemalloc: a trace that another owner started
  is never stopped here.
- ``census``: the number of live objects of each type. It walks every object
  that the garbage collector tracks, so it runs only when the caller asks.

Each function here blocks: a snapshot, a compare and the census can take
seconds on a large heap. Call them from a plain ``def`` route, which FastAPI
runs in its threadpool, or through ``asyncio.to_thread``. Never call them in
a coroutine. A worker thread does not make them free: ``take_snapshot`` and
``gc.get_objects`` are each one C call that holds the GIL, so the event loop
stops for that time and the stall watchdog can log it.

Tracing has a cost: tracemalloc uses memory for each live allocation while
it runs. :func:`start_trace` starts a daemon timer, and the timer stops
tracing after :data:`TRACE_LIMIT_SECONDS` and logs that it stopped. The
timer is a thread, not an asyncio task, because tracemalloc is global to the
process and the tray restarts the server on a new event loop in the same
process. A task would stop with the old loop, and the trace would not.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import functools
import gc
import logging
import os
import sys
import threading
import time
import tracemalloc
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

TRACE_FRAMES = 25
TRACE_LIMIT_SECONDS = 12 * 3600

# Allocations of tracemalloc itself and of the import machinery are not
# growth of the service.
_TRACE_FILTERS = (
    tracemalloc.Filter(False, tracemalloc.__file__),
    tracemalloc.Filter(False, "<frozen importlib._bootstrap>"),
    tracemalloc.Filter(False, "<frozen importlib._bootstrap_external>"),
    tracemalloc.Filter(False, "<unknown>"),
)

# One lock for start, stop and snapshot: a stop cannot run while a snapshot
# reads the traces, and two starts cannot race for the baseline.
_lock = threading.Lock()
_baseline: tracemalloc.Snapshot | None = None
_started_at: float | None = None
_timer: threading.Timer | None = None
# A new start makes the timer of an old start stale, also when that timer
# has fired and waits for the lock.
_generation = 0
# True when this module started tracemalloc. A trace that someone else
# started (PYTHONTRACEMALLOC, -X tracemalloc, other code) is never stopped
# here: a stop only drops this module's baseline and timer.
_owned = False

OWNER_DEBUG_ROUTE = "debug_route"
OWNER_OTHER = "other"


def _iso(epoch: float | None) -> str | None:
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


# --- Process memory ---------------------------------------------------------


class _ProcessMemoryCountersEx(ctypes.Structure):
    # PROCESS_MEMORY_COUNTERS_EX in <psapi.h>. DWORD is c_uint32, so the type
    # builds on every platform. It is at module level on purpose: ctypes keeps
    # each pointer type in a global cache, so a class built in each call would
    # stay alive for good and grow the process that this module measures.
    _fields_ = [
        ("cb", ctypes.c_uint32),
        ("PageFaultCount", ctypes.c_uint32),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


@functools.cache
def _windows_api():
    """``(GetCurrentProcess, GetProcessMemoryInfo)``, built once.

    Own library objects with explicit argtypes and restype: the default int
    marshalling truncates a 64-bit HANDLE, and the shared ``ctypes.windll``
    functions belong to other modules.
    """
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    get_current_process = kernel32.GetCurrentProcess
    get_current_process.argtypes = []
    get_current_process.restype = ctypes.c_void_p
    get_memory_info = psapi.GetProcessMemoryInfo
    get_memory_info.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_ProcessMemoryCountersEx),
        ctypes.c_uint32,
    ]
    get_memory_info.restype = ctypes.c_int
    return get_current_process, get_memory_info


def _windows_memory() -> tuple[int, int, None]:
    get_current_process, get_memory_info = _windows_api()
    counters = _ProcessMemoryCountersEx()
    counters.cb = ctypes.sizeof(counters)
    if not get_memory_info(get_current_process(), ctypes.byref(counters), counters.cb):
        raise ctypes.WinError(ctypes.get_last_error())
    return counters.WorkingSetSize, counters.PrivateUsage, None


class _RUsageInfoV0(ctypes.Structure):
    # struct rusage_info_v0 in <sys/resource.h>.
    _fields_ = [("ri_uuid", ctypes.c_uint8 * 16)] + [
        (name, ctypes.c_uint64)
        for name in (
            "ri_user_time",
            "ri_system_time",
            "ri_pkg_idle_wkups",
            "ri_interrupt_wkups",
            "ri_pageins",
            "ri_wired_size",
            "ri_resident_size",
            "ri_phys_footprint",
            "ri_proc_start_abstime",
            "ri_proc_exit_abstime",
        )
    ]


@functools.cache
def _proc_pid_rusage():
    libproc = ctypes.CDLL(ctypes.util.find_library("proc") or "libproc.dylib", use_errno=True)
    function = libproc.proc_pid_rusage
    function.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.POINTER(_RUsageInfoV0)]
    function.restype = ctypes.c_int
    return function


def _macos_memory() -> tuple[int, int, None]:
    info = _RUsageInfoV0()
    if _proc_pid_rusage()(os.getpid(), 0, ctypes.byref(info)) != 0:  # 0 = RUSAGE_INFO_V0
        raise OSError(ctypes.get_errno(), "proc_pid_rusage failed")
    return info.ri_resident_size, info.ri_phys_footprint, None


def _proc_kib(path: str, fields: tuple[str, ...]) -> int | None:
    """The sum of the named ``kB`` fields of a ``/proc`` file, in bytes.

    >>> import tempfile, os
    >>> with tempfile.TemporaryDirectory() as folder:
    ...     sample = os.path.join(folder, "status")
    ...     with open(sample, "w") as handle:
    ...         _ = handle.write("Name:\\tx\\nVmRSS:\\t  2048 kB\\nRssAnon:\\t 1024 kB\\n")
    ...     _proc_kib(sample, ("VmRSS",)), _proc_kib(sample, ("RssAnon", "VmRSS"))
    (2097152, 3145728)
    """
    found: dict[str, int] = {}
    for line in Path(path).read_text(encoding="ascii", errors="replace").splitlines():
        name, _, rest = line.partition(":")
        if name in fields:
            found[name] = int(rest.split()[0]) * 1024
    if set(found) != set(fields):
        return None
    return sum(found.values())


def _linux_memory(
    status: str = "/proc/self/status", smaps: str = "/proc/self/smaps_rollup"
) -> tuple[int | None, int | None, str | None]:
    """``(resident, private, error)``. A missing smaps_rollup keeps the resident value.

    ``/proc/self/smaps_rollup`` is not there before Linux 4.14 and in some
    sandboxes. Then ``private`` is None and ``error`` names the failure.
    """
    resident = _proc_kib(status, ("VmRSS",))
    try:
        private = _proc_kib(smaps, ("Private_Clean", "Private_Dirty"))
    except OSError as exc:
        return resident, None, type(exc).__name__
    return resident, private, None


def process_memory() -> dict:
    """The resident bytes and the private bytes of this process.

    A value that the system does not give is None, and ``error`` names the
    type of the failure.
    """
    if sys.platform == "win32":
        source, read = "GetProcessMemoryInfo", _windows_memory
    elif sys.platform == "darwin":
        source, read = "proc_pid_rusage", _macos_memory
    elif sys.platform.startswith("linux"):
        source, read = "/proc/self", _linux_memory
    else:
        return {"resident_bytes": None, "private_bytes": None, "source": None, "error": None}
    try:
        resident, private, error = read()
    except (OSError, ValueError, AttributeError) as exc:
        logger.warning("Process memory read failed (%s): %s", source, type(exc).__name__)
        return {
            "resident_bytes": None,
            "private_bytes": None,
            "source": source,
            "error": type(exc).__name__,
        }
    if error:
        logger.warning("Process memory read is not complete (%s): %s", source, error)
    return {"resident_bytes": resident, "private_bytes": private, "source": source, "error": error}


# --- Tracing ----------------------------------------------------------------


def _take_snapshot() -> tracemalloc.Snapshot:
    return tracemalloc.take_snapshot().filter_traces(_TRACE_FILTERS)


def start_trace() -> dict:
    """Start tracemalloc with :data:`TRACE_FRAMES` frames and take the baseline.

    When tracing is on already, this takes a new baseline and starts a new
    timer. When this module started the trace, the timer stops it at
    ``stops_at``. A trace that another owner started keeps its own frame
    count and has no stop time here (``stops_at`` is null): the timer only
    drops the baseline, and this module does not take the trace over. See
    :func:`stop_trace`. Returns :func:`trace_status`.
    """
    global _baseline, _started_at, _timer, _generation, _owned
    with _lock:
        if not tracemalloc.is_tracing():
            tracemalloc.start(TRACE_FRAMES)
            _owned = True
        _baseline = _take_snapshot()
        _started_at = time.time()
        _generation += 1
        if _timer is not None:
            _timer.cancel()
        _timer = threading.Timer(TRACE_LIMIT_SECONDS, _stop_at_limit, args=(_generation,))
        _timer.daemon = True
        _timer.name = "jacked-trace-limit"
        _timer.start()
    logger.info("Memory tracing started with %d frames", TRACE_FRAMES)
    return trace_status()


def _stop_locked() -> dict:
    """Drop the baseline and the timer. Stop tracemalloc only when this module started it."""
    global _baseline, _started_at, _timer, _owned
    if _timer is not None:
        _timer.cancel()
    _timer = None
    _baseline = None
    _started_at = None
    tracing = tracemalloc.is_tracing()
    owned, _owned = _owned, False
    if tracing and owned:
        tracemalloc.stop()
        return {"stopped": True, "held_by_another_owner": False}
    return {"stopped": False, "held_by_another_owner": tracing}


_NOT_OURS = (
    "Memory tracing continues: another owner started it (PYTHONTRACEMALLOC, "
    "-X tracemalloc or other code). The debug baseline is dropped."
)


def stop_trace() -> dict:
    """Stop the trace that this module started, and drop the baseline.

    Returns ``{"stopped": bool, "held_by_another_owner": bool}``. A trace
    that another owner started keeps running, and the answer says so.
    """
    with _lock:
        result = _stop_locked()
    if result["stopped"]:
        logger.info("Memory tracing stopped by the debug route")
    elif result["held_by_another_owner"]:
        logger.info(_NOT_OURS)
    return result


def _stop_at_limit(generation: int) -> None:
    with _lock:
        if generation != _generation:
            return
        result = _stop_locked()
    if result["stopped"]:
        logger.warning(
            "Memory tracing stopped by itself after %d hours: tracing uses "
            "memory while it runs",
            TRACE_LIMIT_SECONDS // 3600,
        )
    elif result["held_by_another_owner"]:
        logger.warning("The %d hour debug trace limit came. %s", TRACE_LIMIT_SECONDS // 3600, _NOT_OURS)


def trace_status() -> dict:
    """Whether tracing is on, since when, until when, and the traced bytes.

    ``stops_at`` is null unless this module started the trace: the timer
    never stops a trace that another owner started.
    """
    with _lock:
        active = tracemalloc.is_tracing()
        started_at = _started_at
        traced, peak = tracemalloc.get_traced_memory() if active else (None, None)
        frames = tracemalloc.get_traceback_limit() if active else None
        owned = active and _owned
        owner = (OWNER_DEBUG_ROUTE if owned else OWNER_OTHER) if active else None
    return {
        "active": active,
        "owner": owner,
        "frames": frames,
        "started_at": _iso(started_at),
        "stops_at": _iso(started_at + TRACE_LIMIT_SECONDS if started_at and owned else None),
        "traced_bytes": traced,
        "traced_peak_bytes": peak,
    }


def _roots_for(entries: list[str]) -> list[tuple[str, str]]:
    """``(normcase root, root)`` for each entry, the longest first."""
    roots = {os.path.normcase(os.path.abspath(entry)): os.path.abspath(entry) for entry in entries}
    return sorted(roots.items(), key=lambda item: len(item[0]), reverse=True)


def _path_roots() -> list[tuple[str, str]]:
    """The import roots: each ``sys.path`` entry and the folder above ``jacked``."""
    import jacked

    entries = [entry for entry in sys.path if entry]
    entries.append(str(Path(jacked.__file__).resolve().parents[1]))
    return _roots_for(entries)


def relative_location(filename: str, roots: list[tuple[str, str]]) -> str:
    """``filename`` from the longest import root that holds it, with ``/``.

    A file under no root gives its base name only, so the answer never holds
    the home folder or the install path. A name such as ``<string>`` stays.
    """
    if filename.startswith("<"):
        return filename
    absolute = os.path.abspath(filename)
    folded = os.path.normcase(absolute)
    for folded_root, root in roots:
        if folded.startswith(folded_root.rstrip(os.sep) + os.sep):
            return Path(os.path.relpath(absolute, root)).as_posix()
    return os.path.basename(filename)


def growth(top: int) -> list[dict]:
    """The ``top`` lines whose traced bytes grew most since the baseline.

    An empty list when tracing is off or has no baseline.
    """
    with _lock:
        if _baseline is None or not tracemalloc.is_tracing():
            return []
        baseline = _baseline
        current = _take_snapshot()
    rows = []
    roots = _path_roots()
    for stat in current.compare_to(baseline, "lineno")[:top]:
        frame = stat.traceback[0]
        rows.append({
            "location": f"{relative_location(frame.filename, roots)}:{frame.lineno}",
            "size_bytes": stat.size,
            "size_diff_bytes": stat.size_diff,
            "count": stat.count,
            "count_diff": stat.count_diff,
        })
    return rows


# --- Python objects ---------------------------------------------------------


def _type_name(kind: type) -> str:
    """The name of a type, with its module unless it is a builtin.

    >>> _type_name(dict), _type_name(Counter)
    ('dict', 'collections.Counter')
    """
    module = getattr(kind, "__module__", None)
    name = getattr(kind, "__qualname__", None) or kind.__name__
    return name if module in (None, "builtins") else f"{module}.{name}"


def census() -> list[dict]:
    """The count of live objects of each type that the collector tracks.

    Every type is in the list, the largest count first. The walk holds the
    GIL for its full time, which is seconds on a large heap.
    """
    objects = gc.get_objects()
    try:
        by_type = Counter(map(type, objects))
    finally:
        del objects
    names: Counter[str] = Counter()
    for kind, count in by_type.items():
        names[_type_name(kind)] += count
    return [{"type": name, "count": count} for name, count in names.most_common()]


def gc_report() -> dict:
    """The counts and the thresholds of the collector, per generation."""
    return {
        "counts": list(gc.get_count()),
        "thresholds": list(gc.get_threshold()),
        "generations": gc.get_stats(),
        "uncollectable_objects": len(gc.garbage),
    }


def report(top: int, with_census: bool) -> dict:
    """The full memory report. ``top`` limits the growth lines only."""
    process = process_memory()
    tracing = trace_status()
    private, traced = process["private_bytes"], tracing["traced_bytes"]
    tracing["untraced_private_bytes"] = (
        private - traced if private is not None and traced is not None else None
    )
    tracing["growth"] = growth(top)
    return {
        "process": process,
        "python": {"allocated_blocks": sys.getallocatedblocks(), "gc": gc_report()},
        "tracing": tracing,
        "census": census() if with_census else None,
    }
