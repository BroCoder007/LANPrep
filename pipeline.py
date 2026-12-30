"""Allowlisted local transforms and coordinator-only ordered, global reductions."""

import base64
import csv
import io
import json
import math
import os
import re
import sqlite3
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml
from PIL import Image, ImageOps

MAX_BYTES = 32 * 1024**2
MAX_PIXELS = 32_000_000
csv.field_size_limit(MAX_BYTES)
CLEAN = {
    "trim",
    "lowercase",
    "uppercase",
    "drop_blank",
    "normalize_whitespace",
    "strip_html",
}
IMAGE_OPS = {"resize", "grayscale", "auto_orient", "flip_horizontal"}
EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
FORMATS = {"csv", "jsonl", "text", "images"}
GLOBAL = {"dedup", "minmax"}


class _JobLoader(yaml.SafeLoader):
    """Keep the job language small. Duplicate keys can silently change a pipeline."""

    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise ValueError("YAML aliases are unsupported")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep)
        if len(mapping) != len(node.value):
            raise ValueError("Duplicate key in YAML")
        return mapping


def load_yaml(text):
    if not isinstance(text, str) or len(text) > 65536:
        raise ValueError("Expected YAML up to 65,536 characters")
    try:
        cfg = yaml.load(text, Loader=_JobLoader)
    except (yaml.YAMLError, RecursionError) as error:
        raise ValueError(f"Invalid YAML: {error}") from error
    if not isinstance(cfg, dict):
        raise TypeError("Expected a YAML mapping")
    return cfg


def _limit(n, name, maximum):
    if type(n) is not int or not 1 <= n <= maximum:
        raise ValueError(f"{name} must be an integer from 1 to {maximum}")
    return n


def _validate_steps(steps, fmt, columns=None, worker=False):
    if not isinstance(steps, list) or len(steps) > 64 or (not steps and not worker):
        raise ValueError("Supply a list of 1–64 steps")
    if not isinstance(fmt, str) or fmt not in FORMATS:
        raise ValueError("format must be csv, text, jsonl or images")
    allowed = IMAGE_OPS if fmt == "images" else CLEAN | {"dedup"}
    if fmt in {"jsonl", "text"}:
        allowed = allowed | {"tokenize"}
    if fmt in {"csv", "jsonl"}:
        allowed = allowed | {"minmax"}
    if worker:
        allowed = allowed - GLOBAL
    seen = set()
    for step in steps:
        if not isinstance(step, dict) or len(step) != 1:
            raise ValueError("Specify one operation per step")
        op, args = next(iter(step.items()))
        if op not in allowed:
            raise ValueError(f"Unknown {fmt} operation {op!r}")
        if "minmax" in seen or ("dedup" in seen and op != "minmax"):
            raise ValueError(
                "Place dedup and minmax once each at the end, in that order"
            )
        seen.add(op)
        if op == "resize":
            if not isinstance(args, dict) or set(args) != {"width", "height"}:
                raise ValueError("resize requires width and height")
            for name, size in args.items():
                _limit(size, name, 8192)
            if args["width"] * args["height"] > MAX_PIXELS:
                raise ValueError("Resize exceeds 32 megapixels")
        elif fmt in {"text", "images"}:
            if args is not True:
                raise ValueError(f"Expected {op}: true")
        else:
            if (
                not isinstance(args, list)
                or not args
                or any(not isinstance(k, str) or not k for k in args)
            ):
                raise ValueError(
                    f"{op} needs a list of column names, e.g. [name, city]"
                )
            if len(set(args)) != len(args):
                raise ValueError(f"Repeated column in {op}")
            if columns is not None and set(args) - set(columns):
                raise ValueError(
                    f"Unknown column(s) for {op}: {set(args) - set(columns)}"
                )


def _encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _size(value):
    return len(_encode(value).encode("utf-8"))


class _PlainText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden = True
        elif tag in ("br", "div", "p", "li", "h1", "h2", "h3"):
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = False

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _clean(op, value):
    if value is None:
        return value
    if not isinstance(value, str):
        raise TypeError(f"{op} needs string values")
    if op == "strip_html":
        parser = _PlainText()
        parser.feed(value)
        parser.close()
        return "".join(parser.parts).replace("\n", " ").replace("\r", " ")
    if op == "tokenize":
        return re.findall(r"\w+|[^\s\w]", value)
    if op == "normalize_whitespace":
        return " ".join(value.split())
    return {"trim": str.strip, "uppercase": str.upper, "lowercase": str.lower}[op](
        value
    )


