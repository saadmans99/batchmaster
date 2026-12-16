# Batchmaster

A job orchestration server for one machine. You queue real commands (video encodes, builds, test
suites, data imports, backups, ...); Batchmaster runs them on a fixed number of **worker slots**, lets a
**scheduling policy** decide who runs next, hands out **shared resources** (a GPU, a database, licences,
memory) without letting jobs deadlock, enforces **memory limits** and **timeouts**, retries failures,
respects **dependencies** between jobs, and **survives restarts and crashes**. You drive it from the
command line, a live terminal view, or a web dashboard.

It is the same idea as cluster schedulers and CI runners, scaled down to a single PC, and it is built
directly on the classic operating-system mechanisms: CPU scheduling, synchronisation, deadlock
avoidance / detection, and memory management, applied to real processes.

![dashboard](docs/dashboard.png)

## Quick start (no typing)

1. Double-click **Setup.bat** once (creates `.venv`, installs psutil and Batchmaster).
2. Double-click **Start Batchmaster.bat**: the server starts in that window (keep it open) and the dashboard opens in your browser.
3. Everything else is done in the dashboard: demo buttons, submitting jobs, policies, deadlock handling, settings,
   pause / resume / kill, job details and output, benchmark, stop server.

`Run Tests.bat` runs the automated test suite.

**Preset jobs** (in the Submit card): nine real jobs to try or show — a sales report, a fractal render with 4 worker
processes, model training that needs the GPU resource, a project's test suite, a `tar` backup, log compression, a
`certutil` checksum, an upload that fails once and is retried, and a job killed at its memory limit. Clicking one fills in
the form; everything they use (programs, sample data, a sample project) is in `workspace/` — see `workspace/README.md`.

## Instruction guide

`docs/Batchmaster_Instruction_Guide.pdf` walks through setting up, running and testing every feature from the web
dashboard, step by step, with screenshots, troubleshooting and a sign-off sheet.

## Install

Python 3.10+ and one package:

```
python -m venv .venv
.venv\Scripts\activate          (Linux / macOS: source .venv/bin/activate)
pip install -r requirements.txt
```

Optionally `pip install -e .` to get a `batchmaster` command; otherwise use `python -m batchmaster`.

## Quick start

```
python -m batchmaster serve --slots 2 --policy rr:quantum=2 --resource gpu=1 --open
```

In a second terminal:

```
python -m batchmaster submit --name encode -p 4 -- python demos/work.py --cpu 6
python -m batchmaster submit --name tests  -p 1 -- python demos/work.py --cpu 1
python -m batchmaster submit --name train  --needs gpu=1 --mem 300 -- python demos/work.py --cpu 3
python -m batchmaster submit --name report --after 1 --after 2 -- python demos/work.py --cpu 1
python -m batchmaster list
python -m batchmaster top          (live view; Ctrl+C to quit)
python -m batchmaster stats
```

`demos/work.py` is a stand-in workload that burns a given amount of **CPU time** (so a paused job really
makes no progress), and can also hold or leak memory, or fail with an exit code. Any command works:
`submit -- ffmpeg -i in.mov out.mp4`, `submit -- cmd /c build.bat`, `submit -- pytest`, ...

## Commands

| command | what it does |
|---|---|
| `start [same options as serve]` / `stop` | run the server in the background so one terminal is enough |
| `serve [--slots N] [--policy P] [--deadlock none\|avoid\|detect] [--resource NAME=N ...] [--ram MB] [--port 7878] [--fresh] [--open]` | start the server and the dashboard |
| `submit [--name] [-p PRIORITY] [-e ESTIMATE] [--mem MB] [--needs NAME=N] [--after ID] [--retries N] [--timeout S] -- command...` | queue a command |
| `batch FILE.json` | queue several jobs, with stages, per-stage resources and dependencies by name |
| `list`, `status ID`, `logs ID [-f]` | look at the queue, one job, a job's output |
| `pause ID...`, `resume ID...`, `kill ID...` | control jobs (pause really suspends the process tree) |
| `policy [SPEC]` | show or change the scheduling policy while jobs are running |
| `deadlock [none\|avoid\|detect\|check]` | show or change deadlock handling, or run detection now |
| `resources` | who holds and who waits for each resource |
| `stats [--jobs]` | waiting, turnaround and response times, utilisation, throughput, preemptions |
| `top` | live terminal view |
| `open` | open the web dashboard |
| `bench [--policies ...] [--slots N] [--out report.html]` | run one workload under every policy and write a comparison report |
| `shutdown` | stop the server (unfinished jobs are kept and re-run on the next start) |

The state folder defaults to `~/.batchmaster` (change with `--state DIR` or `BATCHMASTER_HOME`).

### Scheduling policies

