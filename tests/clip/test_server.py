import asyncio
import socket
import time
from collections.abc import AsyncIterator

import httpx2
import pytest

from sonosify import ClipContentType
from sonosify.clip.media import (
    HostedAudio,
    StreamedAudio,
)
from sonosify.clip.server import AudioClipServer


@pytest.fixture
async def server() -> AsyncIterator[AudioClipServer]:
    server = AudioClipServer(host="127.0.0.1")
    yield server
    await asyncio.to_thread(server.close)


def _url(server: AudioClipServer, token: str) -> str:
    return f"http://127.0.0.1:{server.port}/{token}"


async def test_clip_server_serves_audio_and_marks_it_fetched(
    server: AudioClipServer,
) -> None:
    hosted = HostedAudio(b"wav-data", ClipContentType.WAV)
    token = server.add(hosted)

    async with httpx2.AsyncClient() as client:
        head = await client.head(_url(server, token))
        fetched_by_head = hosted.fetched
        assert hosted.requested_at is None
        before_request = time.monotonic()
        response = await client.get(_url(server, token))
        await asyncio.wait_for(hosted.wait_until_fetched(), timeout=1.0)
        repeated = await client.get(_url(server, token))

    assert head.headers["content-length"] == "8"
    assert fetched_by_head is False
    assert response.content == b"wav-data"
    assert response.headers["content-type"] == "audio/wav"
    assert hosted.fetched is True
    assert before_request <= hosted.requested_at <= time.monotonic()
    assert repeated.status_code == 404


async def test_clip_server_returns_not_found_after_removal(
    server: AudioClipServer,
) -> None:
    token = server.add(HostedAudio(b"audio", ClipContentType.MPEG))
    server.remove(token)

    async with httpx2.AsyncClient() as client:
        response = await client.get(_url(server, token))
        head = await client.head(_url(server, token))

    assert response.status_code == 404
    assert head.status_code == 404


@pytest.mark.parametrize(
    ("content_type", "suffix"),
    [(ClipContentType.MPEG, ".mp3"), (ClipContentType.WAV, ".wav")],
)
async def test_clip_server_names_tokens_after_the_media_type(
    server: AudioClipServer, content_type: ClipContentType, suffix: str
) -> None:
    assert server.add(HostedAudio(b"audio", content_type)).endswith(suffix)
    assert server.add(StreamedAudio(content_type)).endswith(suffix)


async def test_head_request_does_not_claim_a_stream(server: AudioClipServer) -> None:
    streamed = StreamedAudio(ClipContentType.WAV)
    token = server.add(streamed)

    async with httpx2.AsyncClient() as client:
        response = await client.head(_url(server, token))

    assert response.headers["content-type"] == "audio/wav"
    assert streamed.requested is False
    assert streamed.requested_at is None


async def test_clip_server_streams_before_body_is_complete(
    server: AudioClipServer,
) -> None:
    streamed = StreamedAudio(ClipContentType.WAV)
    token = server.add(streamed)

    async def read() -> tuple[bytes, str]:
        async with (
            httpx2.AsyncClient() as client,
            client.stream("GET", _url(server, token)) as response,
        ):
            content = bytearray()
            async for chunk in response.aiter_bytes():
                content.extend(chunk)
            return bytes(content), response.headers["transfer-encoding"]

    reader = asyncio.create_task(read())
    await asyncio.wait_for(streamed.wait_until_requested(), timeout=1.0)
    await streamed.put(b"first")
    await asyncio.sleep(0)
    finished_early = reader.done()
    await streamed.put(b"-second")
    await streamed.finish()
    content, encoding = await asyncio.wait_for(reader, timeout=1.0)

    assert finished_early is False
    assert content == b"first-second"
    assert encoding == "chunked"
    assert streamed.requested is True


async def test_clip_server_rejects_a_second_stream_request(
    server: AudioClipServer,
) -> None:
    streamed = StreamedAudio(ClipContentType.WAV)
    token = server.add(streamed)

    async with httpx2.AsyncClient() as first, httpx2.AsyncClient() as second:
        request = asyncio.create_task(first.get(_url(server, token)))
        await asyncio.wait_for(streamed.wait_until_requested(), timeout=1.0)
        first_request = streamed.requested_at
        response = await second.get(_url(server, token))
        await streamed.finish()
        await asyncio.wait_for(request, timeout=1.0)

    assert response.status_code == 409
    assert first_request is not None
    assert streamed.requested_at == first_request


async def test_clip_server_close_unblocks_a_live_stream() -> None:
    server = AudioClipServer(host="127.0.0.1")
    streamed = StreamedAudio(ClipContentType.WAV)
    token = server.add(streamed)

    async with httpx2.AsyncClient() as client:
        request = asyncio.create_task(client.get(_url(server, token)))
        await asyncio.wait_for(streamed.wait_until_requested(), timeout=1.0)
        await asyncio.wait_for(asyncio.to_thread(server.close), timeout=1.0)
        await asyncio.wait_for(
            asyncio.gather(request, return_exceptions=True), timeout=1.0
        )

    assert streamed.closed is True


async def test_audio_stream_socket_disables_nagle(
    server: AudioClipServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    accepted: list[socket.socket] = []
    accept = socket.socket.accept

    def record(listener: socket.socket) -> tuple[socket.socket, object]:
        connection, address = accept(listener)
        duplicate_outliving_the_server = connection.dup()
        accepted.append(duplicate_outliving_the_server)
        return connection, address

    monkeypatch.setattr(socket.socket, "accept", record)
    streamed = StreamedAudio(ClipContentType.WAV)
    token = server.add(streamed)
    await streamed.put(b"pcm")
    await streamed.finish()

    async with httpx2.AsyncClient() as client:
        response = await client.get(_url(server, token))
        (connection,) = accepted
        nodelay = connection.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY)
    connection.close()

    assert response.content == b"pcm"
    assert nodelay


async def test_clip_server_starts_without_a_dns_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lookups: list[str] = []
    monkeypatch.setattr(socket, "getfqdn", lookups.append)

    server = AudioClipServer(host="127.0.0.1")
    port = server.port
    await asyncio.to_thread(server.close)

    assert port > 0
    assert lookups == []
