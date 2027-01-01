import logging
from datetime import datetime

import pytest

from satel_integra.commands import SatelReadCommand, SatelWriteCommand
from satel_integra.const import FRAME_END, FRAME_START
from satel_integra.exceptions import SatelUnexpectedResponseError
from satel_integra.messages import (
    READ_COMMAND_SPECS,
    READ_DEVICE_NAME_SPECS,
    ReadCommandSpec,
    SatelReadMessage,
    SatelTypedReadMessage,
    SatelWriteMessage,
)
from satel_integra.models import (
    SatelCommandResult,
    SatelCommunicationModuleInfo,
    SatelEventClass,
    SatelEventRecord,
    SatelFirmwareVersion,
    SatelOutputInfo,
    SatelPanelInfo,
    SatelPanelModel,
    SatelPartitionInfo,
    SatelResultCode,
    SatelRtcAndStatus,
    SatelSystemTroubles,
    SatelTrouble,
    SatelTroubleType,
    SatelZoneInfo,
    SatelZoneTemperature,
)
from satel_integra.utils import checksum


def _frame_payload(payload: bytearray) -> bytearray:
    csum = checksum(payload)
    return (
        bytearray(FRAME_START)
        + payload
        + bytearray([csum >> 8, csum & 0xFF])
        + bytearray(FRAME_END)
    )


def _invalid_payload_for_lengths(
    expected_lengths: tuple[int, ...], prefix: bytearray | None = None
) -> bytearray:
    payload = bytearray(prefix or b"")
    while len(payload) in expected_lengths:
        payload.append(0)
    return payload


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(b"", id="empty"),
        pytest.param(b"\x01", id="missing-checksum"),
        pytest.param(b"\x14\x7a", id="checksum-without-command"),
        pytest.param(b"\x01\xfe\xf0", id="too-short-after-unescaping"),
    ],
)
def test_decode_frame_rejects_short_body(body: bytes) -> None:
    with pytest.raises(ValueError, match="Frame too short"):
        SatelReadMessage.decode_frame(bytes(FRAME_START) + body + bytes(FRAME_END))


@pytest.mark.parametrize(
    "payload,data_type,expected_data",
    [
        (
            bytearray([SatelReadCommand.RESULT, 0xFF]),
            SatelCommandResult,
            SatelCommandResult(code=SatelResultCode.COMMAND_ACCEPTED),
        ),
        (
            bytearray([SatelReadCommand.TROUBLES_PART_1])
            + bytearray(40)
            + bytearray.fromhex("80 00 00")
            + bytearray(4),
            SatelSystemTroubles,
            SatelSystemTroubles(frozenset({SatelTrouble(SatelTroubleType.PANEL_AC)})),
        ),
        (
            bytearray([SatelReadCommand.ZONE_TEMPERATURE, 0x01, 0x00, 0x96]),
            SatelZoneTemperature,
            SatelZoneTemperature(zone_id=1, temperature=20.0),
        ),
        (
            bytearray([SatelReadCommand.INTEGRA_VERSION, 72])
            + bytearray(b"12320120527")
            + bytearray([0x00, 0xFF]),
            SatelPanelInfo,
            SatelPanelInfo(
                type_code=72,
                model=SatelPanelModel(
                    name="INTEGRA 256 Plus",
                    max_zones=256,
                    max_outputs=256,
                    max_partitions=32,
                ),
                firmware=SatelFirmwareVersion("1.23", "2012-05-27"),
                language_code=0,
                settings_stored_in_flash=True,
            ),
        ),
        (
            bytearray([SatelReadCommand.READ_DEVICE_NAME, 0x05, 0x01, 0x2A])
            + bytearray(b"Front Door      ")
            + bytearray([0x03]),
            SatelZoneInfo,
            SatelZoneInfo(
                device_number=1,
                name="Front Door",
                type_code=0x2A,
                partition_assignment=3,
            ),
        ),
        (
            bytearray([SatelReadCommand.READ_DEVICE_NAME, 0x10, 0x01, 0x03])
            + bytearray(b"Ground Floor    ")
            + bytearray([0x02]),
            SatelPartitionInfo,
            SatelPartitionInfo(
                device_number=1,
                name="Ground Floor",
                type_code=0x03,
                object_assignment=2,
            ),
        ),
        (
            bytearray([SatelReadCommand.READ_DEVICE_NAME, 0x04, 0x01, 0x10])
            + bytearray(b"Output 1        "),
            SatelOutputInfo,
            SatelOutputInfo(
                device_number=1,
                name="Output 1",
                type_code=0x10,
            ),
        ),
        (
            bytearray([SatelReadCommand.MODULE_VERSION])
            + bytearray(b"12320120527")
            + bytearray([0b0000_0111]),
            SatelCommunicationModuleInfo,
            SatelCommunicationModuleInfo(
                firmware=SatelFirmwareVersion("1.23", "2012-05-27"),
                supports_256_zones_outputs=True,
                supports_trouble_memory_part_8=True,
                supports_arm_no_bypass=True,
            ),
        ),
    ],
)
def test_decode_frame_returns_typed_read_message(
    payload, data_type, expected_data
) -> None:
    msg = SatelReadMessage.decode_frame(_frame_payload(payload))

    assert isinstance(msg, SatelTypedReadMessage)
    assert msg.data_type is data_type
    assert msg.msg_data == payload[1:]
    assert msg.data == expected_data


