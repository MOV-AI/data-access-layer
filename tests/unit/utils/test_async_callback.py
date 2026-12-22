"""AsyncCallback runs synchronous callback code off the event loop (BP-1992)."""
import asyncio
import time
from unittest.mock import Mock


from dal.utils.callback import AsyncCallback


def make_callback(code: str) -> AsyncCallback:
    """Build an AsyncCallback without touching Redis."""
    callback = AsyncCallback.__new__(AsyncCallback)
    callback.name = "test_callback"
    callback.node_name = "test_node"
    callback.port_name = "cloud"
    callback.updated_globals = {}
    callback.callback = Mock(Label="test_callback", Code=code)
    callback.compiled_code = compile(code, callback.name, "exec")
    callback.user = Mock(globals={})
    callback.count = 0
    callback._debug = False
    return callback


def test_slow_callback_does_not_block_event_loop():
    callback = make_callback("import time\ntime.sleep(0.5)\nresponse = {'done': True}")

    async def scenario():
        ticks = 0

        async def ticker():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.05)
                ticks += 1

        task = asyncio.ensure_future(ticker())
        await callback.execute({})
        task.cancel()
        return ticks

    ticks = asyncio.run(scenario())

    # with the code on the loop the ticker gets no turn for the whole 0.5 s
    assert ticks >= 5
    assert callback.updated_globals["response"] == {"done": True}
    assert callback.count == 1


def test_concurrent_callbacks_run_in_parallel():
    code = "import time\ntime.sleep(0.4)"

    async def scenario():
        started = time.perf_counter()
        await asyncio.gather(*(make_callback(code).execute({}) for _ in range(3)))
        return time.perf_counter() - started

    assert asyncio.run(scenario()) < 1.0


def test_callback_sees_msg_and_globals():
    callback = make_callback("response = {'echo': msg['value'], 'count': count}")

    asyncio.run(callback.execute({"value": 42}))

    assert callback.updated_globals["response"] == {"echo": 42, "count": 0}


def test_async_start_is_awaited_on_the_loop():
    callback = make_callback(
        "import asyncio\n"
        "async def start():\n"
        "    asyncio.get_running_loop()\n"
        "    return {'from_start': True}\n"
    )

    asyncio.run(callback.execute({}))

    assert callback.updated_globals["response"] == {"from_start": True}


def test_status_code_is_taken_from_response():
    callback = make_callback("response = {'status_code': 404, 'error': 'missing'}")

    asyncio.run(callback.execute({}))

    assert callback.updated_globals["status_code"] == 404
    assert callback.updated_globals["response"] == {"error": "missing"}
