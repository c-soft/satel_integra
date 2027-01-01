import asyncio
import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from satel_integra.commands import SatelReadCommand, SatelWriteCommand
from satel_integra.const import FRAME_END, FRAME_START
from satel_integra.exceptions import (
    SatelCommandRejectedError,
    SatelConnectFailedError,
    SatelConnectionInitializationError,
    SatelConnectionStoppedError,
    SatelMonitoringStartError,
    SatelNoResponseError,
    SatelPanelBusyError,
    SatelUnexpectedResponseError,
)
from satel_integra.messages import (
    READ_COMMAND_SPECS,
    SatelReadMessage,
    SatelTypedReadMessage,
)
from satel_integra.models import (
    SatelCommandResult,
    SatelOutputInfo,
    SatelPanelInfo,
    SatelPartitionInfo,
    SatelResultCode,
    SatelRtcAndStatus,
    SatelZoneInfo,
)
from satel_integra.satel_integra import MONITORED_COMMANDS, AlarmState, AsyncSatel
from satel_integra.state import SatelState
from satel_integra.utils import checksum


def _raw_frame(payload: bytearray) -> bytearray:
    csum = checksum(payload)
    return (
        bytearray(FRAME_START)
        + payload
        + bytearray([csum >> 8, csum & 0xFF])
        + bytearray(FRAME_END)
    )


def _typed_message(
    command: SatelReadCommand,
    payload: bytearray,
) -> SatelTypedReadMessage:
    message = READ_COMMAND_SPECS[command].construct(command, payload)
    assert isinstance(message, SatelTypedReadMessage)
    return message


def _make_result_message(raw_code: int) -> SatelTypedReadMessage:
    return _typed_message(SatelReadCommand.RESULT, bytearray([raw_code]))


def _panel_info(type_code: int) -> SatelPanelInfo:
    message = _typed_message(
        SatelReadCommand.INTEGRA_VERSION,
        bytearray([type_code]) + bytearray(b"12120230221") + bytearray([0x00, 0xFF]),
    )
    assert isinstance(message.data, SatelPanelInfo)
    return message.data


class FakeLoop:
    def __init__(self) -> None:
        self.now = 0.0

    def time(self) -> float:
        return self.now


@pytest.fixture
def mock_connection():
    conn = AsyncMock()
    conn.connected = True
    conn.stopped = False
    conn.generation = 1
    conn.last_outbound_activity = None
    conn.ensure_connected = AsyncMock(return_value=True)
    conn.wait_reconnected = AsyncMock(return_value=True)
    conn.wait_stopped = AsyncMock(return_value=None)
    conn.add_connection_state_callback = MagicMock()
    return conn


@pytest.fixture
def mock_queue():
    queue = AsyncMock()
    return queue


@pytest.fixture
def satel(monkeypatch, mock_connection, mock_queue) -> AsyncSatel:
    monkeypatch.setattr(
        "satel_integra.satel_integra.SatelConnection", lambda *a, **kw: mock_connection
    )
    monkeypatch.setattr(
        "satel_integra.satel_integra.SatelMessageQueue",
        lambda send, **kwargs: mock_queue,
    )

    satel = AsyncSatel(
        "127.0.0.1",
        7094,
        monitored_zones=[1, 2],
        monitored_outputs=[3, 4],
        partitions=[1],
    )
    satel._connection = mock_connection
    satel._queue = mock_queue
    mock_queue.on_message_received = MagicMock()
    return satel


@pytest.fixture
def fake_loop(monkeypatch):
    loop = FakeLoop()
    monkeypatch.setattr(
        "satel_integra.satel_integra.asyncio.get_running_loop", lambda: loop
    )
    monkeypatch.setattr("satel_integra.satel_integra.KEEPALIVE_INTERVAL", 5)
    return loop


@pytest.fixture
def fake_sleep_factory(monkeypatch, fake_loop):
    def factory(on_sleep=None):
        sleep_calls: list[float] = []

        async def fake_sleep(duration):
            sleep_calls.append(duration)
            fake_loop.now += duration
            if on_sleep is not None:
                on_sleep(len(sleep_calls), duration, fake_loop)

        monkeypatch.setattr("satel_integra.satel_integra.asyncio.sleep", fake_sleep)
        return sleep_calls

    return factory


