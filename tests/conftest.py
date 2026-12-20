import asyncio
from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Any

import httpx2
import pytest

import sonosify.client as client_module

type Spawn = Callable[[Coroutine[object, object, object]], asyncio.Task[object]]


@pytest.fixture
def owned_http_clients(
    monkeypatch: pytest.MonkeyPatch,
) -> list[httpx2.AsyncClient]:
    created: list[httpx2.AsyncClient] = []
    create = httpx2.AsyncClient

    def record(**kwargs: Any) -> httpx2.AsyncClient:
        http = create(**kwargs)
        created.append(http)
        return http

    monkeypatch.setattr(client_module.httpx2, "AsyncClient", record)
    return created


@pytest.fixture
async def spawn() -> AsyncIterator[Spawn]:
    tasks: list[asyncio.Task[object]] = []

    def start(operation: Coroutine[object, object, object]) -> asyncio.Task[object]:
        task = asyncio.create_task(operation)
        tasks.append(task)
        return task

    yield start
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
