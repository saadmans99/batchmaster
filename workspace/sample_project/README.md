# ToyOS

A modular, runnable **operating-system simulator** for learning and experimenting with how an operating system works. Pure Python 3.11, standard library only.
It simulates a CPU running processes and implements, as plug-ins you can switch on per scenario, the main algorithms of an operating system:
CPU scheduling, synchronization, deadlocks, memory management, virtual memory, disks, file systems, protection and more.
Everything is observable: every run produces a Gantt chart, metrics and a complete event log, as text, JSON, or in a local web UI.

| | |
|---|---|
| Code | `toyos/` (about 4,700 lines) |
| Tests | `tests/` (233 tests, all passing; classic numbers from the classic examples are asserted) |
| Scenarios | `scenarios/` (84 ready-made experiments, listed in [scenarios/INDEX.md](scenarios/INDEX.md)) |
| Guidebooks | `guidebooks/Stage1..Stage8_Guidebook.pdf` (illustrated walkthrough of each stage) |
| Testing guide | `guidebooks/ToyOS_Testing_Guide.pdf` (step-by-step checklist to test every feature; rebuild with `python tools/guidebook/testing_guide.py`) |
| Docs | `docs/ARCHITECTURE.md`, `docs/CONCEPT_MAP.md`, `DEVLOG.md`, `PLAN.md` |

## Quick start

```
cd F:\ToyOS
python -m toyos list                                   # what is registered (schedulers, instructions, subsystems, ...)
python -m toyos run scenarios/round_robin_q2.json      # Gantt chart + metrics (matches the hand-worked result)
python -m toyos serve                                  # the web UI at http://127.0.0.1:8765
python -m toyos check                                  # run all 84 scenarios as a health check
python -m unittest discover -s tests -t .              # run the 233 tests
```

More commands:

```
python -m toyos run SCENARIO.json --scheduler rr:quantum=3     # override the CPU scheduler
python -m toyos run SCENARIO.json --trace                      # print the full event log
python -m toyos run SCENARIO.json --json out.json              # metrics + timeline + events + subsystem results
python -m toyos compare scenarios/srtf_example.json --schedulers fcfs sjf srtf rr:quantum=2
python -m toyos demo security | transactions | protection      # topics without a process-level scenario
```

Scheduler specs: `name:key=value,key=value` (`priority:preemptive=true,high_is_better=true,aging=2`, `mlfq:quanta=2/4`, `sjf:predict=exp,alpha=0.5`).

## What is inside

| Stage | Topic | Where |
|---|---|---|
| 1 | Processes, 6 CPU schedulers (FCFS, SJF, SRTF, Priority, RR, MLFQ), metrics, Gantt | `kernel.py`, `schedulers/` |
| 2 | Race conditions, semaphores, mutexes, monitors, reader/writer, spin locks, Peterson, classic problems | `sync.py` |
| 3 | Resource-allocation graphs, Banker's algorithm, prevention, detection, recovery | `deadlock/` |
| 4 | Contiguous allocation, paging, TLB, page-table structures, segmentation | `memory/` |
| 5 | Demand paging, 6 replacement algorithms, thrashing, buddy system | `vm/` |
| 6 | Disk scheduling (6 policies), RAID 0/1/5, file system (4 allocation methods), protection bits | `storage/`, `fs/` |
| 7 | Local web UI | `web/` |
| 8 | Threads, I/O modes, protection domains, security demos, transactions, SJF prediction, aging | `threads.py`, `iomodes.py`, `protection.py`, `security.py`, `transactions.py` |

See [docs/CONCEPT_MAP.md](docs/CONCEPT_MAP.md) for the concept-by-concept coverage, including what was deliberately **not** implemented.

## How to use it for your own experiments

A scenario is a small JSON file: which scheduler, which processes, and what each process does.

```json
{ "name": "my experiment",
  "scheduler": {"name": "rr", "quantum": 3},
  "subsystems": {"vm": {"size": 1024, "page_size": 256, "replacement": "lru"}},
  "processes": [
    {"pid": "A", "arrival": 0, "program": "malloc 2048; access 0; access 256; access 512; access 0"},
    {"pid": "B", "arrival": 2, "program": "cpu 4; io 3 disk; cpu 2"} ] }
```

Processes run tiny programs (`cpu 3; io 2 disk; wait mutex; request A 1; malloc 4096; access 100; fread /f; ...`). Load it with
`python -m toyos run my.json`, or paste it into the web UI's scenario editor. The 50 available instructions are listed by `python -m toyos list`.

## Adding something new (the design goal)

Nothing in the kernel names a concrete algorithm. To add a scheduler, a page-replacement policy, a disk policy, an instruction, or a whole subsystem,
register it (`@registry.register("scheduler", "mine")`) and use its name in a scenario. `docs/ARCHITECTURE.md` explains the extension points
(`registry`, `Op`, `kernel.attach`, `wake`, `block_reason`, `terminate`, `spawn`, `on_tick`, `on_stall`, `busy`).

## Rebuilding the guidebooks and scenarios

```
pip install reportlab pillow                 # only needed for the PDFs
python tools/guidebook/stage1.py ... stage7.py
python tools/make_stage2_scenarios.py ... make_stage8_scenarios.py ; python tools/make_index.py
```

Charts in the guidebooks are drawn from real simulation runs, so rebuild a PDF if behaviour changes. A written project **report** has deliberately not been
produced yet; `docs/`, `DEVLOG.md` and the guidebooks contain everything needed to write it quickly.
