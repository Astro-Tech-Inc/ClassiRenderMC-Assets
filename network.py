"""Networking shared by the game (main.py) and the dedicated server (server.py).

Packets are JSON objects. They travel over one of two transports:

  * plain TCP, one packet per line - used on home networks and with port forwarding
  * WebSocket, one packet per text frame - used through Cloudflare Tunnel, which only
    passes HTTP/WebSocket traffic to players who don't run cloudflared themselves

Servers accept both on the same port: a connection that starts with "GET " is a
WebSocket handshake, anything else is plain TCP.
"""

import base64
import hashlib
import json
import os
import re
import socket
import ssl
import struct
import threading
import time
import urllib.parse
import urllib.request
from xml.sax.saxutils import escape as xml_escape

PROTOCOL_VERSION = 2
DEFAULT_PORT = 40405
DISCOVERY_PORT = 40404
DISCOVERY_MAGIC = "CLASSIRENDERMC_LAN_V1"
MAX_PACKET_BYTES = 32 * 1024 * 1024
HANDSHAKE_TIMEOUT = 10.0

WEBSOCKET_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
OP_CONTINUATION, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA


def get_local_ip():
    """This computer's address on the home network (no traffic is actually sent)."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


def is_web_address(address):
    """True for addresses that need a WebSocket connection (Cloudflare tunnels, ws:// URLs)."""
    address = address.strip().lower()
    return "://" in address or address.endswith(".trycloudflare.com")


# ----------------------------------------------------------------------
# Connections
# ----------------------------------------------------------------------

class Connection:
    """One connection carrying JSON packets. Received packets go into a shared inbox
    as (connection, packet); when it closes, a {"type": "_closed"} packet follows."""

    def __init__(self, sock, inbox, websocket=False, mask_frames=False, initial=b""):
        self.sock = sock
        self.inbox = inbox
        self.websocket = websocket
        # WebSocket clients must mask what they send; servers must not.
        self.mask_frames = mask_frames
        self.buffer = bytearray(initial)
        self.lock = threading.Lock()
        self.open = True
        self.address = ""

        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass

        sock.settimeout(None)
        threading.Thread(target=self.read_loop, daemon=True).start()

    # Sending ---------------------------------------------------------------

    def send(self, packet):
        if not self.open:
            return

        data = json.dumps(packet, separators=(",", ":")).encode("utf-8")
        data = self.frame(OP_TEXT, data) if self.websocket else data + b"\n"
        self.send_raw(data)

    def send_raw(self, data):
        try:
            with self.lock:
                self.sock.sendall(data)
        except OSError:
            self.close()

    def frame(self, opcode, payload):
        header = bytearray([0x80 | opcode])
        mask_bit = 0x80 if self.mask_frames else 0
        length = len(payload)

        if length < 126:
            header.append(mask_bit | length)
        elif length < 65536:
            header.append(mask_bit | 126)
            header += struct.pack(">H", length)
        else:
            header.append(mask_bit | 127)
            header += struct.pack(">Q", length)

        if self.mask_frames:
            key = os.urandom(4)
            header += key
            payload = bytes(b ^ key[i % 4] for i, b in enumerate(payload))

        return bytes(header) + payload

    # Receiving -------------------------------------------------------------

    def read_loop(self):
        try:
            if self.websocket:
                self.read_websocket()
            else:
                self.read_lines()
        except (OSError, ValueError):
            pass

        self.close()
        self.inbox.append((self, {"type": "_closed"}))

    def fill(self, count):
        """Read until the buffer holds at least count bytes."""
        while len(self.buffer) < count:
            if count > MAX_PACKET_BYTES:
                raise ValueError("packet too large")

            chunk = self.sock.recv(65536)

            if not chunk:
                raise OSError("connection closed")

            self.buffer.extend(chunk)

    def take(self, count):
        self.fill(count)
        data = bytes(self.buffer[:count])
        del self.buffer[:count]
        return data

    def deliver(self, data):
        try:
            packet = json.loads(data)
        except ValueError:
            return

        if isinstance(packet, dict):
            self.inbox.append((self, packet))

    def read_lines(self):
        while self.open:
            end = self.buffer.find(b"\n")

            if end == -1:
                self.fill(len(self.buffer) + 1)
                continue

            line = bytes(self.buffer[:end])
            del self.buffer[:end + 1]
            self.deliver(line)

    def read_websocket(self):
        message = bytearray()

        while self.open:
            first, second = self.take(2)
            final = first & 0x80
            opcode = first & 0x0F
            length = second & 0x7F

            if length == 126:
                length = struct.unpack(">H", self.take(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self.take(8))[0]

            if length > MAX_PACKET_BYTES:
                raise ValueError("frame too large")

            key = self.take(4) if second & 0x80 else None
            payload = self.take(length)

            if key:
                payload = bytes(b ^ key[i % 4] for i, b in enumerate(payload))

            if opcode == OP_CLOSE:
                self.send_raw(self.frame(OP_CLOSE, b""))
                return

            if opcode == OP_PING:
                self.send_raw(self.frame(OP_PONG, payload))
                continue

            if opcode == OP_PONG:
                continue

            message += payload

            if len(message) > MAX_PACKET_BYTES:
                raise ValueError("message too large")

            if final:
                self.deliver(bytes(message))
                message = bytearray()

    def close(self):
        if not self.open:
            return

        self.open = False

        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

        try:
            self.sock.close()
        except OSError:
            pass


def read_http_header(sock, initial=b""):
    """Read an HTTP header block. Returns (header text, bytes after it)."""
    data = bytearray(initial)

    while b"\r\n\r\n" not in data:
        if len(data) > 16384:
            raise ValueError("header too large")

        chunk = sock.recv(4096)

        if not chunk:
            raise OSError("connection closed")

        data.extend(chunk)

    end = data.index(b"\r\n\r\n") + 4
    return data[:end].decode("latin-1"), bytes(data[end:])


def header_value(header, name):
    match = re.search(rf"^{name}:\s*(.+?)\s*$", header, re.I | re.M)
    return match.group(1) if match else None


def accept_connection(sock, inbox):
    """Server side: work out whether a new socket is plain TCP or a WebSocket and start
    a Connection for it. Runs in its own thread, because the handshake can be slow."""
    try:
        sock.settimeout(HANDSHAKE_TIMEOUT)
        start = b""

        while len(start) < 4:
            chunk = sock.recv(4096)

            if not chunk:
                raise OSError("connection closed")

            start += chunk

        if not start.startswith(b"GET "):
            return Connection(sock, inbox, initial=start)

        header, rest = read_http_header(sock, start)
        key = header_value(header, "Sec-WebSocket-Key")

        if not key:
            # A browser opening the tunnel address: say what this is.
            body = b"This is a ClassiRenderMC server. Paste this address into Multiplayer > Direct Connect.\n"
            sock.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: "
                         + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
            sock.close()
            return None

        accept = base64.b64encode(hashlib.sha1((key + WEBSOCKET_GUID).encode()).digest()).decode()
        sock.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())
        return Connection(sock, inbox, websocket=True, initial=rest)
    except (OSError, ValueError):
        try:
            sock.close()
        except OSError:
            pass

        return None


def open_connection(address, port, inbox, timeout=8.0):
    """Client side: connect to "host" + port over plain TCP, or to a ws:// / wss:// /
    https:// / *.trycloudflare.com address over WebSocket."""
    address = address.strip()

    if not is_web_address(address):
        sock = socket.create_connection((address, int(port)), timeout=timeout)
        return Connection(sock, inbox)

    if "://" not in address:
        address = "https://" + address

    url = urllib.parse.urlsplit(address)
    secure = url.scheme in ("wss", "https")
    host = url.hostname

    if not host:
        raise ValueError(f"Not a valid address: {address}")

    remote_port = url.port or (443 if secure else 80)
    path = (url.path or "/") + (f"?{url.query}" if url.query else "")

    sock = socket.create_connection((host, remote_port), timeout=timeout)

    if secure:
        sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)

    key = base64.b64encode(os.urandom(16)).decode()
    sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                  f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
                  "User-Agent: ClassiRenderMC\r\n\r\n").encode())

    header, rest = read_http_header(sock)

    if " 101 " not in header.split("\r\n", 1)[0]:
        sock.close()
        status = header.split("\r\n", 1)[0]
        raise OSError(f"the server didn't accept a game connection ({status})")

    return Connection(sock, inbox, websocket=True, mask_frames=True, initial=rest)


