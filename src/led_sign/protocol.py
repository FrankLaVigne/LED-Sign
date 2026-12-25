"""Packet builders for the CoolLEDUX Bluetooth protocol.

Everything here is pure bytes-in, bytes-out, so it can be tested without a
sign. The protocol facts come from community reverse engineering of the
CoolLED1248 app (coolledx-driver, hass-ble-led-sign and CoolLedDiy; see
NOTES.md).

Sending a picture to a CoolLEDUX sign takes three steps:

1. a start packet with the checksum and length of the uncompressed "program",
2. the LZSS-compressed program, split into data packets,
3. a play command.
"""

from __future__ import annotations

from dataclasses import dataclass

from . import lzss

SERVICE_UUID = "0000fff0-0000-1000-8000-00805f9b34fb"
CHARACTERISTIC_UUID = "0000fff1-0000-1000-8000-00805f9b34fb"

FRAME_START = 0x01
FRAME_ESCAPE = 0x02
FRAME_END = 0x03

CMD_START = 0x02
CMD_DATA = 0x03
CMD_PLAY = 0x1A

CONTENT_PICTURE = 0x02
DATA_CHUNK_SIZE = 1024

MODE_STATIC = 1
MODE_SCROLL_LEFT = 2

UX_NAME_PREFIXES = ("CoolLEDUX", "iLedClock", "iLedOpen", "iLedHat", "iDevilEyes")
KNOWN_NAME_PREFIXES = ("CoolLED", "iLed", "iDevilEyes")


@dataclass(frozen=True)
class SignInfo:
    """What a sign says about itself in its Bluetooth advertisement."""

    name: str
    address: str
    width: int
    height: int
    color_type: int
    firmware: int

    @property
    def is_ux(self) -> bool:
        return self.name.startswith(UX_NAME_PREFIXES)


def parse_manufacturer_data(data: bytes) -> tuple[int, int, int, int] | None:
    """Return (width, height, color_type, firmware) from advertisement data.

    Layout after the two-byte company id: six address bytes, the height, the
    width as two big-endian bytes, the colour type and the firmware version.
    """
    if len(data) < 11:
        return None
    height = data[6]
    width = (data[7] << 8) | data[8]
    if width == 0 or height == 0:
        return None
    return width, height, data[9], data[10]


def escape(data: bytes) -> bytes:
    """Escape the bytes 0x01 to 0x03, which are reserved for framing."""
    out = bytearray()
    for byte in data:
        if FRAME_START <= byte <= FRAME_END:
            out.append(FRAME_ESCAPE)
            out.append(byte ^ 0x04)
        else:
            out.append(byte)
    return bytes(out)


def unescape(data: bytes) -> bytes:
    out = bytearray()
    i = 0
    while i < len(data):
        if data[i] == FRAME_ESCAPE and i + 1 < len(data):
            out.append(data[i + 1] ^ 0x04)
            i += 2
        else:
            out.append(data[i])
            i += 1
    return bytes(out)


def frame(payload: bytes) -> bytes:
    """Wrap a payload as 0x01, escaped (length + payload), 0x03."""
    if len(payload) > 0xFFFF:
        raise ValueError("payload too long for one frame")
    body = len(payload).to_bytes(2, "big") + payload
    return bytes([FRAME_START]) + escape(body) + bytes([FRAME_END])


def unframe(data: bytes) -> bytes | None:
    """Return the payload of one frame, or None if it is not a valid frame."""
    if len(data) < 4 or data[0] != FRAME_START or data[-1] != FRAME_END:
        return None
    body = unescape(data[1:-1])
    if len(body) < 2 or int.from_bytes(body[:2], "big") != len(body) - 2:
        return None
    return body[2:]


def crc32(data: bytes) -> int:
    """The app's own CRC-32. It is not the zlib one.

    Polynomial 0x04C11DB7, starting value 0xFFFFFFFF. Each input byte is fed
    in as a 32-bit word, most significant bit first, so only the last eight
    of the 32 shifts per byte can mix in an input bit.
    """
    poly = 0x04C11DB7
    crc = 0xFFFFFFFF
    for byte in data:
        for shift in range(31, -1, -1):
            top = crc & 0x80000000
            crc = (crc << 1) & 0xFFFFFFFF
            if top:
                crc ^= poly
            if (byte >> shift) & 1:
                crc ^= poly
    return crc


