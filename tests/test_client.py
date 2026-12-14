"""Simulated tests only — not live machine verification."""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from nespresso_local_client import NespressoLocalClient


def test_unreachable_host_reports_unknown_status():
    async def run():
        client = NespressoLocalClient("127.0.0.1", timeout=0.2)
        status = await client.async_status()
        # Some CI hosts may have a common port open; unknown fields must
        # still be None rather than pretending the machine is healthy.
        assert status.machine_state is None
        assert status.water_tank_empty is None
        assert status.firmware_version is None
        return status

    asyncio.run(run())


def test_open_port_is_detected():
    async def run():
        server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        client = NespressoLocalClient("127.0.0.1", timeout=0.5)
        assert await client._port_open(port) is True
        server.close()
        await server.wait_closed()

    asyncio.run(run())
