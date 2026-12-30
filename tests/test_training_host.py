"""Integration checks for the desktop training scheduler and version negotiation."""

import contextlib
import json
import time
from pathlib import Path

import pytest
import yaml

import engine
import network


@pytest.fixture
def host(tmp_path, monkeypatch):
    monkeypatch.setattr(network, "listen", lambda *a: contextlib.nullcontext())
    monkeypatch.setattr(network, "interfaces", lambda: [{"ip": "127.0.0.1"}])
    examples = Path(__file__).resolve().parents[1] / "examples"
    cfg = yaml.safe_load((examples / "train.yaml").read_text())
    cfg.update(
        input=str(examples / "training.csv"),
        epochs=4,
        network=dict(min_workers=2, local=True),
    )
    obj = engine.Coordinator(*engine.prepare(yaml.safe_dump(cfg), tmp_path, {})).start()
    try:
        until = time.monotonic() + 4
        while not obj.snapshot().get("waiting") and time.monotonic() < until:
            time.sleep(0.01)
        assert obj.snapshot()["waiting"]
        yield obj
    finally:
        obj.stop.set()
        assert obj.done.wait(4)


def test_incompatible_worker_cannot_consume_training_batch(host):
    reply = host.request(dict(op="take", id="old"), "127.0.0.1")
    assert reply["state"] == "failed" and "1.1" in reply["message"]
    assert not host.peers and not host.pending
    host.resume.set()
    assert host.done.wait(6)
    state = host.snapshot()
    assert state["status"] == "complete", state["message"]
    assert state["progress"]["epoch"] == 4
    assert state["report"] == json.loads((host.spec.output / "report.json").read_text())
    assert state["assigned"] == state["completed"]
    assert state["written"] == 18


def test_stop_during_pairing(host):
    host.stop.set()
    assert host.done.wait(4)
    assert host.snapshot()["status"] == "stopped"
    assert not host.spec.output.exists()
    assert not host.spec.checkpoint.exists()
