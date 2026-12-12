"""Pairing end to end (V2-PLAN M4): fakephone → receiver → output pipeline.

- A new phone pairs (fakephone taps Pair) and is live within 3 s; next time it goes straight to AUTH.
- A wrong key is refused by the phone and the laptop pairs again; a phone that can't prove the key gives no video.
- Cancel on the phone: no video, `iceperch status` says so, the laptop doesn't ask again at once.
- A proto 1 phone: "update the app" in the status, no video.
- An unpaired peer gets HELLO with nothing about the phone, no video, and is dropped.
- Everything after AUTH_OK is sealed: a relay sees no FORMAT, CLIENT or video, and a changed byte ends the
  connection.
"""

from __future__ import annotations

import json
import os
import socket
import stat
import tempfile
import threading
import time

from iceperch import notify as NT
from iceperch import pairing as PA
from iceperch import protocol as P
from iceperch.receiver import Receiver

from .test_switching import SwitchingBase


class PairingBase(SwitchingBase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.keys_dir = os.path.join(self.tmp.name, "laptop")
        self.phone_state = os.path.join(self.tmp.name, "phone.json")

    def phone(self, *args: str):
        # Phones here start unpaired with this test's laptop (keys_dir), unless the test gives --state.
        return super().phone(*args, "--unpaired")

    def connect_receiver(self, allow: bool = True) -> None:
        """allow: the user has clicked Pair (the window is open), as most of these tests need."""
        self.auth = PA.LaptopAuth(PA.KeyStore(self.keys_dir), name="test-laptop")
        if allow:
            self.auth.allow_pairing()
        self.receiver = Receiver(f"tcp://127.0.0.1:{self.port}", self.out, auth=self.auth)
        self.receiver.start()

    def wait_stats(self, pred, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if pred(self.receiver.stats):
                return True
            time.sleep(0.05)
        return False


class PairsAndStreams(PairingBase):
    def test_new_phone_pairs_then_authenticates_next_time(self):
        self.connect_receiver()
        self.settle_placeholder()
        p = self.phone("--state", self.phone_state)
        self.assertIsNotNone(self.rec.wait_live(3.0, after=p.ready_at), self.dump_phone_logs())
        self.assertIn("paired with 'test-laptop'", p.log_text())
        path = os.path.join(self.keys_dir, PA.KeyStore.FILE)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.keys_dir).st_mode), 0o700)
        with open(self.phone_state) as f:
            phone_id = json.load(f)["id"]
        self.assertIsNotNone(PA.KeyStore(self.keys_dir).key_for(phone_id))

        # The phone goes away and comes back (same id and keys): AUTH only, no second prompt.
        p.kill()
        time.sleep(0.5)
        p2 = self.phone("--state", self.phone_state, "--pair", "decline")
        self.assertIsNotNone(self.rec.wait_live(3.0, after=p2.ready_at), self.dump_phone_logs())
        self.assertNotIn("PAIR prompt", p2.log_text())
        self.assertIn("AUTH from laptop", p2.log_text())
        self.assert_output_invariants()

    def test_pairing_code_is_shown_while_the_phone_asks(self):
        self.connect_receiver()
        self.settle_placeholder()
        p = self.phone("--pair-delay", "2")
        self.assertTrue(self.wait_stats(lambda s: s.state == "pairing" and s.pair_code, 3.0))
        code = self.receiver.stats.pair_code
        self.assertRegex(code, r"^\d{6}$")
        self.assertIn(f"code {PA.spaced(code)}", p.log_text())  # the phone's prompt shows the same code
        notes = NT.NotificationPolicy().update(0.0, state="pairing", pair_code=code)
        self.assertEqual([n.key for n in notes], ["pair"])
        self.assertIn(PA.spaced(code), notes[0].summary)
        self.assertIsNotNone(self.rec.wait_live(4.0, after=p.ready_at), self.dump_phone_logs())
        self.assertIsNone(self.receiver.stats.pair_code)


