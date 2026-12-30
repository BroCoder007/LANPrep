"""End-to-end transport and scheduler checks, isolated to IPv4 loopback."""

import contextlib
import secrets
import socket
import time

import pytest

import engine
import network as net
from engine import Coordinator, Worker

IP = "127.0.0.1"


@pytest.fixture
def cluster(tmp_path, monkeypatch):
    monkeypatch.setattr(
        net, "interfaces", lambda: [{"ip": IP, "name": "loopback", "speed": 0}]
    )
    # Avoid colliding with a running copy on the normal ports.
    with socket.socket() as first, socket.socket() as second:
        for listener, role in [(first, "HOST"), (second, "RELAY")]:
            listener.bind((IP, 0))
            monkeypatch.setattr(net, role, listener.getsockname()[1])

    (tmp_path / "data.txt").write_text("one\ntwo\nthree\nfour\n")
    job, opts = engine.prepare(
        "input: data.txt\noutput: result.txt\nbatch_rows: 1\nsteps: [{uppercase: true}]\n"
        "network: {mode: ring, local: false}",
        tmp_path,
        {},
    )
    host = Coordinator(job, opts).start()
    try:
        until = time.monotonic() + 12
        while host.snapshot()["status"] == "starting" and time.monotonic() < until:
            time.sleep(0.02)
        assert host.snapshot()["status"] == "running", host.snapshot()["message"]
        yield host
    finally:
        host.stop.set()
        assert host.done.wait(10)


def test_discovery_relay_and_recovery(cluster):
    host = cluster
    upstream = net.Endpoint(IP, net.HOST)
    with pytest.raises(OSError):
        upstream.rpc(
            net.tls(secrets.token_bytes(32), False), {"op": "probe"}, timeout=3
        )

    # Let the first worker's lease expire, then assign the same batch to another peer.
    first = Worker(host.key.hex(), "first")
    retry = Worker(host.key.hex(), "retry")
    for peer in (first, retry):
        peer.info.update(via="Direct", mbps=0)
    abandoned = upstream.rpc(first.ctx, dict(first.info, op="take"))
    with host.lock:
        host.pending[abandoned["index"]]["until"] = time.monotonic() - 1
    replacement = upstream.rpc(retry.ctx, dict(retry.info, op="take"))
    assert replacement["index"] == abandoned["index"]
    assert replacement["token"] != abandoned["token"]
    obsolete = upstream.rpc(first.ctx, engine.compute(abandoned, first.info))
    assert obsolete["state"] == "stale"
    result = engine.compute(replacement, retry.info)
    assert upstream.rpc(retry.ctx, result)["state"] == "saved"
    assert upstream.rpc(retry.ctx, result)["state"] == "stale"

    # Keep a relay online throughout the test so a tiny four-line job can exercise
    # the real discovery, route selection, TLS forwarding and worker loop.
    retry.route = upstream
    node = Worker(host.key.hex(), "downstream")
    with net.listen([IP], host.key, net.RELAY, retry.forward, retry.log):
        endpoint = net.Endpoint(IP, net.RELAY)
        assert net.probe(endpoint, node.ctx, node.info["id"])["hops"] == 1
        with pytest.raises(OSError):
            net.probe(endpoint, node.ctx, retry.info["id"])
        with contextlib.closing(net.Discovery(host.key, [IP])) as discovery:
            until = time.monotonic() + 8
            while (
                not {upstream, endpoint}.issubset(discovery.candidates())
                and time.monotonic() < until
            ):
                time.sleep(0.05)
            assert {upstream, endpoint}.issubset(discovery.candidates())
        node.start()
        try:
            assert node.done.wait(18)
            status = node.snapshot()
            assert status["status"] == "complete", status["message"]
            assert node.route == endpoint
            assert status["records"] == 3
        finally:
            node.stop.set()
    assert host.done.wait(10)
    state = host.snapshot()
    assert state["status"] == "complete", state["message"]
    assert state["assigned"] == state["completed"] == state["written"] == 4
    assert host.spec.output.read_text() == "ONE\nTWO\nTHREE\nFOUR\n"


def test_local_worker_and_bad_input(tmp_path, monkeypatch):
    monkeypatch.setattr(net, "interfaces", lambda: [{"ip": IP}])
    # This test only covers the local path. Use no sockets or service announcements.
    monkeypatch.setattr(net, "listen", lambda *args: contextlib.nullcontext())
    data = tmp_path / "source.csv"
    data.write_text("name\nx\ny\n")
    text = "input: source.csv\noutput: result.csv\nsteps: [{uppercase: [name]}]"
    job, opts = engine.prepare(text, tmp_path, {})
    host = Coordinator(job, opts).start()
    assert host.done.wait(5)
    assert host.snapshot()["status"] == "complete"
    assert job.output.read_text() == "name\nX\nY\n"
    data.write_text("name\nx\ny,z\n")
    job, opts = engine.prepare(text.replace("result.csv", "other.csv"), tmp_path, {})
    host = Coordinator(job, opts).start()
    assert host.done.wait(5)
    assert host.snapshot()["status"] == "error"
    assert not job.output.exists()


def test_wire_limits_and_roundtrip(monkeypatch):
    message = {"data": "a" * 10000}
    packet = net.encode(message)
    assert packet[:1] == b"Z" and net.decode(packet) == message
    for malformed in [b"", b"?", b"J[]", packet[:-4]]:
        with pytest.raises(ValueError):
            net.decode(malformed)
    monkeypatch.setattr(net, "MAX", 50)
    with pytest.raises(ValueError):
        net.decode(packet)
    with pytest.raises(ValueError):
        net.encode(message)


def test_route_mode_and_fallback(monkeypatch):
    direct = net.Endpoint(IP, net.HOST)
    relay = net.Endpoint(IP, net.RELAY)

    class Links:
        def candidates(self):
            return {direct, relay}

    failed = set()
    mode = "auto"

    def probe(endpoint, *_):
        if endpoint in failed:
            raise ConnectionError("Link disconnected")
        via = endpoint == relay
        return {
            "hops": int(via),
            "mode": mode,
            "via": "Relay" if via else "Direct",
            "ip": IP,
            "mbps": 120 if via else 250,
        }

    monkeypatch.setattr(net, "probe", probe)
    worker = Worker(secrets.token_hex(32), "client")
    worker.discovery = Links()
    assert worker.choose() == "auto" and worker.route == direct
    failed.add(direct)
    assert worker.choose() == "auto" and worker.route == relay
    failed.clear()
    mode = "ring"
    assert worker.choose() == "ring" and worker.route == relay
    failed.add(relay)
    assert worker.choose() == "ring" and worker.route == direct


def test_listener_restart_and_collision():
    with net.Listener((IP, 0), None, None) as first:
        addr = first.server_address
        with pytest.raises(OSError), net.Listener(addr, None, None):
            pass
        # Server initiates close, leaving the accepted socket in TIME_WAIT.
        with socket.create_connection(addr, timeout=3) as client:
            accepted, _ = first.socket.accept()
            accepted.close()
            assert client.recv(1) == b""
    with net.Listener(addr, None, None) as second:
        assert second.server_address == addr
