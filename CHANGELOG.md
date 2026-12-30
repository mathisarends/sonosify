# Changelog

Notable changes to sonosify. The project is pre-1.0: minor releases may break the
API, and every break is listed here with its migration.

## Unreleased

### Changed

- `sonosify`, `sonosify.clip` and `sonosify.events` define `__all__`, so a star import
  binds only the public names and no longer submodules such as `client`.

## 0.8.0 - 2026-12-27

### Added

- `AudioClipStream` and `HostedAudioClip` now offer `wait_until_active()` and a
  `timing` snapshot. `AudioClipTiming` records the first HTTP GET, player-reported
  start and terminal status in local monotonic seconds.

### Changed

- The event subscription logs an unexpected error while it follows its group
  coordinator with a traceback. An unreachable player stays a one-line warning.
- `discover()` skips a player that does not answer, but no longer hides other
  exceptions while it reads the household.

### Fixed

- A player reply that is not a valid message no longer leaves the clip WebSocket
  open. The next command, or closing the client, closes that connection.

## 0.7.0 - 2026-12-24

### Breaking changes

- The aliases `SonosClient` and `Speaker` are gone. They were the names from before
  0.6.0.

  ```python
  # before
  from sonosify import SonosClient, Speaker

  # after
  from sonosify import SpeakerClient, SpeakerInfo
  ```

- `error_details()` returns an `ErrorDetails` record instead of a dictionary. Read its
  fields, or dump it to get the previous dictionary. `sonos_code` is always a string.

  ```python
  # before
  code = error.error_details()["code"]
  payload = error.error_details()
  # after
  code = error.error_details().code
  payload = error.error_details().model_dump(mode="json", exclude_none=True)
  ```

- Using a client, controller, or clip stream outside its lifetime raises
  `LifecycleError` instead of `RuntimeError`: a closed client, a controller that is not
  open or opened twice, and a clip stream that has ended, was closed, or is not loaded.

  ```python
  # before
  except RuntimeError: ...
  # after
  except LifecycleError: ...
  ```

- Invalid arguments raise `InvalidArgumentError`. It is a `ValueError`, so
  `except ValueError` keeps working, but it and `LifecycleError` are also
  `SonosifyError`s. If `except SonosifyError` is meant for failures of players and the
  network only, handle the two before it.

  ```python
  # before
  except SonosifyError: retry()
  # after
  except (InvalidArgumentError, LifecycleError): raise
  except SonosifyError: retry()
  ```

- `soap_call()` in `sonosify.soap` takes `action` and `args` by keyword only.

  ```python
  # before
  await soap_call(http, url, urn, "Play", {"Speed": "1"})
  # after
  await soap_call(http, url, urn, action="Play", args={"Speed": "1"})
  ```

- `LocalAPIError(response=)` and `soap_call(args=)` in `sonosify.soap` no longer accept
  `None`. Omit the argument instead. `LocalAPIError` copies the response, so a later
  change of the passed dictionary does not reach the error.
- `SonosEvent.values` is annotated as `Mapping[str, str]`, because events are frozen. A
  type checker rejects writes to it; copy it with `dict(event.values)` to change it.
- `set_mute()`, `set_shuffle()`, and `set_crossfade()` take their flag by keyword only.

  ```python
  # before
  await speaker.set_mute(True)
  await speaker.set_shuffle(False)
  # after
  await speaker.set_mute(muted=True)
  await speaker.set_shuffle(enabled=False)
  ```

- `PlaybackState.state` is a `TransportState`, or `None` instead of `""` when the
  player reports an unknown state. Comparisons with strings such as `"PLAYING"` keep
  working; replace checks for `""` with `is None`.
- `get_play_mode()`, `set_shuffle()`, and `set_repeat()` return a `PlayMode`, which is
  still a string. `set_play_mode()` raises `ValueError` for an unknown mode without
  asking the player, and `get_play_mode()` raises `LocalAPIError` if the player reports
  one.
- Unexpected HTTP statuses raise `NetworkError` instead of `httpx2.HTTPStatusError`,
  which remains available as its `__cause__`. Unreadable SOAP and clip responses raise
  `LocalAPIError` instead of a parser or validation error, and a player without a route
  raises `NetworkError` instead of `OSError`.
- `open_favorite()` and `open()` raise `UnsupportedFeatureError` for favorites without a
  URI, which are shortcuts into a music service. They used to send the player an empty
  source.
- `pydantic-settings` is no longer installed with sonosify, which never imported it.
  Add it to your own dependencies if you use it.

### Fixed

- Event streams retry transient subscription failures during partial startup and
  report when the affected services recover.
- Clients opened by IP receive their device ID and room name from discovery,
  including when discovery finishes after the client was created.
- Controller handles opened by IP resolve the group coordinator for playback,
  queue, and group volume commands even before discovery.
- A delayed group-state response no longer overwrites a newer discovery result or
  redirects a pending command to the previous coordinator.

- Discovery finds speakers on systems that map the hostname to `127.0.1.1`, such as
  Debian, Ubuntu, and Raspberry Pi OS.
- Playback, queue, and group volume commands follow group changes. `join()` and
  `unjoin()` take effect immediately, changes made elsewhere within five seconds.
  If the addressed room cannot be reached for this check, the command fails with
  `NetworkError` rather than reaching the wrong room.
- `watch()` on a speaker of a `SonosController` receives playback, queue, and group
  volume events from the group coordinator and moves along when it changes. Events of a
  grouped room used to lack the current track.
- Closing an event stream takes seconds instead of minutes if the speaker is gone, and
  no longer waits for idle connections to the callback server. Renewals run
  concurrently and respect the client's `timeout_seconds`.
- The event callback server rejects requests to unknown paths and oversized or stalled
  requests. Other hosts on the network could inject events.
- Favorites carry the metadata that the player needs to start them. Playlists and albums
  are appended to the queue and played from there.
- Preparing audio clips no longer looks up the local host in DNS, which could freeze the
  event loop on macOS and on networks with a slow resolver.
- `queue()` includes the creator, album, and duration of each track.
- `adjust_group_volume()` adjusts the volume in one step on the player, so concurrent
  adjustments no longer overwrite each other.

- `play_pcm()` no longer hides unexpected errors while it cancels a failed clip. Only a
  `SonosifyError` of the cancellation gives way to the error of the audio producer.

### Added

- `SpeakerClient.room_name`, the room name from discovery, without a request.
- `py.typed`: type checkers use the annotations of the package. CI checks them with
  mypy in strict mode.

### Changed

- The package metadata links to the repository, changelog, and issues. The source
  distribution no longer contains the banner image.
- `LocalAPIError.from_response()` is annotated with `Self`, so a subclass gets
  its own type.
- The reasons behind the workarounds for Sonos players moved from source comments to
  `docs/design-notes.md`, and usage notes from docstrings to the README.
- Development uses Smelt 0.34.0 and its house policy, with copies of the shared Smelt
  and Ruff settings in the repository. `smelt.yml` keeps only what the project
  adds, and the README, CONTRIBUTING.md, and `docs/` have word budgets and a paragraph
  limit. Module names may have at most two parts, and modules imported
  together may not share a filename prefix. Duplicate `StrEnum` classes, repeated
  `Annotated` parameter types, mutually exclusive boolean parameters, and mutable
  fields on frozen Pydantic models are errors, as are test modules that import each
  other and methods that name their own class instead of returning `Self`.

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
