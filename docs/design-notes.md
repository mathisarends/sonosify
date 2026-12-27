# Design notes

Sonos speakers have quirks that the code works around, and some code looks odd
without knowing them. The source has no comments, so the reasons are here. Add a
note when you add such code, and back it with a test where one is possible.

## Finding players (`network.py`, `ssdp.py`, `discovery.py`)

- Connecting a datagram socket sends nothing. It only selects the route, which
  tells which local address reaches a player.
- Windows commonly prefers a virtual adapter for multicast, and Debian maps the
  hostname to a loopback address. The search therefore goes out from every local
  IPv4 address as well as the default route. One deadline covers all of them, so
  extra adapters add no latency.
- Any player knows the whole household, so one that fails to answer is skipped.

## Groups (`controller.py`, `client.py`)

- Playback, queue, and group volume only work on the group coordinator.
  `resolve_transport` gives a `SpeakerClient` the client of its current
  coordinator; without it the player addresses itself. `on_group_change` runs
  whenever that coordinator may have changed.
- That includes a `join()` or `unjoin()` that failed or was cancelled: the request
  may still have reached the player.
- Groups also change from outside, such as in the Sonos app. The maximum age of the
  topology bounds how long a command can still go to the previous coordinator.
- Large households on old firmware cannot report their topology; the last known one
  stays in use. An unreachable player fails the command instead of risking the
  wrong room.
- A topology that was read while the groups changed may lack the change, and a newer
  discovery result may arrive in the meantime. Neither may be overwritten or trusted
  beyond the command that asked for it.
- A player opened by IP can belong to a different household. Its topology only routes
  its own command.
- Lookups share one discovery. It is shielded, so cancelling one lookup does not
  cancel it for the others.
- The player scales its rooms by the proportions of the last group volume snapshot.
  They are outdated once a single room changed its volume, so a snapshot is taken
  before every change.

## Sources and metadata (`didl.py`, `client.py`)

- A renderer compares the `protocolInfo` in the DIDL metadata with the scheme of the
  URI. A plain `http(s)` URI with `x-rincon-mp3radio` metadata is rejected as an
  illegal MIME type (UPnP error 714), so radio URLs are rewritten to that scheme.
- The DIDL item of a favorite describes the entry in the favorites list. The metadata
  that the player needs to start it is embedded in `resMD`.
- Playlists and albums hold tracks. A player only accepts them through its queue.

## Audio clips (`clip/`)

- The WebSocket handshake requires an API key header but does not check its value.
  The UUID-shaped placeholder is not a secret.
- Players have no certificate from a public authority. The connection is encrypted,
  but the player is not authenticated: callers trust their local network.
- After a cancelled command the socket reconnects, because the late reply could be
  mistaken for the reply to the next command.
- Nobody awaits the task that reads the socket, so it hands every error to the
  pending commands.
- A status event can arrive before the load reply gives the caller its clip ID.
  The reader keeps recent clips in a bounded cache and timestamps reports as
  they arrive. A live handle keeps its own playback record reachable even when
  other clips fill the cache.
- `HTTPServer` looks up its own name in DNS when it binds. This blocks the event loop
  for as long as the resolver takes, and nothing reads the name.
- A streamed clip is handed from the event loop to one HTTP server thread; methods
  ending in `_threadsafe` are called from such threads. The thread polls the queue, so
  a closed stream releases it even if no chunk arrives.
- An empty chunk terminates an HTTP chunked body. Empty PCM chunks are therefore not
  forwarded.
- Losing the player can free queue space for a chunk that nobody will read. A writer
  checks the stream again after it waited, and closing wakes waiting writers before
  it waits for their lock.
- The first PCM chunk is generated while the player acknowledges the header, and
  buffered audio is available before the player can request it. Both shorten the
  startup delay.
- Closing a player takes the lock of `prepare()`. An unfinished `prepare()` can then
  neither reopen the WebSocket nor leave a server behind.
- If the cancellation on the player fails too with a `SonosifyError`, the error of the
  audio producer is the one that is raised.

## Events (`events/`)

- UPnP has no disconnect notification: a speaker that reboots or leaves the network
  goes quiet. `SubscriptionLost` and `SubscriptionRestored` come from the
  subscription itself, once per outage.
- Subscriptions lapse after their timeout and are renewed at half of it. Nothing but
  cancellation may end the renewal loop or the loop that follows the coordinator.
  Without them the player forgets the subscription and the process is silent forever.
- A player answers a renewal with 412 once it has forgotten the subscription. A fresh
  one replaces it.
- The first `NOTIFY` may arrive before the answer to its `SUBSCRIBE`, so the callback
  path is registered before the request.
- A player that gets no 200 for a `NOTIFY` sends it again and eventually drops the
  subscription. Unusable payloads are acknowledged too.
- Any host on the network can reach the callback server. The path is random and only
  known to the player that received it; size and time are limited.
- A half-open connection or truncated request costs one `NOTIFY`, not the server.
- `UNSUBSCRIBE` is a courtesy. A player that does not answer drops the subscription
  after its timeout, so closing does not wait for it.
- `wait_closed()` also waits for peers that never finish their request, so they are
  aborted first.
- A subscription can be closed by its generator and its client at the same time, and
  a failed start ends the subscriptions that were already accepted.
- `HTControl` returns 503 on players without a home theater input. That is permanent
  and not retried; other server errors are. The retry looks up the coordinator again,
  because the room may have regrouped since.
- Only the coordinator has the values of `AVTransport`, `GroupRenderingControl`, and
  `Queue`. `locate_coordinator` returns its address, and the subscriptions move when
  the player reports a topology change, whether or not the caller asked for topology
  events. If the move fails it is retried: no other event announces the change again.
- `LastChange` wraps its variables in a container per instance. `Queue` calls it
  `QueueID`, the other services `InstanceID`.
- Stereo pairs repeat variables per channel. The plain name holds the `Master` value;
  the others are in `values` under names such as `Volume:LF`.
- Players send values outside the documented range. Unknown enum members become `None`
  in the typed field and stay in `values`.
