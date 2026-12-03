import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from satel_integra.const import FRAME_END
from satel_integra.encryption import EncryptedCommunicationHandler
from satel_integra.exceptions import SatelConnectFailedError
from satel_integra.transport import SatelBaseTransport, SatelEncryptedTransport


@pytest.fixture
def mock_transport():
    reader = AsyncMock()
    writer = AsyncMock()
    writer.close = MagicMock()
    writer.is_closing = MagicMock()
    writer.write = MagicMock()

    transport = SatelBaseTransport("localhost", 1234)

    transport._reader = reader
    transport._writer = writer

    yield transport


@pytest.fixture
def mock_encrypted_transport():
    reader = AsyncMock()
    writer = AsyncMock()
    writer.close = MagicMock()
    writer.is_closing = MagicMock()
    writer.write = MagicMock()

    transport = SatelEncryptedTransport("localhost", 1234, "some_key")

    transport._reader = reader
    transport._writer = writer

    yield transport


@pytest.fixture
def encryption_handler():
    with patch(
        "satel_integra.transport.EncryptedCommunicationHandler", autospec=True
    ) as mock:
        yield mock


@pytest.mark.asyncio
async def test_connect_success(monkeypatch):
    reader, writer = AsyncMock(), AsyncMock()
    monkeypatch.setattr(
        asyncio, "open_connection", AsyncMock(return_value=(reader, writer))
    )

    transport = SatelBaseTransport("localhost", 1234)
    await transport.connect()
    assert transport.connected


@pytest.mark.asyncio
async def test_connect_failure(monkeypatch):
    monkeypatch.setattr(
        asyncio, "open_connection", AsyncMock(side_effect=OSError("boom"))
    )
    transport = SatelBaseTransport("localhost", 1234)

    with pytest.raises(
        SatelConnectFailedError,
        match="Unable to establish TCP connection to localhost:1234",
    ):
        await transport.connect()

    assert not transport.connected


@pytest.mark.asyncio
async def test_connect_timeout(monkeypatch):
    async def never_connects(*args, **kwargs):
        await asyncio.sleep(3600)

    monkeypatch.setattr(asyncio, "open_connection", never_connects)
    monkeypatch.setattr("satel_integra.transport.TCP_CONNECT_TIMEOUT", 0.01)
    transport = SatelBaseTransport("localhost", 1234)

    with pytest.raises(SatelConnectFailedError):
        await transport.connect()

    assert not transport.connected


@pytest.mark.asyncio
async def test_read_initial_data(mock_transport):
    mock_transport._reader.read.return_value = b"Busy!\r\n"

    result = await mock_transport.read_initial_data()

    assert result == b"Busy!\r\n"
    mock_transport._reader.read.assert_awaited_once_with(-1)


@pytest.mark.asyncio
async def test_read_initial_data_not_connected(caplog):
    transport = SatelBaseTransport("h", 1)

    with caplog.at_level(logging.DEBUG):
        result = await transport.read_initial_data()

    assert result is None
    assert "Cannot read initial data, not connected." in caplog.text


@pytest.mark.asyncio
async def test_read_frame_success(mock_transport):
    from satel_integra.const import FRAME_END

    mock_transport._read_from_transport = AsyncMock(return_value=b"data" + FRAME_END)

    frame = await mock_transport.read_frame()
    assert frame is not None
    assert frame.endswith(FRAME_END)
    mock_transport._read_from_transport.assert_awaited_once()


@pytest.mark.asyncio
async def test_read_frame_not_connected():
    transport = SatelBaseTransport("h", 1)
    result = await transport.read_frame()
    assert result is None


@pytest.mark.asyncio
async def test_read_frame_failure(mock_transport):
    mock_transport._read_from_transport = AsyncMock(side_effect=Exception("boom"))

    result = await mock_transport.read_frame()
    assert result is None
    assert not mock_transport.connected


@pytest.mark.asyncio
async def test_read_frame_timeout(mock_transport):
    mock_transport._read_from_transport = AsyncMock(side_effect=asyncio.TimeoutError)

    result = await mock_transport.read_frame()
    assert result is None
    mock_transport._read_from_transport.assert_awaited_once()
    assert not mock_transport.connected  # Should disconnect on timeout


@pytest.mark.asyncio
async def test_read_frame_incomplete_read_logs_remote_close(mock_transport, caplog):
    mock_transport._read_from_transport = AsyncMock(
        side_effect=asyncio.IncompleteReadError(partial=b"", expected=1)
    )

    with caplog.at_level(logging.DEBUG):
        result = await mock_transport.read_frame()

    assert result is None
    assert "Read failed, connection closed by remote peer" in caplog.text
    assert not mock_transport.connected


