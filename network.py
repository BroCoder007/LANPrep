"""One authenticated request per TLS connection. Relay hops are opt-in."""

import contextlib
import errno
import hashlib
import ipaddress
import json
import os
import secrets
import socket
import socketserver
import ssl
import threading
import time
import zlib
from dataclasses import dataclass

import psutil
from zeroconf import IPVersion, ServiceBrowser, ServiceInfo, Zeroconf

HOST, RELAY = 8942, 8943
SERVICE = "_lanprep._tcp.local."
MAX = 34 * 1024**2
PROBE = 256 * 1024


def interfaces():
    stats = psutil.net_if_stats()
    result = []
    for name, addrs in psutil.net_if_addrs().items():
        if name not in stats or not stats[name].isup:
            continue
        for a in addrs:
            if (
                a.family == socket.AF_INET
                and not ipaddress.ip_address(a.address).is_loopback
            ):
                result.append(
                    dict(name=name, ip=a.address, speed=max(0, stats[name].speed))
                )
    return result + [dict(name="This computer", ip="127.0.0.1", speed=0)]


def tls(key, server):
    if len(key) != 32 or not getattr(ssl, "HAS_PSK", False):
        raise ValueError(
            "A 64-digit hex key and Python with TLS PSK support are required."
        )
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    if server:
        ctx.set_psk_server_callback(
            lambda identity: key if identity == "lanprep-1" else b""
        )
    else:
        # PSK authentication only. Reject any certificate-based fallback below.
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        ctx.set_psk_client_callback(lambda hint: ("lanprep-1", key))
    return ctx


def encode(obj):
    data = json.dumps(
        obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode()
    if len(data) > MAX:
        raise ValueError("Batch exceeds transport limit. Reduce batch_rows.")
    if len(data) > 4096 and "padding" not in obj:
        compressed = zlib.compress(data, 1)
        if len(compressed) < 0.9 * len(data):
            return b"Z" + compressed
    return b"J" + data


def decode(data):
    if data[:1] == b"Z":
        decoder = zlib.decompressobj()
        data = decoder.decompress(data[1:], MAX + 1)
        if not decoder.eof or len(data) > MAX:
            raise ValueError("Invalid compressed frame")
    elif data[:1] == b"J":
        data = data[1:]
    else:
        raise ValueError("Invalid protocol")
    message = json.loads(data)
    if not isinstance(message, dict):
        raise ValueError("Expected a message object")
    return message


def send(stream, data):
    stream.write(len(data).to_bytes(4, "big") + data)
    stream.flush()


def receive(stream):
    length = int.from_bytes(stream.read(4), "big")
    if not 0 < length <= MAX + 1:
        raise ConnectionError("Disconnected or invalid frame size")
    data = stream.read(length)
    if len(data) != length:
        raise ConnectionError("Interrupted transfer")
    return data


@dataclass(frozen=True)
class Endpoint:
    ip: str
    port: int = HOST

    def rpc(self, ctx, msg, timeout=45):
        with (
            socket.create_connection((self.ip, self.port), timeout=timeout) as sock,
            ctx.wrap_socket(sock) as client,
            client.makefile("rwb") as stream,
        ):
            if client.getpeercert(binary_form=True):
                raise ConnectionError("Expected PSK authentication")
            send(stream, encode(msg))
            reply = decode(receive(stream))
            if "error" in reply:
                raise ConnectionError(str(reply["error"]))
            return reply


class Listener(socketserver.ThreadingTCPServer):
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, addr, ctx, dispatch):
        self.ctx, self.dispatch = ctx, dispatch
        self.slots = threading.BoundedSemaphore(32)
        super().__init__(addr, Handler)

    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        try:
            return super().server_bind()
        except OSError as exc:
            if os.name != "nt" or exc.errno not in (errno.EADDRINUSE, 10048):
                raise
        # Windows can retain accepted sockets in TIME_WAIT after a job. Its
        # SO_REUSEADDR also permits duplicate listeners, so never use it when
        # another process is listening, or when there's no evidence of TIME_WAIT.
        host, port = self.server_address
        states = {
            conn.status
            for conn in psutil.net_connections(kind="tcp4")
            if conn.laddr.port == port and conn.laddr.ip in ("0.0.0.0", host)
        }
        if psutil.CONN_LISTEN in states or psutil.CONN_TIME_WAIT not in states:
            raise OSError(
                f"{host}:{port} is in use. Stop the other job or choose another adapter."
            )
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        super().server_bind()

    def process_request(self, request, addr):
        if self.slots.acquire(False):
            super().process_request(request, addr)
        else:
            self.shutdown_request(request)

    def process_request_thread(self, request, addr):
        try:
            super().process_request_thread(request, addr)
        finally:
            self.slots.release()


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            self.request.settimeout(60)
            with (
                self.server.ctx.wrap_socket(self.request, server_side=True) as sock,
                sock.makefile("rwb") as stream,
            ):
                try:
                    reply = encode(
                        self.server.dispatch(
                            decode(receive(stream)), self.client_address[0]
                        )
                    )
                except Exception:
                    reply = encode(
                        dict(
                            error="Request failed. Check the upstream connection and job."
                        )
                    )
                send(stream, reply)
        except (OSError, ValueError):
            pass  # Disconnected workers can retry through any route.


