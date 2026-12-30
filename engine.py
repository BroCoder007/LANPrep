"""Distributed job lifecycle, task leases, ordered commit and adaptive routing."""

import contextlib
import ipaddress
import os
import secrets
import socket
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import yaml

import network as net
import pipeline


def prepare(text, base, options):
    cfg = pipeline.load_yaml(text)
    overrides = cfg.pop("network", {})
    if not isinstance(overrides, dict) or set(overrides) - {"mode", "local", "ips"}:
        raise ValueError("network accepts mode, local and ips.")
    opts = dict(mode="auto", local=True, ips=["127.0.0.1"])
    opts.update(options)
    opts.update(overrides)
    if (
        opts["mode"] not in ("auto", "ring", "direct")
        or type(opts["local"]) is not bool
    ):
        raise ValueError("Choose auto, ring or direct and a boolean value for local.")
    ips = opts["ips"]
    if (
        not isinstance(ips, list)
        or not ips
        or any(ip not in {i["ip"] for i in net.interfaces()} for ip in ips)
    ):
        raise ValueError("Select at least one available IPv4 address.")
    opts["ips"] = list(dict.fromkeys(ips))
    return pipeline.Pipeline(
        yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True), Path(base)
    ), opts


class Session:
    def __init__(self, role="idle"):
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.done = threading.Event()
        self.started = time.monotonic()
        self.finished = None
        self.role = role
        self.peers = {}
        self.events = []
        self.state = dict(
            status="idle" if role == "idle" else "starting",
            role=role,
            message="",
            assigned=0,
            completed=0,
            records=0,
            total=0,
            output="",
            written=0,
            key="",
            addresses=[],
            routes=[],
        )
        if role == "idle":
            self.done.set()

    def log(self, message):
        with self.lock:
            self.events.insert(0, time.strftime("%H:%M:%S  ") + str(message)[:300])
            del self.events[60:]

    def update(self, **fields):
        with self.lock:
            self.state.update(fields)

    def snapshot(self):
        with self.lock:
            peers = []
            for uid, p in self.peers.items():
                peer = p.copy()
                peer["active"] = not self.finished and (
                    uid == "local" or time.monotonic() - peer.pop("seen", 0) < 12
                )
                peer.pop("seen", None)
                peers.append(peer)
            return dict(
                self.state,
                peers=peers,
                events=self.events.copy(),
                elapsed=round((self.finished or time.monotonic()) - self.started, 1)
                if self.role != "idle"
                else 0,
            )

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()
        return self

    def _run(self):
        try:
            self.run()
            if self.stop.is_set():
                self.update(status="stopped", message="Stopped.")
            else:
                self.update(status="complete", message="Job complete.")
        except Exception as exc:
            self.log(str(exc))
            self.update(status="error", message=str(exc) or type(exc).__name__)
        finally:
            self.finished = time.monotonic()
            self.done.set()


