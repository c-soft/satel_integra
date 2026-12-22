import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from satel_integra.connection import SatelConnection
from satel_integra.exceptions import (
    SatelConnectFailedError,
    SatelConnectionInitializationError,
    SatelConnectionStoppedError,
    SatelPanelBusyError,
)
from satel_integra.transport import SatelEncryptedTransport


@pytest.fixture
def mock_transport():
    transport = MagicMock()
    transport.connected = False

    async def connect():
        transport.connected = True
        return True

    async def close():
        transport.connected = False

    transport.connect = AsyncMock(side_effect=connect)
    transport.read_initial_data = AsyncMock(return_value=b"")
    transport.send_frame = AsyncMock(return_value=True)
    transport.read_frame = AsyncMock(return_value=b"probe-response")
    transport.close = AsyncMock(side_effect=close)

    return transport


@pytest.fixture
def mock_connection(mock_transport: AsyncMock) -> SatelConnection:
    """Fixture that returns a SatelConnection with a patched _transport."""
    conn = SatelConnection("127.0.0.1", 7094)
    conn._transport = mock_transport

    async def close():
        mock_transport.connected = False
        await conn._transport_connection_lost()

    mock_transport.close.side_effect = close
    return conn


@pytest.mark.asyncio
async def test_connection_state_subscription_can_be_removed(mock_connection):
    callback = MagicMock()

    unsubscribe = mock_connection.add_connection_state_callback(callback)
    await mock_connection.notify_state_changed()
    callback.assert_called_once_with()

    unsubscribe()

    await mock_connection.notify_state_changed()

    callback.assert_called_once_with()


@pytest.mark.asyncio
async def test_connect_success(mock_connection, mock_transport):
    callback = AsyncMock()
    mock_connection.add_connection_state_callback(callback)

    await mock_connection.connect()

    mock_transport.connect.assert_awaited_once()
    mock_transport.read_initial_data.assert_awaited_once()
    mock_transport.send_frame.assert_awaited_once()
    mock_transport.read_frame.assert_awaited_once()
    mock_transport.close.assert_not_awaited()
    assert mock_connection.connected is True
    assert mock_connection.generation == 1
    callback.assert_awaited_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize("validation_method", ["read_initial_data", "read_frame"])
async def test_cancelled_validation_closes_transport_and_allows_retry(
    mock_connection, mock_transport, validation_method
):
    validation_started = asyncio.Event()

    async def wait_during_validation():
        validation_started.set()
        await asyncio.Event().wait()

    validation_mock = getattr(mock_transport, validation_method)
    validation_mock.side_effect = wait_during_validation
    callback = AsyncMock()
    mock_connection.add_connection_state_callback(callback)

    connect_task = asyncio.create_task(mock_connection.connect())
    await validation_started.wait()

    assert mock_transport.connected is True
    assert mock_connection.connected is False

    connect_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await connect_task

    assert mock_transport.connected is False
    assert mock_connection.connected is False
    mock_transport.close.assert_awaited_once()
    callback.assert_not_awaited()

    validation_mock.side_effect = None
    await mock_connection.connect()

    assert mock_transport.connect.await_count == 2
    assert mock_connection.connected is True
    callback.assert_awaited_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize("reconnecting", [False, True])
async def test_cancelled_ready_callback_leaves_connection_fully_finalized(
    mock_connection, mock_transport, reconnecting
):
    if reconnecting:
        await mock_connection.connect()
        await mock_connection.disconnect()

    callback_started = asyncio.Event()

    async def blocking_callback():
        callback_started.set()
        await asyncio.Event().wait()

    mock_connection.add_connection_state_callback(blocking_callback)
    connect_task = asyncio.create_task(mock_connection.connect())
    await callback_started.wait()

    connect_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await connect_task

    expected_generation = 2 if reconnecting else 1
    assert mock_connection.connected is True
    assert mock_connection.generation == expected_generation
    assert mock_connection._had_connection is True
    assert mock_connection._reconnected_event.is_set() is reconnecting
    assert mock_transport.connected is True
    assert mock_transport.connect.await_count == expected_generation

    await mock_connection.connect()

    assert mock_connection.generation == expected_generation
    assert mock_transport.connect.await_count == expected_generation