class PairsOnlyAfterTheClick(PairingBase):
    def test_no_pairing_until_allowed_then_at_once(self):
        self.connect_receiver(allow=False)
        self.settle_placeholder()
        p = self.phone()
        self.assertTrue(self.wait_stats(lambda s: s.wants_pairing, 3.0), self.receiver.stats.waiting_reason)
        self.assertEqual(self.receiver.stats.waiting_reason, PA.NEEDS_PAIRING)
        time.sleep(1.0)
        self.assertNotIn("PAIR prompt", p.log_text(), "paired without the user's click")
        notes = NT.NotificationPolicy().update(0.0, state="waiting", waiting_reason=PA.NEEDS_PAIRING,
                                               wants_pairing=True)
        self.assertEqual([n.key for n in notes], ["pair-ask"])
        t = time.monotonic()
        self.receiver.allow_pairing()  # the click
        self.assertIsNotNone(self.rec.wait_live(3.0, after=t), self.dump_phone_logs())
        self.assertIsNone(self.receiver.stats.wants_pairing)
        self.assertEqual(p.log_text().count("PAIR prompt"), 1)

    def test_the_window_closes_at_the_answer(self):
        self.connect_receiver()
        self.settle_placeholder()
        p = self.phone("--pair", "decline")
        self.assertTrue(self.wait_stats(lambda s: s.wants_pairing, 5.0), self.receiver.stats.waiting_reason)
        self.assertFalse(self.auth.pairing_allowed())
        self.assertEqual(p.log_text().count("PAIR prompt"), 1)

    def test_known_laptop_needs_no_click(self):
        self.connect_receiver()
        self.settle_placeholder()
        p = self.phone("--state", self.phone_state)
        self.assertIsNotNone(self.rec.wait_live(3.0, after=p.ready_at), self.dump_phone_logs())
        self.assertFalse(self.auth.pairing_allowed())  # closed at the phone's Pair
        p.kill()
        time.sleep(0.5)
        p2 = self.phone("--state", self.phone_state)
        self.assertIsNotNone(self.rec.wait_live(3.0, after=p2.ready_at), self.dump_phone_logs())


class Refusals(PairingBase):
    def test_wrong_key_is_refused_then_pairs_again(self):
        store = PA.KeyStore(self.keys_dir)
        phone_id = PA.new_id()
        store.add(phone_id, b"\x01" * 32)
        with open(self.phone_state, "w") as f:
            json.dump({"id": phone_id, "laptops": {store.laptop_id: {"key": ("02" * 32), "name": "x"}}}, f)
        self.connect_receiver()
        self.settle_placeholder()
        p = self.phone("--state", self.phone_state)
        self.assertIsNotNone(self.rec.wait_live(4.0, after=p.ready_at), self.dump_phone_logs())
        log = p.log_text()
        self.assertIn("REFUSED bad-mac", log)
        self.assertLess(log.index("REFUSED bad-mac"), log.index("paired with"))
        self.assertNotEqual(PA.KeyStore(self.keys_dir).key_for(phone_id), b"\x01" * 32)

    def test_phone_that_cannot_prove_the_key_gives_no_video(self):
        self.connect_receiver()
        self.settle_placeholder()
        p = self.phone("--state", self.phone_state)
        self.assertIsNotNone(self.rec.wait_live(3.0, after=p.ready_at))
        p.kill()
        time.sleep(2.5)  # hold, then placeholder
        t = time.monotonic()
        self.phone("--state", self.phone_state, "--bad-auth")
        self.assertIsNone(self.rec.wait_live(3.0, after=t), "video from a phone that failed AUTH")
        self.assertIn("could not prove", self.receiver.stats.last_error)

    def test_cancel_on_the_phone(self):
        self.connect_receiver()
        self.settle_placeholder()
        p = self.phone("--pair", "decline")
        self.assertTrue(self.wait_stats(lambda s: "cancelled" in s.waiting_reason, 3.0),
                        self.receiver.stats.waiting_reason)
        self.assertIsNone(self.rec.wait_live(2.0, after=p.ready_at))
        time.sleep(3.0)
        self.assertEqual(p.log_text().count("PAIR prompt"), 1, "asked again straight after Cancel")
        self.assertEqual(PA.KeyStore(self.keys_dir).phones(), {})

    def test_proto_1_phone_is_told_to_update(self):
        self.connect_receiver()
        self.settle_placeholder()
        p = self.phone("--proto1")
        self.assertTrue(self.wait_stats(lambda s: s.waiting_reason == PA.PHONE_TOO_OLD, 3.0),
                        self.receiver.stats.waiting_reason)
        self.assertIsNone(self.rec.wait_live(1.0, after=p.ready_at))
        self.assertEqual(self.receiver.stats.state, "waiting")


