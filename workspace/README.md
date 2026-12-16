# Workspace for the preset jobs

Everything the dashboard's **Preset jobs** work on lives here, so they run on any computer:

| Path | What it is |
|---|---|
| `presets.json` | the preset jobs (command, working folder, priority, estimate, memory, resources, retries) |
| `tools/` | the job programs (standard-library Python only) |
| `data/sales.csv`, `data/logs/` | generated sample data (fixed seed; `python tools/make_data.py` recreates it if missing) |
| `sample_project/` | a small Python project with its own test suite, used by "Run a test suite" and "Back up the project" |
| `output/` | results: `sales-report.html`, `mandelbrot.bmp`, `model.json`, `archive-*/`, `sample_project-backup.tgz` |

| Preset | Real work | Shows |
|---|---|---|
| Sales report | parses 150,000 CSV records, writes an HTML report (~5 s) | a CPU-bound job, scheduling |
| Render image (4 processes) | fractal rendered by 4 worker processes (~12 s) | a job with child processes: pause / kill act on all of them |
| Train model (needs the GPU) | gradient-descent model fitting (~7 s) | a resource only one job may hold |
| Run a test suite | `python -m unittest` in `sample_project` (~3 s) | a real program's test run |
| Back up the project (tar) | Windows `tar` makes a .tgz | uses the `disk` resource |
| Compress web logs | gzips 100 MB of logs (~4 s) | holds `disk`; a backup submitted meanwhile waits ("needs 1 disk (in use)") |
| Verify a file (certutil) | Windows `certutil` SHA-256 checksum | a short, urgent (priority 1) job |
| Upload results (fails once) | first attempt fails, retry succeeds | automatic retries |
| Load everything in memory | holds several copies of the data | killed at its 150 MB memory limit |
