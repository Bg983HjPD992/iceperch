"""Pairing and AUTH (PROTOCOL.md proto 2, V2-PLAN M4): the crypto, the laptop's key store and the laptop's
handshake against a small in-process phone. No GStreamer: these also run on the Mac
(`python3 -m unittest tests.test_pairing` from linux/, with the `cryptography` package).

The fixed vectors at the top are also checked by ios/IceperchKit's PairingTests.swift, so both sides compute
the same commitment, code, key and MACs.
"""

from __future__ import annotations

import json
import os
import socket
import stat
import tempfile
import threading
import unittest

from iceperch import pairing as PA
from iceperch import protocol as P

# -- fixed vectors (shared with PairingTests.swift) ----------------------------------
LAPTOP_PRIV = bytes(range(1, 33))
PHONE_PRIV = bytes(range(101, 133))
PHONE_ID = "00112233445566778899aabbccddeeff"
LAPTOP_ID = "ffeeddccbbaa99887766554433221100"
NAME = "latitude"
PHONE_NONCE = bytes([0xA5] * 32)
LAPTOP_NONCE = bytes([0x5A] * 32)
AUTH_NONCE = bytes([0x3C] * 32)

VECTORS = {
    "laptop_pub": "07a37cbc142093c8b755dc1b10e86cb426374ad16aa853ed0bdfc0b2b86d1c7c",
    "phone_pub": "5714769d116bf76436ae74bc793d2c30ad1903c59ac5273805c7e2698b410c36",
    "shared": "c9ea6a3f79a000b60b076d4afc990b272f3f0b5aaa3f0b8713c209273e363863",
    "commit": "cc1bf1c8c342414d9d662ed9fe1fbdf3b9f8382ca5ad0b4b4c97d24403ee2fe8",
    "transcript": "39f55a65dfdf5b1597ccd7bf561efaa7474df917c491af52e46cbc56ff25cd8c",
    "code": "746061",
    "key": "f77eebce55aaeead751e34914ea82b534fd81fd065586b8bdafb9ad6b5eb6aa3",
    "pair_ok_mac": "7f8d980037d1f5bd2e8f0871fff78c17d0477950acb33792ed4346cc992b790c",
    "auth_laptop": "2d20610ad8f8b9b505a080d11df9f43b811bb78f71c18f498ef9d139240192ef",
    "auth_phone": "998775febd17316251e3dda34b35dce59124cf9810acb165c7bf82b034482b1e",
    "traffic_phone": "e083a964b8260feddf0f3bc69085f897d17d10d20a9791949b8aa94c4e3d939b",
    "traffic_laptop": "b9b36377f4993e79eaf3fb3f74e716822f584f56f4bf11b69d13e2a0a5f99a42",
    "sealed_0": "50432000000000184024f24f4f3e4a747a44193fe64ad655c5663a1553636c39",
    "sealed_1": "5043210000000018bca5ceda83b2a0f7917e9392d3717c1a39a1dce8ce64fb6a",
}


def compute_vectors() -> dict:
    laptop_pub = PA.public_from_private(LAPTOP_PRIV)
    phone_pub = PA.public_from_private(PHONE_PRIV)
    shared = PA.x25519(LAPTOP_PRIV, phone_pub)
    t = PA.transcript(phone_id=PHONE_ID, laptop_id=LAPTOP_ID, name=NAME, phone_nonce=PHONE_NONCE,
                      laptop_nonce=LAPTOP_NONCE, laptop_pub=laptop_pub, phone_pub=phone_pub)
    key = PA.pair_key(shared, t)
    ids = dict(phone_id=PHONE_ID, laptop_id=LAPTOP_ID, phone_nonce=PHONE_NONCE, laptop_nonce=AUTH_NONCE)
    from_phone, to_phone = PA.traffic_keys(key, **ids)
    sealer = PA.Sealer(from_phone)  # what the phone sends: a PING at counter 0, then a PONG at counter 1
    return {
        "laptop_pub": laptop_pub.hex(),
        "phone_pub": phone_pub.hex(),
        "shared": shared.hex(),
        "commit": PA.commitment(laptop_pub, LAPTOP_NONCE).hex(),
        "transcript": t.hex(),
        "code": PA.pair_code(shared, t),
        "key": key.hex(),
        "pair_ok_mac": PA.pair_ok_mac(key, t).hex(),
        "auth_laptop": PA.auth_mac(key, "laptop", **ids).hex(),
        "auth_phone": PA.auth_mac(key, "phone", **ids).hex(),
        "traffic_phone": from_phone.hex(),
        "traffic_laptop": to_phone.hex(),
        "sealed_0": sealer.seal(P.pack(P.MsgType.PING, (1).to_bytes(8, "big"))).hex(),
        "sealed_1": sealer.seal(P.pack(P.MsgType.PONG, (2).to_bytes(8, "big"))).hex(),
    }