@pytest.mark.asyncio
async def test_start_monitoring_success(satel, mock_queue):
    mock_queue.add_message.return_value = _make_result_message(
        SatelResultCode.COMMAND_ACCEPTED
    )

    await satel.start_monitoring()

    mock_queue.add_message.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command",
    [
        SatelReadCommand.ZONES_ALARM,
        SatelReadCommand.ZONES_ALARM_MEMORY,
        SatelReadCommand.ZONES_TAMPER_ALARM,
        SatelReadCommand.ZONES_TAMPER_ALARM_MEMORY,
    ],
)
async def test_start_monitoring_includes_zone_alarms(satel, mock_queue, command):
    mock_queue.add_message.return_value = _make_result_message(
        SatelResultCode.COMMAND_ACCEPTED
    )

    await satel.start_monitoring()

    monitoring_message = mock_queue.add_message.await_args.args[0]
    monitored = monitoring_message.msg_data
    assert monitored[command.value // 8] & (1 << (command.value % 8))


@pytest.mark.asyncio
async def test_start_monitoring_sets_monitoring_ready_and_notifies(
    satel, mock_queue, mock_connection
):
    mock_queue.add_message.return_value = _make_result_message(
        SatelResultCode.COMMAND_ACCEPTED
    )
    assert satel.monitoring_ready is False

    await satel.start_monitoring()

    assert satel.monitoring_ready is True
    mock_connection.notify_state_changed.assert_awaited_once()

    # A new connection needs its own acknowledgement.
    mock_connection.generation = 2
    assert satel.monitoring_ready is False


@pytest.mark.asyncio
async def test_monitor_loop_retries_monitoring_on_same_connection(
    satel, mock_connection, fake_sleep_factory
):
    sleep_calls = fake_sleep_factory()
    calls = 0

    async def start_monitoring():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise SatelMonitoringStartError("No response to monitoring request")
        satel._monitoring_generation = mock_connection.generation

    satel.start_monitoring = AsyncMock(side_effect=start_monitoring)
    mock_connection.wait_ready_after = AsyncMock(
        side_effect=SatelConnectionStoppedError
    )

    await satel._monitor_reconnection_loop()

    # Previously one unanswered request left monitoring off until the next
    # reconnection; now it is retried on the same connection.
    assert satel.start_monitoring.await_count == 2
    assert sleep_calls == [1.0]
    assert satel.monitoring_ready is True


@pytest.mark.asyncio
async def test_monitor_loop_refreshes_monitoring_on_unchanged_connection(
    satel, mock_connection
):
    satel._monitoring_generation = mock_connection.generation
    satel.start_monitoring = AsyncMock()
    mock_connection.wait_ready_after = AsyncMock(
        side_effect=[TimeoutError, SatelConnectionStoppedError]
    )

    await satel._monitor_reconnection_loop()

    satel.start_monitoring.assert_awaited_once()


@pytest.mark.asyncio
async def test_start_monitoring_rejected(satel, mock_queue):
    mock_queue.add_message.return_value = _make_result_message(
        SatelResultCode.NO_ACCESS
    )

    with pytest.raises(
        SatelMonitoringStartError,
        match="Monitoring startup did not receive a successful acknowledgement",
    ):
        await satel.start_monitoring()


@pytest.mark.asyncio
async def test_start_monitoring_no_response(satel, mock_queue):
    mock_queue.add_message.return_value = None

    with pytest.raises(
        SatelMonitoringStartError, match="No response to monitoring request"
    ):
        await satel.start_monitoring()


@pytest.mark.asyncio
async def test_start_monitoring_unexpected_response(satel, mock_queue):
    mock_queue.add_message.return_value = SatelReadMessage(
        SatelReadCommand.ZONES_VIOLATED, bytearray(32)
    )

    with pytest.raises(
        SatelMonitoringStartError,
        match="Monitoring startup did not receive a successful acknowledgement",
    ):
        await satel.start_monitoring()


def _new_data_message(*commands: int) -> SatelTypedReadMessage:
    payload = bytearray(5)
    for command in commands:
        payload[command // 8] |= 1 << (command % 8)
    return _typed_message(SatelReadCommand.NEW_DATA, payload)


def _answer_new_data_only(*commands: SatelReadCommand):
    """Queue side effect: monitoring mode unanswered, new data answered."""

    async def add_message(msg, wait_for_result=False):
        if msg.cmd is SatelReadCommand.NEW_DATA:
            return _new_data_message(*commands)
        return None

    return add_message


@pytest.mark.asyncio
async def test_start_monitoring_falls_back_to_polling(satel, mock_queue, monkeypatch):
    started = []
    monkeypatch.setattr(satel, "_start_task", lambda coro: started.append(coro))
    mock_queue.add_message.side_effect = _answer_new_data_only()

    await satel.start_monitoring()

    sent = [call.args[0].cmd for call in mock_queue.add_message.await_args_list]
    assert sent == [SatelWriteCommand.START_MONITORING, SatelReadCommand.NEW_DATA]
    assert satel.monitoring_ready is True
    assert satel._monitoring_mode_supported is False
    assert satel._polling_generation == 1
    assert len(started) == 1
    started[0].close()


@pytest.mark.asyncio
async def test_start_monitoring_polls_without_monitoring_request_once_unsupported(
    satel, mock_queue, mock_connection, monkeypatch
):
    started = []
    monkeypatch.setattr(satel, "_start_task", lambda coro: started.append(coro))
    mock_queue.add_message.side_effect = _answer_new_data_only()
    await satel.start_monitoring()
    mock_queue.add_message.reset_mock()

    mock_connection.generation = 2
    await satel.start_monitoring()

    sent = [call.args[0].cmd for call in mock_queue.add_message.await_args_list]
    assert sent == [SatelReadCommand.NEW_DATA]
    assert satel._polling_generation == 2
    for coro in started:
        coro.close()


@pytest.mark.asyncio
async def test_start_monitoring_does_not_poll_after_monitoring_mode_was_acknowledged(
    satel, mock_queue, mock_connection
):
    mock_queue.add_message.return_value = _make_result_message(SatelResultCode.OK)
    await satel.start_monitoring()
    assert satel._monitoring_mode_supported is True

    mock_connection.generation = 2
    mock_queue.add_message.return_value = None
    mock_queue.add_message.side_effect = _answer_new_data_only()

    with pytest.raises(
        SatelMonitoringStartError, match="No response to monitoring request"
    ):
        await satel.start_monitoring()
    assert satel._polling_generation == -1


@pytest.mark.asyncio
async def test_start_monitoring_on_polled_connection_reads_every_state(
    satel, mock_queue, monkeypatch
):
    monkeypatch.setattr(satel, "_start_task", lambda coro: coro.close())
    mock_queue.add_message.side_effect = _answer_new_data_only()
    await satel.start_monitoring()
    satel._poll_pending.clear()
    satel._poll_unanswered = {SatelReadCommand.TROUBLES_PART_1}
    mock_queue.add_message.reset_mock()

    await satel.start_monitoring()

    mock_queue.add_message.assert_not_awaited()
    assert satel._poll_pending == set(MONITORED_COMMANDS) - {
        SatelReadCommand.TROUBLES_PART_1
    }


@pytest.mark.asyncio
async def test_polling_loop_reads_changed_commands(
    satel, mock_queue, mock_connection, monkeypatch
):
    sent: list[SatelReadCommand] = []

    async def add_message(msg, wait_for_result=False):
        sent.append(msg.cmd)
        if msg.cmd is SatelReadCommand.NEW_DATA:
            if sent.count(SatelReadCommand.NEW_DATA) == 1:
                # 0x07 (zones "no violation" trouble) is not monitored.
                return _new_data_message(
                    SatelReadCommand.OUTPUTS_STATE,
                    SatelReadCommand.ZONES_VIOLATED,
                    0x07,
                )
            mock_connection.generation = 2  # end the loop
            return _new_data_message()
        return SatelReadMessage(msg.cmd, bytearray(16))

    mock_queue.add_message.side_effect = add_message
    monkeypatch.setattr("satel_integra.satel_integra.asyncio.sleep", AsyncMock())
    satel._polling_generation = 1
    satel._monitoring_generation = 1

    await satel._polling_loop(1)

    assert sent == [
        SatelReadCommand.NEW_DATA,
        SatelReadCommand.ZONES_VIOLATED,
        SatelReadCommand.OUTPUTS_STATE,
        SatelReadCommand.NEW_DATA,
    ]
    assert satel._polling_generation == -1
    assert satel._monitoring_generation == -1


@pytest.mark.asyncio
async def test_polling_loop_stops_requesting_unanswered_command(
    satel, mock_queue, mock_connection, monkeypatch, caplog
):
    sent: list[SatelReadCommand] = []

    async def add_message(msg, wait_for_result=False):
        sent.append(msg.cmd)
        if msg.cmd is SatelReadCommand.NEW_DATA:
            if sent.count(SatelReadCommand.NEW_DATA) == 3:
                mock_connection.generation = 2
            return _new_data_message(SatelReadCommand.TROUBLES_PART_1)
        return None

    mock_queue.add_message.side_effect = add_message
    monkeypatch.setattr("satel_integra.satel_integra.asyncio.sleep", AsyncMock())
    satel._polling_generation = 1

    await satel._polling_loop(1)

    assert sent.count(SatelReadCommand.TROUBLES_PART_1) == 1
    assert "it is not polled on this connection" in caplog.text


@pytest.mark.asyncio
async def test_polling_loop_marks_connection_lost_without_answer(
    satel, mock_queue, mock_connection
):
    mock_queue.add_message.return_value = None
    satel._polling_generation = 1

    await satel._polling_loop(1)

    mock_connection.disconnect.assert_awaited_once()
    assert satel._polling_generation == -1


def test_legacy_zone_callback(satel):
    msg = _typed_message(
        SatelReadCommand.ZONES_VIOLATED, bytearray([0b00000001]) + bytearray(31)
    )

    called = {}
    satel.register_callbacks(zone_changed_callback=lambda status: called.update(status))

    satel._message_handler_registry.dispatch(msg)

    assert called == {1: 1, 2: 0}
    assert satel.violated_zones == [1]


@pytest.mark.parametrize(
    "command, attribute",
    [
        (SatelReadCommand.ZONES_TAMPER, "tampered"),
        (SatelReadCommand.ZONES_BYPASS, "bypassed"),
        (SatelReadCommand.ZONES_ALARM, "alarm"),
        (SatelReadCommand.ZONES_ALARM_MEMORY, "alarm_memory"),
        (SatelReadCommand.ZONES_TAMPER_ALARM, "tamper_alarm"),
        (SatelReadCommand.ZONES_TAMPER_ALARM_MEMORY, "tamper_alarm_memory"),
    ],
)
@pytest.mark.parametrize("violation_received", [False, True])
def test_legacy_zone_callback_ignores_non_violation_reports(
    satel, command, attribute, violation_received
):
    legacy_events = []
    with pytest.warns(DeprecationWarning, match="register_callbacks"):
        satel.register_callbacks(zone_changed_callback=legacy_events.append)

    payload = bytearray([1]) + bytearray(15)
    if violation_received:
        satel._message_handler_registry.dispatch(
            _typed_message(SatelReadCommand.ZONES_VIOLATED, payload)
        )
        assert legacy_events == [{1: 1, 2: 0}]
        legacy_events.clear()

    observed_states = []
    satel.add_zone_changed_callback(
        lambda: observed_states.append(
            (satel.state.zones[1].violated, getattr(satel.state.zones[1], attribute))
        )
    )

    satel._message_handler_registry.dispatch(_typed_message(command, payload))

    assert legacy_events == []
    assert observed_states == [(True if violation_received else None, True)]


@pytest.mark.parametrize("legacy_raises", [False, True])
def test_zone_violation_callbacks_preserve_order_and_isolate_errors(
    satel, legacy_raises
):
    events = []

    def legacy_callback(status):
        events.append(("legacy", status, satel.state.zones[1].violated))
        if legacy_raises:
            raise RuntimeError("legacy callback failed")

    with pytest.warns(DeprecationWarning, match="register_callbacks"):
        satel.register_callbacks(zone_changed_callback=legacy_callback)
    satel.add_zone_changed_callback(
        lambda: events.append(("modern", satel.state.zones[1].violated))
    )
    msg = _typed_message(
        SatelReadCommand.ZONES_VIOLATED, bytearray([1]) + bytearray(15)
    )

    satel._message_handler_registry.dispatch(msg)

    assert events == [("legacy", {1: 1, 2: 0}, True), ("modern", True)]


@pytest.mark.parametrize(
    "command_byte, attribute",
    [
        # Protocol numbers from the SATEL integration protocol description:
        # 0x02 zones alarm, 0x03 zones tamper alarm, 0x04 zones alarm memory,
        # 0x05 zones tamper alarm memory.
        (0x02, "alarm"),
        (0x03, "tamper_alarm"),
        (0x04, "alarm_memory"),
        (0x05, "tamper_alarm_memory"),
    ],
)
def test_zone_alarm_states_decode_from_protocol_command_bytes(
    satel, command_byte, attribute
):
    payload = bytearray([command_byte, 0b00000100]) + bytearray(15)
    msg = SatelReadMessage.decode_frame(_raw_frame(payload))
    assert msg is not None
    satel._message_handler_registry.dispatch(msg)

    assert getattr(satel.state.zones[3], attribute) is True
    assert getattr(satel.state.zones[1], attribute) is False


ZONE_STATE_ATTRIBUTES_BY_COMMAND_BYTE = {
    0x00: "violated",
    0x01: "tampered",
    0x02: "alarm",
    0x03: "tamper_alarm",
    0x04: "alarm_memory",
    0x05: "tamper_alarm_memory",
    0x06: "bypassed",
}


@pytest.mark.parametrize("command_byte", list(ZONE_STATE_ATTRIBUTES_BY_COMMAND_BYTE))
def test_zone_state_command_byte_sets_only_its_own_state(satel, command_byte):
    payload = bytearray([command_byte, 0b00000100]) + bytearray(15)
    msg = SatelReadMessage.decode_frame(_raw_frame(payload))
    assert msg is not None
    satel._message_handler_registry.dispatch(msg)

    changed = {
        attribute
        for attribute in ZONE_STATE_ATTRIBUTES_BY_COMMAND_BYTE.values()
        if getattr(satel.state.zones[3], attribute) is not None
    }
    assert changed == {ZONE_STATE_ATTRIBUTES_BY_COMMAND_BYTE[command_byte]}


def test_zone_states_are_initialized_unknown(satel):
    assert list(satel.state.zones) == list(range(1, 257))
    assert all(
        state.violated is None
        and state.tampered is None
        and state.bypassed is None
        and state.alarm is None
        and state.alarm_memory is None
        and state.tamper_alarm is None
        and state.tamper_alarm_memory is None
        for state in satel.state.zones.values()
    )


def test_output_states_are_initialized_unknown(satel):
    assert list(satel.state.outputs) == list(range(1, 257))
    assert all(state.active is None for state in satel.state.outputs.values())


@pytest.mark.parametrize("length", [16, 32])
def test_legacy_zone_callback_accepts_16_and_32_byte_masks(satel, length):
    data = bytearray(length)
    data[0] = 0b00000010  # zone 2
    msg = _typed_message(SatelReadCommand.ZONES_VIOLATED, data)

    called = {}
    satel.register_callbacks(zone_changed_callback=lambda status: called.update(status))

    satel._message_handler_registry.dispatch(msg)

    assert called == {1: 0, 2: 1}
    assert satel.violated_zones == [2]


@pytest.mark.parametrize("length", [16, 32])
def test_deprecated_output_view_accepts_16_and_32_byte_masks(satel, length):
    data = bytearray(length)
    data[0] = 0b00001000  # output 4
    msg = _typed_message(SatelReadCommand.OUTPUTS_STATE, data)

    satel._message_handler_registry.dispatch(msg)

    assert satel.violated_outputs == [4]


def test_legacy_output_callback(satel):
    msg = _typed_message(
        SatelReadCommand.OUTPUTS_STATE, bytearray([0b00001000]) + bytearray(15)
    )

    called = {}
    satel.register_callbacks(
        output_changed_callback=lambda status: called.update(status)
    )

    satel._message_handler_registry.dispatch(msg)

    assert called == {3: 0, 4: 1}
    assert satel.violated_outputs == [4]


def test_legacy_alarm_status_callback(satel):
    msg = _typed_message(
        SatelReadCommand.PARTITIONS_ARMED_MODE0,
        bytearray([0b00000001]) + bytearray(3),
    )
    called = False
    satel.register_callbacks(alarm_status_callback=lambda: nonlocal_set(True))

    # helper to mutate closure var
    def nonlocal_set(val):
        nonlocal called
        called = val

    satel._message_handler_registry.dispatch(msg)

    assert satel.state.partition_states[AlarmState.ARMED_MODE0] == [1]
    assert called


def test_add_zone_changed_callback_notifies_after_state_update(satel):
    msg = _typed_message(
        SatelReadCommand.ZONES_VIOLATED, bytearray([0b00000001]) + bytearray(15)
    )
    observed_zones = []
    callback = MagicMock(
        side_effect=lambda: observed_zones.extend(satel.violated_zones)
    )
    satel.add_zone_changed_callback(callback)

    satel._message_handler_registry.dispatch(msg)

    callback.assert_called_once_with()
    assert observed_zones == [1]


def test_add_zone_changed_callback_can_read_zone_states(satel):
    msg = _typed_message(
        SatelReadCommand.ZONES_VIOLATED, bytearray([0b00000001]) + bytearray(15)
    )
    observed_states = []
    callback = MagicMock(
        side_effect=lambda: observed_states.append(
            (
                satel.state.zones[1].violated,
                satel.state.zones[2].violated,
            )
        )
    )
    satel.add_zone_changed_callback(callback)

    satel._message_handler_registry.dispatch(msg)

    callback.assert_called_once_with()
    assert observed_states == [(True, False)]


def test_add_output_changed_callback_notifies_after_state_update(satel):
    msg = _typed_message(
        SatelReadCommand.OUTPUTS_STATE, bytearray([0b00001000]) + bytearray(15)
    )
    observed_outputs = []
    callback = MagicMock(
        side_effect=lambda: observed_outputs.extend(satel.violated_outputs)
    )
    satel.add_output_changed_callback(callback)

    satel._message_handler_registry.dispatch(msg)

    callback.assert_called_once_with()
    assert observed_outputs == [4]


def test_add_output_changed_callback_can_read_output_states(satel):
    msg = _typed_message(
        SatelReadCommand.OUTPUTS_STATE, bytearray([0b00001000]) + bytearray(15)
    )
    observed_states = []
    callback = MagicMock(
        side_effect=lambda: observed_states.append(
            (
                satel.state.outputs[3].active,
                satel.state.outputs[4].active,
            )
        )
    )
    satel.add_output_changed_callback(callback)

    satel._message_handler_registry.dispatch(msg)

    callback.assert_called_once_with()
    assert observed_states == [(False, True)]


def test_add_alarm_status_callback(satel):
    msg = _typed_message(
        SatelReadCommand.PARTITIONS_ARMED_MODE0,
        bytearray([0b00000001]) + bytearray(3),
    )
    callback = MagicMock()
    satel.add_alarm_status_callback(callback)

    satel._message_handler_registry.dispatch(msg)

    callback.assert_called_once_with()


def test_callback_subscriptions_can_be_removed(satel):
    alarm_callback = MagicMock()
    zone_callback = MagicMock()
    output_callback = MagicMock()
    unsubscribe_alarm = satel.add_alarm_status_callback(alarm_callback)
    unsubscribe_zone = satel.add_zone_changed_callback(zone_callback)
    unsubscribe_output = satel.add_output_changed_callback(output_callback)

    unsubscribe_alarm()
    unsubscribe_zone()
    unsubscribe_output()

    satel._message_handler_registry.dispatch(
        _typed_message(SatelReadCommand.PARTITIONS_ARMED_MODE0, bytearray(4))
    )
    satel._message_handler_registry.dispatch(
        _typed_message(SatelReadCommand.ZONES_VIOLATED, bytearray(16))
    )
    satel._message_handler_registry.dispatch(
        _typed_message(SatelReadCommand.OUTPUTS_STATE, bytearray(16))
    )

    alarm_callback.assert_not_called()
    zone_callback.assert_not_called()
    output_callback.assert_not_called()


def test_register_callbacks_is_deprecated(satel):
    alarm_callback = MagicMock()
    zone_callback = MagicMock()

    with pytest.warns(DeprecationWarning, match="register_callbacks is deprecated"):
        satel.register_callbacks(
            alarm_status_callback=alarm_callback,
            zone_changed_callback=zone_callback,
        )

    satel._message_handler_registry.dispatch(
        _typed_message(SatelReadCommand.PARTITIONS_ARMED_MODE0, bytearray(4))
    )
    satel._message_handler_registry.dispatch(
        _typed_message(SatelReadCommand.ZONES_VIOLATED, bytearray(16))
    )

    alarm_callback.assert_called_once_with()
    zone_callback.assert_called_once_with({1: 0, 2: 0})


def test_system_status_callback(satel):
    msg = _typed_message(SatelReadCommand.RTC_AND_STATUS, bytearray(9))
    called = []
    satel.add_system_status_callback(lambda: called.append(satel.state.system_status))

    assert satel.state.system_status is None

    satel._message_handler_registry.dispatch(msg)

    assert called == [msg.data]
    assert satel.state.system_status == msg.data


def test_state_is_read_only(satel):
    assert isinstance(satel.state, SatelState)

    with pytest.raises(AttributeError):
        satel.state = SatelState()


def test_system_status_subscription_can_be_removed(satel):
    callback = MagicMock()
    unsubscribe = satel.add_system_status_callback(callback)
    msg = _typed_message(SatelReadCommand.RTC_AND_STATUS, bytearray(9))
    unsubscribe()

    satel._message_handler_registry.dispatch(msg)

    callback.assert_not_called()


def test_system_troubles_callback(satel):
    msg = _typed_message(SatelReadCommand.TROUBLES_PART_1, bytearray(47))
    called = []
    satel.add_system_status_callback(lambda: called.append(satel.state.system_troubles))

    assert satel.state.system_troubles is None

    satel._message_handler_registry.dispatch(msg)

    assert called == [msg.data]
    assert satel.state.system_troubles == msg.data


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,args",
    [
        ("arm", ("1234", [1], 0)),
        ("disarm", ("1234", [1])),
        ("clear_alarm", ("1234", [1])),
        ("set_output", ("1234", 3, True)),
        ("set_panel_time", ("1234", datetime(2026, 11, 22, 15, 4, 5))),
    ],
)
async def test_send_methods_call_queue_add(satel, mock_queue, method, args):
    result = await getattr(satel, method)(*args)

    assert result is None
    mock_queue.add_message.assert_awaited_once()
    assert mock_queue.add_message.await_args.args[1] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,args",
    [
        ("arm", ("9876", [1], 0)),
        ("disarm", ("9876", [1])),
        ("clear_alarm", ("9876", [1])),
        ("set_output", ("9876", 3, True)),
        ("set_panel_time", ("9876", datetime(2026, 11, 22, 15, 4, 5))),
    ],
)
async def test_send_methods_do_not_log_user_code(
    satel, mock_queue, caplog, method, args
):
    with caplog.at_level(logging.DEBUG):
        await getattr(satel, method)(*args)

    assert "9876" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "state, command",
    [(True, SatelWriteCommand.OUTPUTS_ON), (False, SatelWriteCommand.OUTPUTS_OFF)],
)
async def test_set_output_waits_for_result(satel, mock_queue, state, command):
    mock_queue.add_message.return_value = _make_result_message(
        SatelResultCode.COMMAND_ACCEPTED
    )

    result = await satel.set_output("1234", 3, state, wait_for_result=True)

    assert isinstance(result, SatelCommandResult)
    assert result.is_success
    sent_msg, wait_for_result = mock_queue.add_message.await_args.args
    assert sent_msg.cmd is command
    assert wait_for_result is True


