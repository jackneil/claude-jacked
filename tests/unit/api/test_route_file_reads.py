"""No coroutine of the package reads a file on the event loop.

The guard reads the source of the package (jacked/) with ast. The write
guard of the same kind is in test_route_file_writes.py.
"""

import ast

from tests.unit.api import test_db_off_loop_guard as db_guard
from tests.unit.api.test_route_file_writes import _canonical, _clear_guard_caches


# --- no coroutine reads a file on the event loop ------------------------------
#
# A file read is a blocking call. On the event loop it stops every route and
# every background loop until the disk answers (a slow or busy disk, a network
# home folder, an antivirus scan on Windows). The guard below reads the source
# of the package: no ``async def`` reads a file itself, or through a sync
# function of the package, at any depth. Send the read to a thread
# (``await asyncio.to_thread(...)``) or make the route a plain ``def``.
#
# A read is ``read_text()``, ``read_bytes()``, ``open()`` (the builtin, or a
# ``.open()`` such as ``Path.open`` or ``os.open``) and ``json.load()``. An
# ``exists()`` or a ``stat()`` is not counted: it is one short system call.

_READ_METHODS = frozenset({"read_text", "read_bytes"})
# ``webbrowser.open`` starts a browser; it does not read a file.
_NOT_FILE_OPENERS = frozenset({"webbrowser"})


def _is_file_read(call: ast.Call) -> bool:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id == "open"
    if not isinstance(func, ast.Attribute):
        return False
    receiver = ast.unparse(func.value)
    if func.attr in _READ_METHODS:
        return True
    if func.attr == "open":
        return receiver not in _NOT_FILE_OPENERS
    return func.attr == "load" and receiver in {"json", "tomllib"}


def _is_generator(fn: ast.FunctionDef, parents: dict) -> bool:
    """A ``def`` with its own ``yield``: a call to it runs none of its body."""
    for node in ast.walk(fn):
        if isinstance(node, (ast.Yield, ast.YieldFrom)):
            owner = parents.get(node)
            while owner is not None and not isinstance(
                owner, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
            ):
                owner = parents.get(owner)
            if owner is fn:
                return True
    return False


# Calls that run their arguments in a worker thread, not on the loop.
_THREAD_HOPS = frozenset({"to_thread", "run_in_executor"})


def _only_makes_the_generator(call: ast.Call, parents: dict) -> bool:
    """True when a call to a generator function runs none of its body here.

    Only two forms make the generator object and stop: the value of an
    assignment (``lock = locked(path)``), and an argument of a thread hop
    (``asyncio.to_thread(list, records(path))``). Every other form runs the
    body on the loop: ``with``, ``for``, a comprehension, ``list(...)``,
    ``next(...)``, ``[*...]``, or a ``return`` that gives the generator to a
    caller that runs it.
    """
    parent = parents.get(call)
    if isinstance(parent, (ast.Assign, ast.AnnAssign)) and parent.value is call:
        return True
    if isinstance(parent, ast.keyword):
        parent = parents.get(parent)
    if isinstance(parent, ast.Call) and parent.func is not call:
        func = parent.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        return name in _THREAD_HOPS
    return False


