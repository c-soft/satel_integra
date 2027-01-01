"""satel-integra library against the ETHM simulator - module without monitoring mode.

The original ETHM-1 on INTEGRA firmware v1.10 does not answer 0x7F with a command mask; it only answers
0x7F without data (list of new data). The library then polls the changed states.

    SATEL_LIB=/path/to/library python -m pytest tests -q
"""

import asyncio
import importlib
import os
import pathlib
import sys

import pytest

SIMULATOR_DIR = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SIMULATOR_DIR))
if os.environ.get("SATEL_LIB"):
    sys.path.insert(0, os.environ["SATEL_LIB"])

from ethm_simulator import EthmSimulator  # noqa: E402

# The monitoring request waits 5 s for an answer before polling starts.
pytestmark = pytest.mark.timeout(60)

_package = os.environ.get("SATEL_PACKAGE", "satel_integra")
AsyncSatel = importlib.import_module(_package).AsyncSatel
AlarmState = importlib.import_module(f"{_package}.state").AlarmState


async def _wait_for(condition, limit: float) -> bool:
    end = asyncio.get_running_loop().time() + limit
    while asyncio.get_running_loop().time() < end:
        if condition():
            return True
        await asyncio.sleep(0.05)
    return condition()


async def _polled_client(sim: EthmSimulator):
    k = AsyncSatel("127.0.0.1", sim.port, [5, 6], [7], [1])
    await k.connect()
    await k.start(enable_monitoring=True)
    return k


def test_states_are_polled_without_monitoring_mode():
    """Monitoring mode is not answered: start succeeds and state changes arrive by polling."""

    async def scenario():
        sim = EthmSimulator()
        sim.faults.no_monitoring_mode = True
        sim.zone_violation(6, True)
        await sim.start()
        try:
            k = await _polled_client(sim)
            ready = k.monitoring_ready
            initial = await _wait_for(lambda: k.state.zones[6].violated is True, 3)

            sim.zone_violation(5, True)
            zone = await _wait_for(lambda: k.state.zones[5].violated is True, 3)
            sim.output(7, True)
            output = await _wait_for(lambda: k.state.outputs[7].active is True, 3)
            sim.arming(1, True)
            armed = await _wait_for(
                lambda: 1 in k.state.partition_states.get(AlarmState.ARMED_MODE0, []),
                3,
            )
            result = (ready, sim.monitoring, initial, zone, output, armed, k.connected)
            await k.close()
            return result
        finally:
            await sim.stop()

    ready, monitoring, initial, zone, output, armed, connected = asyncio.run(scenario())
    assert ready, "monitoring_ready must be true while states are polled"
    assert not monitoring, "the simulator never enables monitoring mode"
    assert initial, "the state present before connecting was not read"
    assert zone, "zone violation did not arrive"
    assert output, "output change did not arrive"
    assert armed, "arming did not arrive"
    assert connected


def test_control_commands_are_sent_while_polling():
    """Arming and outputs go through the same queue as the poll requests."""

    async def scenario():
        sim = EthmSimulator()
        sim.faults.no_monitoring_mode = True
        await sim.start()
        try:
            k = await _polled_client(sim)
            await k.set_output("1234", 7, True)
            output = await _wait_for(lambda: k.state.outputs[7].active is True, 3)
            await k.arm("1234", [1])
            armed = await _wait_for(lambda: 1 in sim.state.armed, 3)
            await k.close()
            return output, armed
        finally:
            await sim.stop()

    output, armed = asyncio.run(scenario())
    assert output, "output switched by the library was not reported back"
    assert armed, "arm command did not reach the panel"


def test_polling_resumes_after_reconnection_without_monitoring_request():
    """After a reconnection the module is polled again; monitoring mode is not requested again."""

    async def scenario():
        sim = EthmSimulator()
        sim.faults.no_monitoring_mode = True
        await sim.start()
        try:
            k = await _polled_client(sim)
            requests_before = _monitoring_requests(sim)
            await sim.disconnect()
            reconnected = await _wait_for(lambda: sim.connections >= 2, 20)
            ready = await _wait_for(lambda: k.monitoring_ready, 5)
            sim.zone_violation(5, True)
            zone = await _wait_for(lambda: k.state.zones[5].violated is True, 3)
            requests_after = _monitoring_requests(sim)
            await k.close()
            return reconnected, ready, zone, requests_before, requests_after
        finally:
            await sim.stop()

    reconnected, ready, zone, before, after = asyncio.run(scenario())
    assert reconnected, "the library did not reconnect"
    assert ready
    assert zone, "zone violation after reconnecting did not arrive"
    assert before == 1
    assert after == before, (
        "monitoring mode was requested again after it went unanswered"
    )


def test_monitoring_mode_is_used_when_supported():
    """REGRESSION: a module with monitoring mode is not polled."""

    async def scenario():
        sim = EthmSimulator()
        await sim.start()
        try:
            k = await _polled_client(sim)
            await asyncio.sleep(0.5)
            polls = sum(1 for f in sim.received if f[0] == 0x7F and len(f) == 1)
            result = (sim.monitoring, polls)
            await k.close()
            return result
        finally:
            await sim.stop()

    monitoring, polls = asyncio.run(scenario())
    assert monitoring
    assert polls == 0


def _monitoring_requests(sim: EthmSimulator) -> int:
    """0x7F frames carrying a command mask received by the simulator."""
    return sum(1 for f in sim.received if f[0] == 0x7F and len(f) > 1)