@pytest.mark.asyncio
async def test_set_panel_time_sends_code_and_ascii_time(satel, mock_queue):
    await satel.set_panel_time("1234", datetime(2026, 11, 22, 15, 4, 5))

    sent_msg, wait_for_result = mock_queue.add_message.await_args.args
    # SATEL integration protocol, 0x8E set RTC clock: 8 bytes user code,
    # then 14 ASCII characters yyyymmddhhmmss.
    assert sent_msg.encode_frame() == _raw_frame(
        bytearray([0x8E])
        + bytearray.fromhex("1234FFFFFFFFFFFF")
        + bytearray(b"20261122150405")
    )
    assert wait_for_result is False


@pytest.mark.asyncio
@pytest.mark.parametrize("tz", [UTC, timezone(timedelta(hours=1))])
async def test_set_panel_time_rejects_aware_datetime_without_sending(
    satel, mock_queue, tz
):
    with pytest.raises(ValueError, match="naive"):
        await satel.set_panel_time("1234", datetime(2026, 11, 22, 15, 4, 5, tzinfo=tz))

    mock_queue.add_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_set_panel_time_waits_for_result(satel, mock_queue):
    mock_queue.add_message.return_value = _make_result_message(
        SatelResultCode.COMMAND_ACCEPTED
    )

    result = await satel.set_panel_time(
        "1234", datetime(2026, 11, 22, 15, 4, 5), wait_for_result=True
    )

    assert isinstance(result, SatelCommandResult)
    assert result.is_success
    assert mock_queue.add_message.await_args.args[1] is True


