# Pairing and the authenticated connection: design for review

Status: built 2026-12-11 for the 1.1 beta (V2-PLAN.md M4). Reviewed once (see "Review log"); everything it found
is fixed, encryption after AUTH included. The wire format is in PROTOCOL.md "Pairing and authentication"; this file
says why it looks like that, what it protects against and what it does not.

## The problem

Iceperch's iPhone app is a TCP server on port 7341, bound to the phone's loopback interface. The Linux
service reaches it through usbmuxd over the USB cable. v1 had no authentication, and the v1 security
review found that loopback on iOS is shared by every app: any other app running on the phone while
Iceperch is open could connect to 7341 and read the camera. With a microphone coming in 1.1 (M5), that
is no longer acceptable.

On the laptop side, `/var/run/usbmuxd` is usually open to every local user, so any account on the laptop
can also reach the phone's port.

## Goals

1. Only a laptop the user has paired gets anything from the phone: no video, no audio, not even the device
   model or camera state.
2. Pairing needs the user, on the phone, and cannot be completed by another app on the phone alone.
3. The laptop takes video only from a phone it paired with (it won't feed another phone's picture into
   the user's meeting).
4. Nothing new for the user to do beyond one tap per laptop. No passwords, no accounts, no settings.

5. Nothing on the way (another app relaying the connection, a tap on the cable, later the Wi-Fi network)
   can read or change the stream: everything after AUTH is encrypted and authenticated with keys from
   the pairing (PROTOCOL.md "Encryption"), on every transport.

Not a goal: surviving an app that breaks out of its sandbox on the phone, or code running as the user on
the laptop.

## Design

### Per-connection proof (every connection, every transport)

The phone opens with HELLO `{proto, app, id, nonce}`: a random 16-byte pairing id (not derived from the
device), and a fresh 32-byte nonce. The laptop answers AUTH with its own id, a fresh nonce and
`HMAC-SHA256(key, "iceperch-auth-laptop" ‖ phone_id ‖ laptop_id ‖ np ‖ nl)` (fields length-prefixed). The
phone checks it and answers AUTH_OK with the same construction under the label `"iceperch-auth-phone"`.
Only then does the phone send FORMAT (device and stream details) and video.

- Both nonces are fresh per connection, so a recorded exchange cannot be replayed, and different labels
  stop either side's MAC being reflected back as the other's.
- Mutual: the laptop checks the phone's MAC too (goal 3, and see "fake phone" below).
- Comparisons are constant-time on both sides.

### Pairing (once per laptop and phone)

The plan as first written had the phone generate a key and send it to the laptop in PAIR_OK. That leaks
the key to anyone who can sit between the two, and an app on the phone can: while Iceperch is closed it can
listen on 7341 itself, take the laptop's connection, and relay it to the real app when that opens. So
pairing is an authenticated key exchange instead, with a short code the user compares. It starts only
when the user asks for it on the laptop: a phone the laptop has no key for brings up a notification "Pair
this iPhone with this computer?" with a Pair button (`iceperch pair` in a terminal does the same, for
desktops with notifications off, where even critical ones are dropped). The click allows pairing for 5
minutes, until the phone's answer; until then the laptop sends nothing about pairing, and the phone says
"Confirm on the computer". So each attempt takes a click on the laptop and a tap on the phone.

1. Laptop → PAIR_REQ with its id, hostname and a **commitment** `SHA256(pub_l ‖ nl)` to its ephemeral
   X25519 public value and a nonce.
2. Phone → PAIR_KEY with its ephemeral X25519 public value `pub_p`.
3. Laptop → PAIR_REVEAL `pub_l, nl`; the phone checks the commitment.
4. Both: `shared = X25519`, `T = SHA256(transcript of ids, name, both nonces, both public values)`,
   `code = HKDF(shared, T, "iceperch code") mod 1 000 000` (6 digits), `key = HKDF(shared, T, "iceperch key")`.