@pytest.mark.parametrize(
    "raw_code,code",
    [
        (0x00, SatelResultCode.OK),
        (0x01, SatelResultCode.USER_CODE_NOT_FOUND),
        (0x02, SatelResultCode.NO_ACCESS),
        (0x03, SatelResultCode.USER_DOES_NOT_EXIST),
        (0x04, SatelResultCode.USER_ALREADY_EXISTS),
        (0x05, SatelResultCode.WRONG_CODE_OR_CODE_ALREADY_EXISTS),
        (0x06, SatelResultCode.TELEPHONE_CODE_ALREADY_EXISTS),
        (0x07, SatelResultCode.CHANGED_CODE_IS_THE_SAME),
        (0x08, SatelResultCode.OTHER_ERROR),
        (0x11, SatelResultCode.CANNOT_ARM_CAN_FORCE),
        (0x12, SatelResultCode.CANNOT_ARM),
        (0xFF, SatelResultCode.COMMAND_ACCEPTED),
    ],
)
def test_command_result_decodes_known_codes(raw_code, code) -> None:
    result = SatelCommandResult._from_payload(bytes([raw_code]))

    assert result.code is code
    assert result.code.value == raw_code
    assert str(result.code) == f"{code.name} [0x{raw_code:02X}]"
    assert result.is_success is (
        code in (SatelResultCode.OK, SatelResultCode.COMMAND_ACCEPTED)
    )


@pytest.mark.parametrize(
    "raw_code",
    [0x8A, 0x42],
)
def test_command_result_preserves_unknown_codes(raw_code) -> None:
    result = SatelCommandResult._from_payload(bytes([raw_code]))

    assert result.code == raw_code
    assert result.is_success is False


def test_read_message_parsed_property_is_cached(monkeypatch) -> None:
    calls = 0
    original_from_payload = SatelZoneInfo._from_payload

    def from_payload(payload: bytes) -> SatelZoneInfo:
        nonlocal calls
        calls += 1
        return original_from_payload(payload)

    payload = (
        bytearray([0x05, 0x01, 0x2A])
        + bytearray(b"Front Door      ")
        + bytearray([0x03])
    )
    msg = SatelTypedReadMessage(
        SatelReadCommand.READ_DEVICE_NAME,
        payload,
        data_type=SatelZoneInfo,
    )
    monkeypatch.setattr(SatelZoneInfo, "_from_payload", from_payload)

    first = msg.data
    second = msg.data

    assert first is second
    assert calls == 1


def test_decode_frame_returns_default_message_for_unknown_device_type(caplog) -> None:
    payload = bytearray([0xEE, 0x06, 0x01, 0x10]) + bytearray(b"Device 1        ")

    with caplog.at_level(logging.DEBUG):
        msg = SatelReadMessage.decode_frame(_frame_payload(payload))

    assert type(msg) is SatelReadMessage
    assert msg.cmd is SatelReadCommand.READ_DEVICE_NAME
    assert msg.msg_data == payload[1:]
    assert "Unsupported READ_DEVICE_NAME device type: 0x06" in caplog.text