@pytest.mark.asyncio
async def test_set_panel_time_wait_for_result_rejected(satel, mock_queue):
    mock_queue.add_message.return_value = _make_result_message(
        SatelResultCode.NO_ACCESS
    )

    with pytest.raises(SatelCommandRejectedError) as err:
        await satel.set_panel_time(
            "1234", datetime(2026, 11, 22, 15, 4, 5), wait_for_result=True
        )

    assert err.value.result.code == SatelResultCode.NO_ACCESS


@pytest.mark.asyncio
async def test_read_panel_time(satel, mock_queue):
    mock_queue.add_message.return_value = _typed_message(
        SatelReadCommand.RTC_AND_STATUS,
        bytearray.fromhex("20261122150405") + bytearray(2),
    )

    assert await satel.read_panel_time() == datetime(2026, 11, 22, 15, 4, 5)

    sent_msg, wait_for_result = mock_queue.add_message.await_args.args
    assert sent_msg.cmd is SatelReadCommand.RTC_AND_STATUS
    assert wait_for_result is True


@pytest.mark.asyncio
async def test_read_panel_time_no_response(satel, mock_queue):
    mock_queue.add_message.return_value = None

    assert await satel.read_panel_time() is None


@pytest.mark.asyncio
async def test_set_output_wait_for_result_rejected(satel, mock_queue):
    mock_queue.add_message.return_value = _make_result_message(
        SatelResultCode.NO_ACCESS
    )

    with pytest.raises(SatelCommandRejectedError) as err:
        await satel.set_output("1234", 3, True, wait_for_result=True)

    assert err.value.result.code == SatelResultCode.NO_ACCESS


@pytest.mark.asyncio
async def test_set_output_wait_for_result_no_response(satel, mock_queue):
    mock_queue.add_message.return_value = None

    with pytest.raises(SatelNoResponseError):
        await satel.set_output("1234", 3, True, wait_for_result=True)


@pytest.mark.asyncio
async def test_set_output_wait_for_result_does_not_log_user_code(
    satel, mock_queue, caplog
):
    mock_queue.add_message.return_value = _make_result_message(
        SatelResultCode.COMMAND_ACCEPTED
    )

    with caplog.at_level(logging.DEBUG):
        await satel.set_output("9876", 3, True, wait_for_result=True)

    assert "9876" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,args,command",
    [
        ("arm", ("1234", [1], 0), SatelWriteCommand.PARTITIONS_ARM_MODE_0),
        ("arm", ("1234", [1], 1), SatelWriteCommand.PARTITIONS_ARM_MODE_1),
        ("arm", ("1234", [1], 2), SatelWriteCommand.PARTITIONS_ARM_MODE_2),
        ("arm", ("1234", [1], 3), SatelWriteCommand.PARTITIONS_ARM_MODE_3),
        ("disarm", ("1234", [1]), SatelWriteCommand.PARTITIONS_DISARM),
        (
            "clear_alarm",
            ("1234", [1]),
            SatelWriteCommand.PARTITIONS_CLEAR_ALARM,
        ),
    ],
)
async def test_partition_control_waits_for_result(
    satel, mock_queue, method, args, command
):
    mock_queue.add_message.return_value = _make_result_message(
        SatelResultCode.COMMAND_ACCEPTED
    )

    result = await getattr(satel, method)(*args, wait_for_result=True)

    assert isinstance(result, SatelCommandResult)
    assert result.is_success
    sent_msg, wait_for_result = mock_queue.add_message.await_args.args
    assert sent_msg.cmd is command
    assert wait_for_result is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,args",
    [
        ("arm", ("1234", [1], 0)),
        ("disarm", ("1234", [1])),
        ("clear_alarm", ("1234", [1])),
    ],
)
async def test_partition_control_wait_for_result_rejected(
    satel, mock_queue, method, args
):
    mock_queue.add_message.return_value = _make_result_message(
        SatelResultCode.NO_ACCESS
    )

    with pytest.raises(SatelCommandRejectedError) as err:
        await getattr(satel, method)(*args, wait_for_result=True)

    assert err.value.result.code == SatelResultCode.NO_ACCESS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,args",
    [
        ("arm", ("1234", [1], 0)),
        ("disarm", ("1234", [1])),
        ("clear_alarm", ("1234", [1])),
    ],
)
async def test_partition_control_wait_for_result_no_response(
    satel, mock_queue, method, args
):
    mock_queue.add_message.return_value = None

    with pytest.raises(SatelNoResponseError):
        await getattr(satel, method)(*args, wait_for_result=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,args",
    [
        ("arm", ([1], 0)),
        ("disarm", ([1],)),
        ("clear_alarm", ([1],)),
        ("set_output", (1, True)),
        ("set_panel_time", (datetime(2026, 11, 22, 15, 4, 5),)),
    ],
)
@pytest.mark.parametrize(
    "code",
    [
        "123",
        "12345678901234567",
    ],
)
async def test_control_actions_reject_invalid_user_code_without_sending(
    satel: AsyncSatel, mock_queue, method, args, code
):
    with pytest.raises(ValueError, match="between 4 and 16 characters"):
        await getattr(satel, method)(code, *args)

    mock_queue.add_message.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [-1, 4])
async def test_arm_rejects_invalid_mode_without_sending(
    satel: AsyncSatel, mock_queue, mode
):
    with pytest.raises(ValueError, match="mode must be between 0 and 3"):
        await satel.arm("1234", [1], mode)

    mock_queue.add_message.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "zone_number, payload, expected",
    [
        (1, bytearray([1, 0x00, 0x96]), 20.0),
        (1, bytearray([1, 0xFF, 0xFF]), None),
        (1, None, None),
    ],
)
async def test_read_temperature_returns_expected_value(
    satel, mock_queue, zone_number, payload, expected
):
    mock_queue.add_message.return_value = (
        _typed_message(SatelReadCommand.ZONE_TEMPERATURE, payload)
        if payload is not None
        else None
    )

    result = await satel.read_temperature(zone_number)

    assert result == expected
    mock_queue.add_message.assert_awaited_once()
    sent_msg = mock_queue.add_message.await_args.args[0]
    assert sent_msg.cmd is SatelReadCommand.ZONE_TEMPERATURE


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "side_effect, expected",
    [
        ([20.0, 21.5], {1: 20.0, 2: 21.5}),
        ([20.0, None], {1: 20.0, 2: None}),
    ],
)
async def test_read_temperatures_returns_expected_values(satel, side_effect, expected):
    satel.read_temperature = AsyncMock(side_effect=side_effect)

    result = await satel.read_temperatures([1, 2])

    assert result == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("language_code", "wire_name", "expected_name"),
    [
        # Captured Polish name from c-soft/satel_integra#103.
        pytest.param(0, b"Za\xb3\xb9cz", "Załącz", id="polish"),
        pytest.param(
            0, b"Za\xb3\xb9cz\x81", "Załącz\ufffd", id="polish-undefined-byte"
        ),
        # Captured English name and synthetic samples for the locale defaults.
        pytest.param(1, b"c\x9cur", "cœur", id="english"),
        pytest.param(2, b"\xaa", "Є", id="ukrainian"),
        pytest.param(14, b"\xe1", "α", id="greek"),
        pytest.param(21, b"\xf0", "ğ", id="turkish"),
        pytest.param(30, b"\xcb", "Ė", id="lithuanian"),
        pytest.param(200, b"Za\xb3\xb9cz", "Za³¹cz", id="unmapped"),
        pytest.param(None, b"Za\xb3\xb9cz", "Za³¹cz", id="no-panel-info"),
    ],
)
async def test_device_name_uses_language_at_receipt(
    satel, mock_connection, language_code, wire_name, expected_name
):
    if language_code is not None:
        satel.state.configure_for_panel(
            replace(_panel_info(0), language_code=language_code)
        )
    mock_connection.read_frame.return_value = _raw_frame(
        bytearray([SatelReadCommand.READ_DEVICE_NAME, 0x05, 1, 1])
        + wire_name.ljust(16)
        + b"\x03"
    )
    response = await satel._read_data()
    # Later discovery or a reset must not change the language of this reply.
    satel.state.panel_info = _panel_info(0) if language_code is None else None
    assert isinstance(response, SatelTypedReadMessage)
    assert response.data.name == expected_name