class StrictParsing(unittest.TestCase):
    def test_ids_and_hex(self):
        good = "0f" * 16
        self.assertEqual(PA.check_id(good), good)
        for bad in (good + "\n", good.upper(), " " + good[1:], "0\u0301" * 32):
            with self.assertRaises(PA.PairingError, msg=repr(bad)):
                PA.check_id(bad)
            with self.assertRaises(PA.PairingError, msg=repr(bad)):
                PA.from_hex(bad, 16, "x")
        self.assertEqual(PA.from_hex(good, 16, "x"), bytes([15]) * 16)

    def test_retry_s_must_be_finite(self):
        for raw, want in (("NaN", None), ("Infinity", None), ("-5", 0.0), ("1e9", 300.0), ("true", None), ("3", 3.0)):
            msg = P.Message(P.MsgType.REFUSED, 0, ('{"reason": "busy", "retry_s": %s}' % raw).encode())
            with self.assertRaises(PA.Refused) as cm:
                PA._json(msg)
            self.assertEqual(cm.exception.retry_s, want, raw)

    def test_reader_cap(self):
        r = P.MessageReader(P.MAX_PAYLOAD_BEFORE_AUTH)
        r.feed(P.pack(P.MsgType.HELLO, b"x" * 5000))
        with self.assertRaises(P.ProtocolError):
            list(r)


class Limiter(unittest.TestCase):
    """Same cases as the Swift PairingLimiter tests."""

    def test_doubles_up_to_five_minutes_and_forgets(self):
        lim, t, waits = PA.PairingLimiter(), 1000.0, []
        self.assertEqual(lim.wait(t), 0)
        for _ in range(9):
            lim.aborted(t)
            waits.append(lim.wait(t))
            t += waits[-1]
            self.assertEqual(lim.wait(t), 0)
        self.assertEqual(waits, [3, 6, 12, 24, 48, 96, 192, 300, 300])
        lim.aborted(t + 601)
        self.assertEqual(lim.wait(t + 601), 3)

    def test_gap_after_prompt_never_shortens_a_wait(self):
        lim = PA.PairingLimiter()
        lim.prompt_ended(0.0)
        self.assertEqual(lim.wait(0.0), 3)
        self.assertEqual(lim.wait(3.0), 0)
        lim.aborted(0.0)
        lim.aborted(0.0)
        lim.prompt_ended(0.0)
        self.assertEqual(lim.wait(0.0), 6)

    def test_spaced(self):
        self.assertEqual(PA.spaced("746061"), "746 061")


