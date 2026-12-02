"""Shared device information models."""

from dataclasses import dataclass
from enum import Enum, unique

DEFAULT_DEVICE_NAME_ENCODING = "latin-1"

# Appendix 5 defines language IDs, not encodings. Unverified locale mappings
# follow the legacy Windows defaults listed here:
# https://learn.microsoft.com/en-us/previous-versions/windows/embedded/ms903928(v=msdn.10)
DEVICE_NAME_ENCODING_BY_LANGUAGE_CODE = {
    0: "cp1250",  # PL: verified in c-soft/satel_integra#103.
    1: "cp1252",  # EN: verified with device-name bytes by @Tommatheussen.
    2: "cp1251",  # UA
    3: "cp1251",  # RU
    4: "cp1252",  # DE
    5: "cp1250",  # SK
    6: "cp1252",  # IT
    7: "cp1250",  # CZ
    8: "cp1250",  # HU
    9: "cp1252",  # NL
    10: "cp1252",  # IE
    11: "cp1252",  # NO
    12: "cp1252",  # DK
    13: "cp1252",  # IS
    14: "cp1253",  # GR
    15: "cp1252",  # FR
    16: "cp1252",  # ES
    17: "cp1252",  # PT
    18: "cp1252",  # FI
    19: "cp1250",  # SI
    20: "cp1252",  # SE
    21: "cp1254",  # TR
    22: "cp1250",  # RO
    23: "cp1257",  # EE
    24: "cp1251",  # BG
    25: "cp1257",  # LV
    26: "cp1251",  # MK
    27: "cp1251",  # CYRILLIC (could also be cp1250 for Latin)
    28: "cp1250",  # AL
    29: "cp1252",  # AU
    30: "cp1257",  # LT
    255: DEFAULT_DEVICE_NAME_ENCODING,  # UN: unspecified / universal, no locale.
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
