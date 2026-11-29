"""One shared asyncio event loop for running coroutines from synchronous Flask code.

Importing this module creates the loop, sets it as the current loop and
applies ``nest_asyncio``, so ``run_until_complete`` may be called while the
loop is already running. public_api, analytics_api, inlumen_api,
generators.routes and export.deployment_agents call ``run_async``.
"""
import asyncio

import nest_asyncio


global_loop = asyncio.new_event_loop()
nest_asyncio.apply()
asyncio.set_event_loop(global_loop)


def run_async(coro):
    """Run ``coro`` to completion on the shared loop and return its result.

    Blocks the calling thread. A closed loop is replaced by a new one first.
    Exceptions raised by the coroutine propagate to the caller.
    """
    global global_loop
    if global_loop.is_closed():
        global_loop = asyncio.new_event_loop()
        nest_asyncio.apply()
        asyncio.set_event_loop(global_loop)
    return global_loop.run_until_complete(coro)
