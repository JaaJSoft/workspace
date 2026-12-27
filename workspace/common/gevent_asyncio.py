"""Under gevent, each greenlet runs asyncio on its own.

asyncio keeps the running loop, the task it is stepping and the hooks it sets
for async generators on the OS thread, which every greenlet of a process shares. A
greenlet waiting on the network inside a loop (an LLM call) would leave that
loop visible to all the others: Django refuses their queries
(``SynchronousOnlyOperation``), and a second loop cannot start or enter its
tasks. All three are saved and restored on every switch.
"""

import asyncio
import sys

import greenlet

_NOTHING_RUNNING = (None, None, (None, None))
_STATE = "_asyncio_state"


def _swap_asyncio_state(event, switched):
    origin, target = switched

    loop, task = asyncio._get_running_loop(), None
    if loop is not None:
        # Taken off while its loop is still the running one.
        task = asyncio.tasks._swap_current_task(loop, None)
    setattr(origin, _STATE, (loop, task, sys.get_asyncgen_hooks()))

    loop, task, hooks = getattr(target, _STATE, _NOTHING_RUNNING)
    asyncio._set_running_loop(loop)
    if task is not None:
        asyncio.tasks._swap_current_task(loop, task)
    sys.set_asyncgen_hooks(*hooks)


def isolate_asyncio_per_greenlet():
    """Install the swap in a process gevent has patched, once.

    Tracing is per OS thread: call it from the thread that runs the greenlets.
    A forked process keeps it.
    """
    monkey = sys.modules.get("gevent.monkey")
    if monkey is None or not monkey.is_module_patched("socket"):
        return
    if greenlet.gettrace() is not _swap_asyncio_state:
        greenlet.settrace(_swap_asyncio_state)
