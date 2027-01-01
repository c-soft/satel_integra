from datetime import datetime

import pytest

from satel_integra.models import (
    SatelBitmaskData,
    SatelDeviceType,
    SatelFirmwareVersion,
    SatelOutputInfo,
    SatelPartitionInfo,
    SatelRtcAndStatus,
    SatelSystemTroubles,
    SatelTrouble,
    SatelTroubleType,
    SatelZoneInfo,
)


def test_bitmask_data_from_payload() -> None:
    result = SatelBitmaskData._from_payload(bytes([0b10000001, 0b00000001]))

    assert result.active == frozenset({1, 8, 9})


@pytest.mark.parametrize(
    (
        "partition_byte",
        "name_payload",
        "object_assignment",
        "expected_number",
        "expected_name",
        "expected_object_assignment",
    ),
    [
        (0x01, b"Ground Floor    ", 0x02, 1, "Ground Floor", 2),
        (0x20, b"Guest Wing      ", 0x08, 32, "Guest Wing", 8),
        (
            0x02,
            b"Night\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00",
            0x00,
            2,
            "Night",
            None,
        ),
    ],
)
def test_partition_info_from_payload(
    partition_byte,
    name_payload,
    object_assignment,
    expected_number,
    expected_name,
    expected_object_assignment,
) -> None:
    payload = (
        bytearray([0x10, partition_byte, 0x03])
        + bytearray(name_payload)
        + bytearray([object_assignment])
    )

    partition_info = SatelPartitionInfo._from_payload(payload)

    assert partition_info.device_type is SatelDeviceType.PARTITION
    assert partition_info.device_number == expected_number
    assert partition_info.name == expected_name
    assert partition_info.type_code == 0x03
    assert partition_info.object_assignment == expected_object_assignment


def test_partition_info_from_payload_without_object_assignment() -> None:
    payload = bytearray([0x00, 0x07, 0x00]) + bytearray(b"TAG KEYPAD      ")

    partition_info = SatelPartitionInfo._from_payload(payload)

    assert partition_info.device_number == 7
    assert partition_info.name == "TAG KEYPAD"
    assert partition_info.type_code == 0
    assert partition_info.object_assignment is None


@pytest.mark.parametrize(
    (
        "zone_byte",
        "name_payload",
        "partition_assignment",
        "expected_number",
        "expected_name",
        "expected_partition_assignment",
    ),
    [
        (0x01, b"Front Door      ", 0x03, 1, "Front Door", 3),
        (0x00, b"Top Floor       ", 0x00, 256, "Top Floor", None),
        (
            0x02,
            b"Garage\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00",
            0x01,
            2,
            "Garage",
            1,
        ),
    ],
)
def test_zone_info_from_payload(
    zone_byte,
    name_payload,
    partition_assignment,
    expected_number,
    expected_name,
    expected_partition_assignment,
) -> None:
    payload = (
        bytearray([0x05, zone_byte, 0x2A])
        + bytearray(name_payload)
        + bytearray([partition_assignment])
    )

    zone_info = SatelZoneInfo._from_payload(payload)

    assert zone_info.device_number == expected_number
    assert zone_info.name == expected_name
    assert zone_info.type_code == 0x2A
    assert zone_info.partition_assignment == expected_partition_assignment


@pytest.mark.parametrize(
    (
        "output_byte",
        "name_payload",
        "expected_number",
        "expected_name",
    ),
    [
        (0x01, b"Output 1        ", 1, "Output 1"),
        (0x00, b"Bell            ", 256, "Bell"),
        (
            0x02,
            b"Strobe\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00",
            2,
            "Strobe",
        ),
    ],
)
def test_output_info_from_payload(
    output_byte,
    name_payload,
    expected_number,
    expected_name,
) -> None:
    payload = bytearray([0x04, output_byte, 0x10]) + bytearray(name_payload)

    output_info = SatelOutputInfo._from_payload(payload)

    assert output_info.device_type is SatelDeviceType.OUTPUT
    assert output_info.device_number == expected_number
    assert output_info.name == expected_name
    assert output_info.type_code == 0x10


def test_firmware_version_formats_as_string() -> None:
    firmware = SatelFirmwareVersion("1.23", "2025-05-15")

    assert str(firmware) == "1.23 (2025-05-15)"


def test_rtc_and_status_from_payload():
    result = SatelRtcAndStatus._from_payload(
        bytes.fromhex("20 26 09 06 23 58 49 C6 C8")
    )

    assert result.service_mode
    assert result.troubles
    assert result.acu_100_present
    assert result.int_rx_present
    assert not result.troubles_memory
    assert not result.grade_2_or_3


def test_rtc_and_status_diagnostic_flags():
    result = SatelRtcAndStatus._from_payload(
        bytes.fromhex("20 26 09 06 23 58 49 00 30")
    )

    assert result.troubles_memory
    assert result.grade_2_or_3


def test_rtc_and_status_panel_time():
    result = SatelRtcAndStatus._from_payload(
        bytes.fromhex("20 26 09 06 23 58 49 C6 C8")
    )

    assert result.panel_time == datetime(2026, 9, 6, 23, 58, 49)


