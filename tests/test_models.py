from sonosify import Group, SpeakerInfo


def test_group_coordinator_returns_matching_member() -> None:
    coordinator = SpeakerInfo(ip="1", room_name="Kitchen", uid="k", is_coordinator=True)
    member = SpeakerInfo(ip="2", room_name="Office", uid="o")
    group = Group(id="g", coordinator_uid="k", members=(coordinator, member))

    assert group.coordinator == coordinator


def test_group_coordinator_returns_none_when_absent() -> None:
    member = SpeakerInfo(ip="2", room_name="Office", uid="o")
    group = Group(id="g", coordinator_uid="k", members=(member,))

    assert group.coordinator is None
