# Iceperch wire protocol — proto 2 (rev 2)

The contract between the iPhone app (server) and the Linux service (client).
Both sides build against this file. Change it only in a commit that updates both sides,
and bump `proto` when a change is not backward compatible. Compatible additions bump `rev` instead.

**proto 2** (1.1, V2-PLAN M4) puts pairing and a per-connection proof in front of everything: the phone
says nothing about itself and sends no video until the laptop has shown it holds a key from pairing. See
"Pairing and authentication". proto 1 (v1.0) had no authentication; proto 1 and proto 2 peers refuse each
other with an "update" message (see "Old and new").

## Transport

- TCP. The **phone listens**, the **laptop connects**.
- Device port: **7341**.
- USB (v1): the laptop reaches the phone's port through usbmuxd
  (`libusbmuxd` / `pymobiledevice3` usbmux connect, or `iproxy 7341 7341` during development).
- Wi-Fi (2.0, M6): the phone advertises `_iceperch._tcp` over Bonjour; same port, same protocol. Nothing
  extra is needed for it: proto 2 already encrypts everything after AUTH on every transport (see "Encryption").
- One client at a time. While no laptop has passed AUTH, up to 4 connections may be in the handshake at once
  (a fifth closes the oldest one that is not showing a prompt); the first to pass AUTH takes the slot and
  the others are closed. Once a laptop has passed AUTH, any further connection is closed.

## Message framing

Every message, in both directions:

| Offset | Size | Field   | Notes                                   |
|-------:|-----:|---------|-----------------------------------------|
| 0      | 2    | magic   | ASCII `PC` (0x50 0x43)                  |
| 2      | 1    | type    | see table below                         |
| 3      | 1    | flags   | per type; 0 if unused                   |
| 4      | 4    | length  | payload length in bytes, big-endian u32 |
| 8      | n    | payload |                                         |

A receiver that sees a bad magic or a length over 16 MiB (16 MiB + 16 once sealed, see "Encryption") closes
the connection and reconnects. Before the
handshake is done (AUTH_OK and FORMAT received, or AUTH passed on the phone) the limit is 4 KiB on both sides.
Unknown `type` values are skipped (read and discard `length` bytes), so new message types
do not break older peers.

## Message types

