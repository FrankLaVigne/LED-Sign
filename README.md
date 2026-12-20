# LED-SIGN

Control a Bluetooth full-colour LED window sign from your own code. The sign is a 32" × 6" P5 RGB panel that normally runs from the CoolLED1248 phone app. The plan is to push live content to it on a schedule: weather, stock quotes, images and graphics.

> **Status:** early research. The sign has just arrived and no code exists yet. See [NOTES.md](NOTES.md) for the research so far.

## How it will work

```
data sources (weather, stocks, images)
        │
        ▼
renderer  ──►  frame (about 160×32 pixels, full colour)
        │
        ▼
Bluetooth LE bridge (Pi / ESP32 / USB adapter near the sign)
        │   service FFF0, characteristic FFF1
        ▼
     LED sign
```

- **Transport:** Bluetooth Low Energy, using the CoolLED protocol. It has been documented by the community, so there's no cloud API involved.
- **Rendering:** text, charts and icons are drawn as images on the host and then sent to the sign as pictures.
- **Scheduling:** a small service rotates between screens and refreshes them every few minutes.

## Planned content
- Weather: current temperature, conditions and a 3-day outlook (from Open-Meteo)
- Stock ticker: prices and the day's change, in colour
- Images and simple animations

## Prior work this builds on
- [UpDryTwist/coolledx-driver](https://github.com/UpDryTwist/coolledx-driver): Python driver for CoolLEDX signs (MIT)
- [oe7set/CoolLedDiy](https://github.com/oe7set/CoolLedDiy): desktop app that also covers the CoolLEDU, UX and UD families
- [eigger/hass-ble-led-sign](https://github.com/eigger/hass-ble-led-sign): Home Assistant integration (MIT)

## The vendor app
The official Android app (CoolLED1248) is **not** included in this repo. To inspect it yourself, the download link and its SHA-256 checksum are in [NOTES.md](NOTES.md).

## Disclaimer
This is an independent hobby project. It is not affiliated with or endorsed by the sign's manufacturer or the makers of the CoolLED app.

## License
[MIT](LICENSE)
