"""A fake usbmuxd on a Unix socket: plug/unplug fake iPhones, tunnel Connect to a local TCP port.

Implements just what iceperch uses (Listen with Attached/Detached events, Connect), in the same wire
format as the real daemon (16-byte little-endian header + XML plist), and can "exit" the way Ubuntu's
usbmuxd does when the last phone is unplugged.
"""

from __future__ import annotations

import os
import socket
import threading

from iceperch import usbmux


class FakeUsbmuxd:
    def __init__(self, path: str) -> None:
        self.path = path
        self.devices: dict[int, dict] = {}       # id -> {"props": {...}, "tcp_port": int | None}
        self.listeners: list[socket.socket] = []
        self.tunnels: dict[int, list[socket.socket]] = {}
        self.connect_ports: list[int] = []        # PortNumber of each Connect, decoded from network order
        self.untrusted: set[int] = set()          # device ids with no pair record (Trust not tapped yet)
        self.lock = threading.Lock()
        self.server: socket.socket | None = None
        self.start()

    # -- daemon lifecycle -------------------------------------------------
    def start(self) -> None:
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(self.path)
        srv.listen(8)
        self.server = srv
        threading.Thread(target=self._accept, args=(srv,), daemon=True).start()

    def exit(self) -> None:
        """Like usbmuxd exiting: every connection drops and the socket file disappears."""
        with self.lock:
            srv, self.server = self.server, None
            conns = self.listeners + [s for ts in self.tunnels.values() for s in ts]
            self.listeners, self.tunnels = [], {}
        if srv is not None:
            srv.close()
        for s in conns:
            _kill(s)
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass

    # -- phones -----------------------------------------------------------
    def attach(self, device_id: int, tcp_port: int | None, connection_type: str = "USB") -> None:
        props = {"ConnectionType": connection_type, "DeviceID": device_id,
                 "SerialNumber": f"00008120-{device_id:016X}", "ProductID": 4776}
        with self.lock:
            self.devices[device_id] = {"props": props, "tcp_port": tcp_port}
            listeners = list(self.listeners)
        for s in listeners:
            self._send(s, {"MessageType": "Attached", "DeviceID": device_id, "Properties": props})

    def detach(self, device_id: int) -> None:
        """Unplug: listeners get Detached, and the phone's tunnels drop."""
        with self.lock:
            self.devices.pop(device_id, None)
            listeners = list(self.listeners)
            tunnels = self.tunnels.pop(device_id, [])
        for s in tunnels:
            _kill(s)
        for s in listeners:
            self._send(s, {"MessageType": "Detached", "DeviceID": device_id})

    # -- protocol ---------------------------------------------------------
    def _accept(self, srv: socket.socket) -> None:
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _send(self, s: socket.socket, msg: dict) -> None:
        try:
            usbmux.send_plist(s, msg)
        except OSError:
            pass

    def _serve(self, conn: socket.socket) -> None:
        try:
            req = usbmux.recv_plist(conn)
        except (OSError, ValueError):
            conn.close()
            return
        kind = req.get("MessageType")
        if kind == "Listen":
            self._send(conn, {"MessageType": "Result", "Number": 0})
            with self.lock:
                self.listeners.append(conn)
                current = [(i, d["props"]) for i, d in self.devices.items()]
            for i, props in current:
                self._send(conn, {"MessageType": "Attached", "DeviceID": i, "Properties": props})
        elif kind == "Connect":
            port = socket.ntohs(int(req["PortNumber"]))
            self.connect_ports.append(port)
            with self.lock:
                dev = self.devices.get(int(req["DeviceID"]))
            if dev is None:
                self._send(conn, {"MessageType": "Result", "Number": 2})
                conn.close()
                return
            try:
                if dev["tcp_port"] is None:
                    raise ConnectionRefusedError
                upstream = socket.create_connection(("127.0.0.1", dev["tcp_port"]), timeout=2)
                upstream.settimeout(None)
            except OSError:
                self._send(conn, {"MessageType": "Result", "Number": usbmux.RESULT_CONNREFUSED})
                conn.close()
                return
            self._send(conn, {"MessageType": "Result", "Number": 0})
            with self.lock:
                self.tunnels.setdefault(int(req["DeviceID"]), []).extend([conn, upstream])
            for a, b in ((conn, upstream), (upstream, conn)):
                threading.Thread(target=_pump, args=(a, b), daemon=True).start()
        elif kind == "ListDevices":
            with self.lock:
                entries = [{"DeviceID": i, "MessageType": "Attached", "Properties": d["props"]}
                           for i, d in self.devices.items()]
            self._send(conn, {"DeviceList": entries})
            conn.close()
        elif kind == "ReadPairRecord":
            with self.lock:
                ids = [i for i, d in self.devices.items() if d["props"]["SerialNumber"] == req.get("PairRecordID")]
            if ids and ids[0] not in self.untrusted:
                self._send(conn, {"PairRecordData": b"fake pair record"})
            else:
                self._send(conn, {"MessageType": "Result", "Number": 2})
            conn.close()
        else:
            self._send(conn, {"MessageType": "Result", "Number": 1})
            conn.close()


def _pump(src: socket.socket, dst: socket.socket) -> None:
    try:
        while data := src.recv(65536):
            dst.sendall(data)
    except OSError:
        pass
    _kill(src)
    _kill(dst)


def _kill(s: socket.socket) -> None:
    try:
        s.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    s.close()