@pytest.mark.asyncio
async def test_read_frame_notifies_when_ready_connection_is_lost(
    mock_connection, mock_transport
):
    callback = AsyncMock()
    mock_connection.add_connection_state_callback(callback)
    await mock_connection.connect()
    callback.reset_mock()

    async def lose_connection():
        mock_transport.connected = False
        await mock_connection._transport_connection_lost()
        return None

    mock_transport.read_frame.side_effect = lose_connection

    assert await mock_connection.read_frame() is None
    callback.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_connect_config_failure_raises(mock_connection, mock_transport):
    mock_transport.connect.side_effect = SatelConnectFailedError("boom")

    with pytest.raises(SatelConnectFailedError, match="boom"):
        await mock_connection.connect()

    assert mock_connection.stopped is False
    mock_transport.connect.assert_awaited_once()
    mock_transport.close.assert_awaited_once()
    mock_transport.send_frame.assert_not_awaited()
    mock_transport.read_frame.assert_not_awaited()
    mock_transport.read_initial_data.assert_not_awaited()


@pytest.mark.asyncio
async def test_connect_device_busy_raises(mock_connection, mock_transport, monkeypatch):
    monkeypatch.setattr("satel_integra.connection.BUSY_RETRY_DELAY", 0)
    mock_transport.read_initial_data.return_value = b"Busy!\r\n"

    with pytest.raises(
        SatelPanelBusyError,
        match="Panel reports busy because another client is connected",
    ):
        await mock_connection.connect()

    assert mock_connection.stopped is False
    assert mock_transport.connect.await_count == 2
    assert mock_transport.close.await_count == 2
    mock_transport.send_frame.assert_not_awaited()
    mock_transport.read_frame.assert_not_awaited()
    assert mock_transport.read_initial_data.await_count == 2


@pytest.mark.asyncio
async def test_connect_retries_once_when_device_busy(
    mock_connection, mock_transport, monkeypatch
):
    sleep = AsyncMock()
    monkeypatch.setattr("satel_integra.connection.asyncio.sleep", sleep)
    mock_transport.read_initial_data.side_effect = [b"Busy!\r\n", b""]
    mock_connection._verify_protocol = AsyncMock()

    await mock_connection.connect()

    assert mock_connection.connected
    sleep.assert_awaited_once_with(0.5)
    assert mock_transport.connect.await_count == 2


@pytest.mark.asyncio
async def test_connect_readiness_failure_closes_connection(
    mock_connection, mock_transport
):
    mock_transport.read_initial_data.return_value = None

    with pytest.raises(
        SatelConnectionInitializationError,
        match="Panel did not provide initial data after connecting",
    ):
        await mock_connection.connect()

    assert mock_connection.stopped is False
    mock_transport.connect.assert_awaited_once()
    mock_transport.close.assert_awaited_once()
    mock_transport.send_frame.assert_not_awaited()
    mock_transport.read_frame.assert_not_awaited()
    mock_transport.read_initial_data.assert_awaited_once()


@pytest.mark.asyncio
async def test_connect_can_skip_startup_verification(mock_connection, mock_transport):
    await mock_connection.connect(verify_connection=False)

    mock_transport.connect.assert_awaited_once()
    mock_transport.close.assert_not_awaited()
    mock_transport.read_initial_data.assert_not_awaited()
    mock_transport.send_frame.assert_not_awaited()
    mock_transport.read_frame.assert_not_awaited()


@pytest.mark.asyncio
async def test_connect_protocol_probe_failure_raises(mock_connection, mock_transport):
    mock_transport.read_frame.return_value = None

    with pytest.raises(
        SatelConnectionInitializationError,
        match="Panel did not respond to the startup protocol probe",
    ):
        await mock_connection.connect()

    assert mock_connection.stopped is False
    mock_transport.send_frame.assert_awaited_once()
    mock_transport.read_frame.assert_awaited_once()
    mock_transport.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_failed_reconnection_verification_does_not_notify_ready(
    mock_connection, mock_transport
):
    callback = AsyncMock()
    mock_connection.add_connection_state_callback(callback)
    await mock_connection.connect()

    await mock_connection.disconnect()
    callback.reset_mock()
    mock_transport.read_frame.return_value = None

    with pytest.raises(SatelConnectionInitializationError):
        await mock_connection.connect()

    callback.assert_not_awaited()
    assert mock_connection._ready is False


@pytest.mark.asyncio
async def test_connect_protocol_probe_timeout_raises(mock_connection, mock_transport):
    mock_transport.read_frame.side_effect = asyncio.TimeoutError

    with pytest.raises(
        SatelConnectionInitializationError,
        match="Panel did not respond to the startup protocol probe before timeout",
    ):
        await mock_connection.connect()

    assert mock_connection.stopped is False
    mock_transport.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_connect_raises_when_stopped(mock_connection, mock_transport):
    mock_connection._stopped = True

    with pytest.raises(SatelConnectionStoppedError, match="Connection is stopped"):
        await mock_connection.connect()

    mock_transport.connect.assert_not_awaited()
    mock_transport.read_initial_data.assert_not_awaited()
    mock_transport.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_ensure_connected_already_connected(mock_connection, mock_transport):
    mock_transport.connected = True
    mock_connection._ready = True

    await mock_connection.ensure_connected()

    mock_transport.connect.assert_not_awaited()


