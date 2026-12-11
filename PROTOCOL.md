# Iceperch wire protocol — v1 (rev 2)

The contract between the iPhone app (server) and the Linux service (client).
Both sides build against this file. Change it only in a commit that updates both sides,
and bump `proto` when a change is not backward compatible. Compatible additions bump `rev` instead:
laptops up to v1 refuse any `proto` other than 1, so `proto` stays 1 for as long as old laptops matter.

## Transport

- TCP. The **phone listens**, the **laptop connects**.
- Device port: **7341**.
- USB (v1): the laptop reaches the phone's port through usbmuxd
  (`libusbmuxd` / `pymobiledevice3` usbmux connect, or `iproxy 7341 7341` during development).
- Wi-Fi (after v1): the phone advertises `_iceperch._tcp` over Bonjour; same port, same protocol,
  plus the pairing/encryption layer described in SPEC.md.
- One client at a time. A second connection gets closed by the phone.

## Message framing

Every message, in both directions:

| Offset | Size | Field   | Notes                                   |
|-------:|-----:|---------|-----------------------------------------|
| 0      | 2    | magic   | ASCII `PC` (0x50 0x43)                  |
| 2      | 1    | type    | see table below                         |
| 3      | 1    | flags   | per type; 0 if unused                   |
| 4      | 4    | length  | payload length in bytes, big-endian u32 |
| 8      | n    | payload |                                         |

A receiver that sees a bad magic or a length over 16 MiB closes the connection and reconnects.
Unknown `type` values are skipped (read and discard `length` bytes), so new message types
do not break older peers.

## Message types

