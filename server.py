#!/usr/bin/env python3
"""ClassiRenderMC dedicated server: runs a world without the game window.

    python server.py                                  host "Server World" on port 40405
    python server.py --world "Castle" --password hunter2
    python server.py --upnp                           ask the router to forward the port
    python server.py --cloudflare                     share it through a Cloudflare tunnel
                                                      (no port forwarding needed)

Only needs Python 3.8+; Panda3D isn't required. Worlds are saved in worlds/ in the same
format as the game, so you can open them in singleplayer too.

Type "help" in the console for commands.
"""

import argparse
import ipaddress
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import deque

from network import (
    DEFAULT_PORT,
    DISCOVERY_MAGIC,
    DISCOVERY_PORT,
    PROTOCOL_VERSION,
    UPnP,
    accept_connection,
    get_local_ip
)

WORLDS_DIR = "worlds"
WORLD_FORMAT = 2
AUTOSAVE_SECONDS = 60
SERVER_NAME = "Server"
# Block ids are checked loosely, because mods can add blocks the server doesn't know.
BLOCK_ID = re.compile(r"^[a-z0-9_]{1,40}$")
CHAT_LIMIT = 500


def log(text):
    print(time.strftime("[%H:%M:%S] ") + text, flush=True)


def clean_username(name):
    clean = "".join(c for c in str(name) if c.isalnum() or c == "_")[:16]
    return clean or "Player"


def folder_for(name):
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in name).strip("_") or "World"


def write_json(path, data):
    temp_path = path + ".tmp"

    with open(temp_path, "w", encoding="utf-8") as file:
        json.dump(data, file)

    os.replace(temp_path, path)


