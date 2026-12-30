"""Fit and score jobs through the same serialized tasks used by workers."""

import csv
import json
import shutil
from pathlib import Path

import pytest
import yaml

import training as ml

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@pytest.fixture
def recipe(tmp_path):
    shutil.copy(EXAMPLES / "training.csv", tmp_path)
    return yaml.safe_load((EXAMPLES / "train.yaml").read_text())


def run(job):
    rounds = job.rounds()
    tasks = next(rounds)
    while True:
        responses = []
        for task in tasks:
            assert task["kind"] == "ml" and "input" not in task
            result = ml.transform(json.loads(json.dumps(task, allow_nan=False)))
            responses.append(json.loads(json.dumps(result, allow_nan=False)))
        try:
            tasks = rounds.send(responses)
        except StopIteration as done:
            return done.value


def test_training_then_inference(recipe, tmp_path):
    job = ml.Training(recipe, tmp_path)
    assert run(job) == 18
    assert job.report["metrics"]["accuracy"] > 0.75
    assert job.report["split"] == {"train": 84, "validation": 18, "test": 18}
    assert (
        job.progress["history"][0]["train_loss"]
        > job.progress["history"][-1]["train_loss"]
    )
    assert {p.name for p in job.output.iterdir()} == {
        "model.json",
        "report.json",
        "history.csv",
        "predictions.csv",
        "checkpoint.json",
    }
    assert not job.checkpoint.exists()
    assert json.loads((job.output / "report.json").read_text()) == job.report
    cfg = yaml.safe_load((EXAMPLES / "predict.yaml").read_text())
    predict = ml.Training(cfg, tmp_path)
    assert run(predict) == 120
    with predict.output.open() as f:
        rows = list(csv.DictReader(f))
    assert all(0 <= float(r["probability"]) <= 1 for r in rows)
    with (job.output / "predictions.csv").open() as f:
        for held in csv.DictReader(f):
            assert held["prediction"] == rows[int(held["record"]) - 1]["prediction"]
    with pytest.raises(FileExistsError):
        ml.Training(recipe, tmp_path)


def test_regression_and_search(recipe, tmp_path):
    del recipe["learning_rate"]
    job = ml.Training(
        dict(recipe, model="linear", target="score", learning_rates=[0.01, 0.1, 0.3]),
        tmp_path,
    )
    run(job)
    assert job.report["metrics"]["rmse"] < 8
    assert job.report["metrics"]["r2"] > 0.5
    assert job.report["validation_loss"] == min(
        r["validation_loss"] for r in job.progress["history"]
    )
    assert (
        job.report["learning_rate"]
        == job.progress["history"][job.report["best_epoch"] - 1]["learning_rate"]
    )
    (tmp_path / "unlabeled.csv").write_text("hours,quizzes,track\n,3,new\n")
    pred = ml.Training(
        {
            "format": "predict",
            "model": "trained/model.json",
            "input": "unlabeled.csv",
            "output": "pred.csv",
        },
        tmp_path,
    )
    assert run(pred) == 1
    assert "probability" not in pred.output.read_text()


def test_no_leakage(recipe, tmp_path):
    job = ml.Training(dict(recipe, epochs=3), tmp_path)
    run(job)
    with job.input.open() as f:
        data = list(csv.reader(f))
    for i in job.splits["test"]:
        data[i + 1][0] = "9000"
        data[i + 1][2] = "unseen"
    with job.input.open("w", newline="") as f:
        csv.writer(f).writerows(data)
    other = ml.Training(dict(recipe, epochs=3, output="second"), tmp_path)
    run(other)
    assert other.artifact == job.artifact
    assert other.progress["history"] == job.progress["history"]


def test_resume_after_cancellation(recipe, tmp_path):
    job = ml.Training(dict(recipe, epochs=4), tmp_path)
    gen = job.rounds()
    tasks = next(gen)
    for _ in range(3):
        tasks = gen.send([ml.transform(task) for task in tasks])
    gen.close()
    assert job.checkpoint.exists() and not job.output.exists()
    with pytest.raises(FileExistsError):
        ml.Training(recipe, tmp_path)
    params = dict(recipe, epochs=4, resume="trained.checkpoint.json")
    with pytest.raises(ValueError, match="identical"):
        run(ml.Training(dict(params, seed=1), tmp_path))
    resumed = ml.Training(params, tmp_path)
    run(resumed)
    full = ml.Training(dict(recipe, epochs=4, output="full"), tmp_path)
    run(full)
    assert resumed.artifact == full.artifact and resumed.report == full.report
    assert not resumed.checkpoint.exists()


def test_early_stop_and_best_weights(tmp_path):
    (tmp_path / "constant.csv").write_text("x,y\n" + "1,3\n" * 30)
    job = ml.Training(
        dict(
            format="train",
            model="linear",
            input="constant.csv",
            target="y",
            features=["x"],
            output="trained",
            patience=2,
            epochs=20,
        ),
        tmp_path,
    )
    run(job)
    assert job.report["early_stopped"] and job.report["epochs"] == 3
    assert job.report["metrics"]["r2"] is None and job.report["best_epoch"] == 1
    assert (
        job.artifact["weights"]
        == json.loads((job.output / "checkpoint.json").read_text())["best_weights"]
    )


@pytest.mark.parametrize(
    "change",
    [
        {"features": ["label"]},
        {"target": "unknown"},
        {"features": []},
        {"epochs": True},
        {"learning_rate": float("nan")},
        {"seed": -3},
        {"model": "custom"},
        {"batch_rows": 0},
        {"extra": True},
        {"learning_rates": [0.1, 0.2]},
        {"categorical": ["label"]},
    ],
)
def test_invalid_config(recipe, tmp_path, change):
    with pytest.raises(ValueError):
        ml.Training({**recipe, **change}, tmp_path)


@pytest.mark.parametrize("fault", ["empty", "nan", "length", "count"])
def test_corrupt_results(recipe, tmp_path, fault):
    job = ml.Training(recipe, tmp_path)
    gen = job.rounds()
    replies = [ml.transform(task) for task in next(gen)]
    if fault == "empty":
        replies.clear()
    if fault == "nan":
        replies[0]["partial"][0]["loss"] = float("nan")
    if fault == "length":
        replies[0]["partial"][0]["gradient"].pop()
    if fault == "count":
        replies[0]["count"] += 1
    with pytest.raises(ValueError):
        gen.send(replies)
    assert not job.output.exists() and not job.checkpoint.exists()
