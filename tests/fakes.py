"""Stand-ins for the Bluetooth layer, so tests never touch a real sign."""

from led_sign import ble, protocol

INFO = protocol.SignInfo("CoolLEDUX", "AA:BB", 144, 24, 3, 50)


class FakeSign:
    """Records transfers. Refuses a program it has seen, like the real sign."""

    seen: set[bytes] = set()
    sent: list[protocol.Transfer] = []

    def __init__(self, device, info):
        self.info = info
        self.is_connected = False

    async def connect(self):
        self.is_connected = True

    async def disconnect(self):
        self.is_connected = False

    async def send(self, transfer):
        if transfer.start in FakeSign.seen:
            raise ble.TransferRefused("The sign refused the transfer (reply 0201).")
        FakeSign.seen.add(transfer.start)
        FakeSign.sent.append(transfer)


def reset():
    FakeSign.seen = set()
    FakeSign.sent = []


async def find_sign(address=None, timeout=0):
    return object(), INFO