class Crypto(unittest.TestCase):
    def test_both_sides_agree(self):
        v = compute_vectors()
        self.assertEqual(PA.x25519(PHONE_PRIV, bytes.fromhex(v["laptop_pub"])).hex(), v["shared"])
        self.assertRegex(v["code"], r"^\d{6}$")

    def test_vectors_match_swift(self):
        """Fill VECTORS from compute_vectors() whenever the handshake changes, and copy them into
        PairingTests.swift: both must stay identical."""
        v = compute_vectors()
        for name, want in VECTORS.items():
            if want:
                self.assertEqual(v[name], want, name)

    def test_hkdf_rfc5869_case_1(self):
        okm = PA.hkdf_sha256(bytes.fromhex("0b" * 22), bytes.fromhex("000102030405060708090a0b0c"),
                             bytes.fromhex("f0f1f2f3f4f5f6f7f8f9"), 42)
        self.assertEqual(okm.hex(), "3cb25f25faacd57a90434f64d0362f2a2d2d0a90cf1a5a4c5db02d56ecc4c5bf"
                                    "34007208d5b887185865")

    def test_sealed_vectors_open(self):
        """The laptop opens what the Swift sealer produced (PairingTests checks the same bytes)."""
        r = P.MessageReader(P.MAX_PAYLOAD)
        r.opener = PA.Opener(bytes.fromhex(VECTORS["traffic_phone"]))
        r.feed(bytes.fromhex(VECTORS["sealed_0"] + VECTORS["sealed_1"]))
        got = [(m.type, m.payload) for m in r]
        self.assertEqual(got, [(P.MsgType.PING, (1).to_bytes(8, "big")), (P.MsgType.PONG, (2).to_bytes(8, "big"))])
        r = P.MessageReader(P.MAX_PAYLOAD)
        r.opener = PA.Opener(bytes.fromhex(VECTORS["traffic_phone"]))
        r.feed(bytes.fromhex(VECTORS["sealed_1"]))  # dropped the first one
        with self.assertRaises(P.ProtocolError):
            list(r)

    def test_auth_macs_differ_by_role(self):
        v = compute_vectors()
        self.assertNotEqual(v["auth_laptop"], v["auth_phone"])

    def test_go_between_gets_other_codes(self):
        """A relay that runs its own exchange with each side cannot make the two codes match (except by
        1-in-a-million luck): the laptop committed to its public value before the relay saw the phone's."""
        mismatches = 0
        for _ in range(20):
            laptop = PA.LaptopPairing(laptop_id=LAPTOP_ID, name=NAME, phone_id=PHONE_ID, phone_nonce=PHONE_NONCE)
            laptop_req = laptop.request()
            # The relay pairs with the phone as a fake laptop, and with the laptop as a fake phone.
            fake_laptop = PA.LaptopPairing(laptop_id=LAPTOP_ID, name=NAME, phone_id=PHONE_ID,
                                           phone_nonce=PHONE_NONCE)
            phone = PA.PhonePairing(phone_id=PHONE_ID, phone_nonce=PHONE_NONCE, request=fake_laptop.request())
            phone_code = phone.reveal(fake_laptop.reveal(phone.key_message()))
            fake_phone = PA.PhonePairing(phone_id=PHONE_ID, phone_nonce=PHONE_NONCE, request=laptop_req)
            laptop.reveal(fake_phone.key_message())
            mismatches += laptop.code != phone_code
        self.assertGreaterEqual(mismatches, 19)

    def test_reveal_must_match_commitment(self):
        laptop = PA.LaptopPairing(laptop_id=LAPTOP_ID, name=NAME, phone_id=PHONE_ID, phone_nonce=PHONE_NONCE)
        phone = PA.PhonePairing(phone_id=PHONE_ID, phone_nonce=PHONE_NONCE, request=laptop.request())
        other = PA.LaptopPairing(laptop_id=LAPTOP_ID, name=NAME, phone_id=PHONE_ID, phone_nonce=PHONE_NONCE)
        with self.assertRaises(PA.PairingError):
            phone.reveal(other.reveal(phone.key_message()))

    def test_name_is_cleaned_for_display_but_bound_as_sent(self):
        self.assertEqual(PA.clean_name("lap\x00top\n‮ evil"), "laptop evil")
        self.assertEqual(len(PA.clean_name("x" * 300)), PA.NAME_MAX)
        laptop = PA.LaptopPairing(laptop_id=LAPTOP_ID, name="a\tb", phone_id=PHONE_ID, phone_nonce=PHONE_NONCE)
        phone = PA.PhonePairing(phone_id=PHONE_ID, phone_nonce=PHONE_NONCE, request=laptop.request())
        code = phone.reveal(laptop.reveal(phone.key_message()))
        self.assertEqual(code, laptop.code)
        self.assertEqual(phone.name, "ab")