class UnpairedPeer(PairingBase):
    def test_gets_only_hello_and_is_dropped(self):
        self.phone()
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=0.2)
        reader = P.MessageReader()
        seen, start, closed_at = [], time.monotonic(), None
        while time.monotonic() - start < 6:
            try:
                data = sock.recv(65536)
            except socket.timeout:
                continue
            if not data:
                closed_at = time.monotonic() - start
                break
            reader.feed(data)
            seen += [(m.type, m.payload) for m in reader]
        sock.close()
        types = [t for t, _ in seen]
        self.assertEqual(types[0], P.MsgType.HELLO)
        self.assertEqual(set(P.parse_json(seen[0][1])), {"proto", "app", "id", "nonce"})
        self.assertTrue(set(types[1:]) <= {P.MsgType.PING}, types)
        self.assertIsNotNone(closed_at, "an unpaired, silent peer kept the slot")
        self.assertLess(closed_at, 4.0)


class GrindingGoBetween(PairingBase):
    """PAIRING.md "Rate limits": a go-between playing the laptop can compute the phone's code once it has
    PAIR_KEY and hang up before revealing if it is not the code it wants. Each such attempt must make the
    next one wait (3 s, 6 s, ...), and a peer may not sit between PAIR_KEY and the reveal."""

    def attempt(self, reveal: bool = False) -> tuple[str, dict]:
        """One try: HELLO, PAIR_REQ, then whatever came back (PAIR_KEY or REFUSED); hang up unless reveal."""
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=2)
        reader = P.MessageReader()
        try:
            def next_msg():
                while True:
                    for m in reader:
                        if m.type != P.MsgType.PING:
                            return m
                    data = sock.recv(65536)
                    if not data:
                        return None
                    reader.feed(data)
            hello = P.parse_json(next_msg().payload)
            pairing = PA.LaptopPairing(laptop_id=PA.new_id(), name="grinder", phone_id=hello["id"],
                                       phone_nonce=bytes.fromhex(hello["nonce"]))
            sock.sendall(P.pack_json(P.MsgType.PAIR_REQ, pairing.request()))
            m = next_msg()
            if m.type == P.MsgType.REFUSED:
                return "refused", P.parse_json(m.payload)
            self.assertEqual(m.type, P.MsgType.PAIR_KEY)
            if reveal:
                sock.sendall(P.pack_json(P.MsgType.PAIR_REVEAL, pairing.reveal(P.parse_json(m.payload))))
            return "key", {}
        finally:
            sock.close()

    def test_aborted_attempts_make_the_next_wait_longer(self):
        p = self.phone("--pair", "ignore")
        self.assertEqual(self.attempt()[0], "key")  # first try gets the phone's key, then hangs up
        time.sleep(0.3)
        kind, body = self.attempt()
        self.assertEqual((kind, body.get("reason"), body.get("retry_s")), ("refused", "busy", 3.0))
        time.sleep(3.2)
        self.assertEqual(self.attempt()[0], "key")  # allowed again, and aborted again
        time.sleep(0.3)
        kind, body = self.attempt()
        self.assertEqual(body.get("reason"), "busy")
        self.assertGreaterEqual(body.get("retry_s"), 5.0)  # 6 s now, not 3
        self.assertIn("next one in 6 s", p.log_text())

    def test_peer_may_not_sit_between_key_and_reveal(self):
        self.phone("--pair", "ignore")
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=0.2)
        reader = P.MessageReader()
        start, closed_at, sent = time.monotonic(), None, False
        while time.monotonic() - start < 6:
            try:
                data = sock.recv(65536)
            except socket.timeout:
                continue
            if not data:
                closed_at = time.monotonic() - start
                break
            reader.feed(data)
            for m in reader:
                if m.type == P.MsgType.HELLO and not sent:
                    hello = P.parse_json(m.payload)
                    pairing = PA.LaptopPairing(laptop_id=PA.new_id(), name="staller", phone_id=hello["id"],
                                               phone_nonce=bytes.fromhex(hello["nonce"]))
                    sock.sendall(P.pack_json(P.MsgType.PAIR_REQ, pairing.request()))
                    sent = True
        sock.close()
        self.assertTrue(sent)
        self.assertIsNotNone(closed_at, "a peer that never revealed kept the slot")
        self.assertLess(closed_at, 4.0)