def _image(data, steps):
    with Image.open(
        io.BytesIO(base64.b64decode(data, validate=True)),
        formats=["JPEG", "PNG", "WEBP", "BMP"],
    ) as source:
        if source.width * source.height > MAX_PIXELS:
            raise ValueError("Source image exceeds 32 megapixels")
        im = source.convert("RGBA" if source.has_transparency_data else "RGB")
        for step in steps:
            op, args = next(iter(step.items()))
            if op == "resize":
                im = im.resize(
                    (args["width"], args["height"]), Image.Resampling.LANCZOS
                )
            elif op == "auto_orient":
                im = ImageOps.exif_transpose(im)
            elif op == "flip_horizontal":
                im = ImageOps.mirror(im)
            elif op == "grayscale":
                im = im.convert("LA" if "A" in im.getbands() else "L")
        out = io.BytesIO()
        im.info.clear()
        im.save(out, format="PNG")
        return base64.b64encode(out.getvalue()).decode("ascii")


def transform(task):
    """Execute a batch in memory. No paths, code or executable names are accepted."""
    fmt, steps, rows = task["format"], task["steps"], task["rows"]
    _validate_steps(steps, fmt, worker=True)
    if (
        not isinstance(rows, list)
        or len(rows) != task["count"]
        or _size(task) > MAX_BYTES
    ):
        raise ValueError("Invalid batch")
    result = {"rows": []}
    size = _size(result)
    for source in rows:
        if fmt == "images":
            value = _image(source, steps)
        else:
            if not isinstance(source, dict):
                raise ValueError("Expected a record")
            value = source.copy()
            for step in steps:
                op, args = next(iter(step.items()))
                cols = ["text"] if fmt == "text" else args
                if op == "drop_blank":
                    if any(
                        value.get(k) is None or not str(value[k]).strip() for k in cols
                    ):
                        value = None
                        break
                    continue
                for k in cols:
                    if k not in value:
                        raise ValueError(f"Missing field {k!r} for {op}")
                    item = _clean(op, value[k])
                    value[k] = (
                        " ".join(item) if op == "tokenize" and fmt == "text" else item
                    )
            if value is None:
                continue
        size += _size(value) + 1
        if size > MAX_BYTES:
            raise ValueError(
                "Output exceeds 32 MiB. Reduce batch_rows or output dimensions."
            )
        result["rows"].append(value)
    return result