5. The laptop shows the code (desktop notification and `iceperch status`); the phone shows
   "Pair with <hostname>? Code 482 193. Tap Pair only if the computer shows the same code." Pair → PAIR_OK
   with `HMAC(key, "iceperch-pair-ok" ‖ T)` as key confirmation; both store the key.

This is the commit-then-reveal short-authentication-string pattern (as in Bluetooth numeric comparison and
ZRTP). A go-between has to run its own exchange with each side. Because the laptop commits first and the
phone's value arrives after the go-between had to commit its own, it can't choose values that make the two
codes match: 1 in a million per attempt.

That holds per attempt, so what matters is how many attempts it gets. Facing the phone, the go-between
plays the laptop: it commits, receives `pub_p`, and can then compute the phone's code itself, before
revealing and before the phone shows anything. If the code is not the one the laptop is showing, it hangs
up and tries again. The first version of this design limited only prompts, so these silent attempts were
free and a 4-digit code could be found in seconds (found in our own review, 2026-12-11). Now every attempt
that got PAIR_KEY and ended before the prompt counts against the phone's limit (next section), and the
code has 6 digits.

The key itself never crosses the wire. Nothing secret is stored before the user taps Pair.

### Storage

- Phone: Keychain, `kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly`: keys stay on this phone and are
  not in backups. Each paired laptop is listed in the menu with Forget.
- Laptop: `~/.config/iceperch/pairing.json`, mode 0600 in a 0700 directory, written atomically. One key per
  phone id, plus the laptop's own random id. Each user account has its own, so another account on the same
  laptop cannot use the owner's pairing.

### Rate limits and slots

The phone serves one laptop at a time. Until one has passed AUTH, up to 4 connections may be in the
handshake (a fifth closes the oldest that is not prompting), and the first to pass AUTH takes the slot, so
a peer that keeps reconnecting cannot keep the real laptop out. An unauthenticated peer must pass AUTH or
reach the prompt (a valid PAIR_REVEAL) within 3 s, and AUTH within 3 s of PAIR_OK, or it is dropped.
Before AUTH, messages over 4 KiB close the connection on both sides. Only one pairing prompt exists at a time, and a new PAIR_REQ within 3 s of a prompt ending
is refused `busy`. Each attempt that got PAIR_KEY and ended before the prompt makes the next PAIR_REQ wait
3 s, then 6, 12, 24 ... up to 5 minutes (refused `busy` with that `retry_s`); the count is forgotten after
10 minutes without one. A real laptop reveals at once, so only a cable pulled mid-pairing costs it 3 s.
Against a go-between this leaves about 7 tries in the 3 minutes a laptop shows its code: odds about 1 in
140 000 with 6 digits. The phone saves the limit, so relaunching (or crashing) the app does not reset it. An unanswered prompt gives up after 3 minutes. The laptop's
notification with the code stays on screen until pairing ends (paired, cancelled or timed out) and is then
closed, so a stale code never sits next to a new one. After Cancel (or no answer) pairing needs a new click;
the laptop asks once per plug-in, not again while the phone stays. The laptop keeps the same limit on
attempts that end before the phone's answer, so a fake phone cannot make it run attempt after attempt.

### Failure handling

REFUSED is not authenticated, so the laptop never deletes a key because of one, and always tries AUTH first.
After `unknown` or `bad-mac` the phone keeps the connection open and the laptop pairs on it, which needs the
user's click on the laptop and tap on the phone. Only a successful pairing
replaces a key.

### Versions

proto goes from 1 to 2. A proto 1 laptop refuses HELLO `proto: 2` and closes without a word; the phone
notices two such closes within 10 s and shows "Update Iceperch on the computer". Anyone can fake that
signal (or a REFUSED `proto`), so the message goes 15 s after the last one. A proto 2 laptop refuses
a proto 1 phone with "update the app" in `iceperch status`.

## Threats and what happens