def test_decode_frame_returns_none_for_unknown_command_byte(caplog) -> None:
    payload = bytearray([0xAB, 0x01, 0x02, 0x03])

    with caplog.at_level(logging.WARNING):
        msg = SatelReadMessage.decode_frame(_frame_payload(payload))

    assert msg is None
    assert "Ignoring unknown command byte: 0xab" in caplog.text


def test_decode_frame_decodes_event_record(caplog) -> None:
    payload = bytearray.fromhex("8cbfc554c287fb0301035896035096")

    with caplog.at_level(logging.DEBUG):
        msg = SatelReadMessage.decode_frame(_frame_payload(payload))

    assert isinstance(msg, SatelTypedReadMessage)
    assert msg.cmd is SatelReadCommand.READ_EVENT
    record = msg.data
    assert isinstance(record, SatelEventRecord)
    assert record.present
    assert record.event_class is SatelEventClass.USER_FUNCTIONS
    assert record.timestamp(datetime(2026, 11, 22)) == datetime(2026, 5, 5, 20, 18)
    assert record.index == 0x035896
    assert "Ignoring unknown command byte" not in caplog.text


def test_decode_frame_rejects_missing_device_type() -> None:
    payload = bytearray([0xEE])

    with pytest.raises(
        SatelUnexpectedResponseError,
        match="READ_DEVICE_NAME response missing device type",
    ):
        SatelReadMessage.decode_frame(_frame_payload(payload))


@pytest.mark.parametrize(
    "spec",
    [spec for spec in READ_COMMAND_SPECS.values() if spec.decoder is None],
    ids=lambda spec: spec.command.name,
)
def test_decode_frame_uses_read_command_specs(spec) -> None:
    payloads = {
        SatelReadCommand.PARTITIONS_ARMED_SUPPRESSED: bytearray(4),
        SatelReadCommand.PARTITIONS_ARMED_MODE0: bytearray(4),
        SatelReadCommand.PARTITIONS_ARMED_MODE1: bytearray(4),
        SatelReadCommand.PARTITIONS_ARMED_MODE2: bytearray(4),
        SatelReadCommand.PARTITIONS_ARMED_MODE3: bytearray(4),
        SatelReadCommand.PARTITIONS_ENTRY_TIME: bytearray(4),
        SatelReadCommand.PARTITIONS_EXIT_COUNTDOWN_OVER_10: bytearray(4),
        SatelReadCommand.PARTITIONS_EXIT_COUNTDOWN_UNDER_10: bytearray(4),
        SatelReadCommand.PARTITIONS_ALARM: bytearray(4),
        SatelReadCommand.PARTITIONS_FIRE_ALARM: bytearray(4),
        SatelReadCommand.ZONES_VIOLATED: bytearray(16),
        SatelReadCommand.ZONES_TAMPER: bytearray(16),
        SatelReadCommand.ZONES_BYPASS: bytearray(16),
        SatelReadCommand.ZONES_ALARM: bytearray(16),
        SatelReadCommand.ZONES_ALARM_MEMORY: bytearray(16),
        SatelReadCommand.ZONES_TAMPER_ALARM: bytearray(16),
        SatelReadCommand.ZONES_TAMPER_ALARM_MEMORY: bytearray(16),
        SatelReadCommand.OUTPUTS_STATE: bytearray(16),
        SatelReadCommand.RESULT: bytearray([0x00]),
        SatelReadCommand.TROUBLES_PART_1: bytearray(47),
        SatelReadCommand.MODULE_VERSION: bytearray(b"12320120527")
        + bytearray([0b0000_0111]),
        SatelReadCommand.ZONE_TEMPERATURE: bytearray([0x01, 0x00, 0x96]),
        SatelReadCommand.NEW_DATA: bytearray(5),
        SatelReadCommand.READ_EVENT: bytearray(14),
        SatelReadCommand.READ_EVENT_TEXT: bytearray([0x80, 0x01, 0x02, 0x00, 0x00])
        + bytearray(46),
        SatelReadCommand.RTC_AND_STATUS: bytearray(
            [0x20, 0x24, 0x02, 0x29, 0x12, 0x34, 0x56, 0xC3, 0xF2]
        ),
        SatelReadCommand.INTEGRA_VERSION: bytearray([72])
        + bytearray(b"12320120527")
        + bytearray([0x00, 0xFF]),
        SatelReadCommand.READ_DEVICE_NAME: bytearray([0x05, 0x01, 0x2A])
        + bytearray(b"Front Door      ")
        + bytearray([0x03]),
    }

    msg = SatelReadMessage.decode_frame(
        _frame_payload(bytearray([spec.command]) + payloads[spec.command])
    )

    assert isinstance(msg, SatelTypedReadMessage)
    expected_data_type = spec.data_type
    assert msg.data_type is expected_data_type


