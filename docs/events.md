# Live events

`watch()` streams typed events as they happen, on a `SonosController` with a room
name or on a `SpeakerClient`. By default it covers playback and volume; pass
`services=ALL_SERVICES` for all supported services.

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

[`examples/watch.py`](../examples/watch.py) is a runnable script.