@pytest.mark.asyncio
async def test_read_zone_info_returns_zone_info(satel, mock_queue):
    response = _typed_message(
        SatelReadCommand.READ_DEVICE_NAME,
        bytearray([0x05, 0x01, 0x2A])
        + bytearray(b"Front Door      ")
        + bytearray([0x03]),
    )
    mock_queue.add_message.return_value = response

    result = await satel.read_zone_info(1)

    assert response.data_type is SatelZoneInfo
    assert result == response.data

    mock_queue.add_message.assert_awaited_once()
    sent_msg = mock_queue.add_message.await_args.args[0]
    assert sent_msg.cmd is SatelReadCommand.READ_DEVICE_NAME
    assert sent_msg.msg_data == bytearray([0x05, 0x01])


@pytest.mark.asyncio
async def test_read_partition_info_returns_partition_info(satel, mock_queue):
    response = _typed_message(
        SatelReadCommand.READ_DEVICE_NAME,
        bytearray([0x10, 0x01, 0x03])
        + bytearray(b"Ground Floor    ")
        + bytearray([0x02]),
    )
    mock_queue.add_message.return_value = response

    result = await satel.read_partition_info(1)

    assert isinstance(result, SatelPartitionInfo)
    assert result == response.data

    mock_queue.add_message.assert_awaited_once()
    sent_msg = mock_queue.add_message.await_args.args[0]
    assert sent_msg.cmd is SatelReadCommand.READ_DEVICE_NAME
    assert sent_msg.msg_data == bytearray([0x10, 0x01])


@pytest.mark.asyncio
async def test_read_zone_info_encodes_zone_256_as_zero(satel, mock_queue):
    response = _typed_message(
        SatelReadCommand.READ_DEVICE_NAME,
        bytearray([0x05, 0x00, 0x2A])
        + bytearray(b"Top Floor       ")
        + bytearray([0x00]),
    )
    mock_queue.add_message.return_value = response

    result = await satel.read_zone_info(256)

    assert result is not None
    assert result.device_number == 256
    assert result.partition_assignment is None

    sent_msg = mock_queue.add_message.await_args.args[0]
    assert sent_msg.msg_data == bytearray([0x05, 0x00])


@pytest.mark.asyncio
async def test_read_output_info_returns_output_info(satel, mock_queue):
    response = _typed_message(
        SatelReadCommand.READ_DEVICE_NAME,
        bytearray([0x04, 0x01, 0x10]) + bytearray(b"Output 1        "),
    )
    mock_queue.add_message.return_value = response

    result = await satel.read_output_info(1)

    assert response.data_type is SatelOutputInfo
    assert result == response.data

    mock_queue.add_message.assert_awaited_once()
    sent_msg = mock_queue.add_message.await_args.args[0]
    assert sent_msg.cmd is SatelReadCommand.READ_DEVICE_NAME
    assert sent_msg.msg_data == bytearray([0x04, 0x01])


@pytest.mark.asyncio
async def test_read_output_info_encodes_output_256_as_zero(satel, mock_queue):
    response = _typed_message(
        SatelReadCommand.READ_DEVICE_NAME,
        bytearray([0x04, 0x00, 0x10]) + bytearray(b"Bell            "),
    )
    mock_queue.add_message.return_value = response

    result = await satel.read_output_info(256)

    assert result is not None
    assert result.device_number == 256

    sent_msg = mock_queue.add_message.await_args.args[0]
    assert sent_msg.msg_data == bytearray([0x04, 0x00])


@pytest.mark.asyncio
async def test_read_partition_info_returns_none_without_response(satel, mock_queue):
    mock_queue.add_message.return_value = None

    result = await satel.read_partition_info(1)

    assert result is None


@pytest.mark.asyncio
async def test_read_panel_info_returns_panel_info(satel, mock_queue):
    response = _typed_message(
        SatelReadCommand.INTEGRA_VERSION,
        bytearray([72]) + bytearray(b"12120230221") + bytearray([0x00, 0xFF]),
    )
    mock_queue.add_message.return_value = response

    result = await satel.read_panel_info()

    assert result == response.data

    mock_queue.add_message.assert_awaited_once()
    sent_msg = mock_queue.add_message.await_args.args[0]
    assert sent_msg.cmd is SatelReadCommand.INTEGRA_VERSION


@pytest.mark.asyncio
async def test_read_panel_info_returns_unknown_model_for_unknown_type(
    satel, mock_queue, caplog
):
    mock_queue.add_message.return_value = _typed_message(
        SatelReadCommand.INTEGRA_VERSION,
        bytearray([99]) + bytearray(b"12120230221") + bytearray([0x00, 0x00]),
    )

    with caplog.at_level(logging.WARNING):
        result = await satel.read_panel_info()

    assert result is not None
    assert result.type_code == 99
    assert result.model is None
    assert result.settings_stored_in_flash is False
    assert "Unknown INTEGRA panel type code: 99" in caplog.text
    assert "https://github.com/c-soft/satel_integra/issues/new" in caplog.text


@pytest.mark.asyncio
async def test_read_panel_info_accepts_universal_language_without_warning(
    satel, mock_queue, caplog
):
    mock_queue.add_message.return_value = _typed_message(
        SatelReadCommand.INTEGRA_VERSION,
        bytearray([72]) + b"12120230221" + bytes([255, 0xFF]),
    )

    result = await satel.read_panel_info()

    assert result is not None
    assert result.language_code == 255
    assert "language code 255" not in caplog.text


@pytest.mark.asyncio
async def test_read_panel_info_warns_for_unmapped_language(satel, mock_queue, caplog):
    mock_queue.add_message.return_value = _typed_message(
        SatelReadCommand.INTEGRA_VERSION,
        bytearray([72]) + b"12120230221" + bytes([200, 0xFF]),
    )

    await satel.read_panel_info()

    (warning,) = caplog.records
    assert warning.levelno == logging.WARNING
    assert "language code 200" in warning.getMessage()
    assert "latin-1" in warning.getMessage()
    assert "https://github.com/c-soft/satel_integra/issues/new" in warning.getMessage()


@pytest.mark.asyncio
async def test_read_panel_info_returns_none_without_panel_response(satel, mock_queue):
    mock_queue.add_message.return_value = None

    result = await satel.read_panel_info()

    assert result is None


@pytest.mark.asyncio
@pytest.mark.parametrize("panel_type", [0, 72])
@pytest.mark.parametrize(
    ("family", "info_type", "extra"),
    [
        ("partitions", SatelPartitionInfo, {"object_assignment": 1}),
        ("zones", SatelZoneInfo, {"partition_assignment": 1}),
        ("outputs", SatelOutputInfo, {}),
    ],
)
async def test_scan_family_reads_only_requested_devices(
    satel, family, info_type, extra, panel_type
):
    panel_info = _panel_info(panel_type)
    satel.state.configure_for_panel(panel_info)
    capacity = getattr(panel_info.model, f"max_{family}")
    satel.read_panel_info = AsyncMock(side_effect=AssertionError("unexpected read"))
    readers = {
        "partitions": AsyncMock(),
        "zones": AsyncMock(),
        "outputs": AsyncMock(),
    }
    satel.read_partition_info = readers["partitions"]
    satel.read_zone_info = readers["zones"]
    satel.read_output_info = readers["outputs"]
    expected = [
        info_type(device_number=number, name=f"Device {number}", type_code=1, **extra)
        for number in range(1, capacity + 1)
    ]
    readers[family].side_effect = expected
    progress = []

    result = await getattr(satel, f"scan_{family}")(
        on_progress=lambda completed, total: progress.append((completed, total))
    )

    assert result == expected
    assert [call.args[0] for call in readers[family].await_args_list] == list(
        range(1, capacity + 1)
    )
    assert progress == [(completed, capacity) for completed in range(1, capacity + 1)]
    satel.read_panel_info.assert_not_awaited()
    for other_family, reader in readers.items():
        if other_family != family:
            reader.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("family", ["partitions", "zones", "outputs"])