# ----------------------------------------------------------------------
# UPnP port forwarding
# ----------------------------------------------------------------------

class UPnP:
    """Minimal UPnP client: asks the home router to forward a TCP port to this computer.
    Only talks to devices on the local network."""

    SERVICES = ("urn:schemas-upnp-org:service:WANIPConnection:1",
                "urn:schemas-upnp-org:service:WANIPConnection:2",
                "urn:schemas-upnp-org:service:WANPPPConnection:1")

    def __init__(self):
        self.control_url = None
        self.service = None

    def discover(self, timeout=2.0):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.settimeout(timeout)
        search = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\n"
                  "MX: 2\r\nST: {}\r\n\r\n")

        for target in ("urn:schemas-upnp-org:device:InternetGatewayDevice:1",) + self.SERVICES:
            sock.sendto(search.format(target).encode(), ("239.255.255.250", 1900))

        locations = []
        end = time.time() + timeout

        while time.time() < end:
            try:
                data, _ = sock.recvfrom(65535)
            except socket.timeout:
                break

            for line in data.decode(errors="ignore").split("\r\n"):
                if line.lower().startswith("location:"):
                    location = line.split(":", 1)[1].strip()

                    if location not in locations:
                        locations.append(location)

        sock.close()

        for location in locations:
            try:
                xml = urllib.request.urlopen(location, timeout=3).read().decode(errors="ignore")
            except Exception:
                continue

            for block in re.findall(r"<service>(.*?)</service>", xml, re.S):
                service = next((name for name in self.SERVICES if name in block), None)
                control = re.search(r"<controlURL>(.*?)</controlURL>", block, re.S)

                if service and control:
                    self.service = service
                    self.control_url = urllib.parse.urljoin(location, control.group(1).strip())
                    return True

        return False

    def soap(self, action, arguments):
        body = "".join(f"<{key}>{xml_escape(str(value))}</{key}>" for key, value in arguments)
        envelope = (
            '<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
            f'<u:{action} xmlns:u="{self.service}">{body}</u:{action}></s:Body></s:Envelope>'
        )
        request = urllib.request.Request(self.control_url, data=envelope.encode(), headers={
            "Content-Type": 'text/xml; charset="utf-8"',
            "SOAPAction": f'"{self.service}#{action}"'
        })
        return urllib.request.urlopen(request, timeout=4).read().decode(errors="ignore")

    def add_mapping(self, port, local_ip):
        # Prefer a 2-hour lease so the forward expires on its own after a crash.
        arguments = [("NewRemoteHost", ""), ("NewExternalPort", port), ("NewProtocol", "TCP"),
                     ("NewInternalPort", port), ("NewInternalClient", local_ip), ("NewEnabled", 1),
                     ("NewPortMappingDescription", "ClassiRenderMC")]

        try:
            self.soap("AddPortMapping", arguments + [("NewLeaseDuration", 7200)])
        except Exception:
            self.soap("AddPortMapping", arguments + [("NewLeaseDuration", 0)])

    def remove_mapping(self, port):
        self.soap("DeletePortMapping", [("NewRemoteHost", ""), ("NewExternalPort", port), ("NewProtocol", "TCP")])

    def external_ip(self):
        match = re.search(r"<NewExternalIPAddress>(.*?)</NewExternalIPAddress>",
                          self.soap("GetExternalIPAddress", []))
        return match.group(1).strip() if match else ""