def _reads_on_the_loop() -> list[str]:
    """Coroutines that read a file, directly or through sync functions.

    It uses the jacked.db guard's machinery, like ``_writes_on_the_loop``. It
    also sees a sync ``def`` nested in the coroutine that the coroutine calls
    by name. A call to a generator function (a ``@contextmanager``, or a
    reader that yields) counts unless it only makes the generator
    (``_only_makes_the_generator``). Like the writer guard, it does not
    follow a method called on an object.
    """
    modules = db_guard._modules()
    parents = {module: db_guard._parents(tree) for module, tree in modules.items()}
    generators = {
        name for name, (module, node) in db_guard._sync_functions().items()
        if node.name != "__init__" and _is_generator(node, parents[module])
    }

    def reads_itself(fn, module):
        return any(_is_file_read(call) for call in db_guard._own_calls(fn, parents[module]))

    def runs_a_read(call, module, reading):
        target = _canonical(db_guard._resolve(call, module))
        if target not in reading:
            return None
        if target in generators and _only_makes_the_generator(call, parents[module]):
            return None
        return target

    reading = {
        name for name, (module, node) in db_guard._sync_functions().items()
        if reads_itself(node, module)
    }
    changed = True
    while changed:
        changed = False
        for name, (module, node) in db_guard._sync_functions().items():
            if name not in reading and any(
                runs_a_read(call, module, reading)
                for call in db_guard._own_calls(node, parents[module])
            ):
                reading.add(name)
                changed = True

    found = []
    for module, tree in modules.items():
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.AsyncFunctionDef):
                continue
            nested = {
                node.name for node in ast.walk(fn)
                if isinstance(node, ast.FunctionDef) and (
                    reads_itself(node, module) or any(
                        runs_a_read(call, module, reading)
                        for call in db_guard._own_calls(node, parents[module])
                    )
                )
            }
            for call in db_guard._own_calls(fn, parents[module]):
                if _is_file_read(call):
                    found.append(f"{module}:{call.lineno} {fn.name}() reads a file")
                    continue
                target = runs_a_read(call, module, reading)
                if target:
                    found.append(f"{module}:{call.lineno} {fn.name}() calls {target}")
                elif isinstance(call.func, ast.Name) and call.func.id in nested:
                    found.append(f"{module}:{call.lineno} {fn.name}() calls {call.func.id}")
    return sorted(set(found))


def test_no_coroutine_reads_a_file_on_the_event_loop():
    found = _reads_on_the_loop()
    assert not found, (
        "Send these file reads to a thread (`await asyncio.to_thread(...)`), "
        "or make the route a plain `def`:\n" + "\n".join(found)
    )


def test_the_read_guard_sees_every_call_form(monkeypatch):
    """The detector itself: each read form, a read through a sync helper, a
    module function and a nested ``def``, and the allowed thread forms."""
    src = (
        "import asyncio\n"
        "import json\n"
        "from pathlib import Path\n"
        "def helper(path):\n    return Path(path).read_text()\n"
        "def outer(path):\n    return helper(path)\n"
        "async def text(path):\n    return path.read_text()\n"
        "async def data(path):\n    return path.read_bytes()\n"
        "async def builtin(path):\n    with open(path) as f:\n        return json.load(f)\n"
        "async def method(path):\n    return path.open()\n"
        "async def deep(path):\n    return outer(path)\n"
        "async def local(path):\n"
        "    def work():\n        return helper(path)\n"
        "    return work()\n"
        "async def allowed(path):\n"
        "    def work():\n        return helper(path)\n"
        "    await asyncio.to_thread(work)\n"
        "    await asyncio.to_thread(outer, path)\n"
        "    await asyncio.to_thread(lambda: path.read_text())\n"
        "    return path.exists()\n"
        "def locked(path):\n    Path(path).read_text()\n    yield True\n"
        "async def held(path):\n    with locked(path) as ok:\n        return ok\n"
        "async def made(path):\n    lock = locked(path)\n"
        "    return await asyncio.to_thread(lock.__enter__)\n"
        "async def loops(path):\n    for ok in locked(path):\n        return ok\n"
        "async def listed(path):\n    return list(locked(path))\n"
        "async def nexted(path):\n    return next(locked(path), None)\n"
        "async def comp(path):\n    return [ok for ok in locked(path)]\n"
        "async def hop(path):\n    return await asyncio.to_thread(list, locked(path))\n"
    )
    module = "jacked._read_guard_probe"
    _clear_guard_caches()
    db_guard._modules.cache_clear()
    probed = {**db_guard._modules(), module: ast.parse(src)}
    monkeypatch.setattr(db_guard, "_modules", lambda: probed)
    try:
        _clear_guard_caches()
        probe = [hit for hit in _reads_on_the_loop() if hit.startswith(module)]
    finally:
        _clear_guard_caches()
    assert probe == sorted([
        f"{module}:9 text() reads a file",
        f"{module}:11 data() reads a file",
        f"{module}:13 builtin() reads a file",
        f"{module}:14 builtin() reads a file",
        f"{module}:16 method() reads a file",
        f"{module}:18 deep() calls {module}.outer",
        f"{module}:22 local() calls work",
        f"{module}:34 held() calls {module}.locked",
        f"{module}:40 loops() calls {module}.locked",
        f"{module}:43 listed() calls {module}.locked",
        f"{module}:45 nexted() calls {module}.locked",
        f"{module}:47 comp() calls {module}.locked",
    ])
