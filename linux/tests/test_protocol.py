import json
import unittest

from iceperch import protocol as P


class FramingTest(unittest.TestCase):
    def test_header_layout_matches_protocol_md(self):
        wire = P.pack(P.MsgType.FRAME, b"abc", flags=P.FLAG_KEYFRAME)
        self.assertEqual(wire[:2], b"PC")
        self.assertEqual(wire[2], 0x02)
        self.assertEqual(wire[3], 0x01)
        self.assertEqual(wire[4:8], (3).to_bytes(4, "big"))
        self.assertEqual(wire[8:], b"abc")

    def test_frame_roundtrip(self):
        au = b"\x00\x00\x00\x01\x65" + bytes(100)
        r = P.MessageReader()
        r.feed(P.pack_frame(123456789, au, keyframe=True))
        (msg,) = list(r)
        self.assertEqual(msg.type, P.MsgType.FRAME)
        self.assertTrue(msg.keyframe)
        pts, payload = P.unpack_frame(msg.payload)
        self.assertEqual(pts, 123456789)
        self.assertEqual(bytes(payload), au)

    def test_json_messages(self):
        info = {"proto": 1, "width": 1920, "height": 1080, "future_field": [1, 2]}
        r = P.MessageReader()
        r.feed(P.pack_json(P.MsgType.HELLO, info))
        (msg,) = list(r)
        self.assertEqual(P.parse_json(msg.payload), info)

    def test_laptop_to_phone_types(self):
        self.assertEqual(P.MsgType.KEYFRAME_REQ, 0x10)
        self.assertEqual(P.MsgType.CLIENT, 0x11)
        r = P.MessageReader()
        r.feed(P.pack_json(P.MsgType.CLIENT, {"matrix": "bt601"}))
        (msg,) = list(r)
        self.assertEqual((msg.type, P.parse_json(msg.payload)), (P.MsgType.CLIENT, {"matrix": "bt601"}))

    def test_byte_at_a_time_reassembly(self):
        wire = P.pack_ping(42) + P.pack(P.MsgType.KEYFRAME_REQ) + P.pack_frame(7, b"\x00\x00\x01\x09", False)
        r = P.MessageReader()
        got = []
        for i in range(len(wire)):
            r.feed(wire[i:i + 1])
            got.extend(r)
        self.assertEqual([m.type for m in got], [P.MsgType.PING, P.MsgType.KEYFRAME_REQ, P.MsgType.FRAME])
        self.assertEqual(P.unpack_u64(got[0].payload), 42)
        self.assertEqual(r.buffered, 0)

    def test_unknown_type_is_returned_and_stream_continues(self):
        r = P.MessageReader()
        r.feed(P.pack(0x7F, b"whatever") + P.pack(P.MsgType.KEYFRAME_REQ))
        self.assertEqual([m.type for m in r], [0x7F, P.MsgType.KEYFRAME_REQ])

    def test_bad_magic_raises(self):
        r = P.MessageReader()
        r.feed(b"XX" + bytes(6))
        with self.assertRaises(P.ProtocolError):
            list(r)

    def test_oversize_length_raises_before_buffering(self):
        r = P.MessageReader()
        r.feed(b"PC\x02\x00" + (P.MAX_PAYLOAD + 1).to_bytes(4, "big"))
        with self.assertRaises(P.ProtocolError):
            list(r)

    def test_bad_json(self):
        with self.assertRaises(P.ProtocolError):
            P.parse_json(b"{not json")
        with self.assertRaises(P.ProtocolError):
            P.parse_json(json.dumps([1]).encode())


if __name__ == "__main__":
    unittest.main()