@pytest.mark.asyncio
async def test_ensure_connected_reconnect(mock_connection, mock_transport):
    await mock_connection.ensure_connected()
    assert mock_transport.connect.await_count == 1


@pytest.mark.asyncio
async def test_ensure_connected_retries_after_transient_connect_failure(
    mock_connection, mock_transport, monkeypatch
):
    attempts = 0

    async def flaky_connect():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            mock_transport.connected = False
            raise SatelConnectFailedError("boom")

        mock_transport.connected = True
        return True

    mock_transport.connect = AsyncMock(side_effect=flaky_connect)
    sleep_mock = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep_mock)

    await asyncio.wait_for(mock_connection.ensure_connected(), timeout=1.0)

    assert attempts == 2
    assert mock_connection.stopped is False
    sleep_mock.assert_awaited_once_with(mock_connection._reconnection_timeout)


@pytest.mark.asyncio
async def test_ensure_connected_raises_when_stopped(mock_connection):
    mock_connection._stopped = True

    with pytest.raises(SatelConnectionStoppedError):
        await mock_connection.ensure_connected()


@pytest.mark.asyncio
async def test_disconnect_closes_transport_without_stopping_client(
    mock_connection, mock_transport
):
    mock_transport.connected = True
    mock_connection._last_outbound_activity = 123.0

    await mock_connection.disconnect()

    assert mock_connection.stopped is False
    assert mock_connection.last_outbound_activity is None
    mock_transport.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_send_frame_updates_last_outbound_activity_timestamp(
    mock_connection, monkeypatch
):
    loop = MagicMock()
    loop.time.return_value = 42.0
    monkeypatch.setattr(
        "satel_integra.connection.asyncio.get_running_loop", lambda: loop
    )

    result = await mock_connection.send_frame(b"frame")

    assert result is True
    assert mock_connection.last_outbound_activity == 42.0


@pytest.mark.asyncio
async def test_read_frame_does_not_update_last_outbound_activity(
    mock_connection, monkeypatch
):
    loop = MagicMock()
    loop.time.return_value = 84.0
    monkeypatch.setattr(
        "satel_integra.connection.asyncio.get_running_loop", lambda: loop
    )
    mock_connection._last_outbound_activity = 42.0

    frame = await mock_connection.read_frame()

    assert frame == b"probe-response"
    assert mock_connection.last_outbound_activity == 42.0


@pytest.mark.asyncio
async def test_check_connection_read_exception(mock_connection, mock_transport):
    mock_transport.connected = True
    mock_transport.read_initial_data.side_effect = Exception("boom")

    with pytest.raises(
        SatelConnectionInitializationError,
        match="Panel failed connection readiness checks",
    ):
        await mock_connection._check_connection()

    assert mock_connection.stopped is False
    mock_transport.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_check_connection_raises_when_initial_read_unavailable(
    mock_connection, mock_transport
):
    mock_transport.connected = True
    mock_transport.read_initial_data.return_value = None

    with pytest.raises(
        SatelConnectionInitializationError,
        match="Panel did not provide initial data after connecting",
    ):
        await mock_connection._check_connection()

    mock_transport.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_encrypted_check_connection_treats_unexpected_data_as_busy(
    mock_connection, mock_transport
):
    mock_transport.read_initial_data.return_value = b"\x93\xaa\x10\x01"
    mock_connection._transport = SatelEncryptedTransport(
        "127.0.0.1", 7094, "abcdefghijkl"
    )
    mock_connection._transport.read_initial_data = mock_transport.read_initial_data
    mock_connection._transport.close = mock_transport.close
    mock_connection._transport._reader = object()
    mock_connection._transport._writer = object()

    with pytest.raises(
        SatelPanelBusyError,
        match="Encrypted panel returned startup data indicating the session is busy",
    ):
        await mock_connection._check_connection()

    mock_transport.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_encrypted_check_connection_timeout_is_healthy(
    mock_connection, mock_transport
):
    async def long_read():
        await asyncio.sleep(999)
        return b""

    mock_connection._transport = SatelEncryptedTransport(
        "127.0.0.1", 7094, "abcdefghijkl"
    )
    mock_connection._transport.read_initial_data = AsyncMock(side_effect=long_read)
    mock_connection._transport.close = mock_transport.close
    mock_connection._transport._reader = object()
    mock_connection._transport._writer = object()

    result = await mock_connection._check_connection()

    assert result is None
    mock_transport.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_close_success(mock_connection, mock_transport):
    mock_transport.connected = True

    await mock_connection.close()

    mock_transport.close.assert_awaited_once()
    assert mock_connection.stopped is True


