"""LZSS compression in the variant the CoolLEDM/U/UX firmware expects.

Stream format: a flag byte, then up to eight items, least significant flag
bit first. A set bit means one literal byte. A clear bit means a two-byte
match: ``[pos & 0xFF, ((pos >> 4) & 0xF0) | (length - 3)]``, where ``pos``
is a position in a 512-byte ring buffer and ``length`` is 3 to 18.

The decoder's ring buffer starts zeroed, and the first output byte is stored
at ring position 494. The compressor here only refers back to bytes it has
already produced, so it does not depend on the buffer's initial contents.
"""

from __future__ import annotations

WINDOW = 512
MAX_MATCH = 18
MIN_MATCH = 3
START = WINDOW - MAX_MATCH  # ring position of the first output byte

# A match may not start further back than this. While the decoder copies a
# match it also overwrites the oldest ring bytes, so the oldest MAX_MATCH
# positions are not safe to read from.
MAX_DISTANCE = WINDOW - MAX_MATCH


def _longest_match(data: bytes, i: int) -> tuple[int, int]:
    """Return (start, length) of the longest earlier match for data[i:]."""
    lo = max(0, i - MAX_DISTANCE)
    longest = min(MAX_MATCH, len(data) - i)
    for length in range(longest, MIN_MATCH - 1, -1):
        # The end bound lets a match overlap position i but not start there.
        start = data.find(data[i : i + length], lo, i - 1 + length)
        if start != -1:
            return start, length
    return -1, 0


def compress(data: bytes) -> bytes:
    """Compress data into the sign's LZSS stream."""
    data = bytes(data)
    out = bytearray()
    i = 0
    while i < len(data):
        flags = 0
        group = bytearray()
        for bit in range(8):
            if i >= len(data):
                break
            start, length = _longest_match(data, i)
            if length >= MIN_MATCH:
                pos = (START + start) % WINDOW
                group.append(pos & 0xFF)
                group.append(((pos >> 4) & 0xF0) | (length - MIN_MATCH))
                i += length
            else:
                flags |= 1 << bit
                group.append(data[i])
                i += 1
        out.append(flags)
        out += group
    return bytes(out)


def decompress(stream: bytes, size: int) -> bytes:
    """Decompress a stream to exactly ``size`` bytes, as the sign would."""
    ring = bytearray(WINDOW)
    r = START
    out = bytearray()
    i = 0
    while i < len(stream) and len(out) < size:
        flags = stream[i]
        i += 1
        for bit in range(8):
            if len(out) >= size:
                break
            if flags & (1 << bit):
                if i >= len(stream):
                    raise ValueError("LZSS stream ended inside a literal")
                byte = stream[i]
                i += 1
                out.append(byte)
                ring[r] = byte
                r = (r + 1) % WINDOW
            else:
                if i + 1 >= len(stream):
                    raise ValueError("LZSS stream ended inside a match")
                pos = stream[i] | ((stream[i + 1] & 0xF0) << 4)
                length = (stream[i + 1] & 0x0F) + MIN_MATCH
                i += 2
                for k in range(length):
                    byte = ring[(pos + k) % WINDOW]
                    out.append(byte)
                    ring[r] = byte
                    r = (r + 1) % WINDOW
    if len(out) < size:
        raise ValueError(f"LZSS stream produced {len(out)} of {size} bytes")
    return bytes(out[:size])
