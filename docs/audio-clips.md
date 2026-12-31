# Audio clips

A clip plays over the current music and restores it afterwards. Pick a method by
where the audio comes from:

| Your audio | Method |
| --- | --- |
| PCM chunks from an async iterator | `play_pcm` |
| A URL the speaker can reach | `play_audio_clip` (without a URL: built-in chime) |
| A complete WAV or MP3 in memory | `play_audio_clip_data` |
| A stream you write to yourself | `stream_audio_clip` |

`play_pcm` expects interleaved little-endian PCM, 16-bit mono by default. It
waits until playback ends and aborts the clip on errors, cancellation, or
timeout. `timeout_seconds` covers the whole clip and defaults to 60; pass `None`
for longer audio. Call `prepare_audio()` ahead of time to cut the startup delay
of the first clip.

If your audio plays outside of Sonos, `duck()` lowers the music meanwhile and
`unduck()` restores it.

## When does the speaker start playing?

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
