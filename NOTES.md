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

## First contact (2026-12-20)
- Scanned from the Mac (which has Bluetooth; the "Hardware gap" below was about the old VM). The sign only appeared after Bluetooth was turned off on the phone.
- It advertises as **`CoolLEDUX`**, service `FFF0`, manufacturer data `ff000006daa2 18 0090 03 32`: height 24, width 144, colour type 3 (full-colour UX), firmware 50. So it is **144×24**, not the 160×32 guessed earlier.
- coolledx-driver does not implement UX, and its latest commit (`ba24137`) is a half-finished refactor that cannot build a frame. hass-ble-led-sign only speaks the older 1248 format. CoolLedDiy has the UX format, worked out from the decompiled app, but no licence, so `src/led_sign` is our own implementation of the same protocol. Its packets were compared with CoolLedDiy's and are byte-identical.
- UX picture transfer, as implemented in `src/led_sign/protocol.py`:
  1. Start packet: `02`, CRC-32 of the uncompressed program (the app's own variant, not zlib), length, `00 01 01`.
  2. The program, LZSS-compressed (512-byte window), in 1024-byte data packets: `03 00`, total length, packet index, chunk length, chunk, XOR checksum.
  3. Play: `1A 00`.
- Pixels are RGB444, column by column, two bytes each: `[R, (G<<4)|B]`.
- Replies seen from the sign: `02 00` after the start packet, and `03 00 <index, 2 bytes> 00` after each data packet. A refusal has not been seen yet.
- Sent successfully (all packets acknowledged): a static line, two lines, emoji, and a 1179-pixel-wide picture in scroll-left mode (7 data packets). Scrolling was confirmed by looking at the sign: the whole wide picture moves right to left.

## More findings from building the web app (2026-12-20)
- **The sign refuses a program it has already been sent.** Reply to the start packet is `02 01` instead of `02 00`. It remembers more than the last one: a program sent five transfers earlier was still refused. Changing any byte (so the CRC differs) gets it accepted. The app therefore makes every transfer unique: a still picture carries a counter in the speed byte, which static mode ignores, and a scrolling picture gets 0 to 31 extra blank columns. What the sign would do if we sent "play" after a refusal has not been tried, and neither has whether old programs pile up in its storage.
- **A program with two content blocks does not simply alternate.** A two-picture program (`content_count` 2, `stay_time` 4) was acknowledged, but the sign did not flip between the two pictures as hoped (seen by eye; exactly what it did was not recorded). So modes with several pages send one picture at a time, every 15 seconds.
- **Several content blocks are areas shown at once (2026-12-24).** Each block's start column and width place it on the sign. Seen by eye: a 100-column scrolling block beside a 44-column still block; then three blocks (36 scrolling, 72 scrolling, 36 still), where each scrolling area moved on its own. This explains the earlier two-block result: both pictures covered the whole sign. Modes 3 to 6 were sent to four areas with a three-screen picture and `stay_time` 3; what each does was not recorded.
- **Animations play from one transfer (2026-12-26).** A content block of type 3 holds frames that the sign plays by itself: the same header as a picture block up to the height, then `00`, a 2-byte frame delay, a 4-byte data length, and the data. The data is **four bytes of unknown meaning followed by the frames**, each a whole RGB444 picture laid out like a still. Without those four bytes the sign showed every frame two rows too high, wrapped (seen by eye); with `02 22 02 22` in front (the bytes it had happened to skip) the frames lined up. The delay is per frame and smaller is faster: 90 was "glacial", 10 looked right. A 35-frame, 144×24 flip animation was 30 data packets; a 48-frame one was 58 packets and took 17 seconds to send. Not yet known: what the four bytes mean, the delay's unit, the most frames accepted, and whether playback loops.
- Killing a sender in the middle of a transfer did no lasting harm; the next start packet was handled normally.
- Yahoo's chart endpoint (`query1.finance.yahoo.com/v8/finance/chart/SYMBOL?interval=1d&range=1d`) gives `regularMarketPrice` and `chartPreviousClose` without a key. Stooq's CSV endpoint no longer exists.
- Open-Meteo's geocoder accepts postal codes as well as names, and returns the time zone, which the world clock uses.

## Emoji and other scripts (2026-12-20)
- Pillow without Raqm draws a multi-part emoji (flag, skin tone, family) as its separate parts side by side. The renderer now shapes each emoji with HarfBuzz (`uharfbuzz`) and reads the PNG for each glyph from the font. With Apple Color Emoji this draws 3,941 of the 3,963 emoji in Unicode 18; the rest are Unicode 18 additions the font lacks, plus the male, female and medical signs, which it has only as text.
- Apple stores "facing right" people as a glyph with no picture, named like the usual glyph plus `.u27A1`; the renderer mirrors the usual one.
- Text uses Arial Bold, which covers Latin with accents, Greek and Cyrillic. It has no Chinese, Japanese, Korean, Hindi or Thai, which come out as empty boxes. Hebrew and Arabic letters exist but are drawn left to right and unjoined, so they read wrongly. Not fixed yet.

## Tides, sun and moon (2026-12-20)
- NOAA CO-OPS needs no key. `mdapi/prod/webapi/stations.json?type=tidepredictions` lists about 3,500 stations (2 MB, fetched once per run); `api/prod/datagetter?product=predictions&interval=hilo` gives high and low times. `date=today` ignores `range`, so `begin_date` with `range=72` is used. Times are asked for in station local time (`lst_ldt`) and compared with the clock in the place's time zone.
- The moon's phase uses the mean synodic month from the new moon of 2000-01-06 18:14 UTC. It matched the 2024-04-08 new moon, the 2025-03-14 full moon and the 2026-12-24 full moon, but the true moon can differ from the mean by about half a day.

## News headlines (2026-12-21)

- Headlines are read from RSS 2.0, RSS 1.0 (RDF) and Atom with the standard library's XML parser, matching tag names without their namespaces. A feed is capped at 2 MB and a headline at 140 characters.
- Braces in a headline are turned into parentheses, because the renderer would read `{...}` as a colour marker.
- Named feeds that answered without a key on this date: BBC (top, world, technology), NPR, NYT, CNBC, ESPN, Hacker News, Ars Technica, The Verge, TechCrunch. The Guardian's feed answered 403 to this app's user agent, so it is not in the list.
- A headline with its source is about 950 to 1,100 pixels wide at full height. Open question: how many seconds one pass of that takes at speed 225, which decides whether the default 20 seconds per headline is long enough. It can only be measured by watching the sign.
- The one-line ticker is limited by the 500-character and 4,096-pixel limits, which is about four full headlines; later ones are left out.

## Hardware gap
- This VM (Hyper-V) has **no Bluetooth adapter**: `/sys/class/bluetooth` doesn't exist.
- Options:
  1. A USB Bluetooth adapter passed through to the VM (Hyper-V USB passthrough is awkward)
  2. A Raspberry Pi near the sign running the driver, controlled over the network from here
  3. An ESP32 as a Bluetooth relay (for example, an ESPHome Bluetooth proxy)

## Next steps
1. ~~Find the sign's family~~ Done: CoolLEDUX, 144×24.
2. ~~Send text~~ Done: `uv run sign "..."`.
3. ~~Scrolling~~ Confirmed by eye: a picture wider than the sign, sent with mode 2, scrolls left through the whole sentence. Speed: a higher number scrolls faster. By eye, 100 and 180 were too slow, 255 a little too fast, and 225 looked right, so 225 is the app's default.
4. Brightness and on/off for UX (CoolLedDiy says commands `04` and `05`; not tried).
5. Decide whether the Mac stays the Bluetooth bridge or a Pi/ESP32 near the sign takes over.
6. ~~Web control panel~~ Done: `uv run sign-web`, with clock, world clock, stocks, weather and countdown, plus an MCP server.
7. Find out whether the sign stores every program it is sent, since live modes send one a minute or more.
8. A terminal interface was suggested; see whether it is still wanted now that the web app exists.