class Hardening(PairingBase):
    """The review's fixes (2026-12-11), against fakephone, which mirrors the app."""

    def raw(self):
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=0.2)
        self.addCleanup(sock.close)
        return sock

    def closed_within(self, sock, seconds: float) -> bool:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                if not sock.recv(65536):
                    return True
            except socket.timeout:
                continue
            except OSError:
                return True
        return False

    def test_a_peer_holding_a_connection_does_not_keep_the_laptop_out(self):
        self.phone()
        squatters = [self.raw() for _ in range(2)]  # connected, silent: in the handshake
        self.connect_receiver()
        self.assertTrue(self.wait_stats(lambda s: s.state == "connected", 6.0))  # paired then AUTH, past them
        for sq in squatters:
            self.assertTrue(self.closed_within(sq, 1.0), "the others were not closed once the laptop got in")

    def test_oversize_message_before_auth_closes(self):
        self.phone()
        sock = self.raw()
        sock.sendall(P.pack(P.MsgType.PAIR_REQ, b"{" + b" " * 5000 + b"}"))
        self.assertTrue(self.closed_within(sock, 2.0))

    def test_no_auth_after_pairing_is_dropped(self):
        p = self.phone("--pair-delay", "0.2")
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=2)
        self.addCleanup(sock.close)
        reader = P.MessageReader()

        def next_msg():
            while True:
                for m in reader:
                    if m.type != P.MsgType.PING:
                        return m
                data = sock.recv(65536)
                if not data:
                    return None
                reader.feed(data)
        hello = P.parse_json(next_msg().payload)
        pairing = PA.LaptopPairing(laptop_id=PA.new_id(), name="lingerer", phone_id=hello["id"],
                                   phone_nonce=bytes.fromhex(hello["nonce"]))
        sock.sendall(P.pack_json(P.MsgType.PAIR_REQ, pairing.request()))
        sock.sendall(P.pack_json(P.MsgType.PAIR_REVEAL, pairing.reveal(P.parse_json(next_msg().payload))))
        self.assertEqual(next_msg().type, P.MsgType.PAIR_OK)
        t0 = time.monotonic()
        sock.settimeout(0.2)
        self.assertTrue(self.closed_within(sock, 5.0), "a paired peer that never sent AUTH kept the slot")
        self.assertLess(time.monotonic() - t0, 4.0)
        self.assertIn("lingerer", p.log_text())



