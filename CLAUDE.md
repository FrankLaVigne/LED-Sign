# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project state

This repo is research-only so far: `README.md` (public overview), `NOTES.md` (working research log) and a licence. There is no source code, build system, test suite or dependency manifest yet, so there are no build, lint or test commands. When the first code lands, add the real commands here.

The goal is to drive a sasecgo P5-001 LED window sign (32" × 6", P5 full-colour RGB, about 160×32 pixels) from our own code and push scheduled content to it: weather (Open-Meteo), a stock ticker, images and simple animations.

## Planned architecture

The pipeline in `README.md` has three stages, and they are meant to stay separate:

1. **Data sources** fetch weather, quotes and images.
2. **Renderer** draws everything, including text, to a full-colour bitmap on the host. The sign is sent pictures, not text commands.
3. **BLE bridge** sends frames to the sign. A small scheduler rotates screens and refreshes them every few minutes.

The bridge is a separate stage because the machine running the code may not have Bluetooth near the sign. `NOTES.md` lists the options (USB adapter, Raspberry Pi, ESP32/ESPHome Bluetooth proxy); none is chosen yet.

## Protocol facts that constrain any code

- The sign is **Bluetooth Low Energy only**. There is no Wi-Fi, cloud or official API.
- GATT service `0000fff0-0000-1000-8000-00805f9b34fb`, write/notify characteristic `0000fff1-0000-1000-8000-00805f9b34fb`.
- Frames start with `0x01` and end with `0x03`; those bytes inside a frame are escaped with `0x02`. See coolledx-driver for the exact rules.
- The sign accepts **one connection at a time**. The CoolLED1248 phone app must be closed before anything else can connect.
- Commands differ by device family (CoolLEDX, CoolLEDM, CoolLEDU, CoolLEDUX, CoolLEDUD). **Which family this sign belongs to is not yet known**, and it decides which prior work applies. Do not assume CoolLEDX.

## Prior work to build on rather than re-derive

- [UpDryTwist/coolledx-driver](https://github.com/UpDryTwist/coolledx-driver): the first thing to try. Install from git, because the PyPI release is out of date. It targets CoolLEDX and does not support CoolLEDM.
- [oe7set/CoolLedDiy](https://github.com/oe7set/CoolLedDiy): the best lead if the sign is a U/UX/UD. Early-stage, and its licence is "TBD", so do not copy code from it.
- [eigger/hass-ble-led-sign](https://github.com/eigger/hass-ble-led-sign): protocol docs in its `docs/` folder, not read yet.

If none of these handle the sign, the fallbacks in `NOTES.md` are decompiling the vendor APK with `jadx` (command builders under `com/jtkj/led1248/`) or capturing traffic with an Android HCI snoop log.

## Repo conventions

- The vendor APK is never committed. `.gitignore` excludes `apk/` and `*.apk`; the download URL and SHA-256 are in `NOTES.md`. It has only been inspected statically and has never been installed or run.
- `NOTES.md` is the research log: dated findings, open questions and next steps. Record new protocol findings there. `README.md` stays a short public overview.
- `NOTES.md` was started on a Hyper-V VM with no Bluetooth adapter. Its "Hardware gap" section describes that machine, so check the current host's Bluetooth before relying on it.
- A sibling project, `~/lepro` (a Lepro lamp controller with a web control panel), is the model for what this may become.
