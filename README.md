# LANPrep

Prepare datasets on one PC or share batches across trusted computers on a local network. The host reads a YAML recipe and streams work to available devices. It collects results in input order, removes duplicates across batches and writes the final output.

**[Download Windows installer](https://github.com/BroCoder007/LANPrep/releases/latest/download/LANPrep-Setup.exe)** · [Portable ZIP](https://github.com/BroCoder007/LANPrep/releases/latest/download/LANPrep-Portable.zip) · [Documentation](https://brocoder007.github.io/LANPrep/) · [Release notes](https://github.com/BroCoder007/LANPrep/releases/latest)

![LANPrep host setup with a sample CSV pipeline and example network adapters](docs/host.png)

## Run your first job

1. Install LANPrep on a Windows x64 PC, or extract the portable ZIP and open `LANPrep.exe`. Both builds include the runtime. The binaries are unsigned. Compare your download against `SHA256SUMS.txt` in the [release](https://github.com/BroCoder007/LANPrep/releases/latest) before opening it.
2. Choose **Host a job → Load sample**. Keep **This computer** selected and **Process on this device** enabled. The interface opens locally in a browser window.
3. Select **Validate**, then **Start job**. When the job finishes, choose **Open output folder**. The bundled sample produces five rows from seven inputs.

To share work, select a LAN adapter on the host before starting. Click **Copy key** and privately share the fresh key with the other operators. On each additional PC, select **Join a job**, paste the key and click **Join job**. If discovery fails, enter the host’s IPv4 address. For small jobs, disable local processing so the host waits for a worker.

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
- The host reassigns expired batches and rejects stale results. Keep it running until the merge completes. There is no resume after a host shutdown.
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

## Package for Windows x64

After installing the development dependencies, run [build.ps1](build.ps1) from PowerShell in the repository folder.

```powershell
.\build.ps1
```

The script fetches and verifies the NSIS bundle, builds the application with PyInstaller and writes `LANPrep-Setup.exe`, `LANPrep-Portable.zip` and `SHA256SUMS.txt` to `dist\`. Use a dedicated checkout because the build replaces previous build artifacts. To use another virtual environment, supply `-Python` with the path to its Python executable.

The desktop entry point is [app.py](app.py). The [scheduler](engine.py) manages assignments, [networking](network.py) handles discovery and transport, and [pipelines](pipeline.py) implement transforms and the ordered merge. The documentation site is a static set of files under [docs](docs/) and can also be read offline by opening `docs/index.html`.
