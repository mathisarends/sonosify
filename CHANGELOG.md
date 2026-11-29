# Changelog

Notable changes to sonosify. The project is pre-1.0: minor releases may break the
API, and every break is listed here with its migration.

## Unreleased

## 0.6.0 - 2026-11-29

### Breaking changes

- `SonosController.watch()` and `SpeakerClient.watch()` now return async
  generators of typed events. Use `async for event in controller.watch(room)`
  in place of the subscription context and its `on()` and `run()` methods.
  Use `contextlib.aclosing()` to end a stream early while keeping the controller
  or client open.
- Remove the `timeout_seconds` argument from both `watch()` methods. Drop it
  from existing calls. Sonosify now manages the five-minute subscription and its
  renewal schedule internally. To bound the wait for an event, use
  `asyncio.timeout()` around the read.
- `await controller.speakers()` now returns managed `SpeakerClient` objects.
  Individual room lookups reuse the same clients. For metadata, use
  `system = await controller.discover()` and read `system.speakers`.
  The metadata type is now `SpeakerInfo`. The previous names `SonosClient`
  and `Speaker` remain importable as aliases.
- `SonosController.client()` is now `speaker()` and no longer takes `coordinator`.
  Use `await controller.speaker(room)` and move `async with` from the speaker to
  the controller, which must be open for every operation. Speakers keep their
  room identity; playback, queue, and group volume commands go to the group
  coordinator automatically.
- HTTP clients use `httpx2` instead of `httpx`. Pass `httpx2.AsyncClient()` as
  `http_client` and catch `httpx2` exceptions; the classes of the two packages are
  distinct. HTTPS now uses the operating system's certificate trust store.
- `SonosSystem.client()` is deprecated and still targets the coordinator by
  default. Use `await controller.speaker(room)` to control a room. To migrate
  a call that specifically targets the coordinator, pass
  `system.coordinator_for(system.find(room))` to `SpeakerClient.from_speaker()`.

- **Audio clip options are one value object.** `play_audio_clip()`,
  `play_audio_clip_data()`, and `stream_audio_clip()` take a required
  keyword-only `options: AudioClipOptions` instead of the separate `app_id`, `name`,
  `volume`, `priority`, `clip_type`, and `led_behavior` arguments.

  ```python
  # before
  await client.play_audio_clip(url, app_id="com.example.agent", volume=30)

  # after
  from sonosify import AudioClipOptions

  await client.play_audio_clip(
      url, options=AudioClipOptions(app_id="com.example.agent", volume=30)
  )
  ```

  Invalid options now fail when the object is created, with a Pydantic
  `ValidationError`. It is still a `ValueError`, but its message differs.

- **Durations carry their unit in the name.** Every `timeout` is now
  `timeout_seconds`, with unchanged values and defaults:

  | Before | After |
  | --- | --- |
  | `SonosClient(timeout=)`, `SonosClient.from_speaker(timeout=)` | `timeout_seconds=` |
  | `SonosController(timeout=, discovery_timeout=)` and the properties of the same names | `timeout_seconds`, `discovery_timeout_seconds` |
  | `SonosSystem(timeout=)`, `SonosSystem.timeout` | `timeout_seconds` |
  | `discover(timeout=, discovery_timeout=)` | `timeout_seconds=`, `discovery_timeout_seconds=` |
  | `HostedAudioClip` and `AudioClipStream`: `wait_until_fetched(timeout=)`, `wait_until_finished(timeout=)` | `timeout_seconds=` |
  | `sonosify.client.DEFAULT_TIMEOUT` | `DEFAULT_TIMEOUT_SECONDS` |

- **`PlayMode` and `TransportState` are no longer re-exported from
  `sonosify.events`.** Import them from `sonosify`.
- **Event internals moved.** `sonosify.events.models` keeps the event classes;
  `EventService`, `ALL_SERVICES`, `DEFAULT_SERVICES`, `normalize_service()`, and
  `require_service()` live in `sonosify.events.services`, and `event_type()` and
  `event_path()` in `sonosify.events.registry`. Imports of the public names from
  `sonosify` and `sonosify.events` are unaffected.
- **`sonosify.events.parsing.parse_last_change()` is private.** Use
  `parse_notify_event()`, whose event carries the same data in `values`.
- **`sonosify` and its subpackages no longer define `__all__`.** A star import
  therefore also brings in the submodule names; import the names you use.
- `SonosClient` routes group commands through the new `resolve_transport` callable
  passed to its constructor, replacing the private `_transport_resolver` attribute.
- `sonosify.clip.server` no longer contains the hosted and streamed audio types, and
  `AudioClipServer.add()` takes one of them instead of bytes and a content type.

### Fixed

- PCM production can start while the player acknowledges the WAV header.
  Early terminal clip events stop the producer even when the HTTP queue is full.
- A prepared clip stream restores its status subscription when the WebSocket
  reconnects before the clip loads.
- Coordinator resolution keeps the selected speaker when its identity is missing.

### Added

- `SpeakerClient.play_pcm()` plays PCM from an async iterator over current
  playback. Call `prepare_audio()` in advance to reduce startup delay.
- GitHub Releases can publish verified wheels and source distributions to PyPI
  with Trusted Publishing and build attestations.
- `AudioClipOptions` and `ClipContentType`. `content_type` still accepts the plain
  strings `"audio/wav"` and `"audio/mpeg"`.
- `LocalAPIError` is importable from `sonosify`.
- [smelt](https://github.com/mathisarends/smelt) 0.21.0 enforces the architecture
  and conventions in `smelt.yml` locally, in pre-commit, and in CI. Its agent skill
  is checked in under `.agents/skills/smelt/`.

### Changed

- Clip playback moved from `SonosClient` into `sonosify.clip.player`, SSDP search and
  topology parsing out of `sonosify.discovery`, and event services out of the event
  models. Both copies of the local address lookup are one helper.
- No module name starts with an underscore. `sonosify._parsing`, `_playback`, and
  `_protocol` are now `parsing`, `playback`, and `protocol`; everything in them is
  still private.
- Closing a client stops its clip server before its WebSocket.
- The tests run as native coroutines with `pytest-asyncio`.