@pytest.mark.asyncio
async def test_send_frame_success(mock_transport):
    frame = b"abc"

    result = await mock_transport.send_frame(frame)
    assert result
    mock_transport._writer.write.assert_called_once_with(frame)
    mock_transport._writer.drain.assert_awaited_once()


@pytest.mark.asyncio
async def test_send_frame_not_connected():
    transport = SatelBaseTransport("h", 1)
    result = await transport.send_frame(b"x")
    assert result is False


@pytest.mark.asyncio
async def test_send_frame_failure(mock_transport):
    mock_transport._writer.drain.side_effect = Exception("fail")

    with pytest.raises(Exception) as excinfo:
        await mock_transport.send_frame(b"x")

    assert "fail" in str(excinfo.value)
    assert not mock_transport.connected


@pytest.mark.asyncio
async def test_reset_connection_signals_connection_loss(mock_transport):
    callback = AsyncMock()
    mock_transport._set_connection_lost_callback(callback)

    await mock_transport._reset_connection()

    callback.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_close_success(mock_transport):
    mock_transport._writer.is_closing = MagicMock(return_value=False)

    # Verify initial state
    assert mock_transport.connected

    await mock_transport.close()

    assert not mock_transport.connected
    assert mock_transport._reader is None
    assert mock_transport._writer is None


@pytest.mark.asyncio
async def test_failed_tcp_connect_does_not_consume_sender_id(monkeypatch):
    monkeypatch.setattr(EncryptedCommunicationHandler, "next_id_s", 0xFE)
    monkeypatch.setattr(
        SatelBaseTransport,
        "connect",
        AsyncMock(side_effect=SatelConnectFailedError("connection refused")),
    )
    transport = SatelEncryptedTransport("localhost", 1234, "some_key")

    with pytest.raises(SatelConnectFailedError, match="connection refused"):
        await transport.connect()

    assert EncryptedCommunicationHandler.next_id_s == 0xFE


@pytest.mark.asyncio
async def test_encrypted_connect_failure_leaves_transport_disconnected(monkeypatch):
    reader = AsyncMock(spec=asyncio.StreamReader)
    writer = AsyncMock(spec=asyncio.StreamWriter)
    writer.is_closing.return_value = False
    monkeypatch.setattr(
        asyncio, "open_connection", AsyncMock(return_value=(reader, writer))
    )
    transport = SatelEncryptedTransport(
        "localhost", 1234, "non-ascii key: \N{EURO SIGN}"
    )

    with pytest.raises(UnicodeEncodeError):
        await transport.connect()

    assert not transport.connected
    writer.close.assert_called_once_with()
    writer.wait_closed.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_read_encrypted(encryption_handler, mock_encrypted_transport):
    with patch(
        "satel_integra.transport.SatelBaseTransport.connect",
        new=AsyncMock(return_value=True),
    ):
        await mock_encrypted_transport.connect()

    encryption_handler.assert_called_once_with("some_key")

    encryption_handler_inst = encryption_handler.return_value
    decrypted_data = bytes([0x01, 0x02, 0x03])
    encryption_handler_inst.extract_data_from_pdu.return_value = (
        decrypted_data + FRAME_END + bytes([0, 0, 0, 0])  # some padding at the end
    )

    encrypted_frame_length = 0xAA
    mock_encrypted_transport._reader.read.side_effect = [
        bytes([encrypted_frame_length]),
        b"some_encrypted_data",
    ]

    result = await mock_encrypted_transport.read_frame()
    assert result == decrypted_data + FRAME_END
    mock_encrypted_transport._reader.read.assert_awaited_with(encrypted_frame_length)
    encryption_handler_inst.extract_data_from_pdu.assert_called_with(
        b"some_encrypted_data"
    )


@pytest.mark.asyncio
async def test_write_encrypted(encryption_handler, mock_encrypted_transport):
    encryption_handler_inst = encryption_handler.return_value
    encrypted_data = b"some_encrypted_data"
    encryption_handler_inst.prepare_pdu.return_value = encrypted_data

    with patch(
        "satel_integra.transport.SatelBaseTransport.connect",
        new=AsyncMock(return_value=True),
    ) as base_connect_mock:
        await mock_encrypted_transport.connect()

    base_connect_mock.assert_awaited_once()

    assert mock_encrypted_transport._encryption_handler is not None

    result = await mock_encrypted_transport.send_frame(b"some_plain_data")
    assert result
    encryption_handler_inst.prepare_pdu.assert_called_with(b"some_plain_data")
    mock_encrypted_transport._writer.write.assert_called_once_with(
        bytes([len(encrypted_data)]) + encrypted_data
    )
