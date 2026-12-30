"""Behavioral checks for job parsing, streaming and cross-batch reductions."""

import csv
import json
import shutil
from pathlib import Path

import pytest
from PIL import Image

import pipeline
from pipeline import Pipeline, load_yaml, transform

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def run(job):
    # Always take the same serialization path as remote work.
    tasks = list(job.batches())
    results = []
    for item in tasks:
        payload = json.dumps(item)
        assert str(job.input.name) not in payload
        assert str(job.output.name) not in payload
        assert "dedup" not in payload and "minmax" not in payload
        results.append(json.loads(json.dumps(transform(json.loads(payload)))))
    return job.merge(iter(results))


@pytest.mark.parametrize(
    "name, count", [("job", 5), ("jsonl", 2), ("text", 2), ("images", 3)]
)
def test_examples(tmp_path, name, count):
    folder = shutil.copytree(EXAMPLES, tmp_path / "examples")
    job = Pipeline((folder / f"{name}.yaml").read_text(), folder)
    assert run(job) == count
    if name == "job":
        with job.output.open(newline="") as f:
            rows = list(csv.DictReader(f))
        assert [r["name"] for r in rows] == ["Ada", "Lee, Kim", "Dev", "Bea", "Ana"]
        assert [float(r["score"]) for r in rows] == [0, 1, 0.2, 0.5, 0.3]
        assert rows[1]["city"] == "seoul"
    elif name == "jsonl":
        first = json.loads(job.output.read_text().splitlines()[0])
        assert first == {
            "id": 1,
            "title": "Moon phases",
            "body": ["first", "quarter", "."],
        }
    elif name == "text":
        assert job.output.read_text().splitlines() == [
            "hello , world !",
            "two apples & a pear .",
        ]
    else:
        for png in job.output.glob("*.png"):
            with Image.open(png) as im:
                assert im.size == (224, 224)
                assert im.mode == "L"


def test_original_schema(tmp_path):
    (tmp_path / "data.csv").write_bytes(
        b'\xef\xbb\xbfid,value\r\n1," A,\nB "\r\n2, \r\n'
    )
    job = Pipeline(
        "input: data.csv\noutput: done.csv\nsteps:\n  - trim: [value]\n  - drop_blank: [value]\n",
        tmp_path,
    )
    assert run(job) == 1
    assert job.output.read_text() == 'id,value\n1,"A,\nB"\n'


@pytest.mark.parametrize(
    "text",
    [
        "input: a\ninput: b",
        "a: &x 4\nb: *x",
        "a: !!python/object:example {}",
        "a: !!python/name:os.system",
        "a: {a: 3, a: 4}",
    ],
)
def test_invalid_yaml(text):
    with pytest.raises(ValueError):
        load_yaml(text)


@pytest.mark.parametrize(
    "extra",
    [
        "steps: [{trim: [missing]}]",
        "steps: [{trim: x}]",
        "steps: [{trim: [x, x]}]",
        "steps: [{command: [x]}]",
        "steps: [{trim: [x], lowercase: [x]}]",
        "steps: [{minmax: [x]}, {dedup: [x]}]",
        "steps: [{dedup: [x]}, {trim: [x]}]",
        "steps: [{trim: [x]}]\nbatch_rows: true",
        "steps: [{trim: [x]}]\nlease_seconds: 0",
        "steps: [{trim: [x]}]\nunknown: true",
        "steps: []",
    ],
)
def test_invalid_job(tmp_path, extra):
    (tmp_path / "source.csv").write_text("x\n1\n")
    with pytest.raises(ValueError):
        Pipeline("input: source.csv\noutput: out.csv\n" + extra, tmp_path)


def test_worker_revalidates_unknown_step():
    with pytest.raises(ValueError):
        transform(
            {
                "format": "csv",
                "count": 1,
                "rows": [{"x": "a"}],
                "steps": [{"run": ["x"]}],
            }
        )