def test_decode_frame_uses_spec_expected_data_lengths(monkeypatch) -> None:
    monkeypatch.setitem(
        READ_COMMAND_SPECS,
        SatelReadCommand.RTC_AND_STATUS,
        ReadCommandSpec(
            command=SatelReadCommand.RTC_AND_STATUS,
            expected_data_lengths=(2,),
        ),
    )

    msg = SatelReadMessage.decode_frame(
        _frame_payload(bytearray([SatelReadCommand.RTC_AND_STATUS, 0x01, 0x02]))
    )

    assert type(msg) is SatelReadMessage

    with pytest.raises(
        SatelUnexpectedResponseError,
        match="Invalid response length for RTC_AND_STATUS",
    ):
        SatelReadMessage.decode_frame(
            _frame_payload(bytearray([SatelReadCommand.RTC_AND_STATUS, 0x01]))
        )


@pytest.mark.parametrize(
    "spec",
    [
        spec
        for spec in READ_COMMAND_SPECS.values()
        if spec.expected_data_lengths is not None and spec.decoder is None
    ],
    ids=lambda spec: spec.command.name,
)
def test_decode_frame_validates_command_spec_payload_lengths(spec) -> None:
    assert spec.expected_data_lengths is not None

    with (
        pytest.raises(
            SatelUnexpectedResponseError,
            match=f"Invalid response length for {spec.command.name}",
        ),
    ):
        SatelReadMessage.decode_frame(
            _frame_payload(
                bytearray([spec.command])
                + _invalid_payload_for_lengths(spec.expected_data_lengths)
            )
        )


@pytest.mark.parametrize(
    "selector",
    READ_DEVICE_NAME_SPECS,
    ids=lambda selector: selector.name,
)
def test_decode_frame_validates_device_name_spec_payload_lengths(selector) -> None:
    spec = READ_DEVICE_NAME_SPECS[selector]
    assert spec.expected_data_lengths is not None

    payload = _invalid_payload_for_lengths(
        spec.expected_data_lengths, bytearray([selector])
    )

    with (
        pytest.raises(
            SatelUnexpectedResponseError,
            match="Invalid response length for READ_DEVICE_NAME",
        ),
    ):
        SatelReadMessage.decode_frame(
            _frame_payload(bytearray([SatelReadCommand.READ_DEVICE_NAME]) + payload)
        )


def test_integra_version_message_rejects_invalid_firmware_payload(caplog) -> None:
    msg = SatelTypedReadMessage(
        SatelReadCommand.INTEGRA_VERSION,
        bytearray([72]) + bytearray(b"12x20120527") + bytearray([0x00, 0xFF]),
        data_type=SatelPanelInfo,
    )

    with (
        caplog.at_level(logging.WARNING),
        pytest.raises(
            SatelUnexpectedResponseError, match="Invalid firmware version payload"
        ),
    ):
        _ = msg.data

    assert "Invalid firmware version payload: '12x20120527'" in caplog.text


def test_write_message_encodes_read_query_command() -> None:
    msg = SatelWriteMessage(SatelReadCommand.RTC_AND_STATUS)
    frame = msg.encode_frame()

    assert frame.startswith(bytearray(FRAME_START))
    assert frame[2] == SatelReadCommand.RTC_AND_STATUS
    assert frame.endswith(bytearray(FRAME_END))


def test_write_message_rejects_result_command() -> None:
    with pytest.raises(ValueError, match="RESULT cannot be sent"):
        SatelWriteMessage(SatelReadCommand.RESULT)


def test_write_message_warns_for_deprecated_write_query_command() -> None:
    with pytest.warns(DeprecationWarning, match="SatelReadCommand.ZONE_TEMPERATURE"):
        SatelWriteMessage(
            SatelWriteCommand.ZONE_TEMPERATURE, raw_data=bytearray([0x01])
        )


