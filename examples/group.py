"""Join a speaker to a coordinator, or remove it from its group.

Usage:
    uv run python examples/group.py join MEMBER COORDINATOR
    uv run python examples/group.py leave ROOM
    uv run python examples/group.py join Kitchen "Living Room"
"""

import asyncio
import sys

from sonosify import SonosController


async def main() -> None:
    if len(sys.argv) < 3 or sys.argv[1] not in {"join", "leave"}:
        raise SystemExit(
            "usage: python examples/group.py join MEMBER COORDINATOR\n"
            "       python examples/group.py leave ROOM"
        )

    action = sys.argv[1]
    async with SonosController() as sonos:
        if action == "join":
            system = await sonos.discover()
            member = await sonos.speaker(sys.argv[2])
            await member.join(system.find(sys.argv[3]))
        else:
            member = await sonos.speaker(sys.argv[2])
            await member.unjoin()


asyncio.run(main())
