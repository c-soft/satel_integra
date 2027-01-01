"""Message classes for communication with Satel Integra panel."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from enum import IntEnum, unique
from functools import cached_property
from typing import Protocol, Self, TypeVar
from warnings import warn

from satel_integra.commands import (
    DEPRECATED_QUERY_WRITE_COMMANDS,
    MERGEABLE_WRITE_COMMANDS,
    SatelBaseCommand,
    SatelOutboundCommand,
    SatelReadCommand,
    SatelWriteCommand,
)
from satel_integra.const import (
    FRAME_END,
    FRAME_SPECIAL_BYTES,
    FRAME_SPECIAL_BYTES_REPLACEMENT,
    FRAME_START,
)
from satel_integra.exceptions import SatelUnexpectedResponseError
from satel_integra.models import (
    SatelBitmaskData,
    SatelCommandResult,
    SatelCommunicationModuleInfo,
    SatelEventRecord,
    SatelEventText,
    SatelOutputInfo,
    SatelPanelInfo,
    SatelPartitionInfo,
    SatelRtcAndStatus,
    SatelSystemTroubles,
    SatelZoneInfo,
    SatelZoneTemperature,
)
from satel_integra.utils import (
    checksum,
    decode_bitmask_le,
    encode_bitmask_le,
)

_LOGGER = logging.getLogger(__name__)


TCommand = TypeVar("TCommand", bound=SatelBaseCommand)


class SatelReadMessageData(Protocol):
    """Protocol for typed decoded read message data."""

    @classmethod
    def _from_payload(cls, payload: bytes) -> Self:
        """Parse a raw response payload into typed data."""
        ...


class _TextReadMessageData(SatelReadMessageData, Protocol):
    """Payload model accepting a language only for its panel-provided text."""

    @classmethod
    def _from_payload(cls, payload: bytes, *, language_code: int | None = None) -> Self:
        """Parse text fields using the panel language, if known."""
        ...


@dataclass(frozen=True)
class ReadCommandSpec:
    """Defines how a read command response should be constructed."""

    command: SatelReadCommand
    data_type: type[SatelReadMessageData] | None = None
    expected_data_lengths: tuple[int, ...] | None = None
    decoder: Callable[[SatelReadCommand, bytearray], "SatelReadMessage"] | None = None

    def construct(
        self, cmd: SatelReadCommand, msg_data: bytearray
    ) -> "SatelReadMessage":
        """Construct a read message for this command spec."""
        if self.decoder is not None:
            return self.decoder(cmd, msg_data)

        if self.data_type is not None:
            return SatelTypedReadMessage(
                cmd,
                msg_data,
                data_type=self.data_type,
                expected_data_lengths=self.expected_data_lengths,
            )

        return SatelReadMessage(
            cmd,
            msg_data,
            expected_data_lengths=self.expected_data_lengths,
        )


@unique
class SatelDeviceSelector(IntEnum):
    """Raw 0xEE device selectors used on the wire."""

    OUTPUT = 0x04
    ZONE_WITH_PARTITION_ASSIGNMENT = 0x05
    PARTITION_WITH_OBJECT_ASSIGNMENT = 0x10


def _decode_device_read_message(
    cmd: SatelReadCommand, msg_data: bytearray
) -> "SatelReadMessage":
    """Decode a 0xEE device response into the appropriate message type."""
    if not msg_data:
        raise SatelUnexpectedResponseError(
            "READ_DEVICE_NAME response missing device type"
        )

    try:
        selector = SatelDeviceSelector(msg_data[0])
    except ValueError:
        _LOGGER.debug(
            "Unsupported READ_DEVICE_NAME device type: 0x%02X",
            msg_data[0],
        )
        return SatelReadMessage(cmd, msg_data)

    return SatelTextReadMessage(cmd, msg_data, spec=READ_DEVICE_NAME_SPECS[selector])


def _decode_event_text_message(
    cmd: SatelReadCommand, msg_data: bytearray
) -> "SatelReadMessage":
    """Decode a 0x8F answer; its text is in the panel language."""
    return SatelTextReadMessage(cmd, msg_data, spec=_EVENT_TEXT_SPEC)


def encode_user_code(code: str) -> bytearray:
    """Encode a user code as the 8-byte, 0xF-padded protocol prefix."""
    return bytearray.fromhex(code.strip().ljust(16, "F"))


class SatelBaseMessage[TCommand: SatelBaseCommand]:
    """Base class shared by read/write message types."""

    def __init__(self, cmd: TCommand, msg_data: bytearray) -> None:
        self.cmd = cmd
        self.msg_data = msg_data

    def __str__(self) -> str:
        """Format message string as (SatelMessage) CMD [CMD_HEX] -> DATA_HEX (DATA_LENGTH)"""
        return f"({self.__class__.__name__}) {self.cmd} -> {self.msg_data.hex()} ({len(self.msg_data)})"


class SatelWriteMessage(SatelBaseMessage[SatelOutboundCommand]):
    """Message used to send commands to the panel."""

    def __init__(
        self,
        cmd: SatelOutboundCommand,
        code: str | None = None,
        partitions: list[int] | None = None,
        zones_or_outputs: list[int] | None = None,
        raw_data: bytearray | None = None,
    ) -> None:
        if cmd is SatelReadCommand.RESULT:
            raise ValueError("SatelReadCommand.RESULT cannot be sent as a command")
        if (
            isinstance(cmd, SatelWriteCommand)
            and cmd in DEPRECATED_QUERY_WRITE_COMMANDS
        ):
            replacement = DEPRECATED_QUERY_WRITE_COMMANDS[cmd]
            warn(
                f"{cmd.__class__.__name__}.{cmd.name} is deprecated for query "
                f"commands; use SatelReadCommand.{replacement.name} instead",
                DeprecationWarning,
                stacklevel=2,
            )

        self._code = code
        self._partitions = set(partitions or ())
        self._zones_or_outputs = set(zones_or_outputs or ())
        self._is_raw = raw_data is not None

        if raw_data is not None:
            msg_data = bytearray(raw_data)
        else:
            msg_data = self._encode_payload()

        super().__init__(cmd, msg_data)

    def _encode_payload(self) -> bytearray:
        """Encode code and device bitmasks into the message payload."""
        msg_data = bytearray()
        if self._code:
            msg_data += encode_user_code(self._code)
        if self._partitions:
            msg_data += encode_bitmask_le(sorted(self._partitions), 4)
        if self._zones_or_outputs:
            # 16 bytes cover devices 1-128; only INTEGRA 256 Plus needs 32, and
            # older panels (INTEGRA 32 v1.10) do not answer a 32-byte mask.
            mask_length = 16 if max(self._zones_or_outputs) <= 128 else 32
            msg_data += encode_bitmask_le(sorted(self._zones_or_outputs), mask_length)
        return msg_data

    def can_merge(self, other: "SatelWriteMessage") -> bool:
        """Return True if other can be grouped into this message."""
        return (
            not self._is_raw
            and not other._is_raw
            and self.cmd is other.cmd
            and self.cmd in MERGEABLE_WRITE_COMMANDS
            and self._code == other._code
        )

    def merge(self, other: "SatelWriteMessage") -> None:
        """Group the devices of other into this message."""
        if not self.can_merge(other):
            raise ValueError(f"Cannot merge {other} into {self}")

        self._partitions |= other._partitions
        self._zones_or_outputs |= other._zones_or_outputs
        self.msg_data = self._encode_payload()

    def overlaps(self, other: "SatelWriteMessage") -> bool:
        """Return True if both messages address any of the same devices."""
        return bool(
            self._partitions & other._partitions
            or self._zones_or_outputs & other._zones_or_outputs
        )

    def encode_frame(self) -> bytearray:
        """Construct full message frame for sending to panel."""
        data = self.cmd.to_bytearray() + self.msg_data
        csum = checksum(data)
        data.append(csum >> 8)
        data.append(csum & 0xFF)
        data = data.replace(FRAME_SPECIAL_BYTES, FRAME_SPECIAL_BYTES_REPLACEMENT)
        return bytearray(FRAME_START) + data + bytearray(FRAME_END)


class SatelReadMessage(SatelBaseMessage[SatelReadCommand]):
    """Message representing data received from the panel."""

    def __init__(
        self,
        cmd: SatelReadCommand,
        msg_data: bytearray,
        *,
        expected_data_lengths: tuple[int, ...] | None = None,
    ) -> None:
        super().__init__(cmd, msg_data)
        self._expected_data_lengths = expected_data_lengths
        self._validate_data_length()

    @staticmethod
    def decode_frame(data: bytes) -> "SatelReadMessage | None":
        """Verify checksum and strip header/footer of received frame."""
        if data[0:2] != FRAME_START:
            _LOGGER.error("Bad header: %s", data.hex())
            raise ValueError("Invalid frame header")
        if data[-2:] != FRAME_END:
            _LOGGER.error("Bad footer: %s", data.hex())
            raise ValueError("Invalid frame footer")

        output = data[2:-2].replace(
            FRAME_SPECIAL_BYTES_REPLACEMENT, FRAME_SPECIAL_BYTES
        )

        if len(output) < 3:  # One command byte and two checksum bytes.
            _LOGGER.error("Bad length: %s", data.hex())
            raise ValueError(
                f"Frame too short: expected at least 3 body bytes, got {len(output)}"
            )

        calc_sum = checksum(output[:-2])
        received_sum = (output[-2] << 8) | output[-1]

        if received_sum != calc_sum:
            msg = f"Checksum mismatch: got {received_sum}, expected {calc_sum}"
            _LOGGER.error(
                "Checksum mismatch: get %s, expected %s", received_sum, calc_sum
            )
            raise ValueError(msg)

        cmd_byte, data = output[0], output[1:-2]
        try:
            cmd = SatelReadCommand(cmd_byte)
        except ValueError:
            _LOGGER.warning(
                "Ignoring unknown command byte: %s (payload=%s)",
                hex(cmd_byte),
                output.hex(),
            )
            return None

        _LOGGER.debug("Received command: %s", cmd)

        spec = READ_COMMAND_SPECS.get(cmd)
        if spec is not None:
            return spec.construct(cmd, bytearray(data))

        return SatelReadMessage(cmd, bytearray(data))

    def get_active_bits(self, expected_length: int) -> list[int]:
        """Convenience wrapper around decode_bitmask_le() for this message."""
        return decode_bitmask_le(self.msg_data, expected_length)

    def _validate_data_length(self) -> None:
        """Validate fixed-length structured responses."""
        expected_data_lengths = self._expected_data_lengths
        if expected_data_lengths is None:
            return

        if len(self.msg_data) in expected_data_lengths:
            return

        if len(expected_data_lengths) == 1:
            expected = f"{expected_data_lengths[0]} bytes"
        else:
            expected = f"one of {expected_data_lengths} bytes"

        err = (
            f"Invalid response length for {self.cmd}: "
            f"expected {expected}, got {len(self.msg_data)} "
            f"(payload={self.msg_data.hex()})"
        )
        _LOGGER.warning(err)
        raise SatelUnexpectedResponseError(err)


class SatelTypedReadMessage[TData: SatelReadMessageData](SatelReadMessage):
    """Read message that exposes its decoded payload as typed data."""

    def __init__(
        self,
        cmd: SatelReadCommand,
        msg_data: bytearray,
        *,
        data_type: type[TData],
        expected_data_lengths: tuple[int, ...] | None = None,
    ) -> None:
        self.data_type = data_type
        super().__init__(
            cmd,
            msg_data,
            expected_data_lengths=expected_data_lengths,
        )

    @cached_property
    def data(self) -> TData:
        """Return the decoded response data."""
        return self.data_type._from_payload(self.msg_data)


@dataclass(frozen=True)
class _TextPayloadSpec[TData: _TextReadMessageData]:
    """Model and valid payload lengths for a text-bearing reply."""

    data_type: type[TData]
    expected_data_lengths: tuple[int, ...]


class SatelTextReadMessage[TData: _TextReadMessageData](SatelTypedReadMessage[TData]):
    """Typed reply whose model can decode text in a panel-specific language."""

    def __init__(
        self,
        cmd: SatelReadCommand,
        msg_data: bytearray,
        *,
        spec: _TextPayloadSpec[TData],
        language_code: int | None = None,
    ) -> None:
        super().__init__(
            cmd,
            msg_data,
            data_type=spec.data_type,
            expected_data_lengths=spec.expected_data_lengths,
        )
        self._spec = spec
        self._language_code = language_code

    def with_language(self, language_code: int) -> Self:
        """Return a copy bound to the panel language without parsing its payload."""
        return type(self)(
            self.cmd,
            self.msg_data.copy(),
            spec=self._spec,
            language_code=language_code,
        )

    @cached_property
    def data(self) -> TData:
        """Parse the model using the language captured for this reply."""
        return self.data_type._from_payload(
            bytes(self.msg_data), language_code=self._language_code
        )


_EVENT_TEXT_SPEC = _TextPayloadSpec(
    data_type=SatelEventText,
    expected_data_lengths=(21, 51),
)


READ_DEVICE_NAME_SPECS: dict[
    SatelDeviceSelector, _TextPayloadSpec[_TextReadMessageData]
] = {
    SatelDeviceSelector.PARTITION_WITH_OBJECT_ASSIGNMENT: _TextPayloadSpec(
        data_type=SatelPartitionInfo,
        expected_data_lengths=(20,),
    ),
    SatelDeviceSelector.OUTPUT: _TextPayloadSpec(
        data_type=SatelOutputInfo,
        expected_data_lengths=(19,),
    ),
    SatelDeviceSelector.ZONE_WITH_PARTITION_ASSIGNMENT: _TextPayloadSpec(
        data_type=SatelZoneInfo,
        expected_data_lengths=(20,),
    ),
}


READ_COMMAND_SPECS: dict[SatelReadCommand, ReadCommandSpec] = {
    SatelReadCommand.PARTITIONS_ARMED_SUPPRESSED: ReadCommandSpec(
        command=SatelReadCommand.PARTITIONS_ARMED_SUPPRESSED,
        data_type=SatelBitmaskData,
        expected_data_lengths=(4,),
    ),
    SatelReadCommand.PARTITIONS_ARMED_MODE0: ReadCommandSpec(
        command=SatelReadCommand.PARTITIONS_ARMED_MODE0,
        data_type=SatelBitmaskData,
        expected_data_lengths=(4,),
    ),
    SatelReadCommand.PARTITIONS_ARMED_MODE1: ReadCommandSpec(
        command=SatelReadCommand.PARTITIONS_ARMED_MODE1,
        data_type=SatelBitmaskData,
        expected_data_lengths=(4,),
    ),
    SatelReadCommand.PARTITIONS_ARMED_MODE2: ReadCommandSpec(
        command=SatelReadCommand.PARTITIONS_ARMED_MODE2,
        data_type=SatelBitmaskData,
        expected_data_lengths=(4,),
    ),
    SatelReadCommand.PARTITIONS_ARMED_MODE3: ReadCommandSpec(
        command=SatelReadCommand.PARTITIONS_ARMED_MODE3,
        data_type=SatelBitmaskData,
        expected_data_lengths=(4,),
    ),
    SatelReadCommand.PARTITIONS_ENTRY_TIME: ReadCommandSpec(
        command=SatelReadCommand.PARTITIONS_ENTRY_TIME,
        data_type=SatelBitmaskData,
        expected_data_lengths=(4,),
    ),
    SatelReadCommand.PARTITIONS_EXIT_COUNTDOWN_OVER_10: ReadCommandSpec(
        command=SatelReadCommand.PARTITIONS_EXIT_COUNTDOWN_OVER_10,
        data_type=SatelBitmaskData,
        expected_data_lengths=(4,),
    ),
    SatelReadCommand.PARTITIONS_EXIT_COUNTDOWN_UNDER_10: ReadCommandSpec(
        command=SatelReadCommand.PARTITIONS_EXIT_COUNTDOWN_UNDER_10,
        data_type=SatelBitmaskData,
        expected_data_lengths=(4,),
    ),
    SatelReadCommand.PARTITIONS_ALARM: ReadCommandSpec(
        command=SatelReadCommand.PARTITIONS_ALARM,
        data_type=SatelBitmaskData,
        expected_data_lengths=(4,),
    ),
    SatelReadCommand.PARTITIONS_FIRE_ALARM: ReadCommandSpec(
        command=SatelReadCommand.PARTITIONS_FIRE_ALARM,
        data_type=SatelBitmaskData,
        expected_data_lengths=(4,),
    ),
    SatelReadCommand.ZONES_VIOLATED: ReadCommandSpec(
        command=SatelReadCommand.ZONES_VIOLATED,
        data_type=SatelBitmaskData,
        expected_data_lengths=(16, 32),
    ),
    SatelReadCommand.ZONES_TAMPER: ReadCommandSpec(
        command=SatelReadCommand.ZONES_TAMPER,
        data_type=SatelBitmaskData,
        expected_data_lengths=(16, 32),
    ),
    SatelReadCommand.ZONES_ALARM: ReadCommandSpec(
        command=SatelReadCommand.ZONES_ALARM,
        data_type=SatelBitmaskData,
        expected_data_lengths=(16, 32),
    ),
    SatelReadCommand.ZONES_ALARM_MEMORY: ReadCommandSpec(
        command=SatelReadCommand.ZONES_ALARM_MEMORY,
        data_type=SatelBitmaskData,
        expected_data_lengths=(16, 32),
    ),
    SatelReadCommand.ZONES_TAMPER_ALARM: ReadCommandSpec(
        command=SatelReadCommand.ZONES_TAMPER_ALARM,
        data_type=SatelBitmaskData,
        expected_data_lengths=(16, 32),
    ),
    SatelReadCommand.ZONES_TAMPER_ALARM_MEMORY: ReadCommandSpec(
        command=SatelReadCommand.ZONES_TAMPER_ALARM_MEMORY,
        data_type=SatelBitmaskData,
        expected_data_lengths=(16, 32),
    ),
    SatelReadCommand.ZONES_BYPASS: ReadCommandSpec(
        command=SatelReadCommand.ZONES_BYPASS,
        data_type=SatelBitmaskData,
        expected_data_lengths=(16, 32),
    ),
    SatelReadCommand.OUTPUTS_STATE: ReadCommandSpec(
        command=SatelReadCommand.OUTPUTS_STATE,
        data_type=SatelBitmaskData,
        expected_data_lengths=(16, 32),
    ),
    SatelReadCommand.TROUBLES_PART_1: ReadCommandSpec(
        command=SatelReadCommand.TROUBLES_PART_1,
        data_type=SatelSystemTroubles,
        expected_data_lengths=(47,),
    ),
    SatelReadCommand.RTC_AND_STATUS: ReadCommandSpec(
        command=SatelReadCommand.RTC_AND_STATUS,
        data_type=SatelRtcAndStatus,
        expected_data_lengths=(9,),
    ),
    SatelReadCommand.RESULT: ReadCommandSpec(
        command=SatelReadCommand.RESULT,
        data_type=SatelCommandResult,
        expected_data_lengths=(1,),
    ),
    SatelReadCommand.MODULE_VERSION: ReadCommandSpec(
        command=SatelReadCommand.MODULE_VERSION,
        data_type=SatelCommunicationModuleInfo,
        expected_data_lengths=(12,),
    ),
    # 5 bytes on INT-RS / ETHM-1 v1.x, longer on newer modules: no fixed length.
    SatelReadCommand.NEW_DATA: ReadCommandSpec(
        command=SatelReadCommand.NEW_DATA,
        data_type=SatelBitmaskData,
    ),
    SatelReadCommand.READ_EVENT: ReadCommandSpec(
        command=SatelReadCommand.READ_EVENT,
        data_type=SatelEventRecord,
        expected_data_lengths=(14,),
    ),
    SatelReadCommand.READ_EVENT_TEXT: ReadCommandSpec(
        command=SatelReadCommand.READ_EVENT_TEXT,
        decoder=_decode_event_text_message,
    ),
    SatelReadCommand.ZONE_TEMPERATURE: ReadCommandSpec(
        command=SatelReadCommand.ZONE_TEMPERATURE,
        data_type=SatelZoneTemperature,
        expected_data_lengths=(3,),
    ),
    SatelReadCommand.INTEGRA_VERSION: ReadCommandSpec(
        command=SatelReadCommand.INTEGRA_VERSION,
        data_type=SatelPanelInfo,
        expected_data_lengths=(14,),
    ),
    SatelReadCommand.READ_DEVICE_NAME: ReadCommandSpec(
        command=SatelReadCommand.READ_DEVICE_NAME,
        decoder=_decode_device_read_message,
    ),
}
