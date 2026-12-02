"""Shared device information models."""

from dataclasses import dataclass
from enum import Enum, unique

DEFAULT_DEVICE_NAME_ENCODING = "latin-1"

# Appendix 5 defines language IDs, not encodings. Keep the fallback unless verified.
DEVICE_NAME_ENCODING_BY_LANGUAGE_CODE = {
    0: "cp1250",  # PL: device-name bytes confirmed in c-soft/satel_integra#103.
}


@unique
class SatelDeviceType(Enum):
    """Semantic device types returned by 0xEE reads."""

    PARTITION = "partition"
    OUTPUT = "output"
    ZONE = "zone"


@dataclass(frozen=True)
class SatelDeviceInfo:
    """Shared fields present in 0xEE device information responses."""

    device_type: SatelDeviceType
    device_number: int
    name: str

    @staticmethod
    def _decode_name(payload: bytes, language_code: int | None) -> str:
        """Decode the shared 0xEE device name field."""
        encoding = DEFAULT_DEVICE_NAME_ENCODING
        if language_code is not None:
            encoding = DEVICE_NAME_ENCODING_BY_LANGUAGE_CODE.get(
                language_code, encoding
            )
        return payload[3:19].decode(encoding, errors="replace").rstrip("\x00 ").strip()