| spec | behaviour |
|---|---|
| `fcfs` | first come, first served |
| `sjf` | shortest job first, using `--estimate` or a prediction from earlier runs with the same name (exponential average) |
| `srtf` | preemptive SJF: shortest remaining time first |
| `priority[:preemptive=1][,aging=N]` | lowest number first; `aging=N` improves a waiting job's priority every N seconds (no starvation) |
| `rr[:quantum=S]` | round robin with an S-second time slice |
| `mlfq[:quanta=A/B/...]` | multilevel feedback queue: round robin levels with growing slices, FCFS at the bottom |

Preemption is real: the running process tree is suspended (Windows `NtSuspendProcess`, POSIX `SIGSTOP`)
and later resumed, so a preempted job's CPU time stops counting.

### Deadlock handling

A job can be a list of **stages**; each stage may `acquire` resources before it starts and `release`
some after it ends (everything is released when the job ends). A job that holds one resource and waits
for another can deadlock with a job doing the opposite.

* `none` — grant whenever free. Opposite acquisition orders really deadlock; `deadlock check` and the
  dashboard show the cycle in the wait-for graph.
* `avoid` (default) — **Banker's algorithm**: each job's maximum claim is known up front, and a request
  is granted only if the system stays in a safe state.
* `detect` — grant whenever free, run the **detection algorithm** every second, and roll back a victim
  (fewest rollbacks, fewest resources held, least work done) so the others can finish.

## Demos

```
python -m batchmaster serve --fresh --slots 3 --resource db=1 --resource gpu=1 --resource license=1 --deadlock none
python -m batchmaster batch demos/deadlock.json        # three jobs in a circular wait -> real deadlock
python -m batchmaster deadlock check                   # shows #1 -> #2 -> #3 -> #1
python -m batchmaster deadlock detect                  # the cycle is broken by rolling back a victim
```

| file | shows |
|---|---|
| `demos/deadlock.json` | circular wait across three resources; compare modes `none`, `avoid`, `detect` |
| `demos/scheduling.json` | long and short jobs arriving together; compare `stats` under different policies |
| `demos/pipeline.json` | dependencies (download -> transforms -> report), a flaky job that is retried, a leaking job killed at its memory limit |

`python -m batchmaster bench` runs a fixed workload under every policy and writes
`bench-report.html` (charts of average waiting / turnaround / response time and a timeline per policy).

## Operating-system concepts in a real tool

| concept | where |
|---|---|
| Process creation, states, termination | `runner.py` (start, suspend, resume, kill a process tree), `model.py` (job states) |
| CPU scheduling: FCFS, SJF + exponential averaging, SRTF, priority + aging, RR, MLFQ | `policies/` |
| Preemption and context switches on real processes | `engine.py` (`_expire_quanta`, `_preempt_one`, `_preempt`) |
| Scheduling measures: waiting, turnaround, response time, utilisation, throughput | `metrics.py`, `bench.py` |
| Threads, mutual exclusion, condition variables, lost-wake-up prevention | `engine.py` (one lock + condition, dispatcher / worker / monitor / persister threads) |
| Producer-consumer with a bounded buffer | `events.py` (event log), submit handlers -> dispatcher |
| Lock ordering to prevent deadlock between our own locks | `resources.py` (engine lock always before ledger lock) |
| Deadlock: Banker's safety and request algorithms, detection, wait-for graph, recovery by rollback | `deadlock/algorithms.py`, `resources.py`, `engine.py` (`_detect`, `_rollback`) |
| Memory: reservations from a memory pool (admission control), per-job limits, working-set monitoring | `model.py` (`mem_mb` -> `ram_mb`), `engine.py` (`_monitor_loop`), `runner.py` |
| Crash consistency: atomic writes, recovery of the job table, orphan cleanup | `store.py`, `engine.py` (`_recover`) |
| Protection: loopback-only API, secret token, Host check | `server.py` |

## Project layout

```
batchmaster/
  engine.py        scheduling core and its threads
  model.py         jobs, stages, states, validation
  policies/        scheduling policies (plug-ins via registry.py)
  resources.py     resource ledger and deadlock modes
  deadlock/        pure deadlock algorithms
  runner.py        real process control (psutil)
  store.py         atomic persistent state
  events.py        event log (bounded buffer + writer thread)
  metrics.py       scheduling measures
  server.py        HTTP JSON API + dashboard
  client.py, cli.py, top.py, fmt.py   command line and terminal view
  bench.py         policy comparison and HTML report
  web/             dashboard (plain HTML / CSS / JS)
demos/             workloads and batch files
tests/             unittest suite
docs/              instruction guide (PDF), dashboard screenshot
workspace/         preset jobs: programs, sample data, sample project, output
```

## Tests

```
python -m unittest discover -s tests -t .
```

Unit tests cover the algorithms (classic Banker's and detection examples), the policies, validation,
the ledger, dependencies and storage; the rest run real processes: ordering under each policy,
preemption that really stops a process, all three deadlock modes, retries, timeouts, memory kills,
pause / resume / kill, 200 jobs submitted from 8 threads at once, recovery after a simulated crash, and
the HTTP API's token and Host checks.
