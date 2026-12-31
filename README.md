# 🔊 sonosify

![CI](https://github.com/mathisarends/sonosify/actions/workflows/ci.yml/badge.svg)
![Python](https://img.shields.io/badge/python-3.13%20%7C%203.14-blue)
![PyPI](https://img.shields.io/pypi/v/sonosify)
![License](https://img.shields.io/badge/license-MIT-informational)

Async Python API for Sonos speakers. Find a room by name, control it, react to
what it does, and play your own audio over the music. Everything talks directly
to the speakers on your local network: no cloud account, no API keys.

## Quickstart

Requires Python 3.13 or 3.14 and speakers on the same network. Discovery uses
UDP multicast.

```powershell
uv add sonosify
# or: pip install sonosify
```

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

## Control a room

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

- Volume, mute, and clips apply to the room. Playback, queue, and group volume go
  to its group coordinator. Regrouping in the Sonos app takes up to five seconds to
  be noticed.
- The controller returns the same client for the same room and closes everything
  with the `async with` block.
- `sonos.speaker(ip="192.168.1.42")` skips discovery. `SpeakerClient("192.168.1.42")`
  works without a controller and targets exactly that device.
- `discover()` returns a `SonosSystem`, a snapshot of speakers and groups.
- `room_name` is empty without discovery; `get_room_name()` asks the speaker.
- `seek` takes a position as `H:MM:SS`.
- `open_favorite` appends playlists and albums to the queue. Shortcuts into a music
  service have no audio and raise `UnsupportedFeatureError`.

## React to live events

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

Speakers connect back to your machine, so your firewall must allow it. The
[events guide](https://github.com/mathisarends/sonosify/blob/main/docs/events.md)
covers services, partial events, and lost subscriptions.

## Play audio over the music

A clip plays over the current music and restores it afterwards, which suits
text-to-speech, voice agents, and notifications.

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

The [audio clip guide](https://github.com/mathisarends/sonosify/blob/main/docs/audio-clips.md)
covers URLs, files, streams, and playback timing.

## Handle errors

Every error that sonosify raises itself derives from `SonosifyError`.
`error_details()` returns a record with a stable `code`. Invalid arguments raise
`InvalidArgumentError`, also a `ValueError`; closed clients, controllers, and streams
raise `LifecycleError`. Clip timeouts raise `TimeoutError`.

## More

[Examples](https://github.com/mathisarends/sonosify/tree/main/examples) ·
[Changelog](https://github.com/mathisarends/sonosify/blob/main/CHANGELOG.md) ·
[Contributing](https://github.com/mathisarends/sonosify/blob/main/CONTRIBUTING.md) ·
[Design notes](https://github.com/mathisarends/sonosify/blob/main/docs/design-notes.md) ·
[MIT License](https://github.com/mathisarends/sonosify/blob/main/LICENSE)
