import sonosify.clip


def test_clip_package_exports_only_the_supported_api() -> None:
    exported = {
        name
        for name, value in vars(sonosify.clip).items()
        if not name.startswith("_") and (isinstance(value, type) or callable(value))
    }

    assert exported == {
        "AudioClip",
        "AudioClipOptions",
        "AudioClipStream",
        "AudioClipTiming",
        "ClipContentType",
        "ClipLEDBehavior",
        "ClipPriority",
        "ClipStatus",
        "ClipType",
        "HostedAudioClip",
        "streaming_wav_header",
    }