def test_decode_rtc_and_status():
    msg = SatelReadMessage.decode_frame(
        _frame_payload(
            bytearray(
                [
                    SatelReadCommand.RTC_AND_STATUS,
                    0x20,
                    0x24,
                    0x02,
                    0x29,
                    0x12,
                    0x34,
                    0x56,
                    0xC3,
                    0xF2,
                ]
            )
        )
    )

    assert isinstance(msg, SatelTypedReadMessage)
    assert msg.data_type is SatelRtcAndStatus
    assert msg.data.service_mode
    assert msg.data.troubles
    assert msg.data.acu_100_present
    assert msg.data.int_rx_present
    assert msg.data.troubles_memory
    assert msg.data.grade_2_or_3


@pytest.mark.parametrize("length", [0, 8, 10])
def test_rtc_and_status_invalid_length(length):
    with pytest.raises(SatelUnexpectedResponseError, match="Invalid response length"):
        SatelReadMessage.decode_frame(
            _frame_payload(
                bytearray([SatelReadCommand.RTC_AND_STATUS]) + bytearray(length)
            )
        )


@pytest.mark.parametrize(
    ("outputs", "mask_length"),
    [([1], 16), ([25, 128], 16), ([129], 32), ([1, 256], 32)],
)
def test_write_message_output_mask_length(outputs, mask_length):
    msg = SatelWriteMessage(
        SatelWriteCommand.OUTPUTS_ON, code="1234", zones_or_outputs=outputs
    )

    assert len(msg.msg_data) == 8 + mask_length


def test_write_message_merge_grows_output_mask():
    msg = SatelWriteMessage(
        SatelWriteCommand.OUTPUTS_ON, code="1234", zones_or_outputs=[1]
    )
    msg.merge(
        SatelWriteMessage(
            SatelWriteCommand.OUTPUTS_ON, code="1234", zones_or_outputs=[200]
        )
    )

    assert len(msg.msg_data) == 8 + 32


def test_write_message_merge_outputs():
    msg = SatelWriteMessage(
        SatelWriteCommand.OUTPUTS_ON, code="1234", zones_or_outputs=[1]
    )
    other = SatelWriteMessage(
        SatelWriteCommand.OUTPUTS_ON, code="1234", zones_or_outputs=[256]
    )

    assert msg.can_merge(other)
    msg.merge(other)

    expected = SatelWriteMessage(
        SatelWriteCommand.OUTPUTS_ON, code="1234", zones_or_outputs=[1, 256]
    )
    assert msg.msg_data == expected.msg_data
    assert msg.encode_frame() == expected.encode_frame()


def test_write_message_cannot_merge_incompatible():
    msg = SatelWriteMessage(
        SatelWriteCommand.OUTPUTS_ON, code="1234", zones_or_outputs=[1]
    )

    assert not msg.can_merge(
        SatelWriteMessage(
            SatelWriteCommand.OUTPUTS_OFF, code="1234", zones_or_outputs=[2]
        )
    )
    assert not msg.can_merge(
        SatelWriteMessage(
            SatelWriteCommand.OUTPUTS_ON, code="4321", zones_or_outputs=[2]
        )
    )
    assert not SatelWriteMessage(SatelReadCommand.ZONE_TEMPERATURE).can_merge(
        SatelWriteMessage(SatelReadCommand.ZONE_TEMPERATURE)
    )

    with pytest.raises(ValueError, match="Cannot merge"):
        msg.merge(
            SatelWriteMessage(
                SatelWriteCommand.OUTPUTS_OFF, code="1234", zones_or_outputs=[2]
            )
        )


def test_write_message_overlaps():
    msg = SatelWriteMessage(
        SatelWriteCommand.OUTPUTS_ON, code="1234", zones_or_outputs=[1, 2]
    )

    assert msg.overlaps(
        SatelWriteMessage(
            SatelWriteCommand.OUTPUTS_OFF, code="1234", zones_or_outputs=[2]
        )
    )
    assert not msg.overlaps(
        SatelWriteMessage(
            SatelWriteCommand.OUTPUTS_OFF, code="1234", zones_or_outputs=[3]
        )
    )
    assert not msg.overlaps(
        SatelWriteMessage(
            SatelWriteCommand.PARTITIONS_DISARM, code="1234", partitions=[1]
        )
    )