@pytest.mark.parametrize("panel_type", [None, 99])
async def test_scan_family_requires_known_cached_panel(satel, family, panel_type):
    if panel_type is not None:
        satel.state.configure_for_panel(_panel_info(panel_type))
    satel.read_panel_info = AsyncMock()
    reader = AsyncMock()
    setattr(satel, f"read_{family[:-1]}_info", reader)
    error_type = (
        SatelNoResponseError if panel_type is None else SatelUnexpectedResponseError
    )

    with pytest.raises(error_type):
        await getattr(satel, f"scan_{family}")()

    reader.assert_not_called()
    satel.read_panel_info.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("family", ["partitions", "zones", "outputs"])
@pytest.mark.parametrize(
    "failure",
    [
        None,
        SatelCommandRejectedError(
            SatelReadCommand.READ_DEVICE_NAME,
            SatelCommandResult(SatelResultCode.NO_ACCESS),
        ),
        TimeoutError(),
        ValueError("Malformed metadata"),
        asyncio.CancelledError(),
    ],
    ids=["no_response", "rejection", "timeout", "malformed", "cancelled"],
)
async def test_scan_family_stops_on_failure(satel, family, failure):
    satel.state.configure_for_panel(_panel_info(0))
    unused_address = SatelCommandRejectedError(
        SatelReadCommand.READ_DEVICE_NAME,
        SatelCommandResult(SatelResultCode.OTHER_ERROR),
    )
    reader = AsyncMock(side_effect=[unused_address, failure])
    setattr(satel, f"read_{family[:-1]}_info", reader)
    progress = []
    expected_error = SatelNoResponseError if failure is None else type(failure)

    with pytest.raises(expected_error) as exc_info:
        await getattr(satel, f"scan_{family}")(
            on_progress=lambda completed, total: progress.append((completed, total))
        )

    if failure is not None:
        assert exc_info.value is failure
    else:
        assert str(exc_info.value) == f"No response while scanning {family[:-1]} 2"
    capacity = 4 if family == "partitions" else 24
    assert progress == [(1, capacity)]
    assert [call.args[0] for call in reader.await_args_list] == [1, 2]


@pytest.mark.asyncio
@pytest.mark.parametrize("with_progress", [False, True])
@pytest.mark.parametrize(
    ("family", "capacity", "info_type", "extra"),
    [
        ("partitions", 4, SatelPartitionInfo, {"object_assignment": 1}),
        ("zones", 24, SatelZoneInfo, {"partition_assignment": 1}),
        ("outputs", 24, SatelOutputInfo, {}),
    ],
)
async def test_scan_family_preserves_type_zero_except_outputs(
    satel, family, capacity, info_type, extra, with_progress
):
    satel.state.configure_for_panel(_panel_info(0))
    expected = [
        info_type(device_number=number, name="", type_code=0, **extra)
        for number in range(1, capacity + 1)
    ]
    reader = AsyncMock(side_effect=expected)
    setattr(satel, f"read_{family[:-1]}_info", reader)
    progress = []

    kwargs = {}
    if with_progress:
        kwargs["on_progress"] = lambda completed, total: progress.append(
            (completed, total)
        )
    result = await getattr(satel, f"scan_{family}")(**kwargs)

    assert result == ([] if family == "outputs" else expected)
    assert progress == (
        [(completed, capacity) for completed in range(1, capacity + 1)]
        if with_progress
        else []
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("family", ["partitions", "zones", "outputs"])
async def test_scan_family_skips_unconfigured_devices(satel, family):
    satel.state.configure_for_panel(_panel_info(0))
    unavailable = SatelCommandRejectedError(
        SatelReadCommand.READ_DEVICE_NAME,
        SatelCommandResult(SatelResultCode.OTHER_ERROR),
    )
    reader = AsyncMock(side_effect=unavailable)
    setattr(satel, f"read_{family[:-1]}_info", reader)
    progress = []

    result = await getattr(satel, f"scan_{family}")(
        on_progress=lambda completed, total: progress.append((completed, total))
    )

    capacity = 4 if family == "partitions" else 24
    assert result == []
    assert progress == [(completed, capacity) for completed in range(1, capacity + 1)]
    assert reader.await_count == capacity


@pytest.mark.asyncio
async def test_scan_outputs_keeps_configured_output_without_name(satel):
    satel.state.configure_for_panel(_panel_info(0))
    configured_outputs = [
        SatelOutputInfo(device_number=number, name="", type_code=1) for number in (2, 4)
    ]
    by_number = {output.device_number: output for output in configured_outputs}
    satel.read_output_info = AsyncMock(
        side_effect=lambda number: by_number.get(
            number,
            SatelOutputInfo(device_number=number, name=f"Output {number}", type_code=0),
        )
    )

    result = await satel.scan_outputs()

    assert result == configured_outputs


@pytest.mark.asyncio
async def test_read_panel_info_rejects_unexpected_panel_response(satel, mock_queue):
    mock_queue.add_message.return_value = SatelReadMessage(
        SatelReadCommand.READ_DEVICE_NAME, bytearray()
    )

    with pytest.raises(SatelUnexpectedResponseError, match="Unexpected response type"):
        await satel.read_panel_info()


@pytest.mark.asyncio
async def test_read_panel_info_rejects_wrong_typed_data(satel, mock_queue):
    mock_queue.add_message.return_value = _typed_message(
        SatelReadCommand.MODULE_VERSION,
        bytearray(b"12320120527") + bytearray([0b0000_0101]),
    )

    with pytest.raises(
        SatelUnexpectedResponseError,
        match=("expected SatelPanelInfo, got SatelCommunicationModuleInfo"),
    ):
        await satel.read_panel_info()


@pytest.mark.asyncio
async def test_read_communication_module_info_returns_module_info(satel, mock_queue):
    response = _typed_message(
        SatelReadCommand.MODULE_VERSION,
        bytearray(b"12320120527") + bytearray([0b0000_0101]),
    )
    mock_queue.add_message.return_value = response

    result = await satel.read_communication_module_info()

    assert result == response.data

    mock_queue.add_message.assert_awaited_once()
    sent_msg = mock_queue.add_message.await_args.args[0]
    assert sent_msg.cmd is SatelReadCommand.MODULE_VERSION


@pytest.mark.asyncio
async def test_read_communication_module_info_returns_none_without_module_response(
    satel, mock_queue
):
    mock_queue.add_message.return_value = None

    result = await satel.read_communication_module_info()

    assert result is None


@pytest.mark.asyncio
async def test_read_communication_module_info_rejects_unexpected_response(
    satel, mock_queue
):
    mock_queue.add_message.return_value = SatelReadMessage(
        SatelReadCommand.READ_DEVICE_NAME, bytearray()
    )

    with pytest.raises(SatelUnexpectedResponseError, match="Unexpected response type"):
        await satel.read_communication_module_info()


@pytest.mark.asyncio
async def test_read_temperature_rejects_unexpected_response_type(satel, mock_queue):
    mock_queue.add_message.return_value = SatelReadMessage(
        SatelReadCommand.READ_DEVICE_NAME, bytearray()
    )

    with pytest.raises(SatelUnexpectedResponseError, match="Unexpected response type"):
        await satel.read_temperature(1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,args",
    [
        ("read_temperature", (0,)),
        ("read_zone_info", (0,)),
        ("read_output_info", (0,)),
    ],
)
async def test_single_device_reads_reject_invalid_device_number(satel, method, args):
    with pytest.raises(ValueError, match="device_number must be between 1 and 256"):
        await getattr(satel, method)(*args)


@pytest.mark.asyncio
async def test_read_zone_info_returns_none_without_response(satel, mock_queue):
    mock_queue.add_message.return_value = None

    result = await satel.read_zone_info(1)

    assert result is None


@pytest.mark.asyncio
async def test_read_output_info_returns_none_without_response(satel, mock_queue):
    mock_queue.add_message.return_value = None

    result = await satel.read_output_info(1)

    assert result is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,args",
    [
        ("read_partition_info", (1,)),
        ("read_zone_info", (1,)),
        ("read_output_info", (1,)),
        ("read_panel_info", ()),
    ],
)
async def test_read_method_raises_for_rejected_result(satel, mock_queue, method, args):
    mock_queue.add_message.return_value = _make_result_message(
        SatelResultCode.OTHER_ERROR
    )

    with pytest.raises(SatelCommandRejectedError) as exc_info:
        await getattr(satel, method)(*args)

    assert exc_info.value.result.code is SatelResultCode.OTHER_ERROR


@pytest.mark.asyncio
async def test_read_method_rejects_success_result_without_data(satel, mock_queue):
    mock_queue.add_message.return_value = _make_result_message(SatelResultCode.OK)

    with pytest.raises(SatelUnexpectedResponseError, match="Unexpected response type"):
        await satel.read_panel_info()


@pytest.mark.asyncio
async def test_read_zone_info_rejects_unexpected_response_type(satel, mock_queue):
    mock_queue.add_message.return_value = SatelReadMessage(
        SatelReadCommand.READ_DEVICE_NAME, bytearray([0x01])
    )

    with pytest.raises(SatelUnexpectedResponseError, match="Unexpected response type"):
        await satel.read_zone_info(1)