def test_missing_or_invalid_results(tmp_path):
    (tmp_path / "data.csv").write_text("x\n1\n")
    job = Pipeline("input: data.csv\noutput: out.csv\nsteps: [{trim: [x]}]", tmp_path)
    assert next(job.batches())["count"] == 1
    for bad in (
        [],
        [{"rows": []}],
        [{"rows": [{"y": "3"}]}],
        [{"rows": [{"x": "3"}]}] * 2,
    ):
        with pytest.raises(ValueError):
            job.merge(bad)
        assert not job.output.exists()
        assert not list(tmp_path.glob(".lanprep-*"))


def test_no_overwrite_if_destination_created_during_job(tmp_path):
    (tmp_path / "data.txt").write_text("keep\n")
    cfg = "input: data.txt\noutput: out.txt\nsteps: [{uppercase: true}]"
    job = Pipeline(cfg, tmp_path)
    job.output.write_text("other file")
    with pytest.raises(FileExistsError):
        run(job)
    assert job.output.read_text() == "other file"
    with pytest.raises(FileExistsError):
        Pipeline(cfg, tmp_path)


def test_all_rows_dropped_keeps_header(tmp_path):
    (tmp_path / "data.csv").write_text("field\n  \n")
    job = Pipeline(
        "input: data.csv\noutput: out.csv\nsteps: [{drop_blank: [field]}]", tmp_path
    )
    assert run(job) == 0
    assert job.output.read_text() == "field\n"


def test_size_limited_batching(tmp_path, monkeypatch):
    records = ["α" * 50] * 5
    (tmp_path / "data.txt").write_text("\n".join(records), encoding="utf-8")
    job = Pipeline(
        "input: data.txt\noutput: out.txt\nsteps: [{uppercase: true}]", tmp_path
    )
    monkeypatch.setattr(pipeline, "MAX_BYTES", 250)
    assert len(list(job.batches())) == 5
    assert run(job) == 5


def test_image_tree_and_orientation(tmp_path):
    src = tmp_path / "photos" / "sub"
    src.mkdir(parents=True)
    exif = Image.Exif()
    exif[274] = 6
    Image.new("RGB", (3, 2)).save(src / "front.jpg", exif=exif)
    pipeline_yaml = "input: photos\noutput: result\nsteps: [{auto_orient: true}, {flip_horizontal: true}]"
    job = Pipeline(pipeline_yaml, tmp_path)
    assert run(job) == 1
    with Image.open(job.output / "sub" / "front.jpg.png") as im:
        assert im.size == (2, 3)
        assert not im.getexif()
    with pytest.raises(ValueError):
        Pipeline(
            pipeline_yaml.replace("output: result", "output: photos/result"), tmp_path
        )


def test_normalize_jsonl_after_dedup(tmp_path):
    (tmp_path / "data.jsonl").write_text(
        '{"id":1,"n":3,"k":8}\n{"id":2,"n":4,"k":8}\n{"id":1,"n":0,"k":5}\n'
    )
    job = Pipeline(
        "input: data.jsonl\noutput: out.jsonl\nbatch_rows: 1\n"
        "steps: [{dedup: [id]}, {minmax: [n,k]}]",
        tmp_path,
    )
    assert run(job) == 2
    assert [json.loads(line) for line in job.output.read_text().splitlines()] == [
        {"id": 1, "n": 0.0, "k": 0.0},
        {"id": 2, "n": 1.0, "k": 0.0},
    ]


@pytest.mark.parametrize("value", ["nan", "inf", "bad"])
def test_nonfinite_minmax_rolls_back(tmp_path, value):
    (tmp_path / "data.csv").write_text(f"x\n1\n2\n{value}\n")
    job = Pipeline("input: data.csv\noutput: out.csv\nsteps: [{minmax: [x]}]", tmp_path)
    with pytest.raises(ValueError, match="finite"):
        run(job)
    assert not job.output.exists()
    assert not list(tmp_path.glob(".lanprep-*"))


def test_cancel_during_merge(tmp_path):
    (tmp_path / "data.txt").write_text("Test\n")
    job = Pipeline(
        "input: data.txt\noutput: out.txt\nsteps: [{uppercase: true}]", tmp_path
    )
    checks = iter([False, False, False, True])
    with pytest.raises(InterruptedError):
        job.merge(map(transform, job.batches()), cancelled=lambda: next(checks))
    assert not job.output.exists()
    assert not list(tmp_path.glob(".lanprep-*"))
