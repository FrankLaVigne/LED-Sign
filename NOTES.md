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

## Prior work online (searched 2026-12-20)
| Project | What it covers | Notes |
|---|---|---|
| [UpDryTwist/coolledx-driver](https://github.com/UpDryTwist/coolledx-driver) | Python driver: text (drawn as an image), images, animations, music bars | MIT, ~43 stars, the most active. Targets CoolLEDX. CoolLEDM is "related, but not the same" and not supported. Framing: `0x01` start, length, command, `0x03` end, plus `0x02` escaping. |
| CrimsonClyde's LED FaceShields repo | The original CoolLEDX reverse engineering, which coolledx builds on | Link not found yet; coolledx's README credits it. |
| [oe7set/CoolLedDiy](https://github.com/oe7set/CoolLedDiy) | Python desktop app using bleak: scan, connect, text, images, brightness/speed/mode | Claims CoolLED, X, M, U, UX and UD support and 12x48 to 32x128 panels. Early-stage (2 stars, licence "TBD"). **Probably the best lead if ours turns out to be a U/UX/UD.** |
| [eigger/hass-ble-led-sign](https://github.com/eigger/hass-ble-led-sign) | Home Assistant integration; finds signs whose Bluetooth name starts with `CoolLED*`/`iLed*` on service `FFF0` | Says full RGB, animations, speed and brightness. Its protocol docs are in the repo's `docs/` folder (not read yet). |
| [gabonator gist](https://gist.github.com/gabonator/c4a19f66cd264f5fa2c2f16df2e42a50) | Single-colour 16x64 "car sign" (AT32F421 MCU), same app | Raw frames: brightness `01 02 06 08 xx 03`, speed `01 00 02 06 07 xx 03`, on/off `01 00 02 06 09 ...`. No text or image commands. Dec 2022. |

Takeaway: the framing and transport are well documented. The exact commands depend on the device family, so step 1 is still finding out which family the sign is.

General method if we have to capture traffic ourselves: turn on the phone's Bluetooth HCI snoop log, use the CoolLED app, pull the log with `adb`, and filter by the sign's MAC address in Wireshark.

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
