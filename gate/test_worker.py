import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import rosy_gate as gate

class Missing(Exception):
    pass

async def run():
    sys.modules['discord'] = NS(Object=NS, NotFound=Missing)
    uid = 716097476754407476
    member = NS(id=uid, pending=False, bot=False)
    guild = NS(fetch_member=AsyncMock(return_value=member),
               fetch_ban=AsyncMock(return_value=NS(user=member)))
    for rule in ('ban', 'member'):
        job = dict(uid=str(uid), rule=rule)
        assert await gate.check(guild, job)
        if rule == 'member':
            member.pending = True
            assert not await gate.check(guild, job)
        getattr(guild, 'fetch_' + rule).side_effect = Missing
        assert not await gate.check(guild, job)
    assert not await gate.check(guild, dict(uid='invalid', rule='ban'))
    print('Worker tests passed')

if __name__ == '__main__':
    asyncio.run(run())