class Coordinator(Session):
    def __init__(self, spec, opts):
        super().__init__("host")
        self.key = secrets.token_bytes(32)
        self.spec = spec
        self.opts = opts
        self.pending = {}
        self.eof = False
        self.failure = None
        self.ready = threading.Event()
        self.resume = threading.Event()
        self.closed = False
        self.update(key=self.key.hex(), addresses=opts["ips"], output=str(spec.output))

    def run(self):
        self.log("Starting coordinator")
        with (
            tempfile.TemporaryDirectory(prefix="lanprep-") as folder,
            net.listen(self.opts["ips"], self.key, net.HOST, self.request, self.log),
        ):
            self.folder = Path(folder)
            self.source = iter(self.spec.batches())
            with self.lock:
                self.update(status="running", message="Accepting workers")
            self.log("Listening on " + ", ".join(self.opts["ips"]))
            if self.opts["local"]:
                if any(ip != "127.0.0.1" for ip in self.opts["ips"]):
                    self.update(
                        waiting=True,
                        message="Waiting up to 30 seconds for the first worker before starting locally.",
                    )
                    for _ in range(150):
                        if (
                            self.resume.wait(0.2)
                            or self.stop.is_set()
                            or self.ready.is_set()
                        ):
                            break
                    self.update(waiting=False, message="Accepting workers")
                threading.Thread(target=self.local_worker, daemon=True).start()
            try:
                while not self.ready.wait(0.15):
                    if self.stop.is_set():
                        return
                if self.failure:
                    raise self.failure
                if self.stop.is_set():
                    return
                self.update(status="merging", message="Merging results in order")
                self.log("Applying final operations and writing output")

                def results():
                    for i in range(self.state["assigned"]):
                        yield net.decode((self.folder / str(i)).read_bytes())

                count = self.spec.merge(results())
                self.update(written=count, message="Output ready")
                self.log(f"Wrote {count:,} records")
                # Keep the final acknowledgement available to polling workers.
                if any(p != "local" for p in list(self.peers)):
                    time.sleep(2)
            finally:
                with self.lock:
                    self.closed = True
                    if hasattr(self.source, "close"):
                        self.source.close()
                    self.pending.clear()

    def local_worker(self):
        desc = dict(
            name=socket.gethostname(),
            id="local",
            cores=os.cpu_count() or 1,
            via="Local",
            mbps=0,
        )
        while not self.stop.is_set():
            reply = self.request(dict(desc, op="take"), "127.0.0.1")
            if reply["state"] == "wait":
                self.stop.wait(0.2)
                continue
            if reply["state"] != "work":
                return
            result = compute(reply, desc)
            self.request(result, "127.0.0.1")

    def request(self, msg, ip):
        if msg["op"] == "probe":
            return dict(mode=self.opts["mode"], padding="y" * net.PROBE, hops=[])
        with self.lock:
            if self.closed or self.stop.is_set():
                return dict(state="stopped")
            if self.failure:
                return dict(state="failed", message=str(self.failure))
            if self.state["status"] == "starting":
                return dict(state="wait")
            uid = msg["id"]
            if uid not in self.peers:
                self.peers[uid] = dict(
                    name=str(msg["name"])[:64],
                    cores=int(msg["cores"]),
                    batches=0,
                    records=0,
                )
                self.log(f"{self.peers[uid]['name']} joined via {msg['via']}")
            peer = self.peers[uid]
            peer.update(
                seen=time.monotonic(),
                ip=ip,
                mbps=float(msg["mbps"]),
                via=str(msg["via"])[:128],
            )
            try:
                if msg["op"] == "take":
                    self.resume.set()
                    return self.take(uid)
                if msg["op"] == "submit":
                    return self.submit(uid, msg)
                if msg["op"] == "heartbeat":
                    return dict(state="ok")
                raise ValueError("Unknown request")
            except Exception as exc:
                self.failure = exc
                self.ready.set()
                return dict(state="failed", message=str(exc))

    def take(self, uid):
        if self.state["status"] == "merging":
            return dict(
                state="done" if self.state["message"] == "Output ready" else "wait"
            )
        now = time.monotonic()
        for idx, entry in self.pending.items():
            if now >= entry["until"]:
                self.log(f"Reassigning expired batch {idx + 1}")
                task = entry["task"]
                break
        else:
            # Bound work in RAM even if a worker repeatedly drops its connection.
            if len(self.pending) >= max(4, min(64, len(self.peers) * 2)):
                return dict(state="wait")
            task = None if self.eof else next(self.source, None)
            if task is None:
                self.eof = True
                self.update(total=self.state["assigned"])
                if not self.pending:
                    self.ready.set()
                return dict(state="wait")
            idx = self.state["assigned"]
            self.state["assigned"] += 1

        token = secrets.token_hex(16)
        self.pending[idx] = dict(
            token=token,
            owner=uid,
            task=task,
            until=time.monotonic() + self.spec.lease_seconds,
        )
        return dict(state="work", index=idx, token=token, task=task)

    def submit(self, uid, msg):
        i = msg["index"]
        current = self.pending.get(i)
        if not current or current["owner"] != uid or current["token"] != msg["token"]:
            return dict(state="stale")
        if msg.get("failure"):
            raise ValueError(f"Batch {i + 1}: {msg['failure']}")
        count = current["task"]["count"]
        (self.folder / str(i)).write_bytes(net.encode(msg["result"]))
        del self.pending[i]
        self.state["completed"] += 1
        self.state["records"] += count
        self.peers[uid]["batches"] += 1
        self.peers[uid]["records"] += count
        if self.eof and not self.pending:
            self.ready.set()
        return dict(state="saved")


def compute(reply, desc):
    request = dict(desc, op="submit", index=reply["index"], token=reply["token"])
    try:
        request["result"] = pipeline.transform(reply["task"])
    except Exception as exc:
        request["failure"] = str(exc) or type(exc).__name__
    return request


