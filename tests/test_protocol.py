import random

from led_sign import lzss, protocol


def test_frame_escapes_reserved_bytes():
    assert protocol.frame(bytes([0x1A, 0x00])) == bytes.fromhex("010002061a0003")
    assert protocol.frame(bytes([1, 2, 3, 4])) == bytes.fromhex("010004020502060207" "0403")


def test_unframe_reverses_frame():
    payload = bytes(range(256))
    assert protocol.unframe(protocol.frame(payload)) == payload
    assert protocol.unframe(b"\x01\x00\x03") is None
    assert protocol.unframe(b"garbage") is None


def test_crc32_is_the_app_variant_not_zlib():
    # Value checked against CoolLedDiy's port of the vendor algorithm.
    assert protocol.crc32(b"123456789") == 0x1556F485
    assert protocol.crc32(b"") == 0xFFFFFFFF


def test_parse_manufacturer_data():
    # Advertisement from a real 144x24 CoolLEDUX, firmware 50.
    data = bytes.fromhex("ff000006daa21800900332")
    assert protocol.parse_manufacturer_data(data) == (144, 24, 3, 50)
    assert protocol.parse_manufacturer_data(b"\x00" * 5) is None
    assert protocol.parse_manufacturer_data(b"\x00" * 11) is None


def test_picture_content_layout():
    pixels = bytes(range(8))
    content = protocol.picture_content(pixels, 144, 24, mode=2, speed=100)
    assert int.from_bytes(content[:4], "big") == len(content)
    assert content[4] == protocol.CONTENT_PICTURE
    assert content[17:21] == (144).to_bytes(2, "big") + (24).to_bytes(2, "big")
    assert content[21:24] == bytes([2, 100, 0])
    assert int.from_bytes(content[24:28], "big") == len(pixels)
    assert content[28:] == pixels


def test_start_packet_carries_checksum_and_length():
    program = protocol.program(b"abc")
    payload = protocol.unframe(protocol.start_packet(program))
    assert payload[0] == protocol.CMD_START
    assert int.from_bytes(payload[1:5], "big") == protocol.crc32(program)
    assert int.from_bytes(payload[5:9], "big") == len(program)
    assert payload[9:] == bytes([0, 1, 1])


def test_data_packets_split_and_checksum():
    data = random.Random(7).randbytes(2500)
    packets = protocol.data_packets(data)
    assert len(packets) == 3
    rebuilt = b""
    for index, packet in enumerate(packets):
        payload = protocol.unframe(packet)
        assert payload[0] == protocol.CMD_DATA
        body = payload[1:]
        assert protocol.xor_checksum(body) == 0  # checksum byte cancels the rest
        assert int.from_bytes(body[1:5], "big") == len(data)
        assert int.from_bytes(body[5:7], "big") == index
        size = int.from_bytes(body[7:9], "big")
        rebuilt += body[9 : 9 + size]
    assert rebuilt == data


def test_reply_checks():
    assert protocol.start_accepted(bytes.fromhex("0200"))
    assert not protocol.start_accepted(bytes.fromhex("0201"))
    assert not protocol.start_accepted(b"")
    assert protocol.data_accepted(bytes.fromhex("0300000100"), 1)
    assert not protocol.data_accepted(bytes.fromhex("0300000100"), 2)
    assert not protocol.data_accepted(bytes.fromhex("0300000101"), 1)


def test_picture_transfer_round_trips_through_lzss():
    pixels = bytes([0, 0] * 100 + [15, 255] * 50) * 20
    transfer = protocol.picture_transfer(pixels, 144, 24)
    program = protocol.program(protocol.picture_content(pixels, 144, 24))
    compressed = b""
    for packet in transfer.data:
        body = protocol.unframe(packet)[1:]
        compressed += body[9:-1]
    assert lzss.decompress(compressed, len(program)) == program
    assert len(compressed) < len(program)