class Relay:
    """A go-between that passes bytes on, as a relay between the laptop and the real app would after AUTH.
    Message headers are in the clear, so it can find messages: it records what the phone sent, and can
    flip one byte inside the payload of the phone's FRAME number `tamper_frame`."""

    def __init__(self, phone_port: int, tamper_frame: int | None = None) -> None:
        self.phone_port, self.tamper_frame = phone_port, tamper_frame
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        self.from_phone, self.from_laptop = bytearray(), bytearray()
        self.frames = 0
        self.socks: list[socket.socket] = []
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self) -> None:
        for s in [self.listener, *self.socks]:
            try:
                s.close()
            except OSError:
                pass

    def _accept(self) -> None:
        while True:
            try:
                laptop, _ = self.listener.accept()
            except OSError:
                return
            try:
                phone = socket.create_connection(("127.0.0.1", self.phone_port))
            except OSError:
                laptop.close()  # no phone yet: the laptop retries, as with no app open
                continue
            self.socks += [laptop, phone]
            threading.Thread(target=self._pump, args=(phone, laptop, True), daemon=True).start()
            threading.Thread(target=self._pump, args=(laptop, phone, False), daemon=True).start()

    def _pump(self, src: socket.socket, dst: socket.socket, from_phone: bool) -> None:
        pending = bytearray()
        try:
            while data := src.recv(65536):
                if not from_phone:
                    self.from_laptop += data
                    dst.sendall(data)
                    continue
                self.from_phone += data
                pending += data
                # Pass on whole messages only, so a FRAME's payload can be found.
                while len(pending) >= P.HEADER_SIZE:
                    _, msg_type, _, length = P.HEADER.unpack_from(pending)
                    end = P.HEADER_SIZE + length
                    if len(pending) < end:
                        break
                    msg = bytearray(pending[:end])
                    del pending[:end]
                    if msg_type == P.MsgType.FRAME:
                        self.frames += 1
                        if self.frames == self.tamper_frame:
                            msg[P.HEADER_SIZE + length // 2] ^= 0x01
                    dst.sendall(msg)
        except OSError:
            pass
        finally:
            for s in (src, dst):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass


class Encryption(PairingBase):
    def relay(self, **kw) -> Relay:
        r = Relay(self.port, **kw)
        self.addCleanup(r.close)
        return r

    def connect_via(self, relay: Relay) -> None:
        self.auth = PA.LaptopAuth(PA.KeyStore(self.keys_dir), name="test-laptop")
        self.auth.allow_pairing()
        self.receiver = Receiver(f"tcp://127.0.0.1:{relay.port}", self.out, auth=self.auth)
        self.receiver.start()

    @staticmethod
    def after_auth(stream: bytes, auth_ok_type: int | None) -> list[P.Message]:
        """The messages after AUTH_OK (phone → laptop), or after AUTH (laptop → phone), read without keys."""
        reader = P.MessageReader(P.MAX_PAYLOAD + P.SEAL_OVERHEAD)
        reader.feed(stream)
        msgs = list(reader)
        types = [m.type for m in msgs]
        return msgs[types.index(auth_ok_type) + 1:]

    def test_a_relay_sees_nothing_after_auth(self):
        relay = self.relay()
        self.connect_via(relay)
        self.settle_placeholder()
        p = self.phone()
        self.assertIsNotNone(self.rec.wait_live(4.0, after=p.ready_at), self.dump_phone_logs())
        self.assertTrue(self.wait_stats(lambda s: s.matrix is not None, 3.0))  # CLIENT sent
        time.sleep(1.5)  # a PING each way
        sealed = self.after_auth(bytes(relay.from_phone), P.MsgType.AUTH_OK)
        types = {m.type for m in sealed}
        self.assertTrue({P.MsgType.FORMAT, P.MsgType.FRAME, P.MsgType.PING} <= types, types)
        for m in sealed:
            self.assertNotIn(b"\x00\x00\x00\x01", m.payload, "an H.264 start code in the clear")
            self.assertNotIn(b"iPhone", m.payload)
            self.assertNotIn(b"{", m.payload[:1])
        sent = self.after_auth(bytes(relay.from_laptop), P.MsgType.AUTH)
        self.assertIn(P.MsgType.CLIENT, {m.type for m in sent})
        for m in sent:
            self.assertNotIn(b"matrix", m.payload)
            self.assertEqual(len(m.payload) >= P.SEAL_OVERHEAD, True)

    def test_a_changed_byte_ends_the_connection(self):
        # The pairing itself goes through (all in the clear); then the 20th FRAME arrives changed.
        relay = self.relay(tamper_frame=20)
        self.connect_via(relay)
        self.settle_placeholder()
        self.phone("--state", self.phone_state)
        self.assertTrue(self.wait_stats(lambda s: "integrity" in (s.last_error or ""), 6.0),
                        self.receiver.stats.last_error)

    def test_sealing_on_its_own(self):
        k = bytes(range(32))
        sealer, opener = PA.Sealer(k), PA.Opener(k)
        msgs = [P.pack_json(P.MsgType.FORMAT, {"a": 1}), P.pack_ping(), P.pack(P.MsgType.KEYFRAME_REQ)]
        reader = P.MessageReader()
        reader.opener = opener
        reader.feed(sealer.seal(b"".join(msgs)))  # several messages at once
        self.assertEqual([P.pack(m.type, m.payload, m.flags) for m in reader], msgs)
        for change in ("payload", "flags", "replay", "drop"):
            sealer, opener = PA.Sealer(k), PA.Opener(k)
            a, b = bytearray(sealer.seal(msgs[0])), sealer.seal(msgs[1])
            if change == "payload":
                a[-1] ^= 1
                wire = bytes(a)
            elif change == "flags":
                a[3] ^= 1
                wire = bytes(a)
            elif change == "replay":
                wire = bytes(a) + bytes(a)
            else:
                wire = b
            reader = P.MessageReader()
            reader.opener = opener
            reader.feed(wire)
            with self.assertRaises(P.ProtocolError, msg=change):
                list(reader)


if __name__ == "__main__":
    import unittest

    unittest.main()