class KeyStoreFiles(unittest.TestCase):
    def test_existing_directory_is_tightened(self):
        with tempfile.TemporaryDirectory() as d:
            directory = os.path.join(d, "iceperch")
            os.makedirs(directory, mode=0o755)
            os.chmod(directory, 0o755)
            PA.KeyStore(directory).add(PHONE_ID, b"k" * 32)
            self.assertEqual(stat.S_IMODE(os.stat(directory).st_mode), 0o700)

    def test_private_files_and_round_trip(self):
        with tempfile.TemporaryDirectory() as d:
            directory = os.path.join(d, "iceperch")
            store = PA.KeyStore(directory)
            store.add(PHONE_ID, b"k" * 32)
            self.assertEqual(stat.S_IMODE(os.stat(directory).st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(os.stat(store.path).st_mode), 0o600)
            again = PA.KeyStore(directory)
            self.assertEqual(again.key_for(PHONE_ID), b"k" * 32)
            self.assertEqual(again.laptop_id, store.laptop_id)
            self.assertNotIn("key", json.dumps(again.phones()))
            again.forget(PHONE_ID)
            self.assertIsNone(PA.KeyStore(directory).key_for(PHONE_ID))

    def test_corrupt_file_starts_over(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, PA.KeyStore.FILE), "w") as f:
                f.write("{not json")
            store = PA.KeyStore(d)
            self.assertIsNone(store.key_for(PHONE_ID))
            self.assertTrue(os.path.exists(os.path.join(d, PA.KeyStore.FILE + ".bad")))


class MiniPhone(threading.Thread):
    """Just enough of the phone's handshake (as fakephone and the app do it) to drive LaptopAuth."""

    def __init__(self, sock, *, keys: dict, answer: str = "accept", phone_id: str = PHONE_ID,
                 hello: dict | None = None, bad_auth: bool = False) -> None:
        super().__init__(daemon=True)
        self.sock, self.keys, self.answer, self.phone_id = sock, keys, answer, phone_id
        self.hello, self.bad_auth = hello, bad_auth
        self.nonce = PA.new_nonce()
        self.events: list[str] = []
        self.error: Exception | None = None

    def send(self, t, obj) -> None:
        self.sock.sendall(P.pack_json(t, obj))

    def run(self) -> None:
        try:
            self._run()
        except Exception as e:  # noqa: BLE001
            self.error = e
        finally:
            self.sock.close()

    def _run(self) -> None:
        self.send(P.MsgType.HELLO, self.hello or {"proto": 2, "app": "test", "id": self.phone_id,
                                                  "nonce": self.nonce.hex()})
        reader = P.MessageReader()
        pairing = None
        failed = False
        while True:
            data = self.sock.recv(65536)
            if not data:
                return
            reader.feed(data)
            for msg in reader:
                if msg.type in (P.MsgType.PING, P.MsgType.PONG):
                    continue
                body = P.parse_json(msg.payload)
                self.events.append(P.MsgType(msg.type).name)
                if msg.type == P.MsgType.PAIR_REQ:
                    pairing = PA.PhonePairing(phone_id=self.phone_id, phone_nonce=self.nonce, request=body)
                    self.send(P.MsgType.PAIR_KEY, pairing.key_message())
                elif msg.type == P.MsgType.PAIR_REVEAL:
                    self.code = pairing.reveal(body)
                    if self.answer != "accept":
                        self.send(P.MsgType.REFUSED, {"reason": self.answer})
                        return
                    self.keys[pairing.laptop_id] = pairing.key
                    self.send(P.MsgType.PAIR_OK, pairing.ok_message())
                elif msg.type == P.MsgType.AUTH:
                    # As the app: the first failed AUTH keeps the connection for pairing; a second closes it.
                    key = self.keys.get(body["id"])
                    ids = dict(phone_id=self.phone_id, laptop_id=body["id"], phone_nonce=self.nonce,
                               laptop_nonce=bytes.fromhex(body["nonce"]))
                    reason = ("unknown" if key is None else
                              None if PA.macs_equal(bytes.fromhex(body["mac"]), PA.auth_mac(key, "laptop", **ids))
                              else "bad-mac")
                    if reason:
                        self.send(P.MsgType.REFUSED, {"reason": reason})
                        if failed or pairing is not None:
                            return
                        failed = True
                        continue
                    mac = bytes(32) if self.bad_auth else PA.auth_mac(key, "phone", **ids)
                    self.send(P.MsgType.AUTH_OK, {"mac": mac.hex()})
                    to_laptop, _ = PA.traffic_keys(key, **ids)
                    self.sock.sendall(PA.Sealer(to_laptop).seal(P.pack_json(
                        P.MsgType.FORMAT, {"proto": 2, "device": "iPhone15,2", "camera": "rear"})))
                    return


