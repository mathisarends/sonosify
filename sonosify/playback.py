from .models import PlayMode, RepeatMode


def repeat_from_play_mode(mode: PlayMode) -> RepeatMode:
    if mode in {PlayMode.REPEAT_ONE, PlayMode.SHUFFLE_REPEAT_ONE}:
        return RepeatMode.ONE
    if mode in {PlayMode.REPEAT_ALL, PlayMode.SHUFFLE}:
        return RepeatMode.ALL
    return RepeatMode.OFF


def play_mode_for(repeat: RepeatMode, *, shuffle: bool) -> PlayMode:
    if shuffle:
        return {
            RepeatMode.OFF: PlayMode.SHUFFLE_NOREPEAT,
            RepeatMode.ONE: PlayMode.SHUFFLE_REPEAT_ONE,
            RepeatMode.ALL: PlayMode.SHUFFLE,
        }[repeat]
    return {
        RepeatMode.OFF: PlayMode.NORMAL,
        RepeatMode.ONE: PlayMode.REPEAT_ONE,
        RepeatMode.ALL: PlayMode.REPEAT_ALL,
    }[repeat]
