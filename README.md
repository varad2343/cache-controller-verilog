# 2-Way Set-Associative Write-Back Cache Controller

![cache-controller-verilog technical overview](docs/figure.jpg)

A 2-way set-associative, write-back, write-allocate data cache with LRU
replacement in Verilog-2001. It is verified against an independent Python
reference model on directed and random access traces. The checks cover hit and
miss behaviour, read data, the exact write-back sequence, the performance
counters, and the final memory image.

## Features

- **Geometry:** 16 sets x 2 ways x 16-byte lines (4 x 32-bit words), 512 bytes
  of data, set by parameters `SETS` / `INDEX_W`. The address splits as
  `tag[31:8] | index[7:4] | word[3:2]`.
- **Write-back and write-allocate.** A write hit sets the line's dirty bit. A
  write miss fetches the line first, then merges the bytes.
- **Byte strobes** (`wstrb`) on writes.
- **Replacement:** a miss fills the first invalid way (way 0 first).
  Otherwise it replaces the LRU way. LRU is one bit per set, updated on every
  completed access.
- **Dirty eviction:** the victim line is written back to memory before the
  refill.
- **FLUSH operation:** walks way 0 sets 0-15 and then way 1 sets 0-15. It
  writes back every dirty line and invalidates the whole cache.
- **Performance counters:** hits, misses, evictions and write-backs.
- **Interfaces:**
  - CPU side: valid/ready request, plus a one-cycle response pulse carrying
    the read data and a hit flag.
  - Memory side: one 128-bit line request at a time (valid/ready), answered by
    a one-cycle response pulse.

## Architecture

```
 CPU request ──► IDLE ──(READ/WRITE)──► LOOKUP ──hit──► respond, update LRU (+data/dirty on write) ──► IDLE
                  │                       │
                  │                       ├─miss, victim dirty──► WB_WAIT ──ack──► FILL_WAIT ──line──► LOOKUP (now hits)
                  │                       └─miss, victim clean/invalid────────────► FILL_WAIT ──line──► LOOKUP
                  │
                  └──(FLUSH)──► FLUSH ◄──ack── FL_WAIT      (dirty entry: write back, then invalidate)
                                  └── all 32 entries visited ──► respond ──► IDLE

 storage, indexed by {way, set}:  data[128] | tag[24] | valid | dirty      lru[set]: way to replace next
```

- A hit takes 2 cycles: one to accept the request, one to compare tags and
  respond.
- After a miss the request goes back through LOOKUP, so hits and filled misses
  share one data path. The response still reports `hit = 0`.

## Verification

```
model/cache_model.py      reference model written from the spec (not from the RTL)
model/traces.py           7 directed traces with hand-derived hit/data expectations,
                          4 random trace generators, hex-file writer
tests/test_cache_model.py pytest unit tests for the model (25 tests)
tb/mem_model.v            line memory, random READY stalls, 1..1+max_lat response latency
tb/tb_cache.v             self-checking testbench driven by the model's hex files
run.py                    regression + bug-injection runner (stdlib only)
```

**How the model is checked before it checks the RTL**
1. Directed traces carry hit/miss and data expectations derived by hand from
   the spec (LRU sequences, dirty evictions, strobes, flush). The model must
   reproduce them.
2. A policy-independent oracle replays every trace on a flat, cacheless
   memory, because a correct cache must be transparent. Every read result and
   the memory image after the final FLUSH must match that replay.
3. Every random trace must produce at least one hit, one miss, one clean
   eviction and one dirty eviction, or the run fails.

**What the testbench checks against the model, per trace**
- Hit flag of every READ and WRITE, and data of every READ.
- Every memory write: address and full line data, in order, plus the total
  count.
- The four performance counters and the full 64 KB memory image after the
  trailing FLUSH.
- Port rules:
  - CPU side: exactly one response per accepted request.
  - Memory side: VALID held until READY with a stable payload, only one
    outstanding request, and line-aligned in-range addresses.
- A watchdog fails the run on a hang.

`run.py` then cross-checks the counters and the dumped memory image against
the model a second time, outside the simulator.

**Traces**

| Trace | Content |
|---|---|
| `d_basic` | cold miss, same-line hit, write hit, flush, re-read from memory |
| `d_lru` | 3 tags in one set, LRU victim sequence |
| `d_dirty_evict` | dirty victims written back and re-read |
| `d_wstrb` | every interesting strobe pattern incl. `0000` |
| `d_write_allocate` | partial write miss merged into fetched line |
| `d_flush_mid` | dirty + clean lines, flush mid-trace, flush of empty cache |
| `d_sweep` | all 16 sets through fill / hit / evict cycles |
| `r_hot` | 4000 ops in a 1 KB working set (2x the cache) |
| `r_conflict` | 4000 ops, 6 tags fighting for each 2-way set |
| `r_large` | 4000 ops uniform over 64 KB |
| `r_locality` | 6000 ops, drifting 256 B window, 15% far accesses, random flushes |

## How to run

