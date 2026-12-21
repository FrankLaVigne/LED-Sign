# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

The project uses uv; there is no separate build or lint step.

```sh
uv run pytest                                  # all tests
uv run pytest tests/test_protocol.py::test_reply_checks   # one test
uv run sign "Hello world"                      # send text to the sign
uv run sign --preview out.png "Hello world"    # render to a file, no sign needed
uv run sign --debug "Hi"                       # log every packet sent and received
uv run sign --scan                             # list signs in range
```

Anything that talks to the sign needs it powered on, in range, and not connected to the CoolLED1248 phone app. Tests never touch Bluetooth.

## Project state

A command-line app (`sign`) shows text, emoji and a clock on the sign. The sign is a sasecgo P5-001 (32" × 6", P5 full-colour RGB), which is a **CoolLEDUX** device, 144×24 pixels, firmware 50. The longer-term goal is scheduled content (weather from Open-Meteo, a stock ticker, images) and a web control panel. `NOTES.md` is the research log; `README.md` is the public overview.

## Architecture

`src/led_sign` is split so that a future web app or scheduler can reuse everything except the command line:

- `render.py`: text → a PIL image sized for the sign, and image → RGB444 bytes. It decides the layout (one line, two lines, or a wide picture to scroll) and draws emoji from the system colour-emoji font. No Bluetooth.
- `protocol.py` and `lzss.py`: pure bytes. They build the frames for a CoolLEDUX picture transfer (start packet, LZSS-compressed data packets, play) and check the sign's replies.
- `ble.py`: the only module that imports bleak. It finds the sign, reads its size from the advertisement, and sends a `Transfer` while waiting for each acknowledgement.
- `cli.py`: argument parsing and the interactive and clock loops.

The sign is sent pictures, never text commands: text is always rendered on the host first.

## Protocol facts that constrain any code

- The sign is **Bluetooth Low Energy only**. There is no Wi-Fi, cloud or official API.
- GATT service `0000fff0-0000-1000-8000-00805f9b34fb`, write/notify characteristic `0000fff1-0000-1000-8000-00805f9b34fb`.
- Frames start with `0x01` and end with `0x03`; bytes `0x01` to `0x03` inside a frame are sent as `0x02` followed by the byte XOR `0x04`.
- The sign accepts **one connection at a time**. The CoolLED1248 phone app must be closed before anything else can connect.
- Commands differ by device family (CoolLEDX, CoolLEDM, CoolLEDU, CoolLEDUX, CoolLEDUD). This sign is CoolLEDUX, and that is the only family the code supports. UX uses a compressed "program" format with its own CRC-32 variant (not zlib's); the details are in `protocol.py` and in the "First contact" section of `NOTES.md`.
- What the sign displays can only be checked by looking at it. An acknowledged transfer proves the sign accepted the data, not that it looks right.

## Prior work to build on rather than re-derive

- [oe7set/CoolLedDiy](https://github.com/oe7set/CoolLedDiy): the only one that covers CoolLEDUX, and the source of the protocol facts used here. Its licence is "TBD", so read it for facts but do not copy code from it.
- [UpDryTwist/coolledx-driver](https://github.com/UpDryTwist/coolledx-driver) (MIT): CoolLEDX only, and its latest commit does not work. Useful for the older command set.
- [eigger/hass-ble-led-sign](https://github.com/eigger/hass-ble-led-sign) (MIT): the older 1248 format only.

For anything these do not cover, the fallbacks in `NOTES.md` are decompiling the vendor APK with `jadx` (command builders under `com/jtkj/led1248/`) or capturing traffic with an Android HCI snoop log.

## Repo conventions

- The vendor APK is never committed. `.gitignore` excludes `apk/` and `*.apk`; the download URL and SHA-256 are in `NOTES.md`. It has only been inspected statically and has never been installed or run.
- `NOTES.md` is the research log: dated findings, open questions and next steps. Record new protocol findings there. `README.md` stays a short public overview.
- `NOTES.md` was started on a Hyper-V VM with no Bluetooth adapter, which is what its "Hardware gap" section describes. The Mac this repo now lives on reaches the sign with its own Bluetooth.
- A sibling project, `~/lepro` (a Lepro lamp controller with a web control panel), is the model for what this may become.
