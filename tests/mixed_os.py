"""A single split training round exchanged across three native operating systems.

CI runners have no shared LAN. File artifacts carry our exact framed packets
between them. Each OS also runs its real worker over an authenticated local
socket. No user data, credentials or persistent network services are involved.
"""

import io
import json
import math
import platform
import secrets
import sys
from pathlib import Path

import yaml

import engine
import network as net
import pipeline

IP = "127.0.0.1"
SYSTEMS = ("Windows", "Darwin", "Linux")
PARTS = Path("exchange")


def pack(message):
    stream = io.BytesIO()
    net.send(stream, net.encode(message))
    return stream.getvalue()


def unpack(blob):
    return net.decode(net.receive(io.BytesIO(blob)))


def first_round():
    cfg = pipeline.load_yaml(Path("examples/train.yaml").read_text(encoding="utf8"))
    cfg.update(epochs=3, batch_rows=7, output="../exchange/mixed-model")
    spec, options = engine.prepare(yaml.safe_dump(cfg), "examples", {})
    host = engine.Coordinator(spec, options)
    rounds = spec.rounds()
    tasks = list(next(rounds))
    assert len(tasks) >= len(SYSTEMS)
    return host, rounds, tasks


def prepare():
    PARTS.mkdir(exist_ok=True)
    _, rounds, tasks = first_round()
    for i, task in enumerate(tasks):
        packet = dict(state="work", index=i, token=f"fixture-{i}", task=task)
        (PARTS / f"{SYSTEMS[i % 3]}-{i}.task").write_bytes(pack(packet))
    print("Initial round batches", len(tasks))
    rounds.close()


def worker():
    system = platform.system()
    requests = sorted(PARTS.glob(f"{system}-*.task"))
    assert requests
    key = secrets.token_bytes(32)
    outstanding = {}

    def dispatch(msg, ip):
        if msg["op"] == "probe":
            return dict(mode="direct", padding="y" * net.PROBE, hops=[])
        if msg["op"] == "take":
            if not requests:
                return dict(state="done")
            item = unpack(requests.pop().read_bytes())
            outstanding[item["index"]] = item["token"]
            return item
        if msg["op"] == "heartbeat":
            return dict(state="ok")
        assert msg["op"] == "submit" and msg["system"] == system
        assert outstanding.pop(msg["index"]) == msg["token"]
        assert "result" in msg, msg.get("failure")
        (PARTS / f"{system}-{msg['index']}.result").write_bytes(pack(msg))
        return dict(state="saved")

    with net.Listener((IP, 0), net.tls(key, True), dispatch) as listener:
        import threading

        threading.Thread(target=listener.serve_forever, daemon=True).start()
        try:
            peer = engine.Worker(key.hex(), system, host=IP)
            peer.manual = net.Endpoint(*listener.server_address)
            peer.start()
            assert peer.done.wait(40)
            assert peer.state["status"] == "complete", peer.state["message"]
            assert not outstanding and not requests
            print(system, peer.state["completed"], "authenticated submissions")
        finally:
            listener.shutdown()


def compare(left, right):
    if isinstance(left, float):
        assert math.isclose(left, right, rel_tol=1e-10, abs_tol=1e-10), (left, right)
    elif isinstance(left, dict):
        assert set(left) == set(right)
        for key in left:
            compare(left[key], right[key])
    elif isinstance(left, list):
        for a, b in zip(left, right, strict=True):
            compare(a, b)
    else:
        assert left == right


def merge():
    host, rounds, tasks = first_round()
    host.source = iter(tasks)
    host.folder = PARTS
    host.update(status="running")
    by_index = {}
    for file in PARTS.glob("*.result"):
        result = unpack(file.read_bytes())
        i = result["index"]
        assert i not in by_index and result["system"] == SYSTEMS[i % 3]
        compare(result["result"], engine.training.transform(tasks[i]))
        by_index[i] = result
    assert len(by_index) == len(tasks)
    for i in range(len(tasks)):
        peer = by_index[i]
        desc = {
            k: peer[k]
            for k in ("id", "name", "cores", "system", "capabilities", "via", "mbps")
        }
        assignment = host.request(dict(desc, op="take"), IP)
        assert assignment["index"] == i and peer["token"] == f"fixture-{i}"
        # The freshly reconstructed host must issue its own lease.
        peer["token"] = assignment["token"]
        assert host.request(peer, IP)["state"] == "saved"
    assert {p["system"] for p in host.peers.values()} == set(SYSTEMS)
    print(
        "Mixed round verified:",
        {p["system"]: p["batches"] for p in host.peers.values()},
    )
    batch = rounds.send(host.results())
    try:
        while True:
            batch = rounds.send(map(engine.training.transform, batch))
    except StopIteration:
        pass
    assert (host.spec.output / "model.json").is_file()
    print("Held-out metrics", json.dumps(host.spec.report["metrics"]))


if __name__ == "__main__":
    {"prepare": prepare, "worker": worker, "merge": merge}[sys.argv[1]]()
