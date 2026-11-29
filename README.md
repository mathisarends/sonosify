# 🔊 sonosify

![CI](https://github.com/mathisarends/sonosify/actions/workflows/ci.yaml/badge.svg)
![Python](https://img.shields.io/badge/python-3.13%20%7C%203.14-blue)
![PyPI](https://img.shields.io/pypi/v/sonosify)
![License](https://img.shields.io/badge/license-MIT-informational)

Programmatic Python API for discovering and controlling Sonos speakers on a local
network.

![sonosify banner](static/sonosify_banner.png)

An async Python API for discovery, playback, volume, queue, groups, favorites,
audio clips, and live UPnP event subscriptions. Everything runs against the
speakers on your LAN — no cloud account, no API keys.

## Table of contents

- [Installation](#installation)
- [Quickstart](#quickstart)
- [Architecture](#architecture)
- [API reference](#api-reference)
  - [`SonosController`](#sonoscontroller)
  - [`SonosSystem`](#sonossystem)
  - [`SpeakerClient`](#speakerclient)
    - [Transport control](#transport-control)
    - [Volume and mute](#volume-and-mute)
    - [Status](#status)
    - [Queue](#queue)
    - [Playback modes](#playback-modes)
    - [Favorites](#favorites)
    - [Grouping](#grouping)
    - [Line-in and TV](#line-in-and-tv)
    - [Audio clips](#audio-clips)
  - [Live events](#live-events)
  - [Data models](#data-models)
  - [Errors](#errors)
- [Examples](#examples)
- [Contributing](#contributing)
- [License](#license)

## Installation

Requires **Python 3.13 or 3.14**. Sonos speakers must be reachable on the same
local network (SSDP discovery uses UDP multicast).

```powershell
uv add sonosify
# or: pip install sonosify
```

From a local checkout of this repository:

```powershell
uv pip install -e .
```

Setting up a development environment (dependency groups, tests, linting,
pre-commit) is covered in [CONTRIBUTING.md](CONTRIBUTING.md).

## Quickstart

```python
import asyncio

from sonosify import SonosController


async def main():
    async with SonosController() as sonos:
        kitchen = await sonos.speaker("Kitchen")
        await kitchen.pause()
        await kitchen.set_volume(25)
        print(await kitchen.now_playing())

        for speaker in await sonos.speakers():
            print(speaker.ip, await speaker.get_volume())


asyncio.run(main())
```

Lower-level direct device access is also available, bypassing discovery entirely:

```python
import asyncio

from sonosify import SpeakerClient


async def main():
    async with SpeakerClient("192.168.1.42") as speaker:
        await speaker.play_uri("https://example.com/live.mp3", radio=True, title="Example Radio")


asyncio.run(main())
```

## Architecture

The public surface is fully async and built from three layers:

| Layer | Type | Responsibility |
| --- | --- | --- |
| Household | `SonosController` | Discovery, caching the topology, convenience shortcuts, watching |
| Topology | `SonosSystem` | Snapshot of speakers and groups; resolves a room name to a speaker |
| Device | `SpeakerClient` | Every command against one speaker (UPnP/SOAP + local WebSocket) |

`SonosController` is the normal entry point. Open it with `async with`; it
lazily discovers speakers, caches the topology, and reuses one `SpeakerClient`
per target device. It owns those clients and closes their HTTP connections,
WebSockets, clip servers, and controller-created subscriptions on context exit.

For direct access, `await sonos.speaker(ip="192.168.1.42")` skips discovery.
Use `async with SpeakerClient(ip)` for a standalone connection to one device.

## API reference

### `SonosController`

Household-wide entry point. Import from `sonosify`.

```python
SonosController(
    *,
    timeout_seconds: float = 15.0,            # per-request HTTP timeout
    discovery_timeout_seconds: float = 2.0,   # SSDP listen window
    include_invisible: bool = False,  # include satellites/bonded players
)
```

| Method | Returns | Description |
| --- | --- | --- |
| `await close()` | `None` | Closes all managed clients, active controller subscriptions, and the shared HTTP pool; also called on context exit |
| `await discover()` | `SonosSystem` | Refreshes discovery and caches the resulting topology |
| `await speakers()` | `tuple[SpeakerClient, ...]` | Returns the same managed clients as individual room lookups, in discovery order |
| `await speaker(room=None, *, ip=None)` | `SpeakerClient` | Resolves and reuses a managed client. Discovers on first named lookup; `ip` skips discovery. Pass either a room or an IP. The handle always represents the selected room. Transport, queue, and group-volume commands automatically use its group coordinator |
| `watch(room=None, *, ip=None, services=..., callback_host=None, callback_port=0, timeout_seconds=300)` | async context manager → `EventSubscription` | Subscribes to live UPnP events for one speaker (see [Live events](#live-events)) |
| `await play(room=None, *, ip=None)` | `None` | Plays through a managed client, reusing its connections |
| `await pause(room=None, *, ip=None)` | `None` | Pauses through a managed client |
| `await stop(room=None, *, ip=None)` | `None` | Stops through a managed client |
| `await set_volume(volume, room=None, *, ip=None)` | `None` | Sets the individual speaker volume (`coordinator=False`) |

Read-only properties: `timeout_seconds`, `discovery_timeout_seconds`, `include_invisible`, and
`system` (the cached `SonosSystem`, or `None` before the first discovery).

All controller operations require an open `async with SonosController()`
context. Concurrent first calls to `speaker()` and `speakers()` share one
discovery. Cancelling one lookup leaves discovery running for other callers;
closing the controller cancels it. Discovery and subscription startup do not
block independent speaker lookups. Call `discover()` explicitly to refresh the topology after grouping
changes. Room aliases resolving to the same device return the same client;
manually closing one makes the next lookup create a fresh client.

```python
async with SonosController() as sonos:
    kitchen = await sonos.speaker("Kitchen")
    await kitchen.pause()
    await kitchen.set_volume(25)
```

Keep managed speaker handles inside the controller context. They close when
it exits and reject further commands. A controller can be opened again with a
fresh topology and connections. `watch()` still has its own subscription
context; leaving it keeps the managed speaker's connections available.

**Migrating from the previous API:** rename `await sonos.client(...)` to
`await sonos.speaker(...)`, move `async with` to the controller, and remove the
per-speaker context. To list room names or inspect group membership, use the discovery snapshot:

```python
system = await sonos.discover()
print([info.room_name for info in system.speakers])
```

`SpeakerClient` and `SpeakerInfo` are the new names for `SonosClient` and `Speaker`.
Both previous imports remain available as aliases.

Controller speaker handles keep their room identity: volume, mute, audio clips,
`join()`, and `unjoin()` target that room. Playback, queue, and group volume use
the coordinator from the cached topology. After changing groups, call
`await sonos.discover()`; existing handles then use the refreshed routing.
The controller no longer accepts a `coordinator` flag. Direct `SpeakerClient`
instances and the lower-level `SonosSystem.client()` keep explicit targeting.

The module-level `discover()` function is exported too, if you want a
`SonosSystem` without holding on to a controller:

```python
from sonosify import discover

system = await discover(
    timeout_seconds=15.0, discovery_timeout_seconds=2.0, include_invisible=False
)
```

### `SonosSystem`

An immutable snapshot of the household returned by `discover()`. Re-run
discovery to pick up grouping changes.

| Member | Returns | Description |
| --- | --- | --- |
| `speakers` | `tuple[SpeakerInfo, ...]` | All discovered speakers |
| `groups` | `tuple[Group, ...]` | Zone groups with their members |
| `find(query=None, *, ip=None, include_invisible=False)` | `SpeakerInfo` | Resolves a room name: exact case-insensitive match first, then substring match. Raises `AmbiguousSpeakerError` on multiple substring hits, `SpeakerNotFoundError` on none. With no `query` it returns the only speaker, if there is exactly one |
| `coordinator_for(speaker)` | `SpeakerInfo` | The group coordinator for a speaker, or the speaker itself when standalone |
| `client(query=None, *, ip=None, coordinator=True, include_invisible=False, http_client=None)` | `SpeakerClient` | Deprecated. Creates a caller-owned client for the coordinator by default |

For a caller-owned connection to the same coordinator as the deprecated
`system.client(room)`, select it explicitly:

```python
target = system.coordinator_for(system.find("Kitchen"))
async with SpeakerClient.from_speaker(target, timeout_seconds=system.timeout_seconds) as client:
    await client.pause()
```

### `SpeakerClient`

All commands for a single speaker. Speaks UPnP/SOAP over HTTP on port 1400,
plus the local Control API WebSocket for audio clips.

```python
SpeakerClient(
    ip: str,
    *,
    port: int = 1400,
    uid: str = "",                              # RINCON uid; auto-fetched when needed
    timeout_seconds: float = 15.0,
    http_client: httpx2.AsyncClient | None = None,  # inject to share a connection pool
)

SpeakerClient.from_speaker(speaker, *, timeout_seconds=15.0, http_client=None)  # classmethod
```

Properties: `ip`, `port`, `uid`, `base_url`. Use it as an async context manager,
or call `await close()` yourself. A client constructed with an injected
`http_client` does not close that client.

HTTP client integrations now use `httpx2`. When upgrading from `httpx`, update
injected clients to `httpx2.AsyncClient()` and catch `httpx2` exceptions.
The packages define distinct client, response, and exception classes. HTTPX2
also uses the operating system's certificate trust store for HTTPS by default.

#### Transport control

| Method | Description |
| --- | --- |
| `await play()` / `await pause()` / `await stop()` | Basic transport |
| `await next()` / `await previous()` | Skip within the queue |
| `await seek(position)` | Seek inside the current track; `position` is an `"H:MM:SS"` string |
| `await seek_queue(position)` | Jump to a 1-based queue position |
| `await play_uri(uri, *, title="", radio=False)` | Set the transport URI and start playing. `radio=True` rewrites the URI to `x-rincon-mp3radio://` and generates stream metadata |
| `await open(value, *, title="", radio=False)` | Accepts a URI string or a `Favorite` and dispatches to `play_uri()` / `open_favorite()` |

#### Volume and mute

Speaker-level and group-level volume are separate controls. Group volume scales
every member of the group at once.

| Method | Returns | Description |
| --- | --- | --- |
| `await get_volume()` | `int` | 0–100 |
| `await set_volume(volume)` | `None` | Clamped to 0–100 |
| `await adjust_volume(delta)` | `int` | One relative request; the player clamps to 0–100 and returns the new volume |
| `await get_group_volume()` / `await set_group_volume(volume)` / `await adjust_group_volume(delta)` | | Same three operations for the whole group |
| `await get_mute()` | `bool` | |
| `await set_mute(muted)` | `None` | |
| `await toggle_mute()` | `bool` | Returns the new mute state |
| `await duck(duration_millis=None)` | `None` | Temporarily lowers playback so external audio can be heard; 1–60000 ms, defaults to the player's own 3000 ms |
| `await unduck()` | `None` | Ends ducking early |

Ducking attenuates by a fixed amount chosen by the player — it takes no target
volume. Use it when your integration plays audio *outside* of Sonos (a doorbell,
an intercom, a voice assistant on another device); audio clips already duck the
stream themselves. The duration is a safety net rather than a timer: if your
process dies before `unduck()`, the player restores playback on its own.

#### Status

| Method | Returns | Description |
| --- | --- | --- |
| `await now_playing()` | `PlaybackState` | Fetches transport and position concurrently; combines state, current `Track`, elapsed time, and duration |
| `await get_transport_info()` | `TransportInfo` | Raw `GetTransportInfo` result: `state` (`TransportState`), `status`, `speed` |
| `await get_position_info()` | `PositionInfo` | Raw `GetPositionInfo` result: track number, URI, duration, metadata, relative/absolute time |
| `await get_room_name()` | `str` | The speaker's zone name |
| `await get_zone_group_state()` | `str` | Raw zone group topology XML (used internally by discovery) |

#### Queue

| Method | Returns | Description |
| --- | --- | --- |
| `await queue(*, start=0, count=100)` | `list[Track]` | Paginated queue listing with 1-based `position` on each track |
| `await open(value, *, title="", radio=False, next_=False)` | `int \| None` | Plays a URI or `Favorite`; `next_=True` enqueues it next without replacing current playback and returns its queue position |
| `await enqueue_uri(uri, *, metadata="", next_=False, play=False)` | `int \| None` | Adds a URI to the queue; returns the assigned position. `next_=True` inserts after the current track, `play=True` jumps to it and starts playback |
| `await remove_queue_item(position)` | `None` | Removes one item by queue position |
| `await clear_queue()` | `None` | Empties the queue |

#### Playback modes

Sonos encodes shuffle and repeat in a single `PlayMode` string. The helpers
below read the current mode, flip one dimension, and write it back, so setting
shuffle preserves repeat and vice versa.

| Method | Returns | Description |
| --- | --- | --- |
| `await get_play_mode()` | `str` | Raw mode, e.g. `NORMAL`, `SHUFFLE`, `REPEAT_ONE` |
| `await set_play_mode(mode)` | `None` | Sets the raw mode |
| `await set_shuffle(enabled)` | `str` | Toggles shuffle, keeps repeat; returns the resulting mode |
| `await set_repeat(repeat)` | `str` | Takes `RepeatMode` or `"off"` / `"one"` / `"all"`, keeps shuffle; returns the resulting mode |
| `await get_crossfade()` / `await set_crossfade(enabled)` | `bool` / `None` | Crossfade between tracks |
| `await configure_sleep_timer(duration)` | `None` | `"H:MM:SS"` string, or `None` to cancel |

#### Favorites

| Method | Returns | Description |
| --- | --- | --- |
| `await favorites()` | `list[Favorite]` | Sonos Favorites (`FV:2`), with the DIDL metadata needed to play them |
| `await open_favorite(favorite)` | `None` | Sets the favorite as the transport URI and plays |

#### Grouping

| Method | Description |
| --- | --- |
| `await join(coordinator)` | Joins the group of a `SpeakerInfo` or RINCON uid — this speaker becomes a follower |
| `await unjoin()` | Leaves the group and becomes a standalone coordinator |

#### Line-in and TV

| Method | Description |
| --- | --- |
| `await line_in(source=None)` | Plays the analog line-in of `source` (a `SpeakerInfo`, a RINCON uid, or this speaker when omitted) |
| `await tv()` | Switches a soundbar to its TV/S-PDIF input; requires a client that knows its `uid` |

#### Audio clips

Audio clips play a short sound *over* whatever is currently playing and then
restore it — ideal for TTS and notification sounds. They use the player's local
Control API WebSocket, which targets the speaker's immutable player ID, so
discovery (or a `uid`) is required.

For PCM producers, `play_pcm()` accepts an `AsyncIterable[bytes]`, adds the
streaming WAVE header, feeds the clip, and waits for completion:

```python
async with SonosController() as sonos:
    kitchen = await sonos.speaker("Kitchen")
    await kitchen.prepare_audio()  # optional: prepare before starting the producer
    clip = await kitchen.play_pcm(
        pcm_chunks,
        sample_rate=24_000,
        channels=1,
        options=AudioClipOptions(app_id="my.voice-agent"),
    )
```

PCM bytes keep their original sample rate and channel layout. Samples are
interleaved, little-endian PCM (`sample_width=2` means signed PCM16; 8-bit PCM
uses unsigned samples). Arbitrary chunk boundaries are accepted, but the
complete stream must contain whole frames and at least one frame.
`prebuffer_seconds=0` starts the player with the header before waiting for the
first chunk. Positive values buffer that duration of PCM, excluding the header.
`timeout_seconds` (60 by default, `None` for no deadline) covers preparation,
production, and playback. Errors, cancellation, or timeout abort the clip and
release its stream. Cancellation of the lower-level wait methods alone still
leaves playback running.

`prepare_audio()` opens the Control API subscription and clip server without
playing sound. Repeated calls reuse those resources. The tuned
[`realtime_pcm_clip.py`](examples/realtime_pcm_clip.py) example still explicitly
converts 24 kHz mono to 48 kHz stereo, matching the measured startup comparison;
`play_pcm()` performs no implicit resampling.

```python
import asyncio

from sonosify import AudioClipOptions, ClipPriority, ClipType, SonosController


async def main():
    async with SonosController() as sonos:
        kitchen = await sonos.speaker("Kitchen")
        clip = await kitchen.play_audio_clip(
            "http://192.168.1.50:8000/tts/response.mp3",
            options=AudioClipOptions(
                app_id="com.example.voice-agent",
                name="Agent Voice",
                volume=30,
                priority=ClipPriority.HIGH,
                clip_type=ClipType.VOICE_ASSISTANT,
            ),
        )
        print(clip.id)


asyncio.run(main())
```

| Method | Returns | Description |
| --- | --- | --- |
| `await prepare_audio()` | `None` | Prepares identity, Control API subscription, and clip server without playing sound |
| `await play_pcm(chunks, *, options, sample_rate, channels=1, sample_width=2, prebuffer_seconds=0, timeout_seconds=60, local_host=None)` | `AudioClip` | Streams PCM to completion with automatic header, abort, and resource cleanup |
| `await play_audio_clip(stream_url=None, *, options, http_authorization=None)` | `AudioClip` | Schedules a clip. Omitting `stream_url` plays the built-in chime |
| `await play_audio_clip_data(audio, *, options, content_type=ClipContentType.WAV, local_host=None)` | `HostedAudioClip` | Hosts complete WAV or MP3 data temporarily and schedules it as a clip |
| `await stream_audio_clip(*, options, content_type=ClipContentType.WAV, prebuffer_bytes=0, local_host=None)` | `AudioClipStream` | Creates a push-based clip whose body can be written incrementally |
| `await cancel_audio_clip(clip_id)` | `None` | Cancels a scheduled or active clip |

Every way of playing a clip takes the same `AudioClipOptions`, an immutable model
you can build once and share between calls:

| Option | Default | Constraint |
| --- | --- | --- |
| `app_id` | required | 1–127 characters |
| `name` | `"sonosify"` | 1–64 characters |
| `volume` | `None` (the player's volume) | 0–100 |
| `priority` | `ClipPriority.LOW` | `LOW`, `HIGH` |
| `clip_type` | `None` | `ClipType`: `CHIME`, `CUSTOM`, `VOICE_ASSISTANT` |
| `led_behavior` | `ClipLEDBehavior.NONE` | `NONE`, `WHITE_LED_QUICK_BREATHING` |

Options are validated when the model is created and raise a Pydantic
`ValidationError`, which is a `ValueError`. `stream_url` must be an absolute
HTTP(S) URL and `http_authorization` at most 512 bytes; both are checked before
the request. `ClipContentType` names the hosted formats, `WAV` and `MPEG`.

The player must expose the `AUDIO_CLIP` capability, and it must be able to fetch
the supplied HTTP(S) URL itself. A client keeps its local command WebSocket open
so a subsequent `cancel_audio_clip` does not require another connection
handshake. If the player closes the socket, the next command reconnects.

For audio already available in memory, `play_audio_clip_data` lazily starts a
small HTTP server on the local machine and chooses the LAN address that routes
to the player. The returned handle distinguishes a successful HTTP fetch from
the terminal playback status reported by Sonos:

```python
handle = await kitchen.play_audio_clip_data(
    response.audio,
    content_type=ClipContentType.WAV,
    options=AudioClipOptions(
        app_id="com.example.voice-agent",
        name="Agent Voice",
        priority=ClipPriority.HIGH,
        clip_type=ClipType.VOICE_ASSISTANT,
    ),
)

await handle.wait_until_fetched(timeout_seconds=10)
clip = await handle.wait_until_finished(timeout_seconds=60)
print(clip.status)  # DONE, INTERRUPTED, DISMISSED, or ERROR
```

`local_host` can override the advertised address on machines with unusual
network routing. The temporary server and all remaining clip data are released
when the client closes. `HostedAudioClip.close()` can release one clip earlier.

For a TTS producer, stream PCM as an unbounded WAV body. `loadAudioClip` is
deferred until `prebuffer_bytes` have arrived, which gives the producer a buffer
against network jitter without waiting for the complete response:

```python
from sonosify import AudioClipOptions, streaming_wav_header

stream = await kitchen.stream_audio_clip(
    options=AudioClipOptions(
        app_id="com.example.voice-agent",
        name="Agent Voice",
        priority=ClipPriority.HIGH,
        clip_type=ClipType.VOICE_ASSISTANT,
    ),
    prebuffer_bytes=int(1.5 * sample_rate * channels * 2),
)
await stream.write(streaming_wav_header(sample_rate, channels))
async for pcm_chunk in tts_response:
    await stream.write(pcm_chunk)
await stream.end()
clip = await stream.wait_until_finished(timeout_seconds=60)
```

`write()` applies bounded backpressure. `end()` lets buffered playback finish;
`abort()` tears down the HTTP body and cancels a clip that has already loaded.
`wait_until_fetched()` reports when the player opens the HTTP request. Both
stream wait methods raise `NetworkError` when the stream closes, aborts, or
disconnects before the awaited event.
A timeout or cancellation of `wait_until_finished()` leaves playback running;
you can wait again, or call `abort()` to stop it. Stream data is released when
completion is confirmed or the stream or client is closed. The public clip
types and helpers are also importable from `sonosify.clip`.

#### Low-latency Realtime PCM

For an existing Realtime PCM stream, forward decoded
[`response.output_audio.delta`](https://developers.openai.com/api/docs/guides/realtime-conversations#working-with-audio-output-from-a-websocket)
bytes without writing a temporary file. End the input iterator at
`response.output_audio.done`; cancel the forwarding task to interrupt a turn.

Keep one `SpeakerClient` open across responses, and create the stream and write
its WAV header before waiting for the first PCM chunk. This overlaps the
identity lookup, WebSocket handshake, and HTTP fetch with model generation.
Use `prebuffer_bytes=0` for minimum added startup delay. Increase it only when
your producer needs more protection against delivery gaps.

[`examples/realtime_pcm_clip.py`](examples/realtime_pcm_clip.py) accepts raw
24 kHz mono signed 16-bit little-endian PCM. It incrementally converts it to
48 kHz stereo WAV using a stateful linear interpolator and duplicated channels.
The example needs no extra DSP dependency and preserves speech pitch and
duration. The output uses four times the PCM bandwidth (192 kB/s instead of
48 kB/s). It uses `ClipType.CUSTOM`, which was accepted by the tested Era 100.

Measurements on one Sonos Era 100 on 2026-10-28, with 20 ms chunks delivered at
realtime speed and an already primed HTTP stream (three trials each):

| Path | Median first PCM to reported `ACTIVE` |
| --- | --- |
| Original 24 kHz mono stream, no prebuffer | 357 ms |
| 24 kHz stereo format comparison, no prebuffer | 174 ms |
| 24 kHz mono through the 48 kHz stereo example | 91 ms |

These are player-status timestamps, not microphone measurements of audible
onset, and exclude model generation time. The format results suggest a
byte-based startup buffer on this device; they do not establish a fixed
latency guarantee for other players or firmware. With the `SpeakerClient`
already constructed, preparing the stream took about 200–240 ms on first use
and about 1 ms on later uses. The stream
write path was reduced from about 0.5 ms to 0.04 ms per 20 ms PCM chunk.
The 1.5-second prebuffer previously used by the generic streaming example
added about 1.5 seconds before `ACTIVE`; its default is now 100 ms.

Repeat the measurements on one selected speaker, or play a raw PCM file with
realtime pacing:

```powershell
uv run python examples/measure_clip_latency.py --ip 192.168.1.20 --formats 24000:1 24000:2 48000:2 --repeat 3 --output latency.json
uv run python examples/realtime_pcm_clip.py speech.pcm --ip 192.168.1.20 --volume 8
```

### Live events

Live updates use Sonos UPnP event subscriptions. `EventSubscription` starts a
local HTTP callback server, subscribes the speaker to it, and yields parsed
events — your OS firewall may ask whether Python can accept incoming
connections.

Register handlers with `on()` and let `run()` do the dispatching. Handlers are
selected by event class, may be sync or async, and run in registration order:

```python
import asyncio

from sonosify import AVTransportEvent, RenderingControlEvent, SonosController


async def main():
    async with (
        SonosController() as sonos,
        sonos.watch("Kitchen") as watcher,
    ):

        @watcher.on(AVTransportEvent)
        def transport(event):
            print(event.transport_state, event.track.title if event.track else "")

        @watcher.on(RenderingControlEvent)
        async def rendering(event):
            print(event.volume, event.muted)

        await watcher.run()


asyncio.run(main())
```

`@watcher.on(A, B)` registers one handler for several event classes, and
`@watcher.on()` receives everything. The iterator form still works if you prefer
`match` over handlers:

```python
async for event in watcher:
    match event:
        case AVTransportEvent(transport_state=state):
            print(state)
```

`SonosController.watch()` manages the subscription within the open controller.
`SpeakerClient.watch()` returns a caller-owned `EventSubscription`; use its own
`async with` block to unsubscribe and release the callback server.

| Member | Description |
| --- | --- |
| `async with subscription` | Starts the callback server and subscribes; unsubscribes and shuts down on exit |
| `@subscription.on(*event_types)` | Registers a handler; no arguments means every event |
| `await run()` | Starts if needed, then dispatches every incoming event to the handlers, indefinitely |
| `async for event in subscription` | Yields events as they arrive, indefinitely |
| `await next_event(*, timeout_seconds=None)` | Single event, optionally bounded by a timeout (raises `TimeoutError`) |
| `events(*, timeout_seconds=None)` | Async iterator form of `next_event()` |
| `await start()` / `await close()` | Manual lifecycle, if you are not using `async with` |
| `services` / `subscribed_services` | The services you asked for, and the ones the player actually accepted |
| `connected` / `failing_services` | Whether every subscription is currently being renewed, and which ones are not |

Subscriptions are renewed automatically at half their `timeout_seconds`, so a
watcher keeps running past the player's subscription lifetime.

#### Staying up

A watcher is meant to run for as long as your process does, so nothing short of
cancellation ends it:

- A handler that raises is logged to the `sonosify.events` logger; the remaining
  handlers still see the event and dispatch continues.
- A failed renewal — speaker rebooting, Wi-Fi gone, cable pulled — does not end
  the renewal loop. It retries with a 5 s to 60 s backoff until the player
  answers again, then re-subscribes and returns to the normal half-life rhythm.
- UPnP has no disconnect notification, so the subscription raises none either:
  it emits `SubscriptionLost` once per outage and `SubscriptionRestored` when
  every service is renewing again. Both are ordinary events, so handle them like
  any other. Events emitted while the player was unreachable are gone for good;
  treat `SubscriptionRestored` as a cue to re-read the state you care about.

```python
@watcher.on(SubscriptionLost)
def dropped(event: SubscriptionLost) -> None:
    print("lost", event.affected_services, event.error)

@watcher.on(SubscriptionRestored)
async def back(event: SubscriptionRestored) -> None:
    kitchen = await sonos.speaker("Kitchen")
    print("back", await kitchen.now_playing())
```

An outage is noticed on the next renewal, so within half of `timeout_seconds`
(150 s by default). Pass a smaller `timeout_seconds` if you need to hear about
it sooner.

No player implements every service — a speaker answers `SUBSCRIBE` on the
soundbar-only `HTControl` with `503`. Those services are skipped and listed in
`subscribed_services`; only if the player accepts nothing at all does `start()`
raise `SubscriptionError`. That makes `services=ALL_SERVICES` safe on any model.

#### Event types

Every service Sonos documents with evented state variables has its own frozen
model. All of them carry `service`, the raw `values` dict, `sequence`, and `sid`;
the typed fields below are the documented state variables of that service, and
anything not modelled stays available in `values`. Every field is optional
because a NOTIFY only carries the variables that actually changed.

| `EventService` | Type | Typed fields include |
| --- | --- | --- |
| `AV_TRANSPORT` | `AVTransportEvent` | `transport_state`, `play_mode`, `crossfade`, `track`, `next_track`, `enqueued_track`, `number_of_tracks`, `transport_actions`, `alarm_running` |
| `RENDERING_CONTROL` | `RenderingControlEvent` | `volume`, `muted`, `bass`, `treble`, `loudness`, `night_mode`, `dialog_level`, `sub_enabled`, `surround_enabled`, `trueplay_enabled` |
| `GROUP_RENDERING_CONTROL` | `GroupRenderingControlEvent` | `group_volume`, `group_muted`, `group_volume_changeable` |
| `QUEUE` | `QueueEvent` | `update_id`, `queue_owner_id`, `curated` |
| `CONTENT_DIRECTORY` | `ContentDirectoryEvent` | `system_update_id`, `container_update_ids`, `favorites_update_id`, `share_index_in_progress` |
| `ZONE_GROUP_TOPOLOGY` | `ZoneGroupTopologyEvent` | `zone_group_state`, `zone_group_id`, `zone_player_uuids_in_group`, `available_software_update` |
| `DEVICE_PROPERTIES` | `DevicePropertiesEvent` | `zone_name`, `icon`, `invisible`, `orientation`, `mic_enabled`, `wifi_enabled`, `supports_audio_clip` |
| `ALARM_CLOCK` | `AlarmClockEvent` | `alarm_list_version`, `time_zone`, `time_server`, `time_format` |
| `AUDIO_IN` | `AudioInEvent` | `audio_input_name`, `line_in_connected`, `playing`, `left_line_in_level` |
| `HT_CONTROL` | `HTControlEvent` | `ir_repeater_state`, `remote_configured`, `tos_link_connected` |
| `GROUP_MANAGEMENT` | `GroupManagementEvent` | `group_coordinator_is_local`, `local_group_uuid`, `reset_volume_after` |
| `MUSIC_SERVICES` | `MusicServicesEvent` | `service_list_version` |
| `SYSTEM_PROPERTIES` | `SystemPropertiesEvent` | `customer_id`, `update_id`, `voice_update_id` |
| `VIRTUAL_LINE_IN` | `VirtualLineInEvent` | `transport_state`, `current_track_uri` |
| `RENDERER_CONNECTION_MANAGER` | `RendererConnectionManagerEvent` | `source_protocol_info`, `sink_protocol_info`, `current_connection_ids` |
| `SERVER_CONNECTION_MANAGER` | `ServerConnectionManagerEvent` | same three, for the MediaServer side |
| — | `UnknownSonosEvent` | Fallback for a service this library does not model |

`SonosEvent` is the base class of all of them, so `@watcher.on(SonosEvent)`
matches everything and `event.values` is always available. `DEFAULT_SERVICES`
subscribes to `AV_TRANSPORT` and `RENDERING_CONTROL`; pass `ALL_SERVICES` to
`watch(services=...)` for the full set. `TransportState` enumerates `PLAYING`,
`PAUSED_PLAYBACK`, `STOPPED`, `TRANSITIONING`, and the remaining UPnP states;
`PlayMode` enumerates `NORMAL`, `SHUFFLE`, `REPEAT_ALL`, and the rest.

Values are coerced leniently: unknown enum members, non-numeric numbers, and
malformed flags become `None` rather than raising. For stereo pairs, the typed
field holds the `Master` channel and the other channels stay in `values` under
`Volume:LF`-style keys.

### Data models

Data models and shared playback enums live in `sonosify.models` and are also
importable from `sonosify`. `RepeatMode` names the `off`, `one`, and `all`
options accepted by `set_repeat()`. All data models are frozen Pydantic models.

| Model | Fields |
| --- | --- |
| `SpeakerInfo` | `ip`, `room_name`, `uid`, `zone_name`, `coordinator_uid`, `is_coordinator`, `invisible`, `port` |
| `Group` | `id`, `coordinator_uid`, `members`, plus a `coordinator` property |
| `Track` | `title`, `creator`, `album`, `uri`, `album_art_uri`, `duration`, `position` |
| `PlaybackState` | `state`, `track`, `relative_time`, `absolute_time`, `track_duration` |
| `Favorite` | `title`, `uri`, `metadata`, `album_art_uri` |
| `AudioClip` | `id`, `name`, `app_id`, `priority`, `clip_type`, `status`, `error_code` |
| `TransportInfo` | `state` (`TransportState`), `status`, `speed` |
| `PositionInfo` | `track`, `track_uri`, `track_duration`, `track_metadata`, `relative_time`, `absolute_time` |

### Errors

Every error derives from `SonosifyError` and exposes `error_details()`, a
dictionary with a stable machine-readable `code`.

| Error | Raised when | Extra |
| --- | --- | --- |
| `DiscoveryError` | SSDP found nothing, or no device metadata could be parsed | |
| `SpeakerNotFoundError` | No speaker matches the room name or IP | `query` |
| `AmbiguousSpeakerError` | A room name matches several speakers | `query`, `matches` |
| `NetworkError` | A speaker was unreachable or the HTTP request failed | |
| `UPnPError` | The speaker rejected a SOAP action | `code`, `description` |
| `SubscriptionError` | The speaker accepted none of the requested event subscriptions | `services` |
| `LocalAPIError` | The local WebSocket API returned an error | `response` |
| `UnsupportedFeatureError` | The player does not support the requested feature | |

## Examples

Runnable scripts for every area of the API are in [`examples/`](examples/):

```powershell
uv run python examples/discover.py
uv run python examples/now_playing.py Kitchen
uv run python examples/watch.py Kitchen
uv run python examples/play_radio.py Kitchen https://example.com/live.mp3 "Example Radio"
uv run python examples/local_audio_clip.py --volume 30  # uses SONOS_IP_ADDRESS
uv run python examples/resume_playback.py Kitchen
uv run python examples/volume.py Kitchen 25
uv run python examples/duck_playback.py --seconds 10  # uses SONOS_IP_ADDRESS
uv run python examples/favorites.py Kitchen
uv run python examples/favorites.py Kitchen "Jazz FM"
uv run python examples/track_queue.py Kitchen
uv run python examples/track_queue.py Kitchen add "x-rincon-mp3radio://example.com/live.mp3"
uv run python examples/groups.py
uv run python examples/group.py join Kitchen "Living Room"
uv run python examples/group.py leave Kitchen
uv run python examples/playback_modes.py Kitchen shuffle on
uv run python examples/playback_modes.py Kitchen sleep 0:30:00
```

## Changelog

Notable and breaking changes are listed in [CHANGELOG.md](CHANGELOG.md).

## Contributing

Bug reports and pull requests are welcome. See
[CONTRIBUTING.md](CONTRIBUTING.md) for the development setup, test/lint
commands, and what CI checks on every push.

## License

MIT — see [LICENSE](LICENSE).
