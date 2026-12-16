# Scenario index

84 scenarios. Run one with `python -m toyos run scenarios/NAME.json`, or open the web UI (`python -m toyos serve`).

## Threads

| Scenario | What it shows |
|---|---|
| `threads_many_to_one` | Threads, many-to-one model: one kernel thread, so a blocking call stops everything |
| `threads_one_to_one` | Threads, one-to-one model: three kernel threads overlap their I/O |

## CPU scheduling

| Scenario | What it shows |
|---|---|
| `mixed_io` | Mixed CPU / I-O workload |
| `priority_aging` | Priority scheduling, with aging: one low-priority job against a stream of high-priority ones |
| `priority_preemptive` | Preemptive priority (higher number = higher priority) |
| `priority_starvation` | Priority scheduling, no aging: one low-priority job against a stream of high-priority ones |
| `round_robin_q2` | Round Robin, q = 2 |
| `sjf_exp_average` | SJF with exponential-average burst prediction (the classic example) |
| `srtf_example` | Classic example - preemptive SJF (SRTF) |

## Synchronization

| Scenario | What it shows |
|---|---|
| `bounded_buffer_broken` | Bounded buffer WITHOUT the 'empty' semaphore (overflows) |
| `bounded_buffer_monitor` | Bounded buffer with a monitor and condition variables |
| `bounded_buffer_semaphores` | Bounded buffer with semaphores (capacity 3) |
| `dining_asymmetric` | Dining philosophers fixed: the last philosopher picks up the right fork first |
| `dining_naive_deadlock` | Dining philosophers: everyone grabs the left fork first (DEADLOCK) |
| `dining_room_limit` | Dining philosophers fixed: at most 4 at the table |
| `peterson` | Peterson's solution for two processes |
| `race_condition` | Race condition: two processes do counter++ 5 times each, no protection |
| `race_fixed_mutex` | Race condition fixed with a mutex |
| `readers_writers_reader_pref` | Readers-writers, reader preference (first problem) |
| `readers_writers_writer_pref` | Readers-writers, writer preference (second problem) |
| `semaphore_lock` | Same three processes, blocking semaphore lock |
| `spinlock` | Test-and-set spin lock, three processes |

## Deadlocks

| Scenario | What it shows |
|---|---|
| `banker_example` | Classic Banker's example (A=10, B=5, C=7) |
| `cycle_but_no_deadlock` | A cycle in the resource-allocation graph, but no deadlock |
| `deadlock_banker_avoids` | Same workload with Banker's algorithm (deadlock AVOIDED) |
| `deadlock_two_process` | Two processes, two resources, opposite order (DEADLOCK) |
| `detect_example` | Classic detection example, recovery: none |
| `detect_rollback` | Classic detection example, recovery: rollback |
| `detect_terminate` | Classic detection example, recovery: terminate |
| `detect_terminate_all` | Classic detection example, recovery: terminate_all |
| `dining_res_deadlock` | Dining philosophers with resources: left then right fork (DEADLOCK) |
| `dining_res_ordered` | Prevention: circular wait broken by a resource ordering (f0 < f1 < ... < f4) |
| `dining_res_request_all` | Prevention: no hold-and-wait (request both forks atomically) |
| `dining_res_rollback` | Detection + recovery: the naive philosophers, rescued by rollback |

## Main memory

| Scenario | What it shows |
|---|---|
| `fit_best` | Contiguous allocation, best-fit (30 jobs, 1000 bytes of memory) |
| `fit_first` | Contiguous allocation, first-fit (30 jobs, 1000 bytes of memory) |
| `fit_worst` | Contiguous allocation, worst-fit (30 jobs, 1000 bytes of memory) |
| `frag_compaction` | Same workload with compaction |
| `frag_no_compaction` | External fragmentation: 400 bytes free, but no hole fits F's 220 |
| `mem_wait` | Memory pressure: the third process waits for memory |
| `paging_asid` | Two processes switching: TLB flush vs address-space IDs |
| `paging_internal_fragmentation` | Internal fragmentation: the last page is never full |
| `paging_protection` | Protection: invalid page and write to a read-only page |
| `paging_tlb` | Paging with a 4-entry TLB |
| `segmentation_basic` | Segmentation: code, data and stack segments |