def tag(key):
    return "lp-" + hashlib.sha256(key).hexdigest()[:16] + "-"


@contextlib.contextmanager
def listen(ips, key, port, dispatch, log):
    """Bind only selected interfaces. Discovery failure shouldn't block manual connections."""
    with contextlib.ExitStack() as stack:
        ctx = tls(key, True)
        for ip in ips:
            server = stack.enter_context(Listener((ip, port), ctx, dispatch))
            threading.Thread(
                target=server.serve_forever, args=(0.1,), daemon=True
            ).start()
            stack.callback(server.shutdown)
        try:
            zc = stack.enter_context(
                Zeroconf(interfaces=ips, ip_version=IPVersion.V4Only)
            )
            instance = tag(key) + secrets.token_hex(6)
            info = ServiceInfo(
                SERVICE,
                instance + "." + SERVICE,
                parsed_addresses=ips,
                port=port,
                server=instance + ".local.",
            )
            zc.register_service(info)
            stack.callback(zc.unregister_service, info)
        except Exception as exc:
            log(f"Automatic discovery unavailable ({exc}). Enter a host IP.")
        yield


class Discovery:
    def __init__(self, key, ips):
        self.prefix = tag(key)
        self.zc = Zeroconf(interfaces=ips, ip_version=IPVersion.V4Only)
        self.services = {}
        self.lock = threading.Lock()
        self.browser = ServiceBrowser(self.zc, SERVICE, self)

    def add_service(self, zc, kind, name):
        if name.startswith(self.prefix):
            info = zc.get_service_info(SERVICE, name, timeout=1500)
            if info and info.port in (HOST, RELAY):
                with self.lock:
                    self.services[name] = [
                        Endpoint(ip, info.port) for ip in info.parsed_addresses()
                    ]

    update_service = add_service

    def remove_service(self, zc, kind, name):
        with self.lock:
            self.services.pop(name, None)

    def candidates(self):
        with self.lock:
            return set(e for endpoints in self.services.values() for e in endpoints)

    def close(self):
        self.browser.cancel()
        self.zc.close()


def probe(endpoint, ctx, node_id):
    start = time.monotonic()
    reply = endpoint.rpc(
        ctx, {"op": "probe", "padding": "x" * PROBE, "path": [node_id]}, timeout=4
    )
    elapsed = max(time.monotonic() - start, 1e-6)
    if len(reply.get("padding", "")) != PROBE or reply.get("mode") not in (
        "direct",
        "auto",
        "ring",
    ):
        raise ValueError("Incompatible endpoint")
    hops = reply.get("hops", [])
    if len(hops) > 5 or (hops and reply["mode"] == "direct"):
        raise ValueError("Relay path unavailable")
    return dict(
        ip=endpoint.ip,
        via=" → ".join(hops) or "Direct",
        mbps=round(PROBE * 16 / elapsed / 1e6, 2),
        mode=reply["mode"],
        hops=len(hops),
    )
