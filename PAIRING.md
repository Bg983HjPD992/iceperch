# Pairing and the authenticated connection: design for review

Status: built 2026-12-11 for the 1.1 beta (V2-PLAN.md M4). To be reviewed before 1.1 goes out, and again
with Wi-Fi's encryption (M6). The wire format is in PROTOCOL.md "Pairing and authentication"; this file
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

Not goals for USB: confidentiality of the stream after authentication. The bytes travel over the cable
and into one app's socket; other apps on the phone cannot read another app's loopback connection without
breaking out of their sandbox, which this design does not try to survive. (Wi-Fi, in 2.0, adds encryption.)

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
pairing is an authenticated key exchange instead, with a short code the user compares:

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

The phone serves one laptop at a time. An unauthenticated peer must pass AUTH or reach the prompt (a
valid PAIR_REVEAL) within 3 s or it is dropped, so it can neither hold the slot nor sit between PAIR_KEY
and the reveal. Only one pairing prompt exists at a time, and a new PAIR_REQ within 3 s of a prompt ending
is refused `busy`. Each attempt that got PAIR_KEY and ended before the prompt makes the next PAIR_REQ wait
3 s, then 6, 12, 24 ... up to 5 minutes (refused `busy` with that `retry_s`); the count is forgotten after
10 minutes without one. A real laptop reveals at once, so only a cable pulled mid-pairing costs it 3 s.
Against a go-between this leaves about 7 tries in the 3 minutes a laptop shows its code: odds about 1 in
140 000 with 6 digits. An unanswered prompt gives up after 3 minutes. The laptop's
notification with the code stays on screen until pairing ends (paired, cancelled or timed out) and is then
closed, so a stale code never sits next to a new one. The laptop waits 30 s before asking a phone again
after Cancel.

### Failure handling

REFUSED is not authenticated, so the laptop never deletes a key because of one. `unknown` or `bad-mac`
only switch that phone's next connection to pairing, which needs the user's tap. Only a successful pairing
replaces a key.

### Versions

proto goes from 1 to 2. A proto 1 laptop refuses HELLO `proto: 2` and closes without a word; the phone
notices two such closes within 10 s and shows "Update Iceperch on the computer". A proto 2 laptop refuses
a proto 1 phone with "update the app" in `iceperch status`.

## Threats and what happens

| Attacker | Can | Cannot |
|---|---|---|
| Another app on the phone, Iceperch open | Connect to 7341 and receive HELLO (`proto, app`, a random pairing id, a nonce). Send PAIR_REQ and get a prompt on screen (at most one per ~3 s, and fewer once it abandons attempts; each needing a tap). Hold the client slot for up to 3 s at a time (denial of service). | Get FORMAT, video or audio. Pair without the user tapping Pair. Make its prompt show the code the real laptop shows, except by 1-in-10 000 luck. |
| Another app on the phone, Iceperch closed, listening on 7341 ("fake phone") | Take the laptop's connection and receive its AUTH (useless: it binds the attacker's own nonce) or PAIR_REQ. Show its own fake prompt, if it is the foreground app. | Pass the laptop's check of AUTH_OK without the key, so the laptop takes no video from it. Relay a pairing between the laptop and the real app without the codes differing. |
| Another local user on the laptop | Reach the phone through usbmuxd. | Read the owner's key (0600). Pair without a tap on the phone. |
| Someone who reads the owner's `pairing.json` | Authenticate as that laptop, and receive video whenever the phone is plugged into their machine with the app open. | Anything once the user taps Forget on the phone. |
| A passive observer of USB traffic (physical access to the cable) | See the stream after AUTH (not encrypted on USB). | Learn the key from pairing. |

## Known limits (please check these)

1. **The laptop side pairs without a local tap.** The phone's tap, with the code shown on the laptop, is
   the only confirmation. Someone at the laptop (logged in, with the phone of their choice) can pair
   their own phone and put its picture into the user's camera. We consider that out of scope: they
   could run any program in the user's session anyway.
2. **A hostile foreground app with a fake prompt.** If the user opens a hostile app that listens on 7341
   while Iceperch is closed, it can pair with the laptop by showing its own matching code. The laptop then
   takes video from that app. The user has to start pairing in the wrong app, and the laptop's
   notification names only the code, not the app. Is that acceptable for 1.1?
3. **Denial of service by an app on the phone**, by holding the single slot (3 s at a time), by asking
   to pair over and over (one prompt per ~3 s), or by abandoning attempts on purpose so the phone makes
   the next pairing wait (up to 5 minutes; a paired laptop is not affected, AUTH has no such limit). The
   user can see the prompts, but cannot stop them except by deleting the app.
4. **No encryption on USB.** Deliberate (see "Not goals"). Wi-Fi in M6 adds it, keyed from this pairing.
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