## Virtual memory

| Scenario | What it shows |
|---|---|
| `vm_alloc_equal` | Frame allocation: equal |
| `vm_alloc_proportional` | Frame allocation: proportional |
| `vm_belady_3` | Belady's anomaly: FIFO with 3 frames |
| `vm_belady_4` | Belady's anomaly: FIFO with 4 frames |
| `vm_clock` | Page replacement, CLOCK: the classic reference string with 3 frames |
| `vm_dirty_read` | Dirty pages: read loop over 5 pages with 3 frames |
| `vm_dirty_write` | Dirty pages: write loop over 5 pages with 3 frames |
| `vm_fifo` | Page replacement, FIFO: the classic reference string with 3 frames |
| `vm_global` | Global replacement: a big-loop process next to a small-loop process (12 frames) |
| `vm_local` | Local replacement: a big-loop process next to a small-loop process (12 frames) |
| `vm_lru` | Page replacement, LRU: the classic reference string with 3 frames |
| `vm_opt` | Page replacement, OPT: the classic reference string with 3 frames |
| `vm_thrash_3` | Multiprogramming level 3: each process loops over 6 pages, 24 frames shared |
| `vm_thrash_6` | Multiprogramming level 6: each process loops over 6 pages, 24 frames shared |

## File systems

| Scenario | What it shows |
|---|---|
| `fs_fragmentation_contiguous` | Fragmented disk, contiguous allocation: create a 20-block file after deleting every other file |
| `fs_fragmentation_linked` | Fragmented disk, linked allocation: create a 20-block file after deleting every other file |
| `fs_links` | Directories, hard links and symbolic links |
| `fs_permissions` | Protection: owner / group / other permission bits |

## Disk scheduling

| Scenario | What it shows |
|---|---|
| `disk_clook` | Disk scheduling, CLOOK: queue 98 183 37 122 14 124 65 67, head at 53 |
| `disk_cscan` | Disk scheduling, CSCAN: queue 98 183 37 122 14 124 65 67, head at 53 |
| `disk_fcfs` | Disk scheduling, FCFS: queue 98 183 37 122 14 124 65 67, head at 53 |
| `disk_look` | Disk scheduling, LOOK: queue 98 183 37 122 14 124 65 67, head at 53 |
| `disk_scan` | Disk scheduling, SCAN: queue 98 183 37 122 14 124 65 67, head at 53 |
| `disk_sstf` | Disk scheduling, SSTF: queue 98 183 37 122 14 124 65 67, head at 53 |
| `disk_starvation_fcfs` | Starvation test, FCFS: one request for cylinder 190 among a busy stream near cylinder 50 |
| `disk_starvation_scan` | Starvation test, SCAN: one request for cylinder 190 among a busy stream near cylinder 50 |
| `disk_starvation_sstf` | Starvation test, SSTF: one request for cylinder 190 among a busy stream near cylinder 50 |
| `fs_cache` | Buffer cache: 16 blocks; the same small file is read 8 times |
| `fs_contiguous` | File system, contiguous allocation: a 20-block file, then random and sequential reads, then an append |
| `fs_disk_contention` | Four processes read different files on one disk |
| `fs_fat` | File system, fat allocation: a 20-block file, then random and sequential reads, then an append |
| `fs_indexed` | File system, indexed allocation: a 20-block file, then random and sequential reads, then an append |
| `fs_linked` | File system, linked allocation: a 20-block file, then random and sequential reads, then an append |
| `fs_nocache` | Buffer cache: none; the same small file is read 8 times |

## I/O systems

| Scenario | What it shows |
|---|---|
| `io_dma` | I/O by dma: three 10-tick transfers while another process computes |
| `io_interrupt` | I/O by interrupt: three 10-tick transfers while another process computes |
| `io_polling` | I/O by polling: three 10-tick transfers while another process computes |

## Protection

| Scenario | What it shows |
|---|---|
| `protection_kill` | Same matrix, but a violation kills the process |
| `protection_matrix` | Access matrix: domains D1..D4 and the objects F1, F2, F3, printer |
