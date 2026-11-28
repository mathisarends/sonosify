from sonosify import (
    AlarmClockEvent,
    AVTransportEvent,
    EventService,
    PlayMode,
    RenderingControlEvent,
    TransportState,
    ZoneGroupTopologyEvent,
)


def test_av_transport_event_parses_aliases_and_coerces() -> None:
    event = AVTransportEvent.model_validate(
        {
            "TransportState": "PLAYING",
            "CurrentPlayMode": "SHUFFLE",
            "CurrentCrossfadeMode": "1",
            "CurrentTrack": "3",
            "NumberOfTracks": "12",
            "CurrentTransportActions": "Play, Pause, Next",
        }
    )

    assert event.transport_state is TransportState.PLAYING
    assert event.play_mode is PlayMode.SHUFFLE
    assert event.crossfade is True
    assert event.current_track == 3
    assert event.number_of_tracks == 12
    assert event.transport_actions == ("Play", "Pause", "Next")


def test_event_alias_generator_preserves_upnp_initialisms() -> None:
    event = ZoneGroupTopologyEvent.model_validate(
        {
            "ZoneGroupID": "group-id",
            "ZonePlayerUUIDsInGroup": "player-1, player-2",
            "AreasUpdateID": "update-id",
        }
    )

    assert event.zone_group_id == "group-id"
    assert event.zone_player_uuids_in_group == ("player-1", "player-2")
    assert event.areas_update_id == "update-id"

    serialized = event.model_dump(by_alias=True)
    assert serialized["service"] is EventService.ZONE_GROUP_TOPOLOGY
    assert serialized["ZoneGroupID"] == "group-id"
    assert "Service" not in serialized


def test_av_transport_event_is_lenient_on_garbage() -> None:
    event = AVTransportEvent.model_validate(
        {"TransportState": "BOGUS", "CurrentPlayMode": "BOGUS", "CurrentTrack": "n/a"}
    )

    assert event.transport_state is None
    assert event.play_mode is None
    assert event.current_track is None


def test_rendering_control_event_coerces_flags_and_signed_numbers() -> None:
    event = RenderingControlEvent.model_validate(
        {"Volume": "17", "Mute": "1", "Bass": "-5", "Loudness": "0", "NightMode": "x"}
    )

    assert event.volume == 17
    assert event.muted is True
    assert event.bass == -5
    assert event.loudness is False
    assert event.night_mode is None


def test_fields_accept_values_that_are_already_typed() -> None:
    event = AVTransportEvent(
        transport_state=TransportState.PLAYING,
        crossfade=True,
        current_track=3,
        transport_actions=("Play", "Pause"),
    )
    cleared = AVTransportEvent(transport_state=None, play_mode=None)

    assert event.transport_state is TransportState.PLAYING
    assert event.crossfade is True
    assert event.current_track == 3
    assert event.transport_actions == ("Play", "Pause")
    assert cleared.transport_state is None
    assert cleared.play_mode is None


def test_events_keep_undeclared_variables_in_values() -> None:
    values = {"Volume": "17", "SomeFutureVariable": "42"}

    event = RenderingControlEvent.model_validate({**values, "values": values})

    assert event.values == values


def test_alarm_clock_event_defaults_service() -> None:
    assert AlarmClockEvent().service is EventService.ALARM_CLOCK