class Server:
    def __init__(self, args):
        self.args = args
        self.port = args.port
        self.password = args.password or ""
        self.inbox = deque()
        self.commands = deque()
        # Connection -> username, for everyone who has joined.
        self.players = {}
        self.running = True
        self.dirty = False
        self.upnp = None
        self.tunnel = None
        self.load_world(args.world)

    # World -----------------------------------------------------------------

    def load_world(self, name):
        self.folder = os.path.join(WORLDS_DIR, folder_for(name))
        meta_path = os.path.join(self.folder, "level.json")
        blocks_path = os.path.join(self.folder, "blocks.json")

        if os.path.isfile(meta_path):
            with open(meta_path, "r", encoding="utf-8") as file:
                self.meta = json.load(file)

            with open(blocks_path, "r", encoding="utf-8") as file:
                self.edits = {(int(x), int(y), int(z)): str(b) for x, y, z, b in json.load(file)}

            # Worlds from before chunks stored every block and have no flat ground.
            self.flat = bool(self.meta.get("flat", self.meta.get("format") == WORLD_FORMAT))
            log(f"Loaded world '{self.meta.get('name', name)}' ({len(self.edits)} changed blocks)")
        else:
            now = time.time()
            self.meta = {"name": name, "created": now, "lastPlayed": now, "player": None,
                         "format": WORLD_FORMAT, "flat": True}
            self.edits = {}
            self.flat = True
            os.makedirs(self.folder, exist_ok=True)
            self.save()
            log(f"Created new world '{name}' in {self.folder}")

        self.world_name = str(self.meta.get("name", name))

    def save(self):
        self.meta["lastPlayed"] = time.time()
        self.meta["format"] = WORLD_FORMAT
        self.meta["flat"] = self.flat
        write_json(os.path.join(self.folder, "blocks.json"),
                   [[x, y, z, block] for (x, y, z), block in self.edits.items()])
        write_json(os.path.join(self.folder, "level.json"), self.meta)
        self.dirty = False

    # Network ---------------------------------------------------------------

    def start(self):
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((self.args.bind, self.port))
        server.listen(32)
        server.settimeout(0.5)
        self.server_socket = server

        local_ip = get_local_ip()
        log(f"Listening on port {self.port}")
        log(f"Home-network players: {local_ip}:{self.port} (or pick it from Multiplayer)")

        if self.password:
            log("A password is required to join")

        threading.Thread(target=self.accept_loop, daemon=True).start()
        threading.Thread(target=self.announce_loop, daemon=True).start()
        threading.Thread(target=self.console_loop, daemon=True).start()

        if self.args.upnp:
            threading.Thread(target=self.setup_upnp, args=(local_ip,), daemon=True).start()

        if self.args.cloudflare:
            self.start_tunnel()

    def accept_loop(self):
        while self.running:
            try:
                sock, address = self.server_socket.accept()
            except socket.timeout:
                continue
            except OSError:
                break

            threading.Thread(target=self.accept, args=(sock, address), daemon=True).start()

    def accept(self, sock, address):
        connection = accept_connection(sock, self.inbox)

        if connection:
            connection.address = f"{address[0]} ({'websocket' if connection.websocket else 'tcp'})"

    def announce_loop(self):
        """Broadcast on the home network so the game's Multiplayer screen lists this server."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)

        while self.running:
            ip = get_local_ip()
            data = json.dumps({
                "magic": DISCOVERY_MAGIC, "type": "announce", "world_name": self.world_name,
                "host_username": SERVER_NAME, "ip": ip, "port": self.port, "password": bool(self.password)
            }).encode("utf-8")
            parts = ip.split(".")
            targets = ["255.255.255.255"] + ([f"{parts[0]}.{parts[1]}.{parts[2]}.255"] if len(parts) == 4 else [])

            for target in targets:
                try:
                    sock.sendto(data, (target, DISCOVERY_PORT))
                except OSError:
                    pass

            time.sleep(1.0)

    def setup_upnp(self, local_ip):
        upnp = UPnP()

        try:
            if not upnp.discover():
                raise RuntimeError("no UPnP router found")

            upnp.add_mapping(self.port, local_ip)
            self.upnp = upnp
            ip = upnp.external_ip()

            try:
                public = ipaddress.ip_address(ip).is_global
            except ValueError:
                public = False

            if public:
                log(f"Port forwarded. Internet players can join at {ip}:{self.port}")
            else:
                log(f"Port forwarded, but your router's address ({ip or 'unknown'}) isn't public; "
                    "your provider may block hosting. Try --cloudflare instead.")
        except Exception as e:
            log(f"Automatic port forwarding failed ({e}). Forward TCP port {self.port} to {local_ip} "
                "on your router, or use --cloudflare.")

    def start_tunnel(self):
        """Run a free Cloudflare quick tunnel and print the address players paste in."""
        if not shutil.which("cloudflared"):
            log("--cloudflare needs cloudflared: https://developers.cloudflare.com/cloudflare-one/"
                "connections/connect-networks/downloads/ (Arch: pacman -S cloudflared)")
            return

        log("Starting Cloudflare tunnel...")
        self.tunnel = subprocess.Popen(
            ["cloudflared", "tunnel", "--no-autoupdate", "--url", f"http://localhost:{self.port}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True
        )

        def watch():
            for line in self.tunnel.stderr:
                match = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)

                if match:
                    log(f"Cloudflare tunnel ready. Players join with: {match.group(0)}")
                    log("(Multiplayer > Direct Connect; the address changes each time the server starts.)")

            if self.running:
                log("The Cloudflare tunnel stopped.")

        threading.Thread(target=watch, daemon=True).start()

    def broadcast(self, packet, exclude=None):
        for connection in list(self.players):
            if connection is not exclude:
                connection.send(packet)

    def system_chat(self, message):
        return {"type": "chat", "username": "System", "message": message, "to": None, "private": False}

    def find_player(self, name):
        wanted = name.lower()
        return next((c for c, n in self.players.items() if n.lower() == wanted), None)

    def handle(self, connection, packet):
        kind = packet.get("type", "")

        if kind == "_closed":
            name = self.players.pop(connection, None)

            if name:
                log(f"{name} left")
                self.broadcast(self.system_chat(f"{name} left"))
            return

        if connection not in self.players:
            if kind == "join":
                self.handle_join(connection, packet)
            return

        name = self.players[connection]
        packet["username"] = name

        if kind == "chat":
            message = str(packet.get("message", ""))[:CHAT_LIMIT]
            target = packet.get("to")

            if target:
                target_connection = self.find_player(str(target))
                private = {"type": "chat", "username": name, "message": message, "to": target, "private": True}

                if target_connection:
                    target_connection.send(private)
                    connection.send(private)
                else:
                    connection.send(self.system_chat(f"User '{target}' was not found."))
                return

            log(f"<{name}> {message}")
            self.broadcast({"type": "chat", "username": name, "message": message, "to": None,
                            "private": False}, exclude=connection)

        elif kind == "pos":
            self.broadcast(packet, exclude=connection)

        elif kind == "setblock":
            try:
                x, y, z = int(packet["x"]), int(packet["y"]), int(packet["z"])
            except (KeyError, TypeError, ValueError):
                return

            block = str(packet.get("block", ""))

            if not BLOCK_ID.match(block):
                return

            self.edits[(x, y, z)] = block
            self.dirty = True
            self.broadcast({"type": "setblock", "x": x, "y": y, "z": z, "block": block}, exclude=connection)

    def handle_join(self, connection, packet):
        name = clean_username(packet.get("username", "Player"))
        taken = {n.lower() for n in self.players.values()} | {SERVER_NAME.lower()}

        if packet.get("version") != PROTOCOL_VERSION:
            reason = "Your game version doesn't match the server's"
        elif self.password and packet.get("password") != self.password:
            reason = "Wrong password"
        elif name.lower() in taken:
            reason = f"The name {name} is already in use"
        elif len(self.players) >= self.args.max_players:
            reason = "The server is full"
        else:
            reason = None

        if reason:
            log(f"Refused {name} from {connection.address}: {reason}")
            connection.send({"type": "kick", "message": reason})
            connection.close()
            return

        self.players[connection] = name
        connection.send({
            "type": "welcome",
            "username": self.world_name,
            "flat": self.flat,
            "blocks": [[x, y, z, block] for (x, y, z), block in self.edits.items()]
        })
        log(f"{name} joined from {connection.address}")
        self.broadcast(self.system_chat(f"{name} joined"), exclude=connection)

        if self.args.motd:
            connection.send(self.system_chat(self.args.motd))

    # Console ---------------------------------------------------------------

    def console_loop(self):
        for line in sys.stdin:
            self.commands.append(line.strip())

    def run_command(self, line):
        if not line:
            return

        word, _, rest = line.partition(" ")
        word = word.lower().lstrip("/")
        rest = rest.strip()

        if word == "help":
            log("Commands: list, say <message>, kick <player> [reason], save, stop")
        elif word == "list":
            names = sorted(self.players.values())
            log(f"{len(names)} online: {', '.join(names) or 'nobody'}")
        elif word == "say" and rest:
            log(f"<{SERVER_NAME}> {rest}")
            self.broadcast({"type": "chat", "username": SERVER_NAME, "message": rest, "to": None, "private": False})
        elif word == "kick" and rest:
            target, _, reason = rest.partition(" ")
            connection = self.find_player(target)

            if not connection:
                log(f"No player called {target}")
                return

            connection.send({"type": "kick", "message": reason or "Kicked by the server"})
            connection.close()
            log(f"Kicked {self.players.get(connection, target)}")
        elif word == "save":
            self.save()
            log("World saved")
        elif word in ("stop", "quit", "exit"):
            self.running = False
        else:
            log("Unknown command. Type help.")

    # Main loop ---------------------------------------------------------------

    def run(self):
        self.start()
        last_save = time.time()

        while self.running:
            while self.inbox:
                connection, packet = self.inbox.popleft()
                self.handle(connection, packet)

            while self.commands:
                self.run_command(self.commands.popleft())

            if self.dirty and time.time() - last_save > AUTOSAVE_SECONDS:
                self.save()
                last_save = time.time()

            time.sleep(0.01)

        self.shutdown()

    def shutdown(self):
        log("Stopping...")
        self.running = False

        for connection in list(self.players):
            connection.send({"type": "kick", "message": "The server stopped"})
            connection.close()

        try:
            self.server_socket.close()
        except OSError:
            pass

        if self.upnp:
            try:
                self.upnp.remove_mapping(self.port)
            except Exception:
                pass

        if self.tunnel:
            self.tunnel.terminate()

        self.save()
        log("World saved. Bye!")


def main():
    parser = argparse.ArgumentParser(description="ClassiRenderMC dedicated server")
    parser.add_argument("--world", default="Server World", help="world name (created if it doesn't exist)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"TCP port (default {DEFAULT_PORT})")
    parser.add_argument("--bind", default="0.0.0.0", help="address to listen on (default: all)")
    parser.add_argument("--password", default=os.environ.get("CLASSIRENDER_PASSWORD", ""),
                        help="password players need (or set CLASSIRENDER_PASSWORD)")
    parser.add_argument("--max-players", type=int, default=16)
    parser.add_argument("--motd", default="", help="message shown to players when they join")
    parser.add_argument("--upnp", action="store_true", help="ask the router to forward the port")
    parser.add_argument("--cloudflare", action="store_true",
                        help="share through a free Cloudflare quick tunnel (no port forwarding)")
    args = parser.parse_args()

    server = Server(args)
    # Ctrl+C and service managers stop the server cleanly, saving the world.
    signal.signal(signal.SIGINT, lambda *_: setattr(server, "running", False))
    signal.signal(signal.SIGTERM, lambda *_: setattr(server, "running", False))

    try:
        server.run()
    except OSError as e:
        log(f"Couldn't start: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