class Pipeline:
    def __init__(self, yaml_text: str, base_dir: Path):
        cfg = load_yaml(yaml_text)
        unknown = set(cfg) - {
            "format",
            "input",
            "output",
            "batch_rows",
            "lease_seconds",
            "steps",
        }
        if unknown:
            raise ValueError(f"Unknown job fields: {unknown}")
        for field in ("input", "output"):
            if not isinstance(cfg.get(field), str) or not cfg[field].strip():
                raise ValueError(f"Set {field} to a path")
        self.input = (Path(base_dir) / Path(cfg["input"]).expanduser()).resolve()
        self.output = (Path(base_dir) / Path(cfg["output"]).expanduser()).absolute()
        if os.path.lexists(self.output):
            raise FileExistsError(
                f"Choose a new output path. Already exists: {self.output}"
            )
        if not self.output.parent.is_dir():
            raise ValueError(
                f"Output parent folder does not exist: {self.output.parent}"
            )
        directory = self.input.is_dir()
        self.format = cfg.get(
            "format",
            "images"
            if directory
            else {".jsonl": "jsonl", ".txt": "text"}.get(
                self.input.suffix.lower(), "csv"
            ),
        )
        if self.format == "images":
            if not directory:
                raise ValueError(f"Choose an image folder: {self.input}")
            if self.output.resolve().is_relative_to(self.input):
                raise ValueError("Choose an output folder outside the input tree")
        elif not self.input.is_file():
            raise ValueError(f"Choose an existing input file: {self.input}")
        self.batch_rows = _limit(
            cfg.get("batch_rows", 4 if directory else 500), "batch_rows", 100_000
        )
        self.lease_seconds = _limit(
            cfg.get("lease_seconds", 120), "lease_seconds", 86_400
        )
        self.columns = None
        if self.format == "csv":
            with self.input.open("r", encoding="utf-8-sig", newline="") as f:
                self.columns = next(csv.reader(f, strict=True), [])
            if (
                not self.columns
                or "" in self.columns
                or len(set(self.columns)) != len(self.columns)
            ):
                raise ValueError("CSV needs unique, nonempty column names")
        steps = cfg.get("steps")
        _validate_steps(steps, self.format, self.columns)
        self.steps = [s for s in steps if not GLOBAL.intersection(s)]
        self.dedup = next((s["dedup"] for s in steps if "dedup" in s), None)
        if self.format == "text" and self.dedup:
            self.dedup = ["text"]
        self.minmax = next((s["minmax"] for s in steps if "minmax" in s), [])
        self._paths = []
        self._counts = []

    def _records(self):
        if self.format == "images":

            def fail(error):
                raise error

            for root, dirs, filenames in self.input.walk(on_error=fail):
                dirs[:] = sorted(d for d in dirs if not (root / d).is_junction())
                for filename in sorted(filenames):
                    path = root / filename
                    if (
                        path.suffix.lower() not in EXTENSIONS
                        or path.is_symlink()
                        or not path.is_file()
                    ):
                        continue
                    if path.stat().st_size > 24 * 1024**2:
                        raise ValueError(f"Image too large for transfer: {filename}")
                    # The coordinator alone owns the mapping to original relative names.
                    self._paths.append(path.relative_to(self.input))
                    yield base64.b64encode(path.read_bytes()).decode("ascii")
            if not self._paths:
                raise ValueError("No supported images in source folder")
            return
        with self.input.open("r", encoding="utf-8-sig", newline="") as f:
            if self.format == "csv":
                reader = csv.reader(f, strict=True)
                if next(reader, None) != self.columns:
                    raise ValueError("Input CSV header changed")
                for row in reader:
                    if len(row) != len(self.columns):
                        raise ValueError(
                            f"Invalid column count near line {reader.line_num}"
                        )
                    yield dict(zip(self.columns, row))
            else:
                for line_no, line in enumerate(f, 1):
                    if self.format == "text":
                        yield {"text": line.rstrip("\r\n")}
                    else:
                        try:
                            data = json.loads(line)
                        except ValueError as exc:
                            raise ValueError(
                                f"Invalid JSON on line {line_no}: {exc}"
                            ) from exc
                        if not isinstance(data, dict):
                            raise ValueError(
                                f"Expected a JSON object on line {line_no}"
                            )
                        yield data

    def batches(self):
        """Stream each input record once, keeping task boundaries below the wire cap."""
        self._paths.clear()
        self._counts.clear()
        batch = {"format": self.format, "steps": self.steps, "rows": [], "count": 0}
        overhead = _size(batch) + 16
        size = overhead
        for item in self._records():
            cost = _size(item) + 1
            if cost + overhead > MAX_BYTES:
                raise ValueError("Single record exceeds the 32 MiB transfer limit")
            if batch["count"] and (
                size + cost > MAX_BYTES or batch["count"] >= self.batch_rows
            ):
                self._counts.append(batch["count"])
                yield batch
                batch = dict(batch, rows=[], count=0)
                size = overhead
            batch["rows"].append(item)
            batch["count"] += 1
            size += cost
        if batch["count"]:
            self._counts.append(batch["count"])
            yield batch

    def _ordered(self, results):
        """Check cardinality before publishing anything, including all-dropped results."""
        seen = 0
        for packet in results:
            if seen >= len(self._counts) or not isinstance(packet, dict):
                raise ValueError("Unexpected batch result")
            expected = self._counts[seen]
            rows = packet.get("rows")
            if (
                not isinstance(rows, list)
                or len(rows) > expected
                or _size(packet) > MAX_BYTES
            ):
                raise ValueError("Invalid batch result")
            if len(rows) < expected and not any(
                "drop_blank" in step for step in self.steps
            ):
                raise ValueError("Incomplete batch result")
            for row in rows:
                if self.format == "images":
                    if not isinstance(row, str):
                        raise ValueError("Expected a PNG image")
                elif not isinstance(row, dict):
                    raise ValueError("Expected a record")
                elif self.format == "csv" and (
                    row.keys() != set(self.columns)
                    or not all(isinstance(v, str) for v in row.values())
                ):
                    raise ValueError("Invalid CSV result")
                elif self.format == "text" and (
                    set(row) != {"text"}
                    or not isinstance(row["text"], str)
                    or "\r" in row["text"]
                    or "\n" in row["text"]
                ):
                    raise ValueError("Expected a single line of text")
                yield row
            seen += 1
        if seen != len(self._counts):
            raise ValueError("Missing batch result")

    def _reduce(self, records, folder):
        # Exact keys on disk rather than a growing set of hashes in memory.
        db = sqlite3.connect(folder / "keys.db") if self.dedup else None
        minima, maxima = {}, {}
        spool_path = folder / "records.jsonl"
        try:
            if db:
                db.execute("CREATE TABLE seen(key TEXT PRIMARY KEY) WITHOUT ROWID")
            with spool_path.open("w", encoding="utf-8") as spool:
                for row in records:
                    if db:
                        missing = set(self.dedup).difference(row)
                        if missing:
                            raise ValueError(f"Missing field(s) for dedup: {missing}")
                        key = json.dumps(
                            [row[k] for k in self.dedup],
                            sort_keys=True,
                            ensure_ascii=False,
                        )
                        if not db.execute(
                            "INSERT OR IGNORE INTO seen VALUES (?)", (key,)
                        ).rowcount:
                            continue
                    if not self.minmax:
                        yield row
                        continue
                    for k in self.minmax:
                        try:
                            if isinstance(row[k], bool):
                                raise TypeError()
                            v = float(row[k])
                            if not math.isfinite(v):
                                raise ValueError()
                        except (KeyError, ValueError, TypeError, OverflowError) as exc:
                            raise ValueError(
                                f"minmax requires a finite number in {k!r}"
                            ) from exc
                        minima[k], maxima[k] = (
                            min(minima.get(k, v), v),
                            max(maxima.get(k, v), v),
                        )
                        row[k] = v
                    spool.write(_encode(row) + "\n")
        finally:
            if db:
                db.close()
        if self.minmax:
            with spool_path.open("r", encoding="utf-8") as spool:
                for line in spool:
                    row = json.loads(line)
                    for k in self.minmax:
                        span = maxima[k] - minima[k]
                        if not math.isfinite(span):
                            raise ValueError(
                                f"minmax range exceeds floating-point limits in {k!r}"
                            )
                        row[k] = (row[k] - minima[k]) / span if span else 0.0
                    yield row

    def _merge_images(self, rows, stage, check):
        stage.mkdir()
        count = 0
        for i, encoded in enumerate(rows):
            relative = self._paths[i]
            target = stage / relative.with_name(relative.name + ".png")
            target.parent.mkdir(exist_ok=True, parents=True)
            buf = base64.b64decode(encoded, validate=True)
            with Image.open(io.BytesIO(buf), formats=["PNG"]) as im:
                if im.width * im.height > MAX_PIXELS:
                    raise ValueError("Result exceeds 32 megapixels")
                im.verify()
            with target.open("xb") as f:
                f.write(buf)
            count += 1
        if os.path.lexists(self.output):
            raise FileExistsError(self.output)
        check()
        stage.rename(self.output)
        return count

    def merge(self, results, cancelled=None):
        """Merge ordered results in private staging and publish only after validation."""

        def check():
            if cancelled is not None and cancelled():
                raise InterruptedError("Cancelled during merge")

        def packets():
            for item in results:
                check()
                yield item

        check()
        with TemporaryDirectory(
            prefix=".lanprep-", dir=self.output.parent
        ) as workspace:
            folder = Path(workspace)
            stage = folder / "complete"
            rows = self._ordered(packets())
            if self.format == "images":
                return self._merge_images(rows, stage, check)
            count = 0
            if self.dedup or self.minmax:
                rows = self._reduce(rows, folder)
            with stage.open("w", newline="", encoding="utf-8") as f:
                if self.format == "csv":
                    writer = csv.DictWriter(f, fieldnames=self.columns)
                    writer.writeheader()
                for row in rows:
                    if count % 1024 == 0:
                        check()
                    if self.format == "csv":
                        writer.writerow(row)
                    elif self.format == "text":
                        f.write(row["text"] + "\n")
                    else:
                        f.write(_encode(row) + "\n")
                    count += 1
            check()
            if os.name == "nt":
                # Windows rename fails on collisions, even on volumes without hard links.
                stage.rename(self.output)
            else:
                os.link(stage, self.output)
            return count
