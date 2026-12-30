"""Exercise a packaged build on loopback, without opening an app window."""

import json
import os
import subprocess
import sys
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import ProxyHandler, Request, build_opener


@contextmanager
def desktop(exe, folder):
    env = dict(os.environ, LOCALAPPDATA=str(folder))
    proc = subprocess.Popen([str(exe), "--headless"], env=env)
    # Windowed macOS apps can run the Python runtime in a child of the
    # PyInstaller bootloader. Each instance has its own temporary directory.
    session_dir = folder / "LANPrep"
    try:
        for _ in range(900):
            records = list(session_dir.glob("test-*.url.txt"))
            if len(records) == 1 and "#" in records[0].read_text():
                record = records[0]
                break
            assert proc.poll() is None, proc.returncode
            time.sleep(0.05)
        else:
            raise TimeoutError(f"No recorded app URL in {session_dir}: {records!r}")
        url, token = record.read_text().split("#")
        opener = build_opener(ProxyHandler({}))

        def call(action, **kwargs):
            req = Request(
                url + "api/" + action, json.dumps(kwargs).encode(), {"X-LANPrep": token}
            )
            with opener.open(req, timeout=15) as res:
                return json.load(res)

        yield call
        call("quit")
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def wait(call, status):
    for _ in range(300):
        state = call("state")
        if state["status"] == status:
            return state
        if state["status"] == "error":
            raise RuntimeError(state["message"])
        time.sleep(0.1)
    raise TimeoutError(state["status"])


def main(exe):
    with TemporaryDirectory() as folder, ExitStack() as stack:
        root = Path(folder)
        host, worker1, worker2 = [
            stack.enter_context(desktop(exe, root / str(i))) for i in range(3)
        ]
        info = host("info")
        opts = dict(base=info["base"], mode="auto", ips=["127.0.0.1"])
        host("start", yaml=info["sample"], local=True, **opts)
        assert wait(host, "complete")["written"] == 5
        print("Sample passed")
        src = root / "input.txt"
        src.write_text("hello\n" * 800)
        text = (
            "input: '"
            + src.as_posix()
            + "'\noutput: output.txt\nbatch_rows: 2\nsteps: [{uppercase: true}]"
        )
        host("start", yaml=text, local=False, **opts)
        key = wait(host, "running")["key"]
        for i, worker in enumerate((worker1, worker2)):
            worker("join", name="worker" + str(i), host="127.0.0.1", key=key)
        result = wait(host, "complete")
        assert result["written"] == 800 and result["completed"] == 400
        assert len(result["peers"]) == 2 and all(p["batches"] for p in result["peers"])
        assert Path(result["output"]).read_text() == "HELLO\n" * 800
        for worker in (worker1, worker2):
            wait(worker, "complete")
        # Start a fresh job immediately, while the previous TCP connections
        # may still be in TIME_WAIT on Windows.
        host("start", yaml=host("info")["sample"], local=True, **opts)
        assert wait(host, "complete")["written"] == 5
        print("Immediate restart passed")
        print("Two workers passed:", [p["batches"] for p in result["peers"]])
        # Both workers must join before the first distributed gradient is issued.
        training = info["training"].replace("epochs: 40", "epochs: 4")
        host(
            "start",
            yaml=training + "\nnetwork: {min_workers: 2}\n",
            local=False,
            **opts,
        )
        key = wait(host, "running")["key"]
        for i, worker in enumerate((worker1, worker2)):
            worker("join", name="ml" + str(i), host="127.0.0.1", key=key)
        trained = wait(host, "complete")
        for worker in (worker1, worker2):
            wait(worker, "complete")
        assert trained["written"] == 18 and len(trained["peers"]) == 2
        assert all(p["batches"] for p in trained["peers"])
        assert (Path(trained["output"]) / "model.json").is_file()
        print("Distributed training passed", trained["report"]["metrics"])
        host("start", yaml=info["prediction"], local=True, **opts)
        assert wait(host, "complete")["written"] == 120
        print("Model reload and prediction passed")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
