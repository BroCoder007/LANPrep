# LANPrep

Prepare data, train a model and make predictions on one computer or across a trusted local network. A Windows PC, a Mac and a Linux desktop can share the same training job. Only the host needs the CSV and recipe.

**[Installation guide](https://brocoder007.github.io/LANPrep/#install)** · [Release notes](https://github.com/BroCoder007/LANPrep/releases/latest) · [Training reference](TRAINING.md) · [Example jobs](examples/)

| Platform | Installer | Portable |
| --- | --- | --- |
| Windows x64 | [Setup (.exe)](https://github.com/BroCoder007/LANPrep/releases/latest/download/LANPrep-Setup.exe) | [ZIP](https://github.com/BroCoder007/LANPrep/releases/latest/download/LANPrep-Portable.zip) |
| macOS Apple silicon | [Apple silicon (.pkg)](https://github.com/BroCoder007/LANPrep/releases/latest/download/LANPrep-macOS-arm64.pkg) | — |
| macOS Intel | [Intel (.pkg)](https://github.com/BroCoder007/LANPrep/releases/latest/download/LANPrep-macOS-x86_64.pkg) | — |
| Linux x86-64 | [Debian / Ubuntu (.deb)](https://github.com/BroCoder007/LANPrep/releases/latest/download/LANPrep-Linux-amd64.deb) | [tar.gz](https://github.com/BroCoder007/LANPrep/releases/latest/download/LANPrep-Linux-amd64.tar.gz) |

Check the [SHA-256 sums](https://github.com/BroCoder007/LANPrep/releases/latest/download/SHA256SUMS.txt) before installing. The installers lack publisher signatures. The Mac app is ad hoc signed and has no Apple notarization. Linux requires a desktop, browser and glibc 2.35 or later.

## Train your first model

1. Choose **Host a job → Train model**. Start with the bundled 120-row synthetic dataset. The example predicts a binary label. For linear regression, choose **Linear** and set the target to `score`.
2. Select **Validate**, then **Start job**. Keep **This computer** and **Process on this device** selected for a local run.
3. Inspect the learning curve and test results. Choose **Open output folder** for the JSON model, test predictions, metrics, loss history and checkpoint.
4. Select **Use model** and choose an input CSV containing the same feature columns to score new records.

![Example training results and learning curve, with illustrative device names and timing](docs/training.png)

LANPrep splits rows before fitting numeric and categorical transforms. Workers compute CPU gradients and losses. The host combines contributions in batch order, compares optional learning rates on validation data and evaluates the selected model on a held-out test set. Interrupted training can resume from the latest completed epoch.

Training supports tabular binary logistic classification and linear regression. GPU and neural-network training are outside this release. See [Training and prediction](TRAINING.md) for limits and examples.

## Share one job across operating systems

Install the same release on each computer. Select the host’s LAN adapter. For a Windows host and two remote workers, append this block to [train.yaml](examples/train.yaml).

```yaml
network:
  mode: auto
  min_workers: 2
  local: true
```

Start the job and share its key privately. On each other device choose **Join a job**, enter the key and connect. If discovery fails, enter the host’s IPv4 address. The host waits for both workers before assigning batches.

[Mixed OS verification](https://github.com/BroCoder007/LANPrep/actions/workflows/interop.yml) divides a training round across native Windows, macOS and Linux runners and checks the combined gradients against a reference computation. GitHub artifacts carry framed data between isolated machines. The installed app tests exercise TLS over loopback on each OS. These tests do not cover physical Wi-Fi or USB4 links.

## Prepare datasets

Choose **Prepare data → Load sample** to clean seven CSV records into five output rows. You can also use JSONL, text files or image folders.

![LANPrep host setup with a sample CSV pipeline and example network adapters](docs/host.png)

## Write a pipeline

Import [this sample](examples/job.yaml) alongside [sample.csv](examples/sample.csv), or use **Choose input** and **Choose output** to select your own files. The destination must be new.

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

| Format | Operations | Start here |
| --- | --- | --- |
| CSV | Clean fields, drop blank rows, deduplicate and scale scores | [CSV example](examples/job.yaml) |
| JSONL | Transform top-level fields, extract text and tokenize strings | [JSONL example](examples/jsonl.yaml) |
| Plain text | Normalize, tokenize and deduplicate lines | [Text example](examples/text.yaml) |
| Images | Apply EXIF orientation, resize, mirror or convert to grayscale PNG | [Images example](examples/images.yaml) |

See the [YAML reference](https://brocoder007.github.io/LANPrep/#yaml) or the [offline pipeline guide](PIPELINES.md) for syntax, defaults and limits. Recipes select built-in operations only.

## Networking and reliability

- **Auto** measures reachable routes. **Direct** uses only the host. **Ring** prefers a route through a worker with **Allow forwarding** enabled. Start forwarding workers before downstream workers.
- The app uses IPv4 interfaces, including Wi-Fi, Ethernet and compatible USB4 or Thunderbolt network adapters. Ring mode forwards work at the application layer. It does not create physical links or combine their bandwidth. Never use a passive USB-A to USB-A cable between PCs.
- Discovery uses mDNS on UDP 5353. The host listens on TCP 8942 and optional relays use TCP 8943. [Connection guide](https://brocoder007.github.io/LANPrep/#connections)
- The host reassigns expired batches and rejects stale results. Keep it running until the merge completes. Training supports checkpoint resume. Restart other job types from the original recipe.
- Transfers use TLS 1.3 with a shared pairing key. Participants and relays can access data and submit incorrect results. Use only trusted devices and private networks. Keep pairing keys out of screenshots and reports.

## Run from source

Use Python 3.14 with TLS pre-shared key support and Tk. From the repository folder on Windows, run these commands in PowerShell.

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

For tests, install the development dependencies in the same environment.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest
```

On macOS or Linux use `python3.14 -m venv .venv`, then `.venv/bin/python -m pip install -r requirements.txt` and `.venv/bin/python app.py`. To build native packages, install `requirements-dev.txt` instead and run `.venv/bin/python packaging/portable.py` on the target system. See the [macOS and Linux workflow](.github/workflows/portable.yml) for installation tests.

## Package for Windows x64

After installing the development dependencies, run [build.ps1](build.ps1) from PowerShell in the repository folder.

```powershell
.\build.ps1
```

The script fetches and verifies the NSIS bundle, builds the application with PyInstaller and writes `LANPrep-Setup.exe`, `LANPrep-Portable.zip` and `SHA256SUMS.txt` to `dist\`. Use a dedicated checkout because the build replaces previous build artifacts. To use another virtual environment, supply `-Python` with the path to its Python executable.

The desktop entry point is [app.py](app.py). The [scheduler](engine.py) manages assignments, [networking](network.py) handles discovery and transport, and [pipelines](pipeline.py) implement transforms and the ordered merge. The documentation site is a static set of files under [docs](docs/) and can also be read offline by opening `docs/index.html`.
