# 🔊 sonosify

![CI](https://github.com/mathisarends/sonosify/actions/workflows/ci.yml/badge.svg)
![Python](https://img.shields.io/badge/python-3.13%20%7C%203.14-blue)
![PyPI](https://img.shields.io/pypi/v/sonosify)
![License](https://img.shields.io/badge/license-MIT-informational)

Async Python API for Sonos speakers. Find a room by name, control it, react to
what it does, and play your own audio over the music. Everything talks directly
to the speakers on your local network: no cloud account, no API keys.

## Installation

Requires Python 3.13 or 3.14 and speakers on the same network. Discovery uses
UDP multicast.

```powershell
uv add sonosify
# or: pip install sonosify
```

## Quickstart

```python
import asyncio

from sonosify import SonosController


async def main():
    async with SonosController() as sonos:
        kitchen = await sonos.speaker("Kitchen")
        await kitchen.set_volume(25)
        await kitchen.play()
        print(await kitchen.now_playing())

        for speaker in await sonos.speakers():
            print(speaker.room_name, await speaker.get_volume())


asyncio.run(main())
```

## How it works

| Type | Role |
| --- | --- |
| `SonosController` | Your household. Discovers speakers on first use and owns their connections |
| `SpeakerClient` | One room. Carries every command |
| `SonosSystem` | Snapshot of speakers and groups, returned by `discover()` |

**Address rooms and let the controller handle groups.** Volume, mute, and audio
clips apply to the room you asked for. Playback, queue, and group volume go to
its group coordinator automatically, also after the groups changed. Changes made
elsewhere, such as in the Sonos app, take up to five seconds to be noticed.

**The controller owns its speakers.** Asking for the same room twice returns the
same client. All clients, connections, and event streams close with the
`async with` block.

If you already know the address, `await sonos.speaker(ip="192.168.1.42")` skips
discovery. `SpeakerClient("192.168.1.42")` works without a controller and targets
exactly that device.

## What a speaker can do

| Area | Methods |
| --- | --- |
| Playback | `play`, `pause`, `stop`, `next`, `previous`, `seek`, `now_playing` |
| Sources | `open`, `play_uri`, `favorites`, `open_favorite`, `line_in`, `tv` |
| Volume | `get_volume`, `set_volume`, `adjust_volume` |
| Group volume | `get_group_volume`, `set_group_volume`, `adjust_group_volume` |
| Mute and ducking | `get_mute`, `set_mute`, `toggle_mute`, `duck`, `unduck` |
| Queue | `queue`, `enqueue_uri`, `seek_queue`, `remove_queue_item`, `clear_queue` |
| Modes | `set_shuffle`, `set_repeat`, `set_crossfade`, `configure_sleep_timer` |
| Groups | `join`, `unjoin` |
| Audio clips | `play_pcm`, `play_audio_clip`, `play_audio_clip_data`, `stream_audio_clip` |
| Events | `watch` |

- `seek` takes a position within the track as `H:MM:SS`.
- `room_name` is the name from the last discovery and empty without one;
  `get_room_name()` asks the speaker.
- `open_favorite` appends playlists and albums to the queue and plays them from
  there. Favorites that are mere shortcuts into a music service have no audio of
  their own and raise `UnsupportedFeatureError`.

## Live events

`watch()` streams typed events as they happen. By default it covers playback and
volume; pass `services=ALL_SERVICES` for all supported services.

```python
import asyncio

from sonosify import AVTransportEvent, RenderingControlEvent, SonosController


async def main():
    async with SonosController() as sonos:
        async for event in sonos.watch("Kitchen"):
            match event:
                case AVTransportEvent(transport_state=state, track=track):
                    print(state, track.title if track else "")
                case RenderingControlEvent(volume=volume, muted=muted):
                    print(volume, muted)


asyncio.run(main())
```

- **Events match the room's commands.** Playback, queue, and group volume events come
  from the group coordinator and follow it when the groups change.
- **Fields can be `None`.** An event only carries the values that changed.
- **`values` keeps everything.** It holds the raw payload, including variables without
  a typed field and the channels of a stereo pair, such as `Volume:LF`.
- **Subscriptions renew themselves.** If renewal fails, the stream yields
  `SubscriptionLost`, then `SubscriptionRestored` once it recovers. Events in
  between are lost, so re-read the state you need.
- **Stopping early:** wrap the stream in `contextlib.aclosing()` to unsubscribe
  as soon as you `break`.
- **Speakers connect back to your machine.** Your firewall must allow it. Set
  `callback_host` or `callback_port` if the automatic choice does not fit.

## Audio clips

A clip plays over the current music and restores it afterwards, which suits
text-to-speech, voice agents, and notifications. Pick a method by where the
audio comes from:

| Your audio | Method |
| --- | --- |
| PCM chunks from an async iterator | `play_pcm` |
| A URL the speaker can reach | `play_audio_clip` (without a URL: built-in chime) |
| A complete WAV or MP3 in memory | `play_audio_clip_data` |
| A stream you write to yourself | `stream_audio_clip` |

```python
from collections.abc import AsyncIterable

from sonosify import AudioClipOptions, ClipPriority, SonosController


async def speak(pcm_chunks: AsyncIterable[bytes]) -> None:
    async with SonosController() as sonos:
        kitchen = await sonos.speaker("Kitchen")
        await kitchen.play_pcm(
            pcm_chunks,
            sample_rate=24_000,
            options=AudioClipOptions(
                app_id="com.example.voice-agent",
                volume=30,
                priority=ClipPriority.HIGH,
            ),
        )
```

`play_pcm` expects interleaved little-endian PCM, 16-bit mono by default. It
waits until playback ends and aborts the clip on errors, cancellation, or
timeout. `timeout_seconds` covers the whole clip and defaults to 60; pass `None`
for longer audio. Call `prepare_audio()` ahead of time to cut the startup delay
of the first clip.

If your audio plays outside of Sonos, `duck()` lowers the music meanwhile and
`unduck()` restores it.

### When does the speaker start playing?

The handles from `stream_audio_clip()` and `play_audio_clip_data()` expose the
same timing API. For example, measure the delay between the speaker requesting
a WAV file and reporting playback:

```python
clip = await kitchen.play_audio_clip_data(wav_bytes, options=options)
try:
    active_at = await clip.wait_until_active(timeout_seconds=5)
    requested_at = clip.timing.requested_at
    if active_at is not None and requested_at is not None:
        print(f"GET to ACTIVE: {(active_at - requested_at) * 1000:.0f} ms")
    result = await clip.wait_until_finished(timeout_seconds=30)
finally:
    clip.close()
```

`clip.timing` returns an immutable `AudioClipTiming` snapshot. Its fields use
local `time.monotonic()` seconds and stay `None` until observed.

| Field | First observation |
| --- | --- |
| `requested_at` | HTTP GET for this clip |
| `active_at` | The player reports `ACTIVE` for this clip ID |
| `finished_at` | The player reports `DONE`, `DISMISSED`, `INTERRUPTED`, or `ERROR` |

`wait_until_active()` returns the recorded time even if you start waiting later.
It returns `None` if the clip ends without a reported start. When streaming,
keep writing audio while you wait so the player can fill its buffer.

The player report includes network delay. For echo cancellation, use it as
a starting estimate and refine it against the microphone signal.

## Errors

Every error that sonosify raises itself derives from `SonosifyError`. Its
`error_details()` returns an `ErrorDetails` record with a stable machine-readable
`code`; `error_details().model_dump(mode="json", exclude_none=True)` turns it into JSON
data.

- Players and the network: `NetworkError`, `LocalAPIError`, `UPnPError`,
  `DiscoveryError`, `SpeakerNotFoundError`, and others.
- Invalid arguments: `InvalidArgumentError`. It is also a `ValueError`, which is what
  Python and Pydantic raise for unknown enum values and invalid options.
- Using a closed client, controller, or stream: `LifecycleError`.

Elapsed timeouts of clip methods raise `TimeoutError`.

The package ships its type information (`py.typed`).

## Examples

[`examples/`](https://github.com/mathisarends/sonosify/tree/main/examples) has runnable scripts, including low-latency PCM
streaming. Usage is at the top of each file.

```powershell
uv run python examples/discover.py
uv run python examples/now_playing.py Kitchen
uv run python examples/watch.py Kitchen
uv run python examples/group.py join Kitchen "Living Room"
```

## More

[Changelog](https://github.com/mathisarends/sonosify/blob/main/CHANGELOG.md) ·
[Contributing](https://github.com/mathisarends/sonosify/blob/main/CONTRIBUTING.md) ·
[Design notes](https://github.com/mathisarends/sonosify/blob/main/docs/design-notes.md) ·
[MIT License](https://github.com/mathisarends/sonosify/blob/main/LICENSE)
