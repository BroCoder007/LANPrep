"""CPU training with synchronous gradient aggregation and JSON-only model files."""

import csv
import hashlib
import json
import math
import os
import random
from pathlib import Path
from statistics import fmean, pstdev
from tempfile import TemporaryDirectory

MAX_FRAME = 32 * 1024**2
MAX_WIDTH = 2048
MAX_CELLS = 10_000_000
MAX_ROWS = 500_000
MAX_TRIALS = 8
MAX_EPOCHS = 1000
COMMON = {"format", "input", "output", "batch_rows", "lease_seconds", "model"}
TRAIN = {
    "features",
    "categorical",
    "target",
    "epochs",
    "learning_rate",
    "learning_rates",
    "patience",
    "seed",
    "validation_fraction",
    "test_fraction",
    "l2",
    "resume",
}


def _json(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _number(x, name="number", low=-math.inf, high=math.inf):
    if type(x) not in (int, float) or not math.isfinite(x) or not low <= x <= high:
        raise ValueError(f"Expected a finite {name} between {low} and {high}")
    return float(x)


def _integer(x, name, high, low=1):
    if type(x) is not int or not low <= x <= high:
        raise ValueError(f"Expected {name} from {low} to {high}")
    return x


def _vector(seq, width):
    if not isinstance(seq, list) or len(seq) != width:
        raise ValueError("Unexpected vector dimensions")
    return [_number(v) for v in seq]


def _names(items, count):
    if (
        not isinstance(items, list)
        or len(items) != count
        or not all(isinstance(s, str) and s.strip() for s in items)
        or len(set(items)) != count
    ):
        raise ValueError("Expected distinct nonempty names")
    return items


def _standardize(values):
    return _number(fmean(values)), _number(pstdev(values)) or 1.0


def _load(path):
    if not path.is_file() or path.stat().st_size > MAX_FRAME:
        raise ValueError(f"Expected JSON file up to 32 MiB: {path}")
    obj = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(obj, dict):
        raise ValueError("Expected a JSON object")
    return obj


def _save(path, value):
    data = _json(value).encode()
    if len(data) > MAX_FRAME:
        raise ValueError("Model or checkpoint exceeds 32 MiB")
    path.write_bytes(data)


def _score(model, value):
    z = _number(value)
    if model == "linear":
        return z
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    e = math.exp(z)
    return e / (1.0 + e)


def _loss(model, z, y):
    if model == "linear":
        return (z - y) ** 2 / 2
    # Numerically stable binary cross-entropy, including very large logits.
    return max(z, 0) - y * z + math.log1p(math.exp(-abs(z)))


def transform(task):
    """Worker interface. No filenames, imported functions or executable models."""
    op, model = task["op"], task["model"]
    if (
        task.get("kind") != "ml"
        or op not in ("fit", "validation", "predict")
        or model not in ("logistic", "linear")
    ):
        raise ValueError("Unsupported ML task")
    count = _integer(task["count"], "count", 100_000)
    rows = task["x"]
    if (
        not isinstance(rows, list)
        or len(rows) != count
        or not isinstance(rows[0], list)
    ):
        raise ValueError("Missing feature rows")
    width = _integer(len(rows[0]), "width", MAX_WIDTH)
    if count * width > MAX_CELLS or len(_json(task).encode()) > MAX_FRAME:
        raise ValueError("ML task exceeds 32 MiB or feature limit")
    x = [_vector(row, width) for row in rows]
    weights = task["weights"]
    if not isinstance(weights, list) or not 1 <= len(weights) <= MAX_TRIALS:
        raise ValueError("Invalid candidate count")
    if op == "predict":
        if len(weights) != 1:
            raise ValueError("Prediction requires one model")
        w = _vector(weights[0], width)
        return {"scores": [_score(model, math.sumprod(row, w)) for row in x]}

    y = _vector(task["y"], count)
    if model == "logistic" and any(label not in (0, 1) for label in y):
        raise ValueError("Invalid binary labels")
    partial = []
    for candidate in weights:
        w = _vector(candidate, width)
        gradient = [0.0] * width if op == "fit" else []
        total = 0.0
        for row, label in zip(x, y, strict=True):
            z = _number(math.sumprod(row, w))
            total += _loss(model, z, label)
            if gradient:
                delta = _score(model, z) - label
                for i, v in enumerate(row):
                    gradient[i] += delta * v
        partial.append(
            {"loss": _number(total), "gradient": _vector(gradient, len(gradient))}
        )
    return {"op": op, "count": count, "partial": partial}


def _split_indices(labels, model, seed, val, test):
    groups = {}
    for i, y in enumerate(labels):
        groups.setdefault(y if model == "logistic" else "", []).append(i)
    if model == "logistic" and len(groups) != 2:
        raise ValueError("Logistic training requires exactly two target classes")
    rng = random.Random(seed)
    splits = {"train": [], "validation": [], "test": []}
    for indices in groups.values():
        n = len(indices)
        if n < 3:
            raise ValueError(
                "Need at least three rows per class or three regression rows"
            )
        rng.shuffle(indices)
        a, b = max(1, int(n * val)), max(1, int(n * test))
        splits["validation"].extend(indices[:a])
        splits["test"].extend(indices[a : a + b])
        splits["train"].extend(indices[a + b :])
    rng.shuffle(splits["train"])
    splits["test"].sort()
    return splits


def _fit_features(rows, train, features, categorical):
    schema = []
    for name in features:
        values = [rows[i][name].strip() for i in train if rows[i][name].strip()]
        if not values:
            raise ValueError(f"Feature {name} has no training values")
        if name not in categorical:
            try:
                numeric = [float(v) for v in values]
            except ValueError:
                pass
            else:
                mean, scale = _standardize([_number(v, name) for v in numeric])
                schema.append(
                    {"name": name, "type": "numeric", "mean": mean, "scale": scale}
                )
                continue
        levels = sorted(set(values))
        schema.append({"name": name, "type": "category", "levels": levels})
    return schema


class Encoder:
    """Training-only transforms. Unknown and missing categorical values have separate slots."""

    def __init__(self, schema):
        if not isinstance(schema, list) or not 1 <= len(schema) <= 256:
            raise ValueError("Select 1 to 256 features")
        self.names = _names([f["name"] for f in schema], len(schema))
        self.columns = []
        self.width = 1
        for f in schema:
            if f["type"] == "numeric":
                mean, scale = _number(f["mean"]), _number(f["scale"])
                if scale <= 0:
                    raise ValueError("Invalid scale")
                self.columns.append((f["name"], self.width, None, mean, scale))
                self.width += 1
            elif f["type"] == "category":
                levels = f["levels"]
                if not isinstance(levels, list) or not 1 <= len(levels) <= MAX_WIDTH:
                    raise ValueError("Too many or missing category levels")
                lookup = {v: i for i, v in enumerate(_names(levels, len(levels)))}
                self.columns.append((f["name"], self.width, lookup, None, None))
                self.width += len(levels) + 2
            else:
                raise ValueError("Unrecognized feature type")
            if self.width > MAX_WIDTH:
                raise ValueError(
                    "More than 2048 encoded columns. Drop unique identifiers."
                )

    def encode(self, row):
        vector = [1.0] + [0.0] * (self.width - 1)
        for name, start, lookup, mean, scale in self.columns:
            v = row[name].strip()
            if lookup is None:
                if v:
                    try:
                        vector[start] = _number((float(v) - mean) / scale, name)
                    except ValueError as exc:
                        raise ValueError(
                            f"Expected a finite numeric value for {name}"
                        ) from exc
            else:
                index = lookup.get(v, len(lookup)) if v else len(lookup) + 1
                vector[start + index] = 1.0
        return vector


def _read_model(path):
    data = _load(path)
    if data.get("format") != "lanprep.model.v1" or data.get("model") not in (
        "logistic",
        "linear",
    ):
        raise ValueError("Expected a LANPrep model.json file")
    try:
        encoder = Encoder(data["features"])
        _vector(data["weights"], encoder.width)
        if data["model"] == "logistic":
            _names(data["classes"], 2)
        else:
            _number(data["target_mean"])
            if _number(data["target_scale"]) <= 0:
                raise ValueError("Invalid target scale")
    except (KeyError, TypeError) as exc:
        raise ValueError("Malformed model.json") from exc
    return data, encoder


def _metrics(model, y, scores):
    if model == "linear":
        errors = [p - t for p, t in zip(scores, y, strict=True)]
        mse = fmean(e * e for e in errors)
        mean = fmean(y)
        variance = fmean((v - mean) ** 2 for v in y)
        return {
            "mae": fmean(abs(e) for e in errors),
            "rmse": math.sqrt(mse),
            "r2": 1 - mse / variance if variance else None,
        }
    classes = [int(p >= 0.5) for p in scores]
    tp = sum(a == b == 1 for a, b in zip(y, classes, strict=True))
    precision = tp / (sum(classes) or 1)
    recall = tp / (sum(y) or 1)
    return {
        "accuracy": fmean(a == b for a, b in zip(y, classes, strict=True)),
        "precision": precision,
        "recall": recall,
        "f1": 2 * precision * recall / (precision + recall or 1),
        "log_loss": -fmean(
            math.log(max(1e-15, p if t else 1 - p))
            for p, t in zip(scores, y, strict=True)
        ),
    }


class Training:
    """Coordinator side. Each yield is an independent set of tasks followed by a barrier."""

    def __init__(self, cfg, base_dir):
        self.format = cfg["format"]
        if self.format not in ("train", "predict"):
            raise ValueError("Use format: train or predict")
        unknown = set(cfg) - COMMON - (TRAIN if self.format == "train" else set())
        if unknown:
            raise ValueError(f"Unsupported {self.format} settings: {unknown}")

        def path(key):
            name = cfg.get(key)
            if not isinstance(name, str) or not name.strip():
                raise ValueError(f"Provide a {key} path")
            return (Path(base_dir) / Path(name).expanduser()).absolute()

        self.input, self.output = path("input"), path("output")
        if not self.input.is_file():
            raise ValueError(f"Choose a CSV file: {self.input}")
        if os.path.lexists(self.output):
            raise FileExistsError(f"Choose a new output destination: {self.output}")
        if not self.output.parent.is_dir():
            raise ValueError(f"Output folder missing: {self.output.parent}")
        with self.input.open(encoding="utf-8-sig", newline="") as f:
            columns = next(csv.reader(f, strict=True), [])
            if not columns:
                raise ValueError("CSV needs a header")
            self.columns = _names(columns, len(columns))

        self.batch_rows = _integer(cfg.get("batch_rows", 512), "batch_rows", 100_000)
        self.lease_seconds = _integer(
            cfg.get("lease_seconds", 120), "lease_seconds", 86400
        )
        self.progress = {
            "stage": "Preparing",
            "epoch": 0,
            "epochs": 0,
            "train_loss": None,
            "validation_loss": None,
            "history": [],
        }
        self.report = {}
        if self.format == "predict":
            self.artifact, self.encoder = _read_model(path("model"))
            self.model = self.artifact["model"]
            self.features = self.encoder.names
            self._check_columns()
            reserved = (
                {"prediction", "probability"}
                if self.model == "logistic"
                else {"prediction"}
            )
            if reserved.intersection(self.columns):
                raise ValueError(
                    "Input already contains an output column. Rename it before prediction."
                )
            return

        self.model = cfg.get("model")
        if self.model not in ("linear", "logistic"):
            raise ValueError("Choose model: logistic or linear")
        self.target = cfg.get("target")
        if self.target not in self.columns:
            raise ValueError("Set target to a CSV column")
        columns = cfg.get("features")
        if not isinstance(columns, list) or not 1 <= len(columns) <= 256:
            raise ValueError("Select 1 to 256 features")
        self.features = _names(columns, len(columns))
        self._check_columns()
        if self.target in self.features:
            raise ValueError("Exclude target from features")
        categories = cfg.get("categorical", [])
        if not isinstance(categories, list) or not set(
            _names(categories, len(categories))
        ) <= set(columns):
            raise ValueError("categorical must list selected features")
        self.categories = categories
        self.epochs = _integer(cfg.get("epochs", 40), "epochs", MAX_EPOCHS)
        self.patience = _integer(cfg.get("patience", 6), "patience", MAX_EPOCHS)
        self.seed = _integer(cfg.get("seed", 42), "seed", 2**32 - 1, 0)
        self.val = _number(
            cfg.get("validation_fraction", 0.15), "validation_fraction", 0.01, 0.45
        )
        self.test = _number(cfg.get("test_fraction", 0.15), "test_fraction", 0.01, 0.45)
        self.l2 = _number(cfg.get("l2", 0.0), "l2", 0, 100)
        if "learning_rate" in cfg and "learning_rates" in cfg:
            raise ValueError("Use learning_rates or learning_rate, not both")
        rates = cfg.get("learning_rates", [cfg.get("learning_rate", 0.1)])
        if not isinstance(rates, list) or not 1 <= len(rates) <= MAX_TRIALS:
            raise ValueError("Provide 1 to 8 learning rates")
        self.rates = [_number(r, "learning rate", 1e-9, 10) for r in rates]
        if len(set(self.rates)) != len(self.rates):
            raise ValueError("Duplicate learning rates")
        self.progress = dict(self.progress, epochs=self.epochs, trials=len(self.rates))
        self.resume = path("resume") if "resume" in cfg else None
        self.checkpoint = self.output.with_name(self.output.name + ".checkpoint.json")
        if self.resume and not self.resume.is_file():
            raise ValueError("Choose a valid resume checkpoint")
        if os.path.lexists(self.checkpoint) and (
            self.resume != self.checkpoint or self.checkpoint.is_symlink()
        ):
            raise FileExistsError(
                f"Previous checkpoint exists. Resume from {self.checkpoint} or select a new output."
            )
        self.config = {
            "model": self.model,
            "features": self.features,
            "categorical": self.categories,
            "target": self.target,
            "seed": self.seed,
            "learning_rates": self.rates,
            "validation_fraction": self.val,
            "test_fraction": self.test,
            "l2": self.l2,
        }

    def _check_columns(self):
        missing = set(self.features) - set(self.columns)
        if missing:
            raise ValueError(f"Missing input columns: {missing}")

    def _read(self):
        rows = []
        digest = hashlib.sha256()
        with self.input.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f, strict=True)
            if next(reader, None) != self.columns:
                raise ValueError("Input header changed")
            for record in reader:
                if len(record) != len(self.columns):
                    raise ValueError(f"Wrong field count near line {reader.line_num}")
                if len(rows) >= MAX_ROWS or (len(rows) + 1) * len(record) > MAX_CELLS:
                    raise ValueError(
                        "This in-memory job exceeds 500,000 rows or 10M cells"
                    )
                row = dict(zip(self.columns, record, strict=True))
                rows.append(row)
                digest.update((_json(row) + "\n").encode())
        if not rows:
            raise ValueError("CSV needs at least one row of data")
        return rows, digest.hexdigest()

    def _fit(self, rows):
        targets = [row[self.target].strip() for row in rows]
        if not all(targets):
            raise ValueError("Target values cannot be blank")
        self.splits = _split_indices(
            targets, self.model, self.seed, self.val, self.test
        )
        train = self.splits["train"]
        schema = _fit_features(rows, train, self.features, self.categories)
        self.encoder = Encoder(schema)
        self.artifact = {
            "format": "lanprep.model.v1",
            "model": self.model,
            "features": schema,
            "target": self.target,
        }
        if self.model == "linear":
            labels = [_number(float(y), "numeric target") for y in targets]
            mean, scale = _standardize([labels[i] for i in train])
            self.artifact.update(target_mean=mean, target_scale=scale)
            self.y = [_number((y - mean) / scale) for y in labels]
        else:
            classes = sorted(set(targets))
            self.artifact["classes"] = classes
            self.y = [int(y == classes[1]) for y in targets]

    def _blocks(self, op, indices):
        # Leave room for weights, labels and delimiters even for long float literals.
        n = min(
            self.batch_rows, (MAX_FRAME - 2 * 1024**2) // (26 * self.encoder.width + 32)
        )
        for start in range(0, len(indices), n):
            yield op, indices[start : start + n]

    def _packets(self, blocks, weights):
        for op, ids in blocks:
            yield {
                "kind": "ml",
                "op": op,
                "model": self.model,
                "count": len(ids),
                "x": [self.x[i] for i in ids],
                "y": [] if op == "predict" else [self.y[i] for i in ids],
                "weights": weights,
            }

    def _aggregate(self, blocks, results):
        losses = {op: [0.0] * len(self.rates) for op in ("fit", "validation")}
        gradients = [[0.0] * self.encoder.width for _ in self.rates]
        for (op, ids), packet in zip(blocks, results, strict=True):
            if (
                not isinstance(packet, dict)
                or packet.get("op") != op
                or packet.get("count") != len(ids)
                or not isinstance(packet.get("partial"), list)
                or len(packet["partial"]) != len(self.rates)
            ):
                raise ValueError("Invalid ML result shape")
            for i, chunk in enumerate(packet["partial"]):
                losses[op][i] += _number(chunk["loss"], "batch loss", 0)
                grad = _vector(
                    chunk["gradient"], self.encoder.width if op == "fit" else 0
                )
                for j, v in enumerate(grad):
                    gradients[i][j] += v
        for op, name in (("fit", "train"), ("validation", "validation")):
            losses[op] = [_number(t / len(self.splits[name])) for t in losses[op]]
        return gradients, losses

    def _step(self, weights, gradients):
        n = len(self.splits["train"])
        return [
            [
                _number(
                    w - rate * (g / n + (self.l2 * w if j else 0)), "updated weight"
                )
                for j, (w, g) in enumerate(zip(vector, grad, strict=True))
            ]
            for rate, vector, grad in zip(self.rates, weights, gradients, strict=True)
        ]

    def _restore(self, digest):
        saved = _load(self.resume)
        if (
            saved.get("format") != "lanprep.checkpoint.v1"
            or saved.get("input_sha256") != digest
            or saved.get("config") != self.config
        ):
            raise ValueError("Resume requires identical input and training settings")
        epoch = _integer(saved["epoch"], "checkpoint epoch", MAX_EPOCHS)
        if epoch >= self.epochs:
            raise ValueError("Set epochs above the saved checkpoint epoch")
        history = saved["history"]
        if not isinstance(history, list) or len(history) != epoch:
            raise ValueError("Invalid training history")
        for i, row in enumerate(history, 1):
            if (
                not isinstance(row, dict)
                or set(row)
                != {"epoch", "learning_rate", "train_loss", "validation_loss"}
                or row.get("epoch") != i
                or row.get("learning_rate") not in self.rates
            ):
                raise ValueError("Invalid training history")
            for metric in ("train_loss", "validation_loss"):
                _number(row[metric], metric, 0)
        best = _integer(saved["best_epoch"], "best epoch", epoch)
        width = self.encoder.width
        weights = [_vector(w, width) for w in saved["next_weights"]]
        if len(weights) != len(self.rates):
            raise ValueError("Checkpoint trial count mismatch")
        return history, best, _vector(saved["best_weights"], width), weights

    def _snapshot(self, stage, history):
        latest = history[-1] if history else {}
        self.progress = dict(
            self.progress, stage=stage, history=history.copy(), **latest
        )

    def _train(self, digest, stage):
        train = list(self._blocks("fit", self.splits["train"]))
        both = train + list(self._blocks("validation", self.splits["validation"]))
        if self.resume:
            history, best, best_weights, weights = self._restore(digest)
        else:
            weights = [[0.0] * self.encoder.width for _ in self.rates]
            history, best, best_weights = [], 0, None
            self._snapshot("Training", history)
            results = yield self._packets(train, weights)
            gradients, _ = self._aggregate(train, results)
            weights = self._step(weights, gradients)

        self._snapshot("Training", history)
        owned = self.resume == self.checkpoint
        for epoch in range(len(history) + 1, self.epochs + 1):
            results = yield self._packets(both, weights)
            gradients, loss = self._aggregate(both, results)
            winner = min(range(len(self.rates)), key=loss["validation"].__getitem__)
            current = {
                "epoch": epoch,
                "train_loss": loss["fit"][winner],
                "validation_loss": loss["validation"][winner],
                "learning_rate": self.rates[winner],
            }
            history.append(current)
            if (
                not best
                or current["validation_loss"] < history[best - 1]["validation_loss"]
            ):
                best, best_weights = epoch, weights[winner]
            weights = self._step(weights, gradients)
            saved = {
                "format": "lanprep.checkpoint.v1",
                "config": self.config,
                "input_sha256": digest,
                "history": history,
                "epoch": epoch,
                "best_epoch": best,
                "best_weights": best_weights,
                "next_weights": weights,
            }
            temp = stage / "checkpoint.tmp"
            _save(temp, saved)
            if owned:
                temp.replace(self.checkpoint)
            else:
                _publish(temp, self.checkpoint)
                owned = True
            self._snapshot("Training", history)
            if epoch - best >= self.patience:
                break

        self.artifact["weights"] = best_weights
        _save(stage / "model.json", self.artifact)
        _save(stage / "checkpoint.json", saved)
        with (stage / "history.csv").open("w", encoding="utf8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(current))
            writer.writeheader()
            writer.writerows(history)
        return {
            "best_epoch": best,
            "learning_rate": history[best - 1]["learning_rate"],
            "validation_loss": history[best - 1]["validation_loss"],
            "epochs": len(history),
            "early_stopped": len(history) < self.epochs,
            "split": {k: len(v) for k, v in self.splits.items()},
            "config": self.config,
            "input_sha256": digest,
        }

    def _predict(self, ids, rows, output):
        blocks = list(self._blocks("predict", ids))
        results = yield self._packets(blocks, [self.artifact["weights"]])
        scores = []
        logistic = self.model == "logistic"
        for (_, group), packet in zip(blocks, results, strict=True):
            raw = _vector(packet["scores"], len(group))
            if logistic:
                scores.extend(_number(p, "probability", 0, 1) for p in raw)
            else:
                scores.extend(
                    _number(
                        p * self.artifact["target_scale"] + self.artifact["target_mean"]
                    )
                    for p in raw
                )
        evaluating = self.format == "train"
        with output.open("w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            columns = ["record", "actual"] if evaluating else self.columns.copy()
            columns.append("prediction")
            if logistic:
                columns.append("probability")
            writer.writerow(columns)
            for i, score in zip(ids, scores, strict=True):
                values = (
                    [i + 1, rows[i][self.target]]
                    if evaluating
                    else list(rows[i].values())
                )
                if logistic:
                    values.extend([self.artifact["classes"][int(score >= 0.5)], score])
                else:
                    values.append(score)
                writer.writerow(values)
        if evaluating:
            actual = [
                self.y[i] if logistic else float(rows[i][self.target]) for i in ids
            ]
            return _metrics(self.model, actual, scores)

    def rounds(self):
        """Send ordered worker replies into the generator once per yielded barrier."""
        rows, digest = self._read()
        if self.format == "train":
            self._fit(rows)
        if self.encoder.width * len(rows) > MAX_CELLS:
            raise ValueError("This in-memory job exceeds 10M encoded cells")
        self.x = [self.encoder.encode(row) for row in rows]
        try:
            with TemporaryDirectory(
                prefix=".lanprep-", dir=self.output.parent
            ) as workspace:
                stage = Path(workspace) / "run"
                stage.mkdir()
                report = {"model": self.model, "rows": len(rows)}
                if self.format == "train":
                    report.update((yield from self._train(digest, stage)))
                    self.progress = dict(self.progress, stage="Evaluating")
                    report["metrics"] = yield from self._predict(
                        self.splits["test"], rows, stage / "predictions.csv"
                    )
                    _save(stage / "report.json", report)
                    if os.path.lexists(self.output):
                        raise FileExistsError(self.output)
                    stage.rename(self.output)
                    self.checkpoint.unlink(missing_ok=True)
                    count = len(self.splits["test"])
                else:
                    self.progress = dict(self.progress, stage="Predicting")
                    location = stage / "predictions.csv"
                    yield from self._predict(range(len(rows)), rows, location)
                    _publish(location, self.output)
                    count = len(rows)
                self.report = report
                self.progress = dict(self.progress, stage="Complete")
                return count
        finally:
            self.x = []


def _publish(src, dst):
    if os.name == "nt":
        src.rename(dst)
    else:
        os.link(src, dst)
        src.unlink()