@pytest.mark.asyncio
async def test_read_output_info_rejects_unexpected_response_type(satel, mock_queue):
    mock_queue.add_message.return_value = SatelReadMessage(
        SatelReadCommand.READ_DEVICE_NAME, bytearray([0x01])
    )

    with pytest.raises(SatelUnexpectedResponseError, match="Unexpected response type"):
        await satel.read_output_info(1)


@pytest.mark.asyncio
async def test_read_partition_info_rejects_unexpected_response_type(satel, mock_queue):
    mock_queue.add_message.return_value = SatelReadMessage(
        SatelReadCommand.READ_DEVICE_NAME, bytearray([0x01])
    )

    with pytest.raises(SatelUnexpectedResponseError, match="Unexpected response type"):
        await satel.read_partition_info(1)


@pytest.mark.asyncio
async def test_read_zone_info_rejects_zone_mismatch(satel, mock_queue):
    mock_queue.add_message.return_value = _typed_message(
        SatelReadCommand.READ_DEVICE_NAME,
        bytearray([0x05, 0x02, 0x2A])
        + bytearray(b"Front Door      ")
        + bytearray([0x03]),
    )

    with pytest.raises(ValueError, match="Zone info response zone mismatch"):
        await satel.read_zone_info(1)


@pytest.mark.asyncio
async def test_read_output_info_rejects_output_mismatch(satel, mock_queue):
    mock_queue.add_message.return_value = _typed_message(
        SatelReadCommand.READ_DEVICE_NAME,
        bytearray([0x04, 0x02, 0x10]) + bytearray(b"Output 2        "),
    )

    with pytest.raises(ValueError, match="Output info response output mismatch"):
        await satel.read_output_info(1)


@pytest.mark.asyncio
async def test_read_partition_info_rejects_partition_mismatch(satel, mock_queue):
    mock_queue.add_message.return_value = _typed_message(
        SatelReadCommand.READ_DEVICE_NAME,
        bytearray([0x10, 0x02, 0x03])
        + bytearray(b"Ground Floor    ")
        + bytearray([0x02]),
    )

    with pytest.raises(ValueError, match="Partition info response partition mismatch"):
        await satel.read_partition_info(1)


@pytest.mark.asyncio
async def test_read_partition_info_rejects_invalid_partition_number(satel) -> None:
    with pytest.raises(ValueError, match="partition_id must be between 1 and 32"):
        await satel.read_partition_info(0)

    with pytest.raises(ValueError, match="partition_id must be between 1 and 32"):
        await satel.read_partition_info(33)


@pytest.mark.asyncio
async def test_close_cancels_tasks(satel):
    reading_task = asyncio.create_task(asyncio.sleep(999))
    keepalive_task = asyncio.create_task(asyncio.sleep(999))
    satel._running_tasks = {reading_task, keepalive_task}

    await satel.close()

    assert not satel._running_tasks
    assert reading_task.cancelled()
    assert keepalive_task.cancelled()
    satel._connection.close.assert_awaited_once()
    satel._queue.stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_read_data_exception_returns_none(satel):
    satel._connection.read_frame.side_effect = Exception("boom")

    result = await satel._read_data()
    assert result is None


@pytest.mark.asyncio
async def test_start_starts_background_tasks(satel):
    satel._watch_connection_stopped = AsyncMock()
    satel._reading_loop = AsyncMock()
    satel._keepalive_loop = AsyncMock()
    satel._monitor_reconnection_loop = AsyncMock()
    satel._start_task = MagicMock(side_effect=lambda coro: asyncio.create_task(coro))
    satel.start_monitoring = AsyncMock()

    await satel.start(enable_monitoring=True)

    assert satel._start_task.call_count == 4
    satel._connection.ensure_connected.assert_awaited_once()
    satel._queue.start.assert_awaited_once()
    satel.start_monitoring.assert_awaited()


@pytest.mark.asyncio
async def test_start_initializes_panel_state_before_monitoring(satel):
    panel_info = _panel_info(0)
    satel._start_task = MagicMock(side_effect=lambda coro: coro.close())
    satel.read_panel_info = AsyncMock(return_value=panel_info)

    async def assert_initialized():
        assert satel.state.panel_info is panel_info
        assert len(satel.state.zones) == 24
        assert len(satel.state.outputs) == 24

    satel.start_monitoring = AsyncMock(side_effect=assert_initialized)

    await satel.start(enable_monitoring=True)

    satel.read_panel_info.assert_awaited_once()
    satel.start_monitoring.assert_awaited_once()


@pytest.mark.asyncio
async def test_start_monitoring_continues_when_panel_discovery_fails(satel):
    satel._start_task = MagicMock(side_effect=lambda coro: coro.close())
    satel.read_panel_info = AsyncMock(
        side_effect=SatelUnexpectedResponseError("Malformed panel information")
    )
    satel.start_monitoring = AsyncMock()

    await satel.start(enable_monitoring=True)

    satel.start_monitoring.assert_awaited_once()

    satel._message_handler_registry.dispatch(
        _typed_message(SatelReadCommand.ZONES_VIOLATED, bytearray(16))
    )
    assert len(satel.state.zones) == 256
    assert satel.state.zones[129].violated is None


@pytest.mark.asyncio
async def test_start_skips_monitoring(satel):
    satel._watch_connection_stopped = AsyncMock()
    satel._reading_loop = AsyncMock()
    satel._keepalive_loop = AsyncMock()
    satel._start_task = MagicMock(side_effect=lambda coro: asyncio.create_task(coro))
    satel.read_panel_info = AsyncMock(return_value=_panel_info(0))
    satel.start_monitoring = AsyncMock()

    await satel.start(enable_monitoring=False)

    assert satel._start_task.call_count == 3
    satel.read_panel_info.assert_awaited_once()
    assert len(satel.state.zones) == 24
    assert len(satel.state.outputs) == 24
    satel.start_monitoring.assert_not_awaited()


@pytest.mark.asyncio
async def test_start_returns_early_when_initial_connection_fails(satel, mock_queue):
    satel._connection.ensure_connected.side_effect = SatelConnectionStoppedError
    satel._connection.stopped = True
    satel._start_task = MagicMock()
    satel.start_monitoring = AsyncMock()

    await satel.start(enable_monitoring=True)

    satel._start_task.assert_not_called()
    mock_queue.stop.assert_not_awaited()
    mock_queue.start.assert_not_awaited()
    satel.start_monitoring.assert_not_awaited()


@pytest.mark.asyncio
async def test_keepalive_loop_stops_when_connection_closes(
    satel, mock_connection, fake_sleep_factory
):
    fake_sleep_factory(
        lambda sleep_count, _duration, _loop: (
            setattr(mock_connection, "stopped", True) if sleep_count == 2 else None
        )
    )
    satel._send_data_and_wait = AsyncMock(return_value=MagicMock())

    await satel._keepalive_loop()

    satel._send_data_and_wait.assert_called_once()


@pytest.mark.asyncio
async def test_keepalive_loop_sends_rtc_and_status_query(
    satel, mock_connection, fake_sleep_factory
):
    fake_sleep_factory(
        lambda sleep_count, _duration, _loop: (
            setattr(mock_connection, "stopped", True) if sleep_count == 2 else None
        )
    )
    satel._send_data_and_wait = AsyncMock(return_value=MagicMock())

    await satel._keepalive_loop()

    satel._send_data_and_wait.assert_called_once()
    keepalive_message = satel._send_data_and_wait.await_args.args[0]
    assert satel._send_data_and_wait.await_args.args[1] is SatelRtcAndStatus
    assert keepalive_message.cmd is SatelReadCommand.RTC_AND_STATUS
    assert keepalive_message.msg_data == bytearray()


@pytest.mark.asyncio
async def test_keepalive_timeout_marks_same_connection_as_lost(
    satel, mock_connection, monkeypatch, caplog
):
    monkeypatch.setattr("satel_integra.satel_integra.KEEPALIVE_INTERVAL", 0.01)
    satel._send_data_and_wait = AsyncMock(side_effect=[None, asyncio.CancelledError()])

    with caplog.at_level(logging.DEBUG):
        with pytest.raises(asyncio.CancelledError):
            await satel._keepalive_loop()

    assert "Keepalive timed out on current connection" in caplog.text
    mock_connection.disconnect.assert_awaited_once()


