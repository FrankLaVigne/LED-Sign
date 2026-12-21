import random

import pytest

from led_sign import lzss


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"a",
        b"ab",
        bytes(5000),
        b"abcabcabc" * 300,
        bytes(range(256)) * 20,
        random.Random(1).randbytes(3000),
        bytes(random.Random(2).choice(b"\x00\x0f\xff") for _ in range(7000)),
    ],
)
def test_round_trip(data):
    assert lzss.decompress(lzss.compress(data), len(data)) == data


def test_repetitive_data_shrinks():
    data = bytes(6912)
    assert len(lzss.compress(data)) < len(data) // 5


def test_matches_fit_the_two_byte_encoding():
    data = b"xyz" * 1000
    stream = lzss.compress(data)
    # Decoding with a fresh ring buffer proves no match reached back too far.
    assert lzss.decompress(stream, len(data)) == data


def test_truncated_stream_is_an_error():
    stream = lzss.compress(b"hello hello hello hello")
    with pytest.raises(ValueError):
        lzss.decompress(stream[:-2], 23)