@pytest.mark.parametrize(
    "time_bytes",
    ["FF FF FF FF FF FF FF", "20 26 13 06 23 58 49", "00 00 00 00 00 00 00"],
)
def test_rtc_and_status_invalid_panel_time_is_none(time_bytes):
    result = SatelRtcAndStatus._from_payload(bytes.fromhex(f"{time_bytes} 00 00"))

    assert result.panel_time is None


def test_rtc_and_status_equality_ignores_panel_time():
    earlier = SatelRtcAndStatus._from_payload(
        bytes.fromhex("20 26 09 06 23 58 49 00 00")
    )
    later = SatelRtcAndStatus._from_payload(bytes.fromhex("20 26 09 06 23 59 04 00 00"))

    assert earlier == later
    assert earlier.panel_time != later.panel_time


def test_trouble_is_identified_by_type_and_source() -> None:
    trouble = SatelTrouble(SatelTroubleType.OUTPUT, source_id=2)

    assert trouble.trouble_type is SatelTroubleType.OUTPUT
    assert trouble.source_id == 2
    assert trouble == SatelTrouble(SatelTroubleType.OUTPUT, source_id=2)
    assert trouble != SatelTrouble(SatelTroubleType.OUTPUT, source_id=3)


def test_trouble_without_source_is_hashable() -> None:
    trouble = SatelTrouble(SatelTroubleType.PANEL_AC)

    assert trouble.source_id is None
    assert {trouble} == {SatelTrouble(SatelTroubleType.PANEL_AC)}


@pytest.mark.parametrize(
    "system_bytes,expected",
    [
        ("01 00 00", SatelTrouble(SatelTroubleType.OUTPUT, source_id=1)),
        ("02 00 00", SatelTrouble(SatelTroubleType.OUTPUT, source_id=2)),
        ("04 00 00", SatelTrouble(SatelTroubleType.OUTPUT, source_id=3)),
        ("08 00 00", SatelTrouble(SatelTroubleType.OUTPUT, source_id=4)),
        ("10 00 00", SatelTrouble(SatelTroubleType.KEYPAD_POWER_SUPPLY)),
        ("20 00 00", SatelTrouble(SatelTroubleType.EXPANDER_POWER_SUPPLY)),
        ("40 00 00", SatelTrouble(SatelTroubleType.PANEL_BATTERY)),
        ("80 00 00", SatelTrouble(SatelTroubleType.PANEL_AC)),
        ("00 01 00", SatelTrouble(SatelTroubleType.DT1)),
        ("00 02 00", SatelTrouble(SatelTroubleType.DT2)),
        ("00 04 00", SatelTrouble(SatelTroubleType.DTM)),
        ("00 08 00", SatelTrouble(SatelTroubleType.RTC)),
        ("00 10 00", SatelTrouble(SatelTroubleType.EXTERNAL_DEVICE_DTR)),
        ("00 20 00", SatelTrouble(SatelTroubleType.PANEL_BATTERY_MISSING)),
        ("00 40 00", SatelTrouble(SatelTroubleType.EXTERNAL_MODEM_INITIALIZATION)),
        ("00 80 00", SatelTrouble(SatelTroubleType.EXTERNAL_MODEM_COMMAND)),
        (
            "00 00 01",
            SatelTrouble(
                SatelTroubleType.TELEPHONE_LINE_VOLTAGE_OR_AUXILIARY_PROCESSOR
            ),
        ),
        ("00 00 02", SatelTrouble(SatelTroubleType.TELEPHONE_LINE_BAD_SIGNAL)),
        ("00 00 04", SatelTrouble(SatelTroubleType.TELEPHONE_LINE_NO_SIGNAL)),
        ("00 00 08", SatelTrouble(SatelTroubleType.MONITORING_STATION, source_id=1)),
        ("00 00 10", SatelTrouble(SatelTroubleType.MONITORING_STATION, source_id=2)),
        ("00 00 20", SatelTrouble(SatelTroubleType.EEPROM_OR_RTC_ACCESS)),
        ("00 00 40", SatelTrouble(SatelTroubleType.RAM)),
        ("00 00 80", SatelTrouble(SatelTroubleType.PANEL_RESTART_MEMORY)),
    ],
)
def test_system_troubles_from_payload(system_bytes, expected):
    payload = bytes(40) + bytes.fromhex(system_bytes) + bytes(4)

    result = SatelSystemTroubles._from_payload(payload)

    assert result.troubles == frozenset({expected})


@pytest.mark.parametrize("other_byte", [0x00, 0xFF])
def test_system_troubles_ignores_other_part1_fields(other_byte):
    payload = bytearray([other_byte] * 47)
    payload[40:43] = bytes(3)

    result = SatelSystemTroubles._from_payload(payload)

    assert result.troubles == frozenset()


def test_system_troubles_combines_active_flags():
    payload = bytes(40) + bytes.fromhex("C0 20 18") + bytes(4)

    result = SatelSystemTroubles._from_payload(payload)

    assert result.troubles == frozenset(
        {
            SatelTrouble(SatelTroubleType.PANEL_BATTERY),
            SatelTrouble(SatelTroubleType.PANEL_AC),
            SatelTrouble(SatelTroubleType.PANEL_BATTERY_MISSING),
            SatelTrouble(SatelTroubleType.MONITORING_STATION, source_id=1),
            SatelTrouble(SatelTroubleType.MONITORING_STATION, source_id=2),
        }
    )
