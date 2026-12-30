# LANPrep pipeline reference

Start with [job.yaml](examples/job.yaml) and [sample.csv](examples/sample.csv) in the same writable folder. The host reads the data, sends batches to paired workers and merges their replies in original order. Workers receive record contents and the requested local operations. The host keeps file and folder names.

```yaml
format: csv
input: sample.csv
output: cleaned.csv
batch_rows: 2
lease_seconds: 120
steps:
  - trim: [name, city]
  - lowercase: [city]
  - drop_blank: [name]
  - dedup: [id]
  - minmax: [score]
```

The seven records in this example produce five rows. The host drops the blank name and keeps the first record for ID 3. Only the remaining scores contribute to the global minimum of 50 and maximum of 100. For example, Dev's score of 60 becomes 0.2.

## Configuration

| Key | Meaning |
| --- | --- |
| `input` | Required path to an existing file or image folder. |
| `output` | Required path to a **new** file or image folder. Its parent must exist. |
| `steps` | Ordered list of 1–64 operations. Give each step one key. |
| `format` | Optional. A folder implies `images`, a .txt file implies `text` and a .jsonl file implies `jsonl`. Other files default to `csv`. |
| `batch_rows` | Maximum 1–100,000 records per assignment. Default 500 or 4 for images. |
| `lease_seconds` | Seconds before the host may reassign a batch. Range 1–86,400, default 120. Include time for transfer and processing. |
| `network` | Optional host setting. See [the network guide](https://brocoder007.github.io/LANPrep/#routing). |

Use UTF-8 throughout. Relative paths use the job's base folder. Single quotes work well for Windows paths such as `'D:\Data\customers.csv'`. Quote column names like `'yes'`, `'001'` or `'2026-01-01'` so YAML keeps them as strings. Use a single YAML mapping of up to 65,536 characters. Duplicate keys, aliases and executable instructions are rejected. **Review paths and network settings before running someone else's YAML.**

## Tables and text

* **CSV** uses comma-separated values and a unique, nonempty header for each column. Quoted commas and multiline fields are supported.
* **[JSONL](examples/jsonl.yaml)** takes one JSON object per line. Operate on top-level keys. Unselected fields pass through. String operations preserve null values. Put `drop_blank` before other operations if a field can be missing.
* **[Text](examples/text.yaml)** treats each line as a record. Use `true` in place of a column list, e.g. `- lowercase: true`.

| Operation | Effect |
| --- | --- |
| `trim` | Remove surrounding whitespace. |
| `normalize_whitespace` | Strip surrounding whitespace and collapse internal runs to one space. |
| `lowercase` and `uppercase` | Change Unicode letter case. |
| `drop_blank` | Drop records where any selected field is missing, null, empty or whitespace only. |
| `strip_html` | Extract text from each field and decode HTML references. Script and style bodies are ignored. Never use this for HTML security filtering. |
| `tokenize` | Split Unicode word runs and individual punctuation or symbols. JSONL receives an array. Text joins tokens with spaces. Unavailable in CSV. This tokenizer has no model vocabulary or token IDs. |
| `dedup` | Keep the first row for each distinct combination of selected values, or first occurrence of each line in text. |
| `minmax` | For each selected CSV or JSONL column, map finite values to the interval [0, 1] with double-precision arithmetic. Constant columns become zero. |

Use **dedup** and **minmax** at most once each, at the end, in that order. Workers execute earlier steps independently. During merge the host stores exact deduplication keys in a temporary SQLite file. Scaling takes another pass over a temporary copy of the surviving rows, so all batches use the same statistics. Keep evaluation data separate when fitting ML preprocessing statistics.

## Image folders

[images.yaml](examples/images.yaml) processes JPEG, PNG, WebP and BMP files recursively. Use a new output folder outside the source tree. Each result has the original relative name with `.png` appended, so `cats/01.jpg` and `cats/01.png` stay distinct. The first frame is converted to 8-bit channels. PNG output omits original metadata.

```yaml
format: images
input: photos
output: resized
batch_rows: 2
steps:
  - auto_orient: true
  - resize: {width: 224, height: 224}
  - flip_horizontal: true
  - grayscale: true
```

Place `auto_orient` first to honor EXIF orientation. Resize stretches to the exact dimensions using Lanczos resampling. Each dimension must be 1–8,192 pixels. Source and resized frames may contain up to 32 million pixels each. Grayscale preserves transparency.

## Limits and recovery

* Each encoded task and response must fit within 32 MiB. Input batches split earlier if necessary. Images travel as base64, so single images must be smaller than 24 MiB. For a large result reduce `batch_rows`, then reduce dimensions if one image still exceeds the limit.
* Leave room on the host for temporary worker replies and staging files. These local files contain plaintext data. Use trusted workers and protect both host and worker storage.
* A bad record or malformed reply can fail the whole job. Output is staged before publication. Correct the source or configuration and rerun with an unused destination.
* Treat CSV values as untrusted when opening them in a spreadsheet. LANPrep preserves strings that spreadsheet software may interpret as formulas.