| Attacker | Can | Cannot |
|---|---|---|
| Another app on the phone, Iceperch open | Connect to 7341 and receive HELLO (`proto, app`, a random pairing id, a nonce). Send PAIR_REQ and get a prompt on screen (at most one per ~3 s, and fewer once it abandons attempts; each needing a tap). Take places in the handshake (4 at once, 3 s each), and make the phone's pairing wait by abandoning attempts (denial of service; a paired laptop's AUTH is not slowed). | Get FORMAT, video or audio. Pair without the user tapping Pair. Make its prompt show the code the real laptop shows, except by 1-in-a-million luck. |
| Another app on the phone, Iceperch closed, listening on 7341 ("fake phone") | Take the laptop's connection and receive its AUTH (useless: it binds the attacker's own nonce) or PAIR_REQ. Show its own fake prompt, if it is the foreground app. | Pass the laptop's check of AUTH_OK without the key, so the laptop takes no video from it. Relay a pairing between the laptop and the real app without the codes differing. |
| Another local user on the laptop | Reach the phone through usbmuxd. | Read the owner's key (0600). Pair without a tap on the phone. |
| Someone who reads the owner's `pairing.json` | Authenticate as that laptop, and receive video whenever the phone is plugged into their machine with the app open. | Anything once the user taps Forget on the phone. |
| A relay between the laptop and the app (another app on the phone), or an observer of the cable | See that a connection exists, message sizes and timing (headers stay readable). | Read or change anything after AUTH: FORMAT, CLIENT, video. Learn the key from pairing. |

## Known limits (please check these)

1. **The laptop's click is only as strong as the user's session.** The laptop pairs only after a click on
   Pair in its notification or `iceperch pair` (review finding 4). Someone logged in as the user can do
   either and pair their own phone, but they could run any program in the user's session anyway.
2. **A hostile foreground app with a fake prompt.** If the user opens a hostile app that listens on 7341
   while Iceperch is closed, it can pair with the laptop by showing its own matching code. The laptop then
   takes video from that app. The user has to start pairing in the wrong app, and the laptop's
   notification names only the code, not the app. Is that acceptable for 1.1?
3. **Denial of service by an app on the phone**: flooding the handshake (it can close the real laptop's
   connection by opening new ones fast enough; the laptop retries), asking to pair over and over (one
   prompt per ~3 s), or abandoning attempts so the phone makes the next pairing wait (up to 5 minutes; a
   paired laptop is not affected, AUTH has no such limit). The user can see the prompts, but cannot stop
   them except by deleting the app.
4. **Sizes and timing are visible.** Headers are not encrypted, so a relay sees message types and sizes
   (when a keyframe goes, roughly how much motion). Content is not visible.
5. **Pairing ids are stable per install.** An app on the phone can read the phone's pairing id from HELLO.
   It is random and used by nothing else, but it is a stable identifier while Iceperch stays installed.
6. **6-digit code, limited attempts.** 1 in a million per attempt, and about 7 attempts while a laptop
   shows its code. It was 4 digits until our own review found the abandoned-attempt problem above; 6 is
   what Bluetooth uses and, shown as "482 193", still easy to compare.
7. **Name spoofing.** The hostname in the prompt is whatever the requester claims. The code is the
   defence; the prompt says to compare it.

## Questions for the reviewer

