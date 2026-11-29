"""Stream live playback and volume events from a speaker.

Usage:
    uv run python examples/watch.py [ROOM]
"""

import asyncio
import sys

from sonosify import (
    ALL_SERVICES,
    AVTransportEvent,
    GroupRenderingControlEvent,
    QueueEvent,
    RenderingControlEvent,
    SonosController,
    SubscriptionLost,
    SubscriptionRestored,
    ZoneGroupTopologyEvent,
)


async def main() -> None:
    room = sys.argv[1] if len(sys.argv) > 1 else None
    async with SonosController() as sonos:
        async for event in sonos.watch(room, services=ALL_SERVICES):
            match event:
                case AVTransportEvent(
                    transport_state=state, play_mode=mode, track=track
                ):
                    print("transport", state, mode, track.title if track else "")
                case RenderingControlEvent() | GroupRenderingControlEvent():
                    values = event.model_dump(exclude={"values"}, exclude_none=True)
                    print("rendering", values)
                case QueueEvent() | ZoneGroupTopologyEvent():
                    print(event.service, "changed")
                case SubscriptionLost(affected_services=services, error=error):
                    print("lost", ", ".join(services), error)
                case SubscriptionRestored(affected_services=services):
                    print("restored", ", ".join(services))
                case _:
                    print(event.service, sorted(event.values))


asyncio.run(main())