class Worker(Session):
    def __init__(self, key, name, host="", relay=False):
        super().__init__("worker")
        self.key = bytes.fromhex(key.strip())
        self.ctx = net.tls(self.key, False)
        self.manual = (
            net.Endpoint(str(ipaddress.IPv4Address(host.strip())))
            if host.strip()
            else None
        )
        self.relay = relay
        self.info = dict(
            id=secrets.token_hex(12),
            name=name.strip()[:64] or socket.gethostname(),
            cores=os.cpu_count() or 1,
        )
        self.route = None
        self.discovery = None
        self.upstream_done = False

    def choose(self):
        candidates = {self.manual} if self.manual else self.discovery.candidates()
        routes = []
        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = {
                pool.submit(net.probe, e, self.ctx, self.info["id"]): e
                for e in list(candidates)[:32]
            }
            for f in as_completed(futures):
                try:
                    result = f.result()
                    routes.append((result, futures[f]))
                except (OSError, ValueError, KeyError):
                    continue
        if routes:
            routes.sort(
                key=lambda t: (
                    t[0]["mode"] == "ring" and bool(t[0]["hops"]),
                    t[0]["mbps"],
                ),
                reverse=True,
            )
            best, endpoint = routes[0]
            if endpoint != self.route:
                self.log(
                    f"Using {endpoint.ip} via {best['via']} · {best['mbps']} Mbps probe"
                )
            self.info.update(via=best["via"], mbps=best["mbps"])
            self.update(routes=[r for r, _ in routes], addresses=[endpoint.ip])
            self.route = endpoint
            return best["mode"]
        return None

    def heartbeat(self, ended):
        # Liveness indicators are independent of leases, so a stalled task can expire.
        while not ended.wait(5) and not self.stop.is_set():
            with contextlib.suppress(OSError, ValueError):
                self.route.rpc(self.ctx, dict(self.info, op="heartbeat"), timeout=3)

    def forward(self, msg, ip):
        path = msg.get("path", [])
        if self.info["id"] in path or len(path) > 5 or not self.route:
            raise ValueError("Cyclic or unavailable route")
        msg["path"] = path + [self.info["id"]]
        # During shutdown downstream peers still need to see the host's final status.
        if self.upstream_done and msg["op"] == "take":
            return {"state": "done"}
        reply = self.route.rpc(self.ctx, msg)
        if msg["op"] == "probe":
            reply["hops"].insert(0, self.info["name"])
        return reply

    def run(self):
        ips = [i["ip"] for i in net.interfaces()]
        self.log("Looking for a coordinator")
        with contextlib.ExitStack() as stack:
            if not self.manual:
                self.discovery = stack.enter_context(
                    contextlib.closing(net.Discovery(self.key, ips))
                )
                self.stop.wait(1.6)
            deadline = time.monotonic() + 15
            while not self.stop.is_set():
                mode = self.choose()
                if mode:
                    break
                if time.monotonic() > deadline:
                    raise ConnectionError(
                        "No matching host. Check the key, firewall and network or enter its IP."
                    )
                self.stop.wait(1)
            else:
                return
            if self.relay and mode != "direct":
                stack.enter_context(
                    net.listen(ips, self.key, net.RELAY, self.forward, self.log)
                )
                self.log("Relay enabled on port 8943")
            self.update(status="running", message="Connected")
            heartbeat_stop = threading.Event()
            stack.callback(heartbeat_stop.set)
            threading.Thread(
                target=self.heartbeat, args=(heartbeat_stop,), daemon=True
            ).start()
            request = None
            lost = None
            benchmark = time.monotonic()
            while not self.stop.is_set():
                try:
                    if (
                        not self.manual
                        and time.monotonic() - benchmark > 60
                        and request is None
                    ):
                        self.choose()
                        benchmark = time.monotonic()
                    reply = self.route.rpc(
                        self.ctx, request or dict(self.info, op="take")
                    )
                    lost = None
                except OSError:
                    if lost is None:
                        lost = time.monotonic()
                        self.log("Connection lost. Retrying available routes.")
                    if time.monotonic() - lost > 20:
                        raise ConnectionError(
                            "Coordinator unavailable. Check job status on the host."
                        )
                    self.stop.wait(0.8)
                    self.choose()
                    continue
                state = reply["state"]
                if state == "done":
                    self.upstream_done = True
                    self.log("Coordinator finished")
                    if self.relay and mode != "direct":
                        self.stop.wait(2)
                    return
                if state in ("failed", "stopped"):
                    raise RuntimeError(reply.get("message", "Coordinator stopped"))
                if state == "wait":
                    self.stop.wait(0.25)
                    continue
                if state == "work":
                    self.update(assigned=self.state["assigned"] + 1)
                    records = reply["task"]["count"]
                    request = compute(reply, self.info)
                elif state in ("saved", "stale"):
                    if state == "saved":
                        self.update(
                            completed=self.state["completed"] + 1,
                            records=self.state["records"] + records,
                        )
                    else:
                        self.log("Batch already committed or reassigned")
                    request = None
                else:
                    raise ValueError("Unexpected host response")