| Type | Name        | Direction       | Payload |
|-----:|-------------|-----------------|---------|
| 0x01 | HELLO       | phone → laptop  | UTF-8 JSON, see below. Always the first message after connect. |
| 0x02 | FRAME       | phone → laptop  | u64 BE `pts_us` + one H.264 access unit in **Annex B** byte-stream format. `flags` bit 0 = keyframe (IDR). |
| 0x03 | FORMAT      | phone → laptop  | Same JSON as HELLO; sent when camera, orientation, resolution or fps changes. Next FRAME is a keyframe. |
| 0x10 | KEYFRAME_REQ| laptop → phone  | Empty. Phone sends an IDR as soon as possible. |
| 0x11 | CLIENT      | laptop → phone  | UTF-8 JSON, see below. Sent right after HELLO, and again when its contents change. |
| 0x12 | PAUSE       | laptop → phone  | Empty (rev 2). No app is using the camera: stop sending FRAMEs. See "Pause". |
| 0x13 | RESUME      | laptop → phone  | Empty (rev 2). An app opened the camera: send FRAMEs again, starting with an IDR. |
| 0x20 | PING        | either          | u64 BE sender timestamp (µs, sender's monotonic clock). |
| 0x21 | PONG        | either          | Echo of the PING payload. Used for round-trip / lag stats. |

### HELLO / FORMAT JSON

```json
{
  "proto": 1,                  // breaking version; a laptop refuses anything else
  "rev": 2,                    // compatible additions; absent = 1 (phones before PAUSE/RESUME)
  "app": "0.1.0",
  "device": "iPhone15,2",
  "camera": "rear",            // "rear" | "front"
  "orientation": "portrait",   // how the phone is mounted: "portrait" | "landscape"
  "width": 1920,               // encoded stream size; always landscape 16:9
  "height": 1080,
  "fps": 30,                   // nominal; may run down to 24 in low light
  "codec": "h264",
  "bitrate": 25000000
}
```

Fields may be added; receivers ignore unknown fields.

### CLIENT JSON

```json
{
  "matrix": "bt601",           // colour matrix the laptop wants: "bt709" | "bt601"
  "rev": 2                     // the laptop's rev; absent = 1 (never sends PAUSE/RESUME)
}
```

- `matrix`: `bt709` (the default, standard HD) when the laptop decodes and converts colour on its GPU.
  Otherwise the matrix the app reading the virtual camera expects (`bt601` for Firefox, Zoom and any app
  the laptop doesn't know, `bt709` for Chrome, Chromium and OBS: linux/iceperch/colour.py), so the laptop's
  CPU never converts between matrices. The laptop sends CLIENT again whenever this changes mid-connection:
  a VA-API failure switches it to software, or an app with the other matrix opens the camera (sent before
  the RESUME for that app).
- The phone converts on its own GPU and switches at the next IDR, which it sends straight away. The stream's
  SPS VUI says which matrix it is: `bt709` = primaries/transfer/matrix 1/1/1; `bt601` = 6/1/6 (SMPTE 170M
  primaries, BT.709 transfer, BT.601 matrix). Only the matrix is converted; the primaries tag is SMPTE 170M
  because GStreamer's vapostproc mishandles a 601 matrix with BT.709 primaries. No FORMAT is sent: the
  laptop reads the colour from the stream.
- Each connection starts at `bt709`, so a laptop that never sends CLIENT gets what v1 sent. An older phone
  skips CLIENT (unknown type) and keeps sending BT.709; the laptop converts it, at a higher CPU cost.
- An unknown `matrix` value is ignored (the phone keeps what it sends). Fields may be added.

### Pause (rev 2)

- The laptop watches who has its virtual camera open. With no app on it for 10 s it sends PAUSE; when an
  app opens it, RESUME. It sends either only to a phone whose HELLO says `rev` ≥ 2.
- Right after CLIENT, the laptop sends PAUSE or RESUME to say where things stand (PAUSE straight away if no
  app has had the camera open for 10 s, or ever since the laptop service started).
- On PAUSE the phone stops encoding and sending FRAMEs but keeps its camera running, and keeps PINGing.
  On RESUME it sends an IDR as soon as possible and then FRAMEs as usual. Target: live video on the laptop
  under 1 s after the app opened the camera.
- The phone shows a live indicator between RESUME and PAUSE. With a laptop that never sends them (rev 1),
  video is always going out, so the indicator is always on while connected.
- Each connection starts unpaused; an older phone skips PAUSE/RESUME (unknown types) and keeps streaming.

## Stream rules

- Codec: H.264, Annex B, **no B-frames** (decode order = display order).
- **SPS and PPS are repeated in front of every IDR.** The laptop can therefore join at any keyframe
  and needs no separate config message. (VideoToolbox emits AVCC; the app converts to Annex B and
  prepends the parameter sets itself.)
- Keyframe at least every 2 s, plus on KEYFRAME_REQ, plus after every FORMAT and every colour matrix change.
- Colour: limited (video) range, BT.709 unless CLIENT asked for BT.601 (see CLIENT), tagged in the SPS VUI.
- Encoded size is always landscape 16:9: 1920×1080 normally, 1280×720 when the phone is hot.
  Portrait mounting is handled on the phone (4K capture, centre crop); the laptop never rotates.
- `pts_us` is the capture time on the phone's monotonic clock. v1 uses it for stats only.

## Liveness

- Phone sends PING every 1 s; laptop answers PONG (and vice versa if the laptop wants RTT).
- Laptop: no FRAME for 2 s → treat link as dead, close, show placeholder, reconnect. While the phone is
  paused there are no FRAMEs: then no message at all (PING included) for 3 s means dead. After RESUME the
  2 s FRAME rule applies again from the RESUME.
- Phone: send queue above ~0.5 s of video → drop non-IDR frames until it drains, then send an IDR.

## Test sender

`linux/tools/fakephone` implements the phone side of this protocol on Linux
(GStreamer `videotestsrc` → `x264enc tune=zerolatency bframes=0 key-int-max=60` → framer),
listening on 127.0.0.1:7341. The service connects to it with `--connect tcp://127.0.0.1:7341`,
so the whole laptop side can be built and tested before the iPhone app exists.