@pytest.mark.asyncio
async def test_stale_keepalive_timeout_does_not_disconnect_reconnected_session(
    satel, mock_connection, monkeypatch, caplog
):
    monkeypatch.setattr("satel_integra.satel_integra.KEEPALIVE_INTERVAL", 0.01)
    calls = 0

    async def timeout_after_reconnect(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls > 1:
            raise asyncio.CancelledError
        mock_connection.generation = 2
        return None

    satel._send_data_and_wait = AsyncMock(side_effect=timeout_after_reconnect)

    with caplog.at_level(logging.DEBUG):
        with pytest.raises(asyncio.CancelledError):
            await satel._keepalive_loop()

    assert (
        "Ignoring stale keepalive timeout from connection generation 1" in caplog.text
    )
    mock_connection.disconnect.assert_not_awaited()


@pytest.mark.asyncio
async def test_keepalive_loop_logs_late_wakeup(
    satel, mock_connection, monkeypatch, caplog, fake_loop
):
    sleep_calls = []

    async def fake_sleep(duration):
        sleep_calls.append(duration)
        fake_loop.now += duration + 2
        if len(sleep_calls) > 1:
            raise asyncio.CancelledError

    monkeypatch.setattr("satel_integra.satel_integra.asyncio.sleep", fake_sleep)
    satel._send_data_and_wait = AsyncMock(return_value=MagicMock())

    with caplog.at_level(logging.DEBUG):
        with pytest.raises(asyncio.CancelledError):
            await satel._keepalive_loop()

    assert "Keepalive woke up 2.000s after the idle deadline" in caplog.text


@pytest.mark.asyncio
async def test_keepalive_loop_waits_full_interval_while_disconnected(
    satel, mock_connection, fake_sleep_factory
):
    mock_connection.connected = False
    sleep_calls = fake_sleep_factory(
        lambda sleep_count, _duration, _loop: (
            setattr(mock_connection, "connected", True) if sleep_count == 2 else None
        )
    )
    satel._send_data_and_wait = AsyncMock(side_effect=asyncio.CancelledError())

    with pytest.raises(asyncio.CancelledError):
        await satel._keepalive_loop()

    assert sleep_calls == [5, 5]
    satel._send_data_and_wait.assert_awaited_once()


@pytest.mark.asyncio
async def test_keepalive_loop_skips_send_when_recent_outbound_traffic_seen(
    satel, mock_connection, fake_sleep_factory
):
    sleep_calls = fake_sleep_factory(
        lambda sleep_count, _duration, loop: (
            setattr(mock_connection, "last_outbound_activity", loop.now)
            if sleep_count == 1
            else None
        )
    )
    satel._send_data_and_wait = AsyncMock(side_effect=asyncio.CancelledError())

    with pytest.raises(asyncio.CancelledError):
        await satel._keepalive_loop()

    assert sleep_calls == [5, 5]
    satel._send_data_and_wait.assert_awaited_once()


@pytest.mark.asyncio
async def test_keepalive_loop_logs_why_send_was_skipped(
    satel, mock_connection, caplog, fake_sleep_factory
):
    fake_sleep_factory(
        lambda sleep_count, _duration, loop: (
            setattr(mock_connection, "stopped", True)
            if sleep_count == 2
            else setattr(mock_connection, "last_outbound_activity", loop.now)
        )
    )

    with caplog.at_level(logging.DEBUG):
        await satel._keepalive_loop()

    assert "Keepalive skipped because outbound activity was seen" in caplog.text


@pytest.mark.asyncio
async def test_reading_loop_processes_message(satel, mock_connection):
    msg = MagicMock()
    msg.cmd = 1

    satel._connection.ensure_connected = AsyncMock(
        side_effect=[None, SatelConnectionStoppedError]
    )
    satel._read_data = AsyncMock(return_value=msg)
    satel._message_handler_registry.dispatch = MagicMock(return_value=True)

    await satel._reading_loop()

    satel._message_handler_registry.dispatch.assert_called_once_with(msg)


@pytest.mark.asyncio
async def test_reading_loop_continues_after_handler_error(satel, mock_connection):
    first = MagicMock()
    first.cmd = 1
    second = MagicMock()
    second.cmd = 1

    satel._connection.ensure_connected = AsyncMock(
        side_effect=[None, None, SatelConnectionStoppedError]
    )
    satel._read_data = AsyncMock(side_effect=[first, second])

    satel._message_handler_registry.dispatch = MagicMock(
        side_effect=[ValueError("bad frame"), True]
    )

    await satel._reading_loop()

    assert satel._message_handler_registry.dispatch.call_count == 2


@pytest.mark.asyncio
async def test_reading_loop_forwards_expected_read_response_to_queue(
    satel, mock_connection, mock_queue
):
    msg = MagicMock()
    msg.cmd = SatelReadCommand.RTC_AND_STATUS

    satel._connection.ensure_connected = AsyncMock(
        side_effect=[None, SatelConnectionStoppedError]
    )
    satel._read_data = AsyncMock(return_value=msg)

    await satel._reading_loop()

    mock_queue.on_message_received.assert_called_once_with(msg)


@pytest.mark.asyncio
async def test_reading_loop_forwards_unexpected_read_response_to_queue_filter(
    satel, mock_connection, mock_queue
):
    msg = MagicMock()
    msg.cmd = SatelReadCommand.ZONES_VIOLATED

    satel._connection.ensure_connected = AsyncMock(
        side_effect=[None, SatelConnectionStoppedError]
    )
    satel._read_data = AsyncMock(return_value=msg)

    await satel._reading_loop()

    mock_queue.on_message_received.assert_called_once_with(msg)


@pytest.mark.asyncio
async def test_reading_loop_stops_when_reconnect_closes_connection(
    satel, mock_connection
):
    satel._connection.ensure_connected = AsyncMock(
        side_effect=SatelConnectionStoppedError
    )
    satel._read_data = AsyncMock()

    await satel._reading_loop()

    satel._read_data.assert_not_awaited()
    satel._queue.stop.assert_not_awaited()


@pytest.mark.asyncio
async def test_monitor_reconnection_loop_exits_when_connection_closes(satel):
    satel._connection.wait_reconnected.side_effect = SatelConnectionStoppedError
    satel._connection.stopped = True
    satel.start_monitoring = AsyncMock()

    await satel._monitor_reconnection_loop()

    satel._queue.stop.assert_not_awaited()
    satel.start_monitoring.assert_not_awaited()


@pytest.mark.asyncio
async def test_watch_connection_stopped_stops_queue_and_tasks(satel):
    satel._running_tasks = {
        asyncio.create_task(asyncio.sleep(999)),
        asyncio.create_task(asyncio.sleep(999)),
        asyncio.create_task(asyncio.sleep(999)),
    }

    await satel._watch_connection_stopped()

    assert not satel._running_tasks
    satel._queue.stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_connect_passes_verify_connection_flag(satel, mock_connection):
    await satel.connect(verify_connection=False)

    mock_connection.connect.assert_awaited_once_with(
        verify_connection=False,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc_type",
    [
        SatelConnectFailedError,
        SatelPanelBusyError,
        SatelConnectionInitializationError,
        SatelConnectionStoppedError,
    ],
)
async def test_connect_returns_false_in_compat_mode_for_connect_exceptions(
    satel, mock_connection, exc_type
):
    mock_connection.connect.side_effect = exc_type("boom")

    result = await satel.connect()

    assert result is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc_type",
    [
        SatelConnectFailedError,
        SatelPanelBusyError,
        SatelConnectionInitializationError,
        SatelConnectionStoppedError,
    ],
)
async def test_connect_raises_in_strict_mode_for_connect_exceptions(
    satel, mock_connection, exc_type
):
    mock_connection.connect.side_effect = exc_type("boom")

    with pytest.raises(exc_type, match="boom"):
        await satel.connect(raise_exceptions=True)


def test_add_connection_status_callback_forwards_to_connection(satel, mock_connection):
    callback = MagicMock()
    unsubscribe = MagicMock()
    mock_connection.add_connection_state_callback.return_value = unsubscribe

    result = satel.add_connection_status_callback(callback)

    mock_connection.add_connection_state_callback.assert_any_call(callback)
    assert result is unsubscribe


def test_connection_state_changed_logs_lost_once(satel, mock_connection, caplog):
    mock_connection.connected = False
    mock_connection.stopped = False

    with caplog.at_level(logging.INFO):
        satel._connection_state_changed()
        satel._connection_state_changed()

    assert caplog.text.count("Connection to Satel Integra panel lost") == 1


def test_connection_state_changed_logs_restored_once_after_loss(
    satel, mock_connection, caplog
):
    mock_connection.connected = False
    satel._connection_state_changed()

    mock_connection.connected = True
    with caplog.at_level(logging.INFO):
        satel._connection_state_changed()
        satel._connection_state_changed()

    assert caplog.text.count("Connection to Satel Integra panel restored") == 1


def test_connection_state_changed_does_not_log_restored_without_prior_loss(
    satel, mock_connection, caplog
):
    mock_connection.connected = True

    with caplog.at_level(logging.INFO):
        satel._connection_state_changed()

    assert "Connection to Satel Integra panel restored" not in caplog.text


def test_connection_state_changed_does_not_log_during_shutdown(
    satel, mock_connection, caplog
):
    satel._closing = True
    mock_connection.connected = False

    with caplog.at_level(logging.INFO):
        satel._connection_state_changed()

    assert "Connection to Satel Integra panel lost" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error_type", [SatelMonitoringStartError, asyncio.CancelledError]
)
async def test_start_rolls_back_when_monitoring_fails(satel, error_type):
    error = error_type()
    # Dispose of background coroutines without scheduling real tasks.
    satel._start_task = MagicMock(side_effect=lambda coro: coro.close())
    satel.start_monitoring = AsyncMock(side_effect=error)
    satel.close = AsyncMock()

    with pytest.raises(error_type) as exc_info:
        await satel.start(enable_monitoring=True)

    satel.close.assert_awaited_once()
    assert exc_info.value is error