@pytest.mark.asyncio
async def test_close_already_stopped(mock_connection, mock_transport):
    mock_connection._stopped = True

    await mock_connection.close()

    mock_transport.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_reconnection_event_set_on_subsequent_connect(
    mock_connection, mock_transport
):
    await mock_connection.connect()

    assert mock_connection._had_connection is True
    assert mock_connection._reconnected_event.is_set() is False

    mock_connection._reconnected_event.clear()
    mock_transport.connected = False
    await mock_connection._transport_connection_lost()

    await mock_connection.connect()

    assert mock_connection._reconnected_event.is_set() is True
    assert mock_connection.generation == 2


@pytest.mark.asyncio
async def test_reconnection_waiter_blocks_until_ready_callback_completes(
    mock_connection, mock_transport
):
    await mock_connection.connect()
    await mock_connection.disconnect()

    waiter = asyncio.create_task(mock_connection.wait_reconnected())
    await asyncio.sleep(0)

    callback_started = asyncio.Event()
    release_callback = asyncio.Event()

    async def blocking_callback():
        callback_started.set()
        await release_callback.wait()

    mock_connection.add_connection_state_callback(blocking_callback)
    reconnect_task = asyncio.create_task(mock_connection.connect())
    await callback_started.wait()

    assert mock_connection.connected is True
    assert mock_connection.generation == 2
    assert mock_connection._reconnected_event.is_set() is False
    assert waiter.done() is False

    release_callback.set()
    await reconnect_task
    await asyncio.wait_for(waiter, timeout=1.0)


@pytest.mark.asyncio
async def test_wait_reconnected_blocks_and_returns_true(
    mock_connection, mock_transport
):
    await mock_connection.connect()

    waiter = asyncio.create_task(mock_connection.wait_reconnected())
    await asyncio.sleep(0)
    mock_connection._reconnected_event.set()

    await asyncio.wait_for(waiter, timeout=1.0)


@pytest.mark.asyncio
async def test_wait_reconnected_raises_when_connection_closes(
    mock_connection, mock_transport
):
    await mock_connection.connect()

    waiter = asyncio.create_task(mock_connection.wait_reconnected())

    await asyncio.sleep(0)
    await mock_connection.close()

    with pytest.raises(SatelConnectionStoppedError):
        await asyncio.wait_for(waiter, timeout=1.0)


@pytest.mark.asyncio
async def test_wait_reconnected_cleans_up_waiters_when_cancelled(
    mock_connection, mock_transport
):
    await mock_connection.connect()

    existing_tasks = asyncio.all_tasks()
    waiter = asyncio.create_task(mock_connection.wait_reconnected())
    await asyncio.sleep(0)

    internal_waiters = asyncio.all_tasks() - existing_tasks - {waiter}
    assert len(internal_waiters) == 2

    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter

    assert all(task.done() for task in internal_waiters)


@pytest.mark.asyncio
async def test_wait_stopped_blocks_until_connection_closes(
    mock_connection, mock_transport
):
    waiter = asyncio.create_task(mock_connection.wait_stopped())

    await asyncio.sleep(0)
    await mock_connection.close()

    await asyncio.wait_for(waiter, timeout=1.0)


@pytest.mark.asyncio
async def test_wait_ready_after_returns_for_connection_made_before_call(
    mock_connection, mock_transport
):
    await mock_connection.connect()

    # The connection became ready before anyone waited: it must not be missed.
    assert await asyncio.wait_for(mock_connection.wait_ready_after(0), 1.0) == 1


@pytest.mark.asyncio
async def test_wait_ready_after_waits_for_newer_ready_connection(
    mock_connection, mock_transport
):
    await mock_connection.connect()

    waiter = asyncio.create_task(mock_connection.wait_ready_after(1))
    await asyncio.sleep(0)
    assert not waiter.done()

    await mock_connection.disconnect()
    await asyncio.sleep(0)
    assert not waiter.done()

    await mock_connection.connect()

    assert await asyncio.wait_for(waiter, 1.0) == 2


@pytest.mark.asyncio
async def test_wait_ready_after_raises_when_connection_closes(
    mock_connection, mock_transport
):
    await mock_connection.connect()

    waiter = asyncio.create_task(mock_connection.wait_ready_after(1))
    await asyncio.sleep(0)
    await mock_connection.close()

    with pytest.raises(SatelConnectionStoppedError):
        await asyncio.wait_for(waiter, 1.0)


@pytest.mark.asyncio
async def test_notify_state_changed_calls_callbacks(mock_connection):
    callback = AsyncMock()
    mock_connection.add_connection_state_callback(callback)

    await mock_connection.notify_state_changed()

    callback.assert_awaited_once_with()