- Is commit-then-reveal with a 6-digit SAS and the attempt limit enough here, or should the laptop also confirm (e.g. typing
  the phone's code), which would close limit 1 at the cost of a step?
- Is HKDF with the transcript hash as salt (and labels as info) a sound way to derive the code and the key
  from one X25519 result?
- Anything missing from the transcript?
- For M6 (Wi-Fi): we expect to derive per-connection traffic keys from `key` and both AUTH nonces and use
  an AEAD (or TLS 1.3 with an external PSK). Any preference?

## Where it is

- Wire format: PROTOCOL.md "Pairing and authentication".
- Laptop: `linux/iceperch/pairing.py` (crypto, `LaptopAuth` handshake, `KeyStore`), used by `receiver.py`.
- Phone: `ios/IceperchKit/Sources/IceperchProtocol/Pairing.swift` (crypto, `PhoneHandshake`),
  `ios/Iceperch/StreamServer.swift` (I/O, prompt and timers), `ios/Iceperch/PairingStore.swift` (Keychain).
- Test vectors shared by both sides: `linux/tests/test_pairing.py` and
  `ios/IceperchKit/Tests/IceperchProtocolTests/PairingTests.swift` (same fixed keys and nonces; both must
  produce the same commitment, transcript, code, key and MACs).
- End to end: `linux/tests/test_pairing_service.py` (fakephone), `ios/tools/phoneprobe --no-key`,
  `--wrong-key`, `--forget` against the real phone.

## Review log

**2026-12-11, our own review:** a go-between could grind the code by abandoning attempts after PAIR_KEY,
unseen and unlimited. Fixed: the attempt limit and 6 digits ("Pairing" and "Rate limits" above).

**2026-12-11, independent review (a fresh reviewer given only this file, PROTOCOL.md and the code):**

| # | Finding | Status |
|---|---|---|
| 1 | High. A relay between the laptop and the real app (see "Pairing") passes AUTH through and then reads and injects the stream in clear: "no encryption on USB" contradicts goals 1 and 3. | Fixed: everything after AUTH is sealed with ChaCha20-Poly1305, a key per direction and per connection from HKDF over the pairing key and both nonces (PROTOCOL.md "Encryption"); any failure closes the connection. |
| 2 | High. An id of 32 "characters" made of digits with combining marks passed the check (Swift counted Characters), and `enc` then trapped on its 64 KiB precondition: any peer could crash the app, which also reset the attempt limit. | Fixed: ids and hex checked on UTF-8 bytes (lowercase only, exact length); the limit is saved. |
| 3 | Medium. One slot: a peer reconnecting at once kept the laptop out indefinitely; a prompting peer held it 180 s; unauthenticated signals made "Update…" messages stick. | Fixed: 4 places in the handshake, first AUTH wins; messages expire after 15 s. |
| 4 | Medium. No limit on the laptop: a fake phone could make it pair over and over, each with a new code. | Fixed: the laptop pairs only after the user clicks Pair in its notification (or runs `iceperch pair`), within 5 minutes and until the phone's answer, with the same attempt limit. Notifications switched off: `iceperch status` and the phone ("Confirm on the computer") point to `iceperch pair`. |
| 5 | Medium-low. An unauthenticated REFUSED `bad-mac` made the laptop stop using a working key. | Fixed: the laptop always tries AUTH first and keeps its key; after `unknown`/`bad-mac` the phone keeps the connection open and the laptop pairs on it, only once the user has clicked. |
| 6 | Low. A prompt could replace a known laptop's key without saying so (ids are not secret). | Fixed: the prompt says "Pair with … again? It replaces the pairing you have now." |
| 7 | Low. No AUTH deadline after PAIR_OK. | Fixed: 3 s. |
| 8 | Low. A tap applied to whatever prompt was current. | Fixed: a tap counts only for the prompt it was made on. |
| 9 | Low. Parsing: trailing newline in ids, spaces and capitals in hex, non-finite `retry_s`, 16 MiB messages before AUTH. | Fixed: strict ids and hex, finite `retry_s` (0–300 s), 4 KiB before AUTH. |
| 10 | Note. Stale text (4-digit odds, "3 s" slot), the key directory's mode is not tightened if it already exists, HELLO's `app` tells an app the installed version, no tests of the app's server itself. | Text fixed; directory mode tightened; `app` kept (low value, useful for "update" messages); the app's server is covered by phoneprobe on the real phone. |

Its answers to the questions: 6 digits with the limit is adequate once 2 and 4 are fixed (it suggested
the laptop click); HKDF with T as salt is sound; nothing missing from the transcript; for encryption,
a small AEAD layer rather than TLS-PSK (poor external-PSK support in Python's `ssl`).

