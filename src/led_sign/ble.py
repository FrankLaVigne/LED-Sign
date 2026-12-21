"""Find the sign over Bluetooth Low Energy and send packets to it."""

from __future__ import annotations

import asyncio
import logging

from bleak import BleakClient, BleakScanner
from bleak.backends.device import BLEDevice

from .protocol import (
    CHARACTERISTIC_UUID,
    KNOWN_NAME_PREFIXES,
    SERVICE_UUID,
    SignInfo,
    Transfer,
    data_accepted,
    parse_manufacturer_data,
    start_accepted,
    unframe,
)

LOGGER = logging.getLogger(__name__)

SCAN_TIMEOUT = 12.0
ACK_TIMEOUT = 3.0
WRITE_DELAY = 0.015  # the vendor app waits 15 ms between writes
MAX_WRITE_SIZE = 180
MIN_WRITE_SIZE = 20


class SignNotFound(Exception):
    pass


class SignError(Exception):
    pass


class TransferRefused(SignError):
    """The sign answered the start packet with a refusal.

    Seen when the same program (same checksum) is sent a second time.
    """


def _describe(device: BLEDevice, adv) -> SignInfo | None:
    """Return a SignInfo if this advertisement looks like a CoolLED sign."""
    name = adv.local_name or device.name or ""
    uuids = {uuid.lower() for uuid in adv.service_uuids}
    if not name.startswith(KNOWN_NAME_PREFIXES) and SERVICE_UUID not in uuids:
        return None
    for data in adv.manufacturer_data.values():
        parsed = parse_manufacturer_data(bytes(data))
        if parsed:
            width, height, color_type, firmware = parsed
            return SignInfo(name, device.address, width, height, color_type, firmware)
    return None


async def scan(timeout: float = SCAN_TIMEOUT) -> list[tuple[SignInfo, int]]:
    """List every sign in range with its signal strength."""
    found = await BleakScanner.discover(timeout=timeout, return_adv=True)
    signs = []
    for device, adv in found.values():
        info = _describe(device, adv)
        if info:
            signs.append((info, adv.rssi))
    return sorted(signs, key=lambda item: -item[1])


async def find_sign(
    address: str | None = None, timeout: float = SCAN_TIMEOUT
) -> tuple[BLEDevice, SignInfo]:
    """Return the first sign seen, or the one with the given address."""
    seen: dict[str, SignInfo] = {}

    def matches(device: BLEDevice, adv) -> bool:
        if address and device.address.lower() != address.lower():
            return False
        info = _describe(device, adv)
        if info is None:
            return False
        seen[device.address] = info
        return True

    device = await BleakScanner.find_device_by_filter(matches, timeout=timeout)
    if device is None:
        which = f"the sign at {address}" if address else "a CoolLED sign"
        raise SignNotFound(
            f"Could not find {which}. Check that it is powered on and in range, "
            "and that the CoolLED1248 phone app is closed: the sign stops "
            "advertising while the app is connected to it."
        )
    return device, seen[device.address]


class Sign:
    """An open connection to one sign."""

    def __init__(self, device: BLEDevice, info: SignInfo) -> None:
        self.info = info
        self._client = BleakClient(device)
        self._replies: asyncio.Queue[bytes] = asyncio.Queue()
        self._write_size = MIN_WRITE_SIZE
        self._with_response = False

    @property
    def is_connected(self) -> bool:
        return self._client.is_connected

    async def __aenter__(self) -> Sign:
        await self.connect()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.disconnect()

    async def connect(self) -> None:
        await self._client.connect()
        char = self._client.services.get_characteristic(CHARACTERISTIC_UUID)
        if char is None:
            await self._client.disconnect()
            raise SignError("The device does not have the CoolLED characteristic.")
        self._with_response = "write-without-response" not in char.properties
        size = char.max_write_without_response_size
        self._write_size = max(MIN_WRITE_SIZE, min(MAX_WRITE_SIZE, size))
        LOGGER.debug(
            "connected: write size %d, with response %s",
            self._write_size,
            self._with_response,
        )
        await self._client.start_notify(CHARACTERISTIC_UUID, self._on_notify)

    async def disconnect(self) -> None:
        if self._client.is_connected:
            await self._client.disconnect()

    def _on_notify(self, _sender, data: bytearray) -> None:
        LOGGER.debug("rx %s", bytes(data).hex())
        self._replies.put_nowait(bytes(data))

    async def _write(self, packet: bytes) -> None:
        LOGGER.debug("tx %d bytes: %s", len(packet), packet[:24].hex())
        for offset in range(0, len(packet), self._write_size):
            await self._client.write_gatt_char(
                CHARACTERISTIC_UUID,
                packet[offset : offset + self._write_size],
                response=self._with_response,
            )
            await asyncio.sleep(WRITE_DELAY)

    def _drain(self) -> None:
        while not self._replies.empty():
            self._replies.get_nowait()

    async def _reply(self, timeout: float = ACK_TIMEOUT) -> bytes | None:
        """Wait for the sign's next reply and return its payload."""
        try:
            data = await asyncio.wait_for(self._replies.get(), timeout)
        except TimeoutError:
            return None
        payload = unframe(data)
        return payload if payload is not None else data

    async def send(self, transfer: Transfer) -> None:
        """Send one picture and tell the sign to show it."""
        self._drain()
        await self._write(transfer.start)
        reply = await self._reply()
        if reply is None:
            raise SignError("The sign did not answer the start of the transfer.")
        if not start_accepted(reply):
            raise TransferRefused(f"The sign refused the transfer (reply {reply.hex()}).")
        for index, packet in enumerate(transfer.data):
            await self._write(packet)
            reply = await self._reply()
            which = f"data packet {index + 1} of {len(transfer.data)}"
            if reply is None:
                raise SignError(f"The sign did not confirm {which}.")
            if not data_accepted(reply, index):
                raise SignError(f"The sign refused {which} (reply {reply.hex()}).")
        await asyncio.sleep(0.1)
        await self._write(transfer.play)
        # Give the last write time to leave before a possible disconnect.
        await asyncio.sleep(0.2)
