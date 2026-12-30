"""LANPrep desktop entry point. The control surface is loopback-only."""

import json
import os
import queue
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml

import engine
import network
import pipeline

VERSION = "1.1.0"
ROOT = Path(__file__).resolve().parent
if sys.platform == "darwin":
    USER_DATA = Path.home() / "Library/Application Support"
else:
    USER_DATA = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
DATA = Path(os.environ.get("LOCALAPPDATA", USER_DATA)) / "LANPrep" / "Examples"
DIALOGS = queue.Queue()


def sample():
    DATA.mkdir(parents=True, exist_ok=True)
    text = (ROOT / "examples/job.yaml").read_text(encoding="utf-8")
    for src in (ROOT / "examples").rglob("*"):
        dst = DATA / src.relative_to(ROOT / "examples")
        if (
            src.is_file()
            and not dst.exists()
            and src.suffix in (".csv", ".jsonl", ".txt", ".png", ".yaml")
        ):
            dst.parent.mkdir(parents=True, exist_ok=True)
            with dst.open("xb") as f:
                f.write(src.read_bytes())
    output = DATA / "cleaned.csv"
    n = 2
    while output.exists():
        output = DATA / f"cleaned-{n}.csv"
        n += 1
    return text.replace("output: cleaned.csv", "output: " + output.name)


def ml_examples():
    recipes = {}
    for field, filename in (("training", "train.yaml"), ("prediction", "predict.yaml")):
        path = ROOT / "examples" / filename
        cfg = pipeline.load_yaml(path.read_text(encoding="utf8"))
        out = Path(cfg["output"])
        n = 1
        while (DATA / cfg["output"]).exists() or (
            DATA / (cfg["output"] + ".checkpoint.json")
        ).exists():
            n += 1
            cfg["output"] = f"{out.stem}-{n}{out.suffix}"
        recipes[field] = dump(cfg)
    return recipes


def dump(cfg):
    return yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False, width=120)


def dialog(kind):
    # Pickers must run on the main thread.
    import tkinter as tk
    from tkinter import filedialog

    parent = tk.Tk()
    parent.withdraw()
    parent.attributes("-topmost", True)
    common = dict(parent=parent, title="LANPrep · " + kind.title())
    if kind in ("directory", "folder"):
        path = filedialog.askdirectory(**common, mustexist=True)
    elif kind in ("save", "output"):
        path = filedialog.asksaveasfilename(
            **common, defaultextension=".yaml" if kind == "save" else ""
        )
    elif kind == "yaml":
        path = filedialog.askopenfilename(
            **common, filetypes=[("Pipeline", "*.yaml *.yml")]
        )
    else:
        path = filedialog.askopenfilename(**common)
    parent.destroy()
    return path


def pick(kind, data):
    if kind not in (
        "directory",
        "folder",
        "save",
        "output",
        "input",
        "yaml",
        "model",
        "resume",
    ):
        raise ValueError("Unknown dialog type")
    answer = queue.Queue()
    DIALOGS.put((kind, answer))
    selected = answer.get()
    if isinstance(selected, Exception):
        raise selected
    if not selected:
        return dict(path="")
    path = Path(selected)
    if kind == "directory":
        path = path / ("trained" if data.get("suffix") == "trained" else "processed")
    result = dict(path=str(path), base=str(path.parent))
    if kind == "yaml":
        if path.stat().st_size > 262144:
            raise ValueError("Choose a smaller YAML file.")
        result["yaml"] = path.read_text(encoding="utf-8-sig")
    elif kind == "save":
        text = data["yaml"]
        if data.get("base") and Path(data["base"]) != path.parent:
            cfg = pipeline.load_yaml(text)
            fields = ["input", "output", "resume"]
            if cfg.get("format") == "predict":
                fields.append("model")
            for field in fields:
                if isinstance(cfg.get(field), str):
                    cfg[field] = str(Path(data["base"]) / Path(cfg[field]).expanduser())
            text = dump(cfg)
        path.write_text(text, encoding="utf8")
    elif "yaml" in data:
        cfg = pipeline.load_yaml(data["yaml"])
        field = {"folder": "input", "directory": "output"}.get(kind, kind)
        cfg[field] = str(path)
        result["yaml"] = dump(cfg)
    return result