def xor_checksum(data: bytes) -> int:
    value = 0
    for byte in data:
        value ^= byte
    return value


def picture_content(
    pixels: bytes,
    width: int,
    height: int,
    *,
    mode: int = MODE_STATIC,
    speed: int = 0,
    stay_time: int = 0,
    column: int = 0,
    row: int = 0,
) -> bytes:
    """Build one picture ("graffiti") content block.

    ``pixels`` is RGB444 data from :func:`led_sign.render.to_rgb444`.
    ``width`` and ``height`` are the size of the area it is shown in, and
    ``column`` and ``row`` are where that area starts on the sign.
    """
    inner = (
        bytes([CONTENT_PICTURE])
        + bytes(7)
        + bytes([0])  # layer type
        + column.to_bytes(2, "big")
        + row.to_bytes(2, "big")
        + width.to_bytes(2, "big")
        + height.to_bytes(2, "big")
        + bytes([mode & 0xFF, speed & 0xFF, stay_time & 0xFF])
        + len(pixels).to_bytes(4, "big")
        + pixels
    )
    return (len(inner) + 4).to_bytes(4, "big") + inner


def program(content: bytes, *, content_count: int = 1, show_count: int = 0) -> bytes:
    """Wrap content blocks in the program header."""
    return bytes(8) + bytes([content_count & 0xFF, show_count & 0xFF]) + content


def start_packet(
    program_data: bytes, *, content_count: int = 1, show_count: int = 1
) -> bytes:
    """Announce a program: its checksum and uncompressed length."""
    payload = (
        bytes([CMD_START])
        + crc32(program_data).to_bytes(4, "big")
        + len(program_data).to_bytes(4, "big")
        + bytes([0, content_count & 0xFF, show_count & 0xFF])
    )
    return frame(payload)


def data_packets(compressed: bytes) -> list[bytes]:
    """Split compressed program data into checksummed, framed packets."""
    total = len(compressed).to_bytes(4, "big")
    packets = []
    for index, offset in enumerate(range(0, len(compressed), DATA_CHUNK_SIZE)):
        chunk = compressed[offset : offset + DATA_CHUNK_SIZE]
        body = (
            bytes([0])
            + total
            + index.to_bytes(2, "big")
            + len(chunk).to_bytes(2, "big")
            + chunk
        )
        body += bytes([xor_checksum(body)])
        packets.append(frame(bytes([CMD_DATA]) + body))
    return packets


def start_accepted(reply: bytes) -> bool:
    """Check the sign's reply to a start packet.

    Seen on a CoolLEDUX (firmware 50): ``02 00`` when it accepts.
    """
    return len(reply) >= 2 and reply[0] == CMD_START and reply[1] == 0


def data_accepted(reply: bytes, index: int) -> bool:
    """Check the sign's reply to data packet number ``index``.

    Seen on a CoolLEDUX (firmware 50): ``03 00 <index, 2 bytes> 00`` when it
    accepts. Only success has been observed, so any other value in the
    second or last byte is treated as a refusal.
    """
    return (
        len(reply) >= 5
        and reply[0] == CMD_DATA
        and reply[1] == 0
        and int.from_bytes(reply[2:4], "big") == index
        and reply[4] == 0
    )


def play_packet() -> bytes:
    return frame(bytes([CMD_PLAY, 0x00]))


@dataclass(frozen=True)
class Transfer:
    """The packets that put one picture on the sign, in sending order."""

    start: bytes
    data: list[bytes]
    play: bytes


def program_transfer(contents: list[bytes]) -> Transfer:
    """Build the transfer for a program of one or more content blocks.

    Only single-block programs are known to work. A two-block program was
    accepted by a CoolLEDUX (firmware 50) but did not simply alternate, so the
    app flips between pictures by sending them one at a time instead.
    """
    if not 1 <= len(contents) <= 255:
        raise ValueError("a program needs between 1 and 255 content blocks")
    program_data = program(b"".join(contents), content_count=len(contents))
    return Transfer(
        start=start_packet(program_data, content_count=len(contents)),
        data=data_packets(lzss.compress(program_data)),
        play=play_packet(),
    )


def picture_transfer(
    pixels: bytes,
    width: int,
    height: int,
    *,
    mode: int = MODE_STATIC,
    speed: int = 0,
    stay_time: int = 0,
) -> Transfer:
    return program_transfer(
        [picture_content(pixels, width, height, mode=mode, speed=speed, stay_time=stay_time)]
    )