| Type | Name        | Direction       | Payload |
|-----:|-------------|-----------------|---------|
| 0x01 | HELLO       | phone → laptop  | UTF-8 JSON `{proto, app, id, nonce}`. Always the first message after connect. |
| 0x02 | FRAME       | phone → laptop  | u64 BE `pts_us` + one H.264 access unit in **Annex B** byte-stream format. `flags` bit 0 = keyframe (IDR). |
| 0x03 | FORMAT      | phone → laptop  | UTF-8 JSON, see below. First right after AUTH_OK, then whenever camera, orientation, resolution or fps changes. Next FRAME is a keyframe. |
| 0x10 | KEYFRAME_REQ| laptop → phone  | Empty. Phone sends an IDR as soon as possible. |
| 0x11 | CLIENT      | laptop → phone  | UTF-8 JSON, see below. Sent right after the first FORMAT, and again when its contents change. |
| 0x12 | PAUSE       | laptop → phone  | Empty (rev 2). No app is using the camera: stop sending FRAMEs. See "Pause". |
| 0x13 | RESUME      | laptop → phone  | Empty (rev 2). An app opened the camera: send FRAMEs again, starting with an IDR. |
| 0x20 | PING        | either          | u64 BE sender timestamp (µs, sender's monotonic clock). |
| 0x21 | PONG        | either          | Echo of the PING payload. Used for round-trip / lag stats. |
| 0x30 | PAIR_REQ    | laptop → phone  | JSON `{proto, id, name, commit}`: ask to pair. See "Pairing". |
| 0x31 | PAIR_KEY    | phone → laptop  | JSON `{pub}`: the phone's X25519 public value. |
| 0x32 | PAIR_REVEAL | laptop → phone  | JSON `{pub, nonce}`: the laptop's public value and nonce, matching `commit`. |
| 0x33 | PAIR_OK     | phone → laptop  | JSON `{mac}`: the user tapped Pair; proves the phone derived the same key. |
| 0x34 | AUTH        | laptop → phone  | JSON `{proto, id, nonce, mac}`: proof that the laptop holds the key. |
| 0x35 | AUTH_OK     | phone → laptop  | JSON `{mac}`: the phone's proof; FORMAT follows. |
| 0x36 | REFUSED     | phone → laptop  | JSON `{reason, retry_s?}`; the phone closes after sending it, except after a first failed AUTH (see "Every connection"). |

### HELLO JSON (proto 2)

```json
{
  "proto": 2,                  // breaking version; a laptop refuses anything else
  "app": "0.2.0",
  "id": "00112233445566778899aabbccddeeff",   // the phone's pairing id: 16 random bytes, hex
  "nonce": "<64 hex digits>"   // 32 fresh random bytes for this connection
}
```

Nothing else: a peer that has not passed AUTH learns no device model, camera or format.

### FORMAT JSON

The first FORMAT comes right after AUTH_OK and carries what HELLO carried in proto 1:

```json
{
  "proto": 2,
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
  app opens it, RESUME. It sends either only to a phone whose first FORMAT says `rev` ≥ 2.
- Right after CLIENT, the laptop sends PAUSE or RESUME to say where things stand (PAUSE straight away if no
  app has had the camera open for 10 s, or ever since the laptop service started).
- On PAUSE the phone stops encoding and sending FRAMEs but keeps its camera running, and keeps PINGing.
  On RESUME it sends an IDR as soon as possible and then FRAMEs as usual. Target: live video on the laptop
  under 1 s after the app opened the camera.
- The phone shows a live indicator between RESUME and PAUSE. With a laptop that never sends them (rev 1),
  video is always going out, so the indicator is always on while connected.
- Each connection starts unpaused; an older phone skips PAUSE/RESUME (unknown types) and keeps streaming.

## Pairing and authentication (proto 2)

Why: the phone's server listens on loopback, which every app on the phone shares, so "it came through the
USB cable" proves nothing. Rationale, threat model and limits: PAIRING.md.

Notation: `enc(x)` = u16 BE length of `x` + `x` (strings as UTF-8). Binary values in JSON are lowercase hex,
exactly the stated length (no spaces, capitals or other characters; checked on bytes, not characters).
A number in JSON that is not finite is invalid.
Ids are 16 random bytes (32 hex digits); nonces 32 random bytes. SHA-256, HMAC-SHA256, HKDF-SHA256
(RFC 5869) and X25519 (RFC 7748).

### Every connection

1. Phone → HELLO `{proto: 2, app, id: phone_id, nonce: np}`.
2. The laptop answers at once (a PING is enough; a laptop with nothing to say must still send it), so the
   phone can tell a proto 2 laptop from a proto 1 one (see "Old and new").
3. Laptop with a key for `phone_id` → AUTH `{proto: 2, id: laptop_id, nonce: nl, mac}` with a fresh `nl` and
   `mac = HMAC(key, "iceperch-auth-laptop" ‖ enc(phone_id) ‖ enc(laptop_id) ‖ enc(np) ‖ enc(nl))`.
   Without one → pairing (below), then AUTH on the same connection.
4. Phone: no key for `laptop_id` → REFUSED `unknown`; wrong `mac` → REFUSED `bad-mac`. After the first
   such REFUSED on a connection the phone keeps it open, so the laptop can pair on it; a second failed
   AUTH, or one after pairing, closes it.
   Otherwise AUTH_OK `{mac}` with label `"iceperch-auth-phone"` instead (same fields), then FORMAT, then the
   connection carries on as in proto 1 (KEYFRAME_REQ, CLIENT, PAUSE/RESUME, FRAMEs), every message from
   FORMAT on sealed both ways (see "Encryption").
5. Laptop: a wrong AUTH_OK `mac` means the peer is not the paired phone: close, use nothing from it.

Before AUTH_OK the phone sends only HELLO, PING, PONG, PAIR_KEY, PAIR_OK and REFUSED, and skips everything
it receives except PING, PAIR_REQ, PAIR_REVEAL and AUTH. A peer that has neither passed AUTH nor reached
the pairing prompt (a valid PAIR_REVEAL) within 3 s is closed, and so is one that does not send AUTH within
3 s of PAIR_OK, so a peer cannot hold a place in the handshake.

### Pairing

On a connection whose HELLO names a phone the laptop has no key for, or after the phone answered its AUTH
with REFUSED `unknown`/`bad-mac`, the laptop pairs, but only once its user has allowed it: a click on Pair
in the notification "Pair this iPhone with this computer?" (or `iceperch pair` in a terminal) allows
pairing for 5 minutes, and the phone's first answer (Pair, Cancel or the prompt timing out) ends that.
Until then the laptop closes the connection after its PING (or after the REFUSED) and tries again every 2 s,
so a fake phone cannot make it pair over and over. A phone that sees the laptop answer and close twice
within 10 s without pairing or AUTH success shows "Confirm on the computer". The laptop also keeps its own
limit: attempts that end before the phone's answer wait 3 s, 6, 12, ... up to 300 s, as on the phone.

1. Laptop: new X25519 key pair (`priv_l`, `pub_l`), fresh nonce `nl`. → PAIR_REQ `{proto: 2, id: laptop_id,
   name, commit}` with `name` = its hostname (≤ 255 UTF-8 bytes) and
   `commit = SHA256("iceperch-commit-1" ‖ enc(pub_l) ‖ enc(nl))`.
2. Phone: not yet allowed (below) → REFUSED `busy` with `retry_s` (whole seconds). Otherwise a new X25519
   key pair → PAIR_KEY `{pub: pub_p}`.
3. Laptop → PAIR_REVEAL `{pub: pub_l, nonce: nl}`.
4. Phone: checks `commit` (a mismatch closes the connection). Both sides now compute
   - `shared = X25519(own priv, other pub)` (an all-zero result is an error),
   - `T = SHA256("iceperch-pair-1" ‖ enc(phone_id) ‖ enc(laptop_id) ‖ enc(name) ‖ enc(np) ‖ enc(nl) ‖ enc(pub_l) ‖ enc(pub_p))`
     with `name` exactly as sent,
   - `code = u32_be(HKDF(shared, salt T, info "iceperch code", 4 bytes)) mod 1000000`, 6 digits, shown
     as two groups of three ("482 193"),
   - `key = HKDF(shared, salt T, info "iceperch key", 32 bytes)`.
   The laptop shows the code in a desktop notification and `iceperch status`; the phone shows
   "Pair with <name>? Code NNN NNN. Tap Pair only if the computer shows the same code." (the name with
   control and format characters removed, ≤ 63 characters). If `laptop_id` is already paired, the prompt
   says pairing again replaces that pairing (ids are not secret: a fake phone learns the laptop's id).
   A tap counts only for the prompt it was made on.
5. Pair → the phone stores `key` against `laptop_id` (Keychain) and sends PAIR_OK
   `{mac: HMAC(key, "iceperch-pair-ok" ‖ T)}`; the laptop checks it and stores `key` against `phone_id`
   (`~/.config/iceperch/pairing.json`, 0600). Cancel → REFUSED `declined`; no answer in 3 minutes → REFUSED
   `timeout`. The laptop waits up to 185 s, PINGing every second meanwhile, as does the phone. Each new
   attempt has a new code; the laptop shows each in a notification that it closes when the attempt ends.
6. The laptop continues with AUTH (step 3 of "Every connection").

The key is never sent. The commitment means neither side can choose its public value after seeing the
other's, so a go-between cannot steer the two codes to match: 1 in a million per attempt.

When the phone takes a PAIR_REQ (step 2): not while a prompt is up (`retry_s` 3), not within 3 s of a
prompt ending, and not before the wait set by attempts that got PAIR_KEY and ended before the prompt (no
valid PAIR_REVEAL: the connection closed, timed out or the commitment did not match). Such an attempt is
what a go-between playing the laptop does when it has computed the phone's code from PAIR_KEY and does not
like it, so each one makes the next PAIR_REQ wait 3 s, then 6, 12, ... up to 300 s; the count is forgotten
after 10 minutes without one. A real laptop reveals at once and never meets this.

### REFUSED reasons

| reason     | when | the laptop then |
|------------|------|-----------------|
| `busy`     | a prompt is up or just ended, or the wait after aborted attempts (step 2 above) | retries after `retry_s`, or after 5 s if that is sooner |
| `declined` | Cancel on the phone | pairs again only after a new click |
| `timeout`  | nobody answered in 3 minutes | as `declined` |
| `unknown`  | AUTH from a laptop the phone has no key for (e.g. Forget on the phone) | pairs on the same connection if its user has allowed pairing, otherwise asks the user; keeps its old key until a new pairing replaces it |
| `bad-mac`  | AUTH with the wrong key | as `unknown` |
| `proto`    | PAIR_REQ/AUTH with a `proto` the phone doesn't speak | shows "update Iceperch on this computer" |

The laptop never deletes a key because of a REFUSED: REFUSED is not authenticated, so it only leads to
pairing, which needs a click on the laptop and a tap on the phone. The laptop tries AUTH first on every
connection where it has a key.

### Old and new

- A proto 1 laptop reads HELLO `proto: 2`, refuses it and closes without sending anything. The phone counts
  connections closed before the laptop sent a byte; two within 10 s → status "Update Iceperch on the computer".
- A proto 2 laptop that gets HELLO `proto: 1` (a v1.0 phone) closes and shows "the Iceperch app on the iPhone
  is too old: update it from the App Store" in `iceperch status`, retrying every 5 s.
- Any other `proto` in HELLO → "update Iceperch on this computer", likewise.

### Encryption

Everything after AUTH is encrypted and authenticated, both ways, on every transport: the cable's loopback is
shared by every app on the phone, and Wi-Fi by everything on the network.

- Keys, one per direction and per connection (same notation and values as AUTH):
  `k_phone = HKDF(ikm = key, salt = np ‖ nl, info = "iceperch-traffic-phone" ‖ enc(phone_id) ‖ enc(laptop_id), 32)`
  for phone → laptop, and `k_laptop` the same with `"iceperch-traffic-laptop"` for laptop → phone.
- Each message is sealed with ChaCha20-Poly1305 (RFC 8439). Nonce: 4 zero bytes ‖ u64 BE count of messages
  sealed so far in that direction (0, 1, 2, ...). The header stays readable, with `length` = payload
  length + 16; the payload becomes ciphertext ‖ 16-byte tag; the 8-byte header (with that length) is the
  associated data, so type and flags cannot be changed either.
- Where it starts. The phone sends AUTH_OK in the clear and seals everything it sends after it (FORMAT is
  counter 0). It opens everything it receives after AUTH. The laptop sends nothing between AUTH and AUTH_OK
  (no PING or PONG; the 3 s deadline is far shorter than either side's silence timeout), checks AUTH_OK,
  then seals everything it sends and opens everything it receives.
- A message that fails to open (changed, dropped, replayed, reordered, or sealed with the other direction's
  key) closes the connection. Unknown types are opened before they are skipped, so the counters stay in step.
- Test vectors: `linux/tests/test_pairing.py` VECTORS (`traffic_phone`, `traffic_laptop`, and `sealed_0`/
  `sealed_1`: a PING with u64 1 and a PONG with u64 2 sealed phone → laptop), the same in `PairingTests.swift`.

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

`linux/tools/fakephone` implements the phone side of this protocol on Linux (pairing included: `--pair`,
`--state`, `--bad-auth`, `--proto1`)
(GStreamer `videotestsrc` → `x264enc tune=zerolatency bframes=0 key-int-max=60` → framer),
listening on 127.0.0.1:7341. The service connects to it with `--connect tcp://127.0.0.1:7341`,
so the whole laptop side can be built and tested before the iPhone app exists.