class Desktop:
    def __init__(self):
        self.session = engine.Session()
        self.guard = threading.Lock()
        self.picker = threading.Lock()
        self.quitting = False
        self.last = time.monotonic()
        self.token = secrets.token_urlsafe(32)

    def api(self, action, body):
        self.last = time.monotonic()
        if action == "info":
            return dict(
                name=socket.gethostname(),
                version=VERSION,
                interfaces=network.interfaces(),
                sample=sample(),
                base=str(DATA),
                **ml_examples(),
            )
        if action == "state":
            return self.session.snapshot()
        if action in ("pick", "save"):
            with self.picker:
                return pick("save" if action == "save" else body["kind"], body)
        if action == "open":
            snapshot = self.session.snapshot()
            if snapshot["status"] != "complete" or not snapshot["output"]:
                raise ValueError("No completed output.")
            out = Path(snapshot["output"])
            folder = out if out.is_dir() else out.parent
            if sys.platform == "win32":
                os.startfile(folder)
            else:
                subprocess.Popen(
                    ["open" if sys.platform == "darwin" else "xdg-open", str(folder)]
                )
            return {}
        with self.guard:
            if action == "resume" and self.session.role == "host":
                self.session.resume.set()
                return {}
            if action in ("quit", "stop"):
                if self.session.state["status"] == "merging":
                    raise ValueError(
                        "Finishing output. Wait for the merge to complete."
                    )
                self.session.stop.set()
                if action == "quit":
                    self.quitting = True
                return {}
            if action == "validate":
                job, _ = engine.prepare(body["yaml"], body["base"], {})
                return dict(
                    input=str(job.input), output=str(job.output), format=job.format
                )
            if not self.session.done.is_set() or self.quitting:
                raise ValueError(
                    "A session is active. Stop it before starting another."
                )
            if action == "start":
                opts = {k: body[k] for k in ("mode", "local", "ips")}
                spec, options = engine.prepare(body["yaml"], body["base"], opts)
                self.session = engine.Coordinator(spec, options).start()
            elif action == "join":
                self.session = engine.Worker(
                    body["key"],
                    body["name"],
                    body.get("host", ""),
                    body.get("relay", False),
                ).start()
            else:
                raise ValueError("Unknown action")
            return {}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, data, mime="application/json"):
        if not isinstance(data, bytes):
            data = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        )
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?")[0].lstrip("/") or "index.html"
        mime = {
            ".svg": "image/svg+xml",
            ".css": "text/css",
            ".js": "application/javascript",
            ".html": "text/html; charset=utf-8",
        }
        file = ROOT / "ui" / path
        if (
            path not in ("index.html", "logo.svg", "mesh.svg", "style.css", "app.js")
            or not file.is_file()
        ):
            return self.reply(404, {})
        self.reply(200, file.read_bytes(), mime[file.suffix])

    def do_POST(self):
        app = self.server.app
        host = f"127.0.0.1:{self.server.server_port}"
        if (
            self.headers.get("Host") != host
            or self.headers.get("Origin", "http://" + host) != "http://" + host
            or not secrets.compare_digest(self.headers.get("X-LANPrep", ""), app.token)
            or not self.path.startswith("/api/")
        ):
            return self.reply(403, {"error": "Open LANPrep from its desktop shortcut."})
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if not (0 < n <= 1024**2):
                raise ValueError("Expected JSON up to 1 MiB")
            data = app.api(self.path[5:], json.loads(self.rfile.read(n)))
        except Exception as exc:
            return self.reply(400, dict(error=str(exc) or type(exc).__name__))
        self.reply(200, data)


def launch(url):
    if sys.platform == "win32":
        for var in ("ProgramFiles(x86)", "ProgramFiles", "LocalAppData"):
            edge = (
                Path(os.environ.get(var, "C:/"))
                / "Microsoft/Edge/Application/msedge.exe"
            )
            if edge.is_file():
                subprocess.Popen([str(edge), "--app=" + url, "--window-size=1240,900"])
                return
    if sys.platform == "darwin":
        subprocess.Popen(["/usr/bin/open", url])
        return
    if not webbrowser.open(url):
        raise RuntimeError("No web browser available")


def main():
    # Relaunching the shortcut restores an active job even after closing its window.
    headless = "--headless" in sys.argv
    session_dir = DATA.parent
    session_dir.mkdir(parents=True, exist_ok=True)
    record = session_dir / (
        f"test-{os.getpid()}.url.txt" if headless else "active.url.txt"
    )
    if not headless and record.is_file():
        existing = record.read_text(encoding="utf8")
        if re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}/#[a-zA-Z0-9_-]{43}", existing):
            base, token = existing.split("#")
            try:
                req = urllib.request.Request(
                    base + "api/state", b"{}", {"X-LANPrep": token}
                )
                with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                    req, timeout=2
                ) as res:
                    json.load(res)
            except (OSError, ValueError):
                pass
            else:
                launch(existing)
                return
    try:
        serve(record, headless)
    finally:
        record.unlink(missing_ok=True)


def serve(record, headless):
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        app = server.app = Desktop()
        url = f"http://127.0.0.1:{server.server_port}/#{app.token}"
        with record.open("w", encoding="utf8") as f:
            if os.name != "nt":
                os.chmod(record, 0o600)
            f.write(url)
        if headless:
            if sys.stdout is not None:
                print(url, flush=True)
        else:
            launch(url)
        server.timeout = 0.45
        while not app.quitting:
            server.handle_request()
            if not DIALOGS.empty():
                kind, answer = DIALOGS.get()
                try:
                    answer.put(dialog(kind))
                except Exception as exc:
                    answer.put(exc)
            if (
                time.monotonic() - app.last > 120
                and app.session.done.is_set()
                and not app.picker.locked()
            ):
                break
        if app.quitting:
            time.sleep(0.25)
            app.session.done.wait(6)


if __name__ == "__main__":
    main()