class Handshake(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.auth = PA.LaptopAuth(PA.KeyStore(self.tmp.name), name=NAME)
        self.auth.allow_pairing()  # the user clicked Pair
        self.phone_keys: dict = {}

    def connect(self, **phone_kw):
        laptop_sock, phone_sock = socket.socketpair()
        self.addCleanup(laptop_sock.close)
        phone = MiniPhone(phone_sock, keys=self.phone_keys, **phone_kw)
        phone.start()
        codes = []
        try:
            result = self.auth.handshake(laptop_sock, P.MessageReader(), on_code=codes.append)
        finally:
            laptop_sock.close()  # as the receiver does after any handshake failure
            phone.join(5)
        return result, phone, codes

    def test_pairs_then_authenticates(self):
        (phone_id, fmt), phone, codes = self.connect()
        self.assertEqual(phone_id, PHONE_ID)
        self.assertEqual(fmt["device"], "iPhone15,2")
        self.assertEqual(phone.events, ["PAIR_REQ", "PAIR_REVEAL", "AUTH"])
        self.assertEqual(codes, [phone.code, None])  # shown while waiting, cleared after
        self.assertIsNotNone(self.auth.store.key_for(PHONE_ID))
        self.assertEqual(self.auth.store.phones()[PHONE_ID].get("device"), "iPhone15,2")
        # Next connection: straight to AUTH, no prompt.
        _, phone, codes = self.connect()
        self.assertEqual(phone.events, ["AUTH"])
        self.assertEqual(codes, [])

    def test_wrong_key_is_refused_then_pairs_on_the_same_connection(self):
        self.auth.store.add(PHONE_ID, b"w" * 32)
        self.phone_keys[self.auth.store.laptop_id] = b"r" * 32
        _, phone, _ = self.connect()
        self.assertEqual(phone.events, ["AUTH", "PAIR_REQ", "PAIR_REVEAL", "AUTH"])
        self.assertEqual(self.auth.store.key_for(PHONE_ID), self.phone_keys[self.auth.store.laptop_id])

    def test_forgotten_on_the_phone_pairs_again_after_a_click(self):
        self.connect()  # paired: that closed the window
        self.phone_keys.clear()  # Forget on the phone
        with self.assertRaises(PA.NeedsPairing):
            self.connect()
        self.auth.allow_pairing()
        _, phone, _ = self.connect()
        self.assertEqual(phone.events, ["AUTH", "PAIR_REQ", "PAIR_REVEAL", "AUTH"])

    def test_no_pairing_without_the_click(self):
        self.auth.close_window()
        with self.assertRaises(PA.NeedsPairing) as cm:
            self.connect()
        self.assertEqual(cm.exception.phone_id, PHONE_ID)
        self.assertEqual(cm.exception.args[0], PA.NEEDS_PAIRING)

    def test_impostor_phone_is_not_used(self):
        self.connect()
        with self.assertRaises(PA.PairingError):
            self.connect(bad_auth=True)

    def test_declined_needs_a_new_click(self):
        with self.assertRaises(PA.Refused) as cm:
            self.connect(answer="declined")
        self.assertEqual(cm.exception.reason, "declined")
        with self.assertRaises(PA.NeedsPairing):
            self.connect()
        self.assertIsNone(self.auth.store.key_for(PHONE_ID))

    def test_proto_1_phone_is_told_to_update(self):
        with self.assertRaises(PA.NeedsUpdate) as cm:
            self.connect(hello={"proto": 1, "device": "iPhone15,2", "width": 1920})
        self.assertEqual(cm.exception.which, "phone")

    def test_newer_phone_means_update_the_laptop(self):
        with self.assertRaises(PA.NeedsUpdate) as cm:
            self.connect(hello={"proto": 3})
        self.assertEqual(cm.exception.which, "laptop")


if __name__ == "__main__":
    print(json.dumps(compute_vectors(), indent=1))
