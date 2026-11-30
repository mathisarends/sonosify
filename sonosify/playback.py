from .models import PlayMode as _PlayMode, RepeatMode as _RepeatMode


def _repeat_from_play_mode(mode: _PlayMode) -> _RepeatMode:
    if mode in {_PlayMode.REPEAT_ONE, _PlayMode.SHUFFLE_REPEAT_ONE}:
        return _RepeatMode.ONE
    if mode in {_PlayMode.REPEAT_ALL, _PlayMode.SHUFFLE}:
        return _RepeatMode.ALL
    return _RepeatMode.OFF


def _play_mode(shuffle: bool, repeat: _RepeatMode) -> _PlayMode:
    if shuffle:
        return {
            _RepeatMode.OFF: _PlayMode.SHUFFLE_NOREPEAT,
            _RepeatMode.ONE: _PlayMode.SHUFFLE_REPEAT_ONE,
            _RepeatMode.ALL: _PlayMode.SHUFFLE,
        }[repeat]
    return {
        _RepeatMode.OFF: _PlayMode.NORMAL,
        _RepeatMode.ONE: _PlayMode.REPEAT_ONE,
        _RepeatMode.ALL: _PlayMode.REPEAT_ALL,
    }[repeat]
