# LED sign project — notes

Started 2026-12-20. Goal: control the new LED window sign from this machine (like the Lepro lamp project in `~/lepro`).

## The device
- Amazon link: https://link.amazon/B0j4XecZ4 (ASIN B0FZB9YSG1)
- sasecgo P5-001: 32" x 6" P5 full-colour RGB LED window sign
- Control: **Bluetooth Low Energy only** — no Wi-Fi and no cloud API
- Vendor app: **CoolLED1248** (Android package `com.jtkj.led1248`)

## Is there an API?
No official API, but the Bluetooth protocol is already known from community work, so we shouldn't need to reverse-engineer it from scratch.

- **coolledx-driver** — https://github.com/UpDryTwist/coolledx-driver
  Python driver for CoolLED signs. Install it from git; the PyPI release is out of date.
- **hass-ble-led-sign** — https://github.com/eigger/hass-ble-led-sign
  Home Assistant integration for the same family of signs.

## Bluetooth protocol (summary)
- GATT service `0000fff0-0000-1000-8000-00805f9b34fb`
- Write/notify characteristic `0000fff1-0000-1000-8000-00805f9b34fb`
- Frames start with `0x01` and end with `0x03`, and any of those bytes inside a frame are escaped (details in coolledx)
- The sign accepts **one connection at a time**, so close the phone app before connecting from anything else

## APK check (2026-12-20)
- File: `apk/CoolLed1248.apk` (about 320 MB). Downloaded from the vendor's CDN:
  https://download.s21i.co99.net/29716575/0/0/ABUIABBKGAAgnY2yuAYo5P2-5wQ.apk?f=CoolLed1248.apk&v=1795661018
- SHA-256: `a9b88677121c1812f1256abf73ad9ddbc22f39b13d506463665c934eb18d2590`
- Static look only (unzipped, `strings` on the 4 dex files). It was never installed or run.
- Found the `fff0` / `fff1` UUIDs above, so it uses the same channel as coolledx.
- The app covers several device families with separate screens: **CoolLEDU, CoolLEDUX, CoolLEDUD, CoolLEDM**, plus the base 1248. Commands may differ between families.
  **Still to find out:** which family this sign is (the app should show it once it connects).
- If coolledx doesn't handle our model, decompile the APK with `jadx` (not installed yet) and read the command builders under `com/jtkj/led1248/`.

## Hardware gap
- This VM (Hyper-V) has **no Bluetooth adapter**: `/sys/class/bluetooth` doesn't exist.
- Options:
  1. A USB Bluetooth adapter passed through to the VM (Hyper-V USB passthrough is awkward)
  2. A Raspberry Pi near the sign running the driver, controlled over the network from here
  3. An ESP32 as a Bluetooth relay (for example, an ESPHome Bluetooth proxy)

## Next steps
1. When the sign arrives: pair it with the CoolLED app on a phone and write down its model/family.
2. Choose how to bridge Bluetooth (adapter vs Pi vs ESP32).
3. Try coolledx: send text, then a still image.
4. Then decide what to build (for example, a web control panel like the lepro one).
