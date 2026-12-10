# Iceperch wire protocol — v1

The contract between the iPhone app (server) and the Linux service (client).
Both sides build against this file. Change it only in a commit that updates both sides,
and bump `proto` when a change is not backward compatible.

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
| 0x20 | PING        | either          | u64 BE sender timestamp (µs, sender's monotonic clock). |
| 0x21 | PONG        | either          | Echo of the PING payload. Used for round-trip / lag stats. |

### HELLO / FORMAT JSON

```json
{
  "proto": 1,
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

## Stream rules

- Codec: H.264, Annex B, **no B-frames** (decode order = display order).
- **SPS and PPS are repeated in front of every IDR.** The laptop can therefore join at any keyframe
  and needs no separate config message. (VideoToolbox emits AVCC; the app converts to Annex B and
  prepends the parameter sets itself.)
- Keyframe at least every 2 s, plus on KEYFRAME_REQ, plus after every FORMAT.
- Encoded size is always landscape 16:9: 1920×1080 normally, 1280×720 when the phone is hot.
  Portrait mounting is handled on the phone (4K capture, centre crop); the laptop never rotates.
- `pts_us` is the capture time on the phone's monotonic clock. v1 uses it for stats only.

## Liveness

- Phone sends PING every 1 s; laptop answers PONG (and vice versa if the laptop wants RTT).
- Laptop: no FRAME for 2 s → treat link as dead, close, show placeholder, reconnect.
- Phone: send queue above ~0.5 s of video → drop non-IDR frames until it drains, then send an IDR.

## Test sender

`linux/tools/fakephone` implements the phone side of this protocol on Linux
(GStreamer `videotestsrc` → `x264enc tune=zerolatency bframes=0 key-int-max=60` → framer),
listening on 127.0.0.1:7341. The service connects to it with `--connect tcp://127.0.0.1:7341`,
so the whole laptop side can be built and tested before the iPhone app exists.