Requirements: Icarus Verilog (`iverilog`, `vvp`) and Python 3 (`pytest` for
the unit tests only). `run.py` looks for the tools on `PATH`, then in
`$IVERILOG_BIN`, then in `D:\iverilog\bin`.

```
python -m pytest -q        # reference-model unit tests
python run.py              # 17 traces, exits 0 only on ALL TESTS PASSED
python run.py --mutants    # inject 7 bugs one at a time, exits 0 only if all are caught
```

Generated hex files and logs go to `build/` (git-ignored).
`build/traces/<name>/` can be replayed by hand with
`vvp -n build/tb_cache.vvp +cnt=... +trace=...`; see the header of
`tb/tb_cache.v` for the full plusarg list.

## Measured results

Measured with Icarus Verilog 12.0 (devel build) on Windows, Python 3.12.

- `pytest`: 25 passed.
- `python run.py`: 17/17 traces passed in 12.0 s, ending with
  `ALL TESTS PASSED`. Over all traces the model saw 46,219 operations: 18,752
  hits, 27,407 misses, 11,287 clean evictions and 14,523 dirty evictions.
- `python run.py --mutants`: 7/7 injected bugs caught in 12.8 s. The baseline
  passed the same 9 traces first.

Latency is measured in clock cycles from the request handshake to the response
pulse.

| Trace (seed) | Memory model | Ops | Hit rate | Hit lat | Clean-miss lat avg / max | Dirty-miss lat avg / max | Total cycles |
|---|---|---|---|---|---|---|---|
| r_hot (1) | stall 30%, lat 0-6 | 4,001 | 1998/4000 = 50.0% | 2 | 9.39 / 16 | 15.78 / 26 | 39,498 |
| r_conflict (1) | stall 30%, lat 0-6 | 4,001 | 1324/4000 = 33.1% | 2 | 9.36 / 15 | 15.80 / 26 | 44,433 |
| r_large (1) | stall 30%, lat 0-6 | 4,001 | 31/4000 = 0.8% | 2 | 9.41 / 16 | 15.75 / 25 | 58,388 |
| r_locality (1) | stall 30%, lat 0-6 | 6,001 | 3494/5985 = 58.4% | 2 | 9.37 / 16 | 15.83 / 28 | 53,035 |
| r_conflict (3) | no stall, lat 0, no CPU gaps | 4,001 | 1340/4000 = 33.5% | 2 | 6 / 6 | 9 / 9 | 26,683 |
| r_locality (4) | stall 70%, lat 0-12 | 6,001 | 3527/5988 = 58.9% | 2 | 14.39 / 32 | 25.56 / 50 | 81,136 |

With an ideal memory, a hit takes 2 cycles, a clean miss 6 and a dirty miss 9.

**Injected bugs and the checks that caught them**

| Injected bug | Failing traces | Checks fired |
|---|---|---|
| LRU bit points at the most recently used way | 5/9 | hit_flag, writeback, counters |
| Write hit does not set dirty | 8/9 | read_data, writeback, counters, final_mem |
| Victim written back to the new line's address | 3/9 | writeback, read_data, final_mem |
| Byte strobes ignored on write hits | 4/9 | read_data, writeback, final_mem |
| Refilled line inherits the victim's dirty bit | 3/9 | writeback, counters |
| Clean victims also written back | 5/9 | writeback, counters |
| FLUSH skips way 1 | 4/9 | hit_flag, writeback, counters, final_mem |

A further mutant, "fill the LRU way even if the other way is invalid", went
undetected. On inspection it is equivalent in this design, so it was removed
from the list. Lines only become invalid through FLUSH, which invalidates both
ways and resets LRU, so the LRU bit always already points at the invalid way.

## Limitations

- **Simulation only.** The design has not been synthesized, so there are no
  area, timing or Fmax numbers, and no FPGA or silicon testing.
- **Only the default geometry was simulated.** The RTL is parameterised by
  `SETS`/`INDEX_W`, but the model, the traces and the testbench are fixed at
  16 sets and a 64 KB memory.
- **Flip-flop storage.** Tag and data arrays are flip-flop arrays with
  combinational read. A real implementation would use SRAM macros with
  registered reads, which adds a pipeline stage.
- **Blocking cache.** It handles one request at a time: no hit-under-miss, no
  write buffer and no pipelining, so the best case is one hit every 2 cycles.
- **Word accesses only.** Address bits [1:0] are ignored and sub-word reads
  are not supported.
- **Simple memory interface.** It is a custom line-wide valid/ready protocol,
  not AXI, with no bursts or critical-word-first.
- **FLUSH is a full walk.** It visits all 32 entries, even when nothing is
  dirty.
- **No coherence** and no uncached or MMIO path.
- **Shared author.** The RTL and the reference model have the same author.
  The hand-derived directed expectations and the flat-memory oracle reduce
  the risk of a shared misunderstanding, but do not remove it. No code
  coverage was collected.
- **Toolchain coverage.** Verified only with Icarus Verilog 12.0 on Windows.
  The GitHub Actions workflow (Ubuntu, apt `iverilog`) is included but has not
  been run.
