# Performance

How fast the emulator runs, how to measure it, and where the time
goes.  AGENTS.md: performance matters, but not cycle accuracy; measure
before and after any optimization.

## Reproducing

```
make bench                                  # everything, a few minutes
make bench BENCH_ARGS="--save-baseline before"
make bench BENCH_ARGS="--baseline before"   # after a change: the difference
cargo bench -p mc683xx-bench --bench core -- 'core/nop$'   # one benchmark
```

The benchmarks are [criterion](https://crates.io/crates/criterion)
0.8, without its plotting and rayon features, in the workspace member
`benches/` (package `mc683xx-bench`, not published).  `make ci` does
not run them; its clippy compiles them, and its tests run the shared
setup's own tests (`benches/src/lib.rs`), so a kernel that stops
working fails `make ci`.

Criterion's times move with the machine's load and clock.  For a
count that does not, `benches/examples/iterations.rs` runs a fixed
count of a `core/*` or `chip/*` kernel's iterations under `perf
stat`, whose host instruction count is the same from run to run:

```
cargo build --profile bench -p mc683xx-bench --example iterations
taskset -c 2 perf stat -e instructions:u,cycles:u \
    target/release/examples/iterations core nop 5000
```

## What is measured

- `core/*` (`benches/core.rs`): the core alone, on 256 Kbytes of
  zero-wait RAM, nothing on the bus, no interrupts.  Each kernel
  (`benches/src/kernel.rs`) is a few instructions repeated end to end
  into a sled; an iteration runs the sled from its start for 20,000
  clocks.  A kernel the core does not have yet takes an illegal
  instruction or line A/F exception in calibration and is skipped, so
  the list names instructions before they land.
- `chip/*` (`benches/chip.rs`): the MC68331 with the Z3805A's map
  (`benches/src/board.rs`): boot code programs its chip selects, stops
  the watchdog, then runs a sled from the boot flash on CSBOOT (one
  wait state).  `flash_nop` fetches only; `ram_move` reads RAM through
  the page tables (`move.w (abs).l,d0`); `peripheral_move` reads a peripheral
  on CS5 (8-bit, 12 wait states) through the `Bus` and the chip-select
  decode.  `flash_nop_pit_masked` runs the PIT at its shortest period
  with interrupts masked, so the run syncs every 1024 clocks;
  `flash_nop_pit_interrupting` also takes each PIT interrupt, whose
  handler is `rte`.  `flash_nop_qspi_words` and `flash_nop_qspi_bytes`
  run a 16-entry QSPI queue in wraparound beside the sled, to a
  peripheral that echoes, at the fastest SCK and the shortest delays
  the 58503A's firmware uses (SPBR 2, DSCKL 1, the standard delay
  after transfer, CONT): 16-bit transfers, 83 clocks an entry, or
  8-bit, 51.  `flash_nop_qspi_bytes_deferred` runs the 8-bit queue to
  a peripheral whose calls may be deferred (`SpiPeripheral::deferrable`).
- `spi/*` (`benches/spi.rs`): one 16-bit QSPI transfer to a 36-stage
  shift register on the falling edge, an MC144110's, walked edge by
  edge (`mc683xx_board::spi::exchange`) in modes 2 and 3, against the
  same register shifted as a word (`word`).  Throughput is transfers.
  On the machine below: 40-50 ns a walked transfer, under 1 ns a
  word.  A 16-bit transfer at the fastest SCK takes 64 system
  clocks, so a peripheral that walks its bits costs well under the chip's
  time for them; a peripheral that does not care about edges answers with
  the word.  The `chip/*qspi*` benchmarks do not go through a board's
  peripherals and are unchanged by it.
- `peripherals/*` (`benches/peripherals.rs`): the board layer (`mc683xx-board`),
  a board file's peripheral on CS1 that the firmware writes in a loop, a
  word a write, from the reset clock, an iteration 1 ms of board time.
  `registers_writes` writes a `registers` peripheral, which drives nothing;
  `latch_writes` a 74x374 whose Q0 is on PQS0 and changes at each
  write.
- `demo/mandelbrot` (`benches/demo.rs`, `benches/src/demo.rs`): compiled
  code, not a kernel.  The example demo board
  (`examples/boards/demo.toml`) and its C firmware, from a snapshot
  at its first prompt: `m` typed, a byte a 1 ms turn as `mc683xx-run`
  types piped input, and run to the next prompt.  An iteration
  restores the snapshot, then runs 0.273 s of board time, 483,040
  instructions: the 64 by 24 Mandelbrot set in Q12 fixed point, and
  its about 1,590 characters to the SCI at its fastest rate, SCBR 1,
  524288 baud.  Counted with the runner's `--watch-code` on the SCSR
  reads, `put_char` finds TDRE clear 259 times, 777 instructions and
  0.36 ms of the board time, and the PIT's 279 interrupts run about
  2,500 instructions: over 99% of the instructions are the command's
  computation and its writes to SCDR.
- `access/*` (`benches/access.rs`): a debugger's access with no bus
  cycle, a bare machine's `poke_bytes` and `peek_bytes` of 512 Kbytes, into RAM
  (`ram_*`) and through a peripheral that peeks and pokes its own array
  (`peripheral_*`), as a host loads an image into a part.  Throughput
  is bytes.
- `hooks/*` (`benches/hooks.rs`): what the hooks cost the core, on
  the `nop`, `move_indirect` and `clr_indirect` kernels: `unhooked`;
  `code_elsewhere` and `write_elsewhere`, a hook on two bytes of the
  RAM's pages that no sled reaches, so it never fires; and
  `code_everywhere`, a Rust code hook that does nothing, called on
  every instruction.  `hooks/add_remove` adds and removes a code
  hook on the RAM; `opcode_elsewhere`, `opcode_unmatched` and
  `opcode_everywhere` an opcode hook beside the sled, over it matching
  no opcode, and everywhere matching every one; `coverage_elsewhere`
  and `coverage_sled` add an execute coverage beside the sled or over
  it, `read_coverage_data` a read coverage over the data the kernels
  read (A0's) and `write_coverage_output` a write coverage over what
  they write (A1's).  From Python,
  `crates/python/benches/hooks.py`
  (Python hooks, below).
- `core/*_limited` (`benches/core.rs`): the `nop` and
  `move_indirect` sleds run by `Cpu::run_limited`, their
  instructions the limit, as a bare host runs: what the limits'
  checks cost.
- `*/short_runs`: 1000 runs of one clock each, the cost of a run call:
  `Cpu::run_for` alone, and `Mc68331::run_for` with its syncing.
- `tables/*` (`benches/tables.rs`): building the 64K-entry instruction
  and timing tables.  The core builds each once per process, so each
  sample is a fresh process timing the first run that builds it.

Throughput is instructions per second (criterion's "elem/s"), counted
in a calibration run one instruction at a time; interrupt entries
count as instructions.  Each benchmark prints its calibration: the
instructions and emulated clocks an iteration runs.  The emulated
clock rate is the clocks per iteration over the time per iteration,
and the speed relative to a real 68331 that rate over 16.777216 MHz
(the 68331's usual clock from a 32.768 kHz crystal) or 25 MHz (its
fastest part).

## Baseline

The plain interpreter, with the QSM, the GPT and most instructions,
without any of the optimizations below: the reference they are
measured against.  Machine: Intel Core i9-13900H (6 performance and 8
efficiency cores, 20 threads), 64 GB, Linux 7.0.0, rustc 1.98.1, the
default release profile (no LTO, 16 codegen units), under a load
average of about 30 from other builds on the same machine, so the numbers are pessimistic and
noisy: runs of the same code differed by up to 10% (`chip/*`) and 2x
(single kernels, at worst).  Treat them as a floor and an order of
magnitude; compare before and after on one machine, interleaved.

| Benchmark | Clocks per instruction | ns per instruction | MIPS | Emulated MHz | vs 16.78 MHz | vs 25 MHz |
| --- | --- | --- | --- | --- | --- | --- |
| `core/nop` | 2.00 | 24.6 | 40.7 | 81 | 4.9x | 3.3x |
| `core/moveq` | 2.00 | 24.8 | 40.4 | 81 | 4.8x | 3.2x |
| `core/move_register` | 2.00 | 47.0 | 21.3 | 43 | 2.5x | 1.7x |
| `core/move_indirect` | 4.00 | 60.4 | 16.6 | 66 | 3.9x | 2.6x |
| `core/move_postincrement` | 10.00 | 92.2 | 10.8 | 109 | 6.5x | 4.3x |
| `core/move_displacement` | 7.00 | 72.4 | 13.8 | 97 | 5.8x | 3.9x |
| `core/move_indexed` | 10.00 | 77.1 | 13.0 | 130 | 7.7x | 5.2x |
| `core/move_immediate_absolute` | 10.00 | 89.5 | 11.2 | 112 | 6.7x | 4.5x |
| `core/add_register` | 2.00 | 48.3 | 20.7 | 41 | 2.5x | 1.7x |
| `core/addq` | 2.00 | 48.5 | 20.6 | 41 | 2.5x | 1.6x |
| `core/cmp_register` | 2.00 | 44.1 | 22.7 | 45 | 2.7x | 1.8x |
| `core/tst` | 2.00 | 36.6 | 27.3 | 55 | 3.3x | 2.2x |
| `core/lsl_immediate` | 6.00 | 44.2 | 22.6 | 136 | 8.1x | 5.4x |
| `core/mulu` | 26.00 | 36.7 | 27.3 | 709 | 42.3x | 28.4x |
| `core/lea_displacement` | 5.00 | 44.9 | 22.3 | 111 | 6.6x | 4.5x |
| `core/bra_self` | 8.00 | 27.6 | 36.2 | 290 | 17.3x | 11.6x |
| `core/dbra_self` | 9.00 | 36.4 | 27.5 | 247 | 14.7x | 9.9x |
| `chip/flash_nop` | 4.00 | 40.5 | 24.7 | 99 | 5.9x | 4.0x |
| `chip/ram_move` | 16.00 | 99.9 | 10.0 | 160 | 9.5x | 6.4x |
| `chip/peripheral_move` | 28.00 | 253.0 | 4.0 | 111 | 6.6x | 4.4x |
| `chip/flash_nop_pit_masked` | 4.00 | 40.7 | 24.6 | 98 | 5.9x | 3.9x |
| `chip/flash_nop_pit_interrupting` | 4.24 | 42.4 | 23.6 | 100 | 6.0x | 4.0x |

| Benchmark | Time |
| --- | --- |
| `core/short_runs` | 29.3 ns per run |
| `chip/short_runs` | 183.2 ns per run |
| `tables/instructions` | 5.66 ms; 0.97 ms with registration enumerating only a pattern's free bits |
| `tables/timing` | 5.22 ms |

So the plain interpreter runs firmware about 2 to 10 times faster than
a 16.78 MHz 68331, not the "tens of times" PLAN.md expects; register
to register instructions, which the real part does in 2 clocks, are
the slowest relative to it, and those the tables charge many clocks
(`mulu`, at its maximum of 26) the fastest.

## Where the time goes

`perf` is not available to unprivileged users on the measuring
machine (`perf_event_paranoid` 4), so the evidence is from gdb: a
sampling profile (SIGINT every 20 ms, 400 samples, inlined frames
resolved from debug info, `CARGO_PROFILE_BENCH_DEBUG=true`), and exact
counts of host instructions per emulated instruction (`stepi` from one
entry of an instruction's handler to the next, in the measured loop),
on the baseline.

| Benchmark | Host instructions per emulated instruction |
| --- | --- |
| `core/nop` | 240 |
| `core/move_register` | 473 |
| `chip/flash_nop` | 358 |
| `chip/peripheral_move` | 1923 |
| `chip/short_runs` | 1736 per run |

The baseline's hot spots, largest first, each with what
Optimizations, below, does about it:

1. **The run loop's per-instruction bookkeeping** (`Cpu::run_for`,
   `Cpu::step`): about 100 of a NOP's 240 host instructions.  Each
   instruction resets about ten fields, builds a `Core`, samples the
   interrupt level through `dyn Interrupts`, loads both tables through
   their `OnceLock`s, and matches a `(Result<Flow, Exception>,
   Option<Fault>)` pair through closures.  Cut by 70 a NOP, in two
   passes (Optimizations, a leaner `step`).
2. **Instruction fetch** (`fetch_word`, `access_read`, `cycle_read`,
   `Memory::read`): about 80 of a NOP's.  Every fetch goes through the
   page table: the address mask, `program_space` (11 alone), three
   bounds-checked indexings and the stall computation.  Cut by a
   cached code page (Optimizations).
3. **Effective addresses decoded at run time**: MOVE.L D0,D1 costs
   473, twice a NOP; `move_` and `effective_address` are 70% of its
   samples, with one handler per family that decodes both fields each
   time.  Cut by specializing the families by size and mode
   (Optimizations).
4. **The chip's interrupt level, every instruction** (`Board::level`):
   about 120 host instructions per instruction (`chip/flash_nop` 358
   against `core/nop` 240), polling the SIM, every module's request
   and every wired peripheral's `interrupt_request`.  Cached
   (Optimizations).
5. **Chip-select decode on every external cycle**: of a peripheral read's
   1923, about 600 are `ChipSelects::matches` scanning all twelve
   selects, collecting into a `Vec` (a heap allocation and free per
   cycle); a word on an 8-bit port decodes three times.  Decoded per
   page, with no allocation (Optimizations).
6. **Next-event syncing** (`chip/short_runs`): a one-clock run costs
   1736, of which about 800 are the GPT's `next_event` (`tick_matters`,
   `next_tick`, `matches`) and its `advance`, though the benchmark
   never enables a GPT interrupt: 183 ns a run, against 64 ns for the
   same run without the GPT.  It matters to hosts that run in short
   quanta and to firmware that keeps the PIT or a GPT channel busy.
   With the GPT's next event cached, and the SIM's and the modules' in
   the chip (Optimizations): 1225.
7. **Table builds**: registering each of about 90 opcode patterns by
   filtering all 65536 opcodes is 6 million tests, so the instruction
   table enumerates only the opcodes each pattern leaves free; the
   timing table decodes every opcode by a linear search of the
   encoding rows.  About 11 ms once per process by filtering, about 6
   by enumerating.

## Candidate optimizations

Measured with an interleaved A/B harness (the original and a modified
copy of the crates in one binary, alternating trials, minimum of 1000
each; an A/A run differs by up to 9%).  Those marked done are in
Optimizations; the others are open, each needing its own design and
review.

| Change | Measured or estimated gain |
| --- | --- |
| Specialize MOVE (and the other families) by mode, as PLAN.md intends | Measured: a register-to-register fast path made `core/move_register` 0.55x the time (1.8x faster).  Done (below). |
| Cache the chip's interrupt level, recomputed after a bus cycle to the board, a quantum's `advance`, an acknowledge, a reset or a host call that changes pins or peripherals | Measured (sampled once per quantum, an upper bound): `chip/flash_nop` 0.79x, `flash_nop_pit_interrupting` 0.69x, `ram_move` 0.90x.  Done (below). |
| Cache each module's next event, recomputed only when its registers are written or it is advanced past it | Estimated from counts: `chip/short_runs` about 2x faster (1736 to about 900).  Done for the GPT: measured with criterion, `chip/short_runs` 218 to 126 ns per run (0.58x), `chip/flash_nop` within noise (+4%, load average 27).  A debug assertion checks the cache against the search.  Then for the SIM and the modules together, in the chip (below): 1335 to 1225 host instructions a run. |
| Leaner `step`: fewer per-instruction resets, no `OnceLock` loads in the loop, the common no-fault path first | Estimated from counts: about 100 of a NOP's 240, up to 1.5x on simple instructions.  Done in two passes, 29 and then 41 (below); about 9 more are the `dyn Interrupts` call and handler results in memory. |
| Fetch through a cached code page (PLAN.md, Memory) | Estimated from counts: about half of the 80 fetch instructions.  A naive shortcut through `Memory::read` measures slower (1.05-1.2x the time), so this needs the real cache, not a bypass.  Done (below). |
| Chip-select decode cached per page for peripheral pages, no `Vec` | Estimated from counts: about 30% of a peripheral cycle.  Removing the `Vec` alone measured 0.94x on `peripheral_move`, within noise of the level cache's share.  Done (below). |
| Fat LTO and one codegen unit | Measured with criterion: 5-20% on most benchmarks.  A host's profile, not ours: a library's profile settings do not reach its users.  Measured again at 0.2.0, for the wheels we build ourselves: mixed, `chip/flash_nop` -16% and `chip/short_runs` -10% but `core/move_register` +44%, `core/add_register` +40% and `core/move_indirect` +22%, inlining moving across the whole build; not adopted. |
| Instruction table registration by enumerating only a pattern's free bits | Measured: `tables/instructions` 5.7 ms to 0.97 ms (done). |
| Timing table built at compile time (its decoder is `const fn`) | Estimated: its 5.2 ms to zero, at some compile time. |

A predecoded block cache and lazy condition codes (PLAN.md, Deferred
optimizations) come after these: the per-instruction overhead they
would amortize is mostly the loop and fetch above, which are cheaper
to cut directly.

## Against silicon

The only real-hardware timing so far
([smartclock](https://github.com/charlieh0tel/smartclock),
`docs/firmware/restart.md`, "The watchdog"): on a bench Z3801A (3543-A), a watchdog
reset to the `scpi >` prompt took roughly 1.0 to 2.1 s by hand.  The
chip reaches the Z3805A 3543B's prompt (same boot code and checksums)
at 1.1 s of emulated time, Unicorn's 2-cycles-a-byte estimate at
0.68 s.  Coarse (a Z3801A, a warm reset, a hand timing), but it fits
the CPU32RM section 8 model and not the flat estimate.  A host-
timestamped first console byte after power-on is the better number
still to get.

## Optimizations

Each measured two ways on the same machine under the same load: host
instructions per emulated instruction, counted with gdb (`stepi`
across one whole `Cpu::run_for` of the benchmark's kernel, a few hundred
clocks, divided by the instructions it ran; exact and repeatable, but
a rebuild that changes only inlining elsewhere moves a count by up to
10%), and criterion's median time per iteration, the before and after
trees run interleaved three times and the lowest median of each
taken (load average about 26).

**Handlers specialized by size and effective address kind** (PLAN.md,
Interpreter): MOVE by size, source and destination; MOVEA, TST and
ADD, SUB, CMP, AND, OR `<ea>, Dn` by size and source.

| Benchmark | Host instructions before | After | Criterion before | After | Speedup |
| --- | --- | --- | --- | --- | --- |
| `core/nop` | 240 | 240 | 244 us | 236 us | 1.0x |
| `core/move_register` | 473 | 258 | 474 us | 256 us | 1.85x |
| `core/move_indirect` | 592 | 400 | 318 us | 181 us | 1.75x |
| `core/move_postincrement` | 917 | 742 | 182 us | 138 us | 1.3x |
| `core/move_displacement` | 692 | 503 | 202 us | 126 us | 1.6x |
| `core/move_indexed` | 741 | 551 | 151 us | 105 us | 1.45x |
| `core/move_immediate_absolute` | 921 | 681 | 180 us | 127 us | 1.4x |
| `core/add_register` | 446 | 284 | 438 us | 242 us | 1.8x |
| `core/tst` | 365 | 254 | 364 us | 174 us | 2.1x |
| `chip/ram_move` | 982 | 780 | 73 us | 48 us | 1.5x |

Building the instruction table, picking a handler per opcode, takes
as long as without it (`tables/instructions`, 0.76 ms and 0.70 ms).

**The chip's interrupt level cached** (PLAN.md, Interrupts): the board
recomputes it only after an event that can change a source (a bus
cycle to the board, an acknowledge, a quantum's `advance`, a reset, the
host's change of a pin, a peripheral or a module), not at every
instruction.  A debug assertion checks the cached level against a
fresh one at every sample, so every debug test checks it; a test runs
a PIT and an SCI interrupt program in one long run and one
instruction at a time and checks both logs against a log recorded
without the cache.  Criterion's medians are noisier here (load average
about 26).

| Benchmark | Host instructions before | After | Criterion before | After | Speedup |
| --- | --- | --- | --- | --- | --- |
| `chip/flash_nop` | 422 | 279 | 103 us | 65 us | 1.5x |
| `chip/flash_nop_pit_interrupting` | 428 | 282 | 89 us | 59 us | 1.5x |
| `chip/ram_move` | 780 | 640 | 51 us | 38 us | 1.2x to 1.35x |
| `chip/peripheral_move` | 1813 | 1819 | 65 us | 65 us | 1.0x: a peripheral cycle each instruction recomputes it |

**Chip-select decode per page** (PLAN.md, Memory): a page table
rebuild also records, for each 2-Kbyte page, the selects whose blocks
hold it (`ChipSelects::at`; a block is at least a page and aligned to
its size), and an external cycle tries only those, collected on the
stack, not into a `Vec`.  While a decode change awaits its rebuild a
cycle tries all twelve; a debug assertion checks every cycle's
matches against all twelve.

| Benchmark | Host instructions before | After | Criterion before | After | Speedup |
| --- | --- | --- | --- | --- | --- |
| `chip/peripheral_move` | 1819 | 1539 | 61.8 us | 52.2 us | 1.18x |

**Fetch through a cached code page** (PLAN.md, Memory): the fetch
fast path, inlined, reads the word through the page fetch last used,
with no page table lookup; the rest of fetch, out of line.  Criterion
did not separate this change from the load (medians moved both ways
by up to 1.6x between rounds), so the counts are the evidence.

| Benchmark | Host instructions before | After |
| --- | --- | --- |
| `core/nop` | 250 | 214 |
| `core/move_register` | 268 | 232 |
| `core/move_indirect` | 412 | 375 |
| `core/add_register` | 294 | 257 |
| `chip/flash_nop` | 282 | 246 |
| `chip/ram_move` | 639 | 522 |
| `chip/peripheral_move` | 1626 | 1507 |

**A leaner `step`**: the common case (the instruction completed,
untraced, no released write's fault) is taken first, with no
exception matching; the stall, extra and refunded clocks are cleared
once, by `Cpu::run_for`, not again by `step`; MOVEM's continuation is moved
only when there is one.

| Benchmark | Host instructions before | After |
| --- | --- | --- |
| `core/nop` | 216 | 187 |
| `core/move_register` | 234 | 205 |
| `core/move_indirect` | 377 | 348 |
| `core/add_register` | 259 | 230 |
| `core/tst` | 230 | 201 |
| `chip/flash_nop` | 248 | 219 |
| `chip/ram_move` | 524 | 495 |
| `chip/peripheral_move` | 1509 | 1479 |

**A leaner per-instruction loop still** (PLAN.md, Interpreter): one
`Core` serves a whole run, its start time moved to each instruction,
not one for the interrupt sample and another for the instruction; the
tables are loaded once a run, as arrays an opcode indexes with no
bounds check, not through their `OnceLock`s at every instruction; the
opcode fetch's fast path, `Memory::fetch` included, is inlined into
the loop, not a call returning its `Result<u16, Exception>` through
memory; an instruction that does not simply complete, and an
interrupt taken, finish out of line.  Counted before and after in one
small driver binary per tree (gdb `stepi` across one whole `Cpu::run_for` of 2000 clocks, or 4000 on
the chip, divided by the instructions it ran), so the before column
differs from the table above's, counted in the benchmark binary.

| Benchmark | Host instructions before | After |
| --- | --- | --- |
| `core/nop` | 198 | 157 |
| `core/move_register` | 216 | 175 |
| `core/move_indirect` | 352 | 310 |
| `core/add_register` | 241 | 200 |
| `core/tst` | 212 | 171 |
| `chip/flash_nop` | 223 | 182 |
| `chip/ram_move` | 489 | 441 |
| `chip/peripheral_move` | 1496 | 1448 |

Of a NOP's 157, about 40 are the fetch (the address mask, the program
space from SR, the cached page's checks and bounds), about 15 the
interrupt sample, about 10 the handler's call and its result.  Two
costs the estimate counted are left: the interrupt sample is still a
call through `dyn Interrupts` (about 5: a run generic over its
`Interrupts` would remove it, at a change to `Cpu::run_for`'s signature
and a copy of the loop per host type), and a handler still returns its
`Result<Flow, Exception>` through memory (about 4 for a NOP: an
`Exception` is 16 bytes, so only a smaller error, the exception kept
in the CPU, would return in registers, a change to every handler).

**The other families specialized by size and mode** (PLAN.md,
Interpreter): `Dn, <ea>` ADD, SUB, AND, OR and EOR by size and
destination; ADDI, SUBI, ANDI, ORI, EORI, CMPI, ADDQ and SUBQ by size
and destination; ADDA, SUBA and CMPA by size and source; NEG, NEGX,
NOT and CLR by size and operand; the register shifts by size, type,
direction and where the count is, the memory shifts by type, direction
and operand; the bit instructions by operation and operand; LEA and
PEA by source.  Counted without the leaner loop above, with the
kernels added for it, `stepi` across one 400-clock `Cpu::run_for` (its entry and exit included,
so the per-instruction count is a little higher than above for
kernels that run few instructions).  Not timed with criterion: other
builds loaded the machine.

| Benchmark | Host instructions before | After | Fewer |
| --- | --- | --- | --- |
| `core/nop` | 198 | 198 | 1.0x |
| `core/add_register` | 241 | 241 | 1.0x, specialized already |
| `core/add_to_memory` | 641 | 511 | 1.25x |
| `core/eor_register` | 376 | 217 | 1.75x |
| `core/adda` | 315 | 208 | 1.5x |
| `core/addq` | 408 | 231 | 1.75x |
| `core/addi` | 604 | 358 | 1.7x |
| `core/cmpi` | 498 | 296 | 1.7x |
| `core/neg` | 392 | 263 | 1.5x |
| `core/clr_indirect` | 411 | 338 | 1.2x |
| `core/lsl_immediate` | 326 | 223 | 1.45x |
| `core/lsr_register` | 304 | 250 | 1.2x |
| `core/btst_immediate` | 421 | 274 | 1.55x |
| `core/bset_memory` | 606 | 465 | 1.3x |
| `core/lea_displacement` | 335 | 285 | 1.2x |
| `core/pea_displacement` | 540 | 490 | 1.1x |

The cost is code: the instruction handlers' machine code (`nm`, the
symbols under `mc683xx_cpu32::instructions`) is 588 Kbytes against
295 unspecialized, a release binary's text 1120 Kbytes against 764.  A firmware's working
set takes few of the variants, but whether the instruction cache
notices on a whole firmware run is not measured yet.

**The SIM's and the modules' next event cached** (PLAN.md,
Peripherals, Time): the GPT keeps its own; the chip keeps
the earliest of the SIM's, the QSM's and the GPT's, found again only
after an access to the SIM or a module, an acknowledge, a reset, a
restore, the host's change of a module or a SIM pin, or an advance
that reaches it.  The peripherals' are asked every quantum.  A debug
assertion checks the cache against a fresh search every quantum.
Measured as host instructions in one
`Mc68331::run_for` of one clock (gdb `stepi`, as above, the same in five
runs), and criterion's median per 1000 runs, the before and after
binaries run interleaved three times, the lowest median of each
(load average 4 to 10).  What a one-clock run spends with it: the GPT's
advance about 250 (TCNT's catch-up, the fast edges' search, the PWM's
sync), the diversions' check about 50, the CPU's run and step about
160.

| Benchmark | Host instructions before | After | Criterion before | After |
| --- | --- | --- | --- | --- |
| `chip/short_runs` | 1335 per run | 1225 | 64.1 us | 61.5 us |
| `chip/flash_nop` | not counted | | 48.5 us | 48.2 us |
| `chip/flash_nop_pit_interrupting` | not counted | | 49.5 us | 49.5 us |

**Forced inlining**: the core keeps `#[inline(always)]` only where
`#[inline]` alone changes the optimized code of the benchmarks, found
by dropping each in turn and comparing the `core` and `chip` benchmark
binaries' symbols and function sizes.  `Core::interrupt` compiles the
same either way and has no `always`.

| Function | With `#[inline]` alone |
| --- | --- |
| `Core::step` | `Cpu::run_instructions`, the run loop, changes: 2091 bytes to 2041 |
| `Core::fetch_fast` | out of line, seven copies: a call per opcode fetch |
| `Memory::fetch` | out of line, seven copies, in `fetch_fast` |
| `Core::effective_address_of` | out of line: a handler decodes every kind, not its own |
| `arithmetic::read_modify_write` | out of line, one per operation |
| `shift::shift` | three rotate handlers change |
| `shift::set_flags` | 85 shift and rotate handlers change |

**A long operand in one page lookup** (PLAN.md, Memory): an even long
whose two words the fast table serves from one page is read or written
at once (`Memory::read_long`, `write_long`), its stall two words';
any other takes the two word cycles as before.  Longs are about 87% of
the firmware's data accesses (Z3805A: 25.7 of 29.4 million, 58503A:
21.8 of 25.2 million, counted in the first 30 s).  Measured on the real
firmware (Real firmware in long quanta, below) for 30 s of board time
from power-on: host instructions (`perf stat`, user space, pinned to
the performance cores) less those of a 1 ms run (the load), over the
instructions run; the same in each of three runs to within 0.01.

| Run | Instructions | Host instructions each, before | After |
| --- | --- | --- | --- |
| Z3805A, 30 s | 32.9 million | 446.1 | 364.1 (-18.4%) |
| 58503A, 30 s | 31.0 million | 445.2 | 363.6 (-18.3%) |

Criterion, the before and after binaries interleaved on the
performance cores, six rounds (and twelve more of those that came out
slower), the lowest of each: `core/move_postincrement` -32%,
`core/pea_displacement` -26%, `core/move_register`, `moveq` and `nop`
-5% to -6%, `core/move_indirect` -4%; most others within 2%; slower
`chip/peripheral_move` +3.4% and `core/dbra_self` +3.2%, though
`dbcc` and `run_instructions` compile to the same instructions in both
(`dbcc` moved from 16 to 48 bytes past a 64-byte line: placement, not
work).

## QSPI queues

A run syncs only where the queue shows (PLAN.md, Peripherals): with a
peripheral that is not deferrable, once an entry, at its transfer;
with a deferrable one, or none, only at an interrupt, a halt or a
buffered SPCR2 taking effect.  Entry by entry, each entry would end a
run's quantum twice, at its transfer and at the end of its delay,
about 1100 host instructions a quantum.  Measured on `flash_nop` with the queues of `chip/flash_nop_qspi_*` beside it,
against the same sled with the QSPI idle: host instructions in a
2000-clock iteration (gdb `stepi`, as above), and the time, the
minimum of 2000 trials of each, the loads interleaved, the two
binaries run in turn twice (load average 21).

| Queue | Quanta entry by entry / batched (20,000 clocks) | Host instructions entry by entry | Batched | Time entry by entry | Batched |
| --- | --- | --- | --- | --- | --- |
| idle | 1 / 1 | 111,020 | 111,054 | 1.00 | 1.00 |
| 16-bit | 483 / 242 | 1.48x | 1.30x | 1.64x | 1.43x |
| 8-bit | 785 / 393 | 1.79x | 1.50x | 1.97x | 1.69x |
| 8-bit, deferrable | 785 / 1 | 1.79x | 1.08x | 1.97x | 1.07x |

What is left with a deferrable peripheral is the entries' own work; a
peripheral that is not deferrable still pays a sync a transfer, the
cost of a quantum (`chip/short_runs`) the next thing to cut.
The smartclock firmware (58503A 3704, `qspi_queue_setup`) runs no
queue in wraparound: each transfer is one pass of up to 16 entries
ending in SPIF, polled or interrupting, so these are its worst case
held for ever, not its load.

That quantum a call is the floor for a peripheral that is not
deferrable: its calls must come with the CPU and the board's other
peripherals at their time.  In the randomized test of the QSPI's batching
(`batched_entries_show_what_entry_by_entry_does`, 300 programs) such a
peripheral is called in 58,930 distinct instructions, and its runs
sync 62,351 times, against 9,413 with a deferrable peripheral or none
and 66,717 entry by entry; the difference from the calls is mostly
the interrupts, halts and buffered SPCR2 writes any peripheral syncs
for.  A queue's stop without wraparound, or its turn to a slave,
after an entry without CONT, whose release of PCS already called the
peripheral at the transfer, does not sync: 336 syncs in that test.  A polled pass of a queue (no SPIFIE) whose last entry has
no CONT saves its last sync.  Anything more needs a peripheral that
says its calls may wait: on a board of `mc683xx-board` peripherals, every
peripheral on the QSPI saying so (`Peripheral::qspi_deferrable`; a `SpiAdapter`
asks its model's `deferrable`) and no PCS pin on a sensed net.

## Board peripherals

A peripheral called within the chip's run that drives a net, writes a
memory or moves its next event before the run's end ends the run
after that instruction, for the board to settle there (PLAN.md,
Boards, Board time): the run is then the same however the host
quanta it.  Measured with criterion, without and with the end, the
same machine under other builds (load average 7 to 20):

| Benchmark | Without | With |
| --- | --- | --- |
| `peripherals/registers_writes` (a call a write, no drive) | 12.25 us | 12.98 us (+4%) |
| `peripherals/latch_writes` (a drive and a sync a write) | 30.4 us | 46.7 us (+51%) |
| `chip/*` | | within noise (-14% to +10%, no direction) |

An iteration is 1 ms of board time, 282 instructions, 94 of them
writes.  A peripheral that drives at every write costs a sync a write,
about 170 ns each; one that drives nothing pays only the check of
its next event after each call.  The chip pays a flag's test per bus
cycle (`SyncRequest`).

A chip output on a net a peripheral or the chip senses ends the run where
it changes, likewise (`Mc68331::set_output_stop`).  Measured the
same way (load average 3 to 4), without the stop set and with it:

| Benchmark | Without | With |
| --- | --- | --- |
| `peripherals/port_unwired` (PF0 toggled at each write, on no net) | 11.84 us | 9.11 us (layout; the same work) |
| `peripherals/port_sensed` (PF0 on an edge counter: a sync a write) | 29.1 us | 42.3 us (+45%) |
| `peripherals/registers_writes`, `peripherals/latch_writes` | | within 2% |
| `chip/*` | | within noise (-5% to +1%; `short_runs` +0.4% rerun) |

A sensed output that changes at every write costs a sync a write,
about 140 ns each; an output nothing senses, or a board that senses
none, costs a comparison of `OutputStop` with none per quantum.

## The board generic over its chip

`Board<C: Chip>` (PLAN.md, Boards, Chip) and the merge of the chip's
and the bare machine's mapped peripherals into one trait.  Measured
with criterion, the whole suite, against a board for the MC68331
alone with a trait for each (load average 2 to 3).  Two alternatives
measure slower and are not taken: the chip telling its peripherals'
cycles whether exception processing is stacking costs a borrow of
its bus at each stacking change (`chip/short_runs` +6%,
`chip/flash_nop_qspi_bytes` +8%), so the chip leaves
`BusCycle::stacking` false; and the board taking the chip's outputs
through a `dyn FnMut` into a fresh vector each quantum costs
`peripherals/port_unwired` +102% and `port_sensed` +53%, so
`Chip::collect` is generic over its closure and the board filters as
the chip emits, into a vector it keeps.

| Benchmark | Change |
| --- | --- |
| `peripherals/*` | -8% to +1% |
| `chip/flash_nop`, `ram_move`, `pit_masked`, `qspi_bytes_deferred` | within 0.4% |
| `chip/peripheral_move` | -5% |
| `chip/flash_nop_pit_interrupting`, `qspi_words`, `qspi_bytes` | +3% to +5% |
| `chip/short_runs` | +9% to +10% |
| `core/*` | -7% to +3% |
| `spi/exchange_mode_3` | +10% |

The chip's own code in the run loop is unchanged but for names, and
`spi::exchange` and `core/*` not at all, yet they move as much: the
changes are code placement across the crates (no LTO, 16 codegen
units), not work, and within this machine's noise for a moved build.

## The bare CPU

Two-level page tables (PLAN.md, Memory and Bare CPU): page tables in slabs, then limited runs, stop-on-fault,
intercepts, hook context and the parity deviations, none costing a run
that does not ask.  Measured as the best of 40 rounds of 100
iterations, without and with them built side by side and run
interleaved three times on one pinned core (no gdb); within the noise
but `move_postincrement`.  A run loop generic over its limits
measures +20% on `nop`: two copies of the loop stop `step` being
inlined, so the loop is not generic.

| Benchmark | Without | With |
| --- | --- | --- |
| `core/nop` | 81 us | 79 us |
| `core/move_indirect` | 75 us | 75 us |
| `core/move_displacement` | 51 us | 49 us |
| `core/move_postincrement` | 55 us | 59 us |
| `core/add_register` | 97 us | 99 us |
| `core/dbra_self` | 26 us | 26 us |

From Python, `mc683xx.Machine` runs about 700,000 calls a second of a
three-instruction function to its return (`test_cpu.py`'s
`test_thousands_of_short_calls_a_second`, a release build; 180,000 in
the debug build `make python` makes), and makes 15,000 CPUs a second
with 64 Kbytes mapped.

## Real firmware in long quanta

The benchmarks are kernels; the Z3805A 3543B and 58503A 3704 images
run from power-on in 100,000-clock quanta, as a host runs, are the
workload they stand for.  `perf` (`perf_event_paranoid` 1 on the
measuring machine, the i9-13900H above, pinned to one performance core) on 10
seconds of each at 16.78 MHz: 11.8 and 10.1 million instructions in
280 and 240 ms, about 36 and 42 times real time and 42 MIPS.

| Where | Share |
| --- | --- |
| Instruction handlers and the run loop (`run_instructions`, `branch`, `quick`, `movem`) | about 41% |
| Bus cycles through the page tables (`cycle_read`, `cycle_write`, `access_*`, `fetch_long`) | about 31% |
| `Interrupts::level`, once an instruction | 7.2% |
| Page-table rebuilds (`Memory::map`, `memory_alone`, `ChipSelects::matching`) | about 7%, all at boot |

The level's 7% was nearly all its cached path's prologue and
epilogue: the recompute, inlined beside it, made every call save and
restore four registers to return a cached byte.  Moved out of line
(`#[cold]`, `#[inline(never)]`):

| Run | Before | After |
| --- | --- | --- |
| Z3805A, 10 s | 279.8 ms | 271.9 ms (-2.8%) |
| 58503A, 10 s | 239.6 ms | 233.5 ms (-2.5%) |
| `chip/flash_nop` | | -5.9% |
| `chip/ram_move` | | -3.2% |
| `chip/peripheral_move` | | -6.6% |

(three runs each, the same to within 0.5%; the benchmarks against the
`v020` baseline.)  The rebuilds, about 32 an image as the firmware
programs its selects at boot at about 0.6 ms each, are a fixed cost
that shrinks with a run's length.  Boot smoke, which steps one clock
at a time to catch milestones by PC, is the `chip/short_runs` case,
not this one.

The demo board's C firmware (`demo/mandelbrot`, above), with the release
profile on the machine above (load average 3 to 5):

| Benchmark | Time per run | MIPS | vs real time |
| --- | --- | --- | --- |
| `demo/mandelbrot` | 7.29 ms | 66.3 | 37x |

Real time is its 0.273 s of board time at 16.78 MHz; the run includes
the snapshot's restore.

## On a board, and the memory path

The Z3805A and 58503A firmware on their board files (smartclock's
`boards/`, with smartclock's own parts as recording stubs and the stock
parts real), 30 s of board time from power-on: 446 and 445 host
instructions an instruction before the long-operand lookup
(Optimizations).  The core is about 94% of the profile; the board
crate and the stock parts under 1%, the SIM and modules about 3%.  A
board costs what its chip does.

Measuring on this machine (a hybrid i9-13900H, shared):

- Pin to the performance cores (`taskset -c 0-11`): a process the
  scheduler moves to an efficiency core has its `instructions:u`
  scaled across two counters (bogus counts, 540 to 897 for 446), and
  criterion's times swing 2x.
- The primary figure is host instructions an instruction, (30 s run -
  1 ms run) / instructions run: the same to within 0.01% run to run,
  whatever the load.
- A criterion slowdown is checked with `perf stat` of instructions and
  cycles over a fixed number of the kernel's iterations (2N - N): the
  same instructions and cycles, in a build whose handler compiles the
  same, is code placement, not work.

The memory fast path, each change against the same main (host
instructions an instruction on both firmwares; criterion lowest of
interleaved runs on one performance core):

| Change | Host instructions | Criterion | Outcome |
| --- | --- | --- | --- |
| A long operand in one page lookup | -18.4% | slower only by placement | adopted (Optimizations) |
| A long instruction fetch in one read from the fetch page | -3.5% more | | not adopted: below 5% |
| A one-entry data page cache per direction, as the fetch page's | -4.4% | within 3% | not adopted: below 5% |
| A compact fast entry (32 bytes, stalls precomputed) and a fixed slab directory | -12.5% | `cmpi`, `btst_immediate` +2 to +5% cycles, real | not adopted: most of the gain is `cycle_read` inlining into `access_read`, which any change to it can undo |
| The compact entry and the long lookup | -21.4% | as the compact entry | not adopted: 3 points over the long lookup for the cost above |
| The compact entry and the data page cache | -3.0% | up to +6.8% | not adopted: the cache stops `cycle_read` inlining |

The bar was 5% fewer host instructions on both firmwares and no
benchmark 3% slower in fact.  What is left of a data access is the
page walk itself (mask, slab, entry, region, bounds checks, about 20
instructions); the compact entry is the next candidate once `cmpi`'s
and `btst_immediate`'s cost is understood.

## Hooks

A hook costs nothing while none is installed; one installed costs
what looking it up costs, and a Python one the call into Python.
`crates/python/benches/hooks.py` measures the bare `Machine` from
Python: a two-instruction loop (`move.w d0,(a0)`, `bra.s`) with no
hook, a code hook outside it, a no-op code hook on every
instruction, a no-op write hook, and write hooks that read A7; and
adding and removing a code hook.  Built with `maturin develop
--release`, pinned to one core:

```
taskset -c 16 python crates/python/benches/hooks.py
```

On the machine above, pinned to an efficiency core (16) while the
performance cores' siblings were loaded, release builds, best of 7,
before the changes below and after them:

| Case | Before | After | Before, core 2 | After, core 2 |
| --- | --- | --- | --- | --- |
| no hook | 38.7 M instructions/s | 36.6 M instructions/s | 80.8 M instructions/s | 77.4 M instructions/s |
| code hook elsewhere | 34.6 M instructions/s | 35.7 M instructions/s | 68.9 M instructions/s | 75.6 M instructions/s |
| no-op code hook, a call | 0.42 us | 0.27-0.29 us | 0.25 us | 0.16 us |
| no-op write hook, a call | 0.50 us | 0.32-0.34 us | 0.30 us | 0.18 us |
| write hook reading `registers['A7']`, a call | 5.2-5.3 us | 2.2 us | 2.6 us | 0.82-0.85 us |
| write hook reading `register('A7')`, a call | | 0.70 us | | 0.25 us |
| add and remove a code hook | 15.5 us | 0.42 us | 7.1 us | 0.24 us |

(core 2: a performance core, measured once the machine was quiet.)
The run with no hook runs the same host instructions before and
after, to within 0.2% (`perf stat` of 20 million instructions), in
4% more cycles: not placement, as first recorded, but a
store-forwarding stall the self-loop stop brought in, fixed since
(The 0.9.0 audit, below).

The changes:

- A hook argument's register dictionary is made at the first ask
  and kept, its keys interned once: a hook that reads
  `registers['A7']` no longer allocates 24 strings, and one that
  reads `register('A7')` makes no dictionary.
- The bare `Machine`'s run borrows itself once a turn, not five
  times: each borrow of an `unsendable` class checks the thread
  (`std::thread::current`), which with the borrow flag was about a
  quarter of a no-op hook's cost.  The handles that stay the
  machine's (its pending exception, its stop request) are taken
  once a run, and the first hook a turn fired is not looked up
  again, as nothing can have removed it.
- The queue of hooks fired keeps its allocation from turn to turn.
- An instruction on a page with no code or block hook compares its
  page number with the quiet page's and looks nothing up (below).
- Adding or removing a hook rewatches only its own pages.

`benches/hooks.rs`, on the same core, two interleaved runs each,
before and after a change:

| Benchmark | Before | After | Change |
| --- | --- | --- | --- |
| `hooks/nop_code_elsewhere` | 200-205 us | 174 us | the quiet page |
| `hooks/move_indirect_code_elsewhere` | 173 us | 151-155 us | the quiet page |
| `hooks/clr_indirect_code_elsewhere` | 131-141 us | 119 us | the quiet page |
| `hooks/nop_write_elsewhere` | 213-260 us | 180-185 us | the quiet page |
| `hooks/add_remove` | 15.1 us | 80 ns | one hook's pages rewatched |

With the quiet page a code hook that never fires costs `nop` about
7% and the kernels that touch memory 2 to 3% (`unhooked`: 155-160,
147-153 and 115-119 us); a write hook elsewhere costs a little
more, as the registers are kept as each instruction begins for the
write hooks to read.

A coverage (`Cpu::add_coverage`) off the instructions' pages costs
what a code hook there does (`hooks/nop_coverage_elsewhere` 161 us,
`move_indirect_coverage_elsewhere` 147 us, against 150 and 144
unhooked); over the whole sled, a bit set for every instruction,
`nop` takes 236-238 us and `move_indirect` 188 us: about 4 ns an
instruction on this core, where a Python code hook that does nothing
costs about 280 ns.

Coverage kinds, on performance core 2, three interleaved
runs against the code before them (`unhooked` 77.8, 70.7 and 53-55 us
both): an execute coverage now holds a page's bits only once one is
set (review r13, R2).  The page last recorded in is held out of the
table, so a record there, as most are, looks no table up: the sled
costs 0.9 ns an instruction over the flat bitmap (`nop_coverage_sled`
116 to 125 us, `move_indirect` 94 to 99, `clr_indirect` 71 to 76,
interleaved), where the table alone cost 2.3 ns (139, 106 and 81) and
a `BTreeMap` of pages 4.7 ns (167, 112 and 91); neither was kept.  A read or write coverage off the
cycles' pages costs nothing (`nop_read_coverage_data` and
`nop_write_coverage_output` 81 us, as `nop_code_elsewhere`;
`clr_indirect_read_coverage_data` 56 us, the kernel writing alone).
Over the data a kernel reads or writes it takes that access off the
fast path and records its bytes: `move_indirect_read_coverage_data`
120 us and `write_coverage_output` 126 us against 71, about 5 ns an
access, and `clr_indirect_write_coverage_output` 140 against 53 us,
about 9 ns a write, where a no-op Python write hook costs 180 ns.

An opcode hook (`Cpu::add_opcode_hook`), interleaved
three times each on performance core 2 against the code before it:
off the instructions' pages it costs what a code hook there does
(`nop_opcode_elsewhere` 79-80 us, `nop_code_elsewhere` 80 us,
`nop_unhooked` 78 us).  Over the sled, matching nothing,
`nop_opcode_unmatched` takes 129 us and `move_indirect` 100 us
against 78 and 71 unhooked: about 5 and 3 ns an instruction for the
page lookup, reading the opcode through the fetch page (which the
opcode fetch then finds cached; a cycle-free peek instead cost 154
and 113) and the compare, where a no-op Rust code hook on every
instruction costs 16 ns.  Matching every instruction it costs about
what that code hook does (251 against 237 us).  A plain code hook's
`Instruction` carries no opcode: filling it for every code hook cost
a no-op Rust hook on every instruction 4 ns (`nop_code_everywhere`
238 to 271-282 us, `move_indirect` 146 to 169, `clr_indirect` 115 to
131), and without it they are back where they were (237, 148 and 114
against 239, 146 and 115 for the code before round 14, interleaved).  From Python
(`hooks.py`), the opcode hook matching the loop's `move.w` is called
for it alone at 0.165 us a call (a plain code hook 0.161 us); one
matching nothing runs the loop at 48.5 M instructions/s, against 78
with no hook and 5.7 with a no-op code hook.  The pages with neither
run as before: `none` executes the same host instructions (perf
stat, 20 M emulated instructions: 6.0266 against 6.0268 G) in 4%
more cycles, both builds taking the store-forwarding stall
on every instruction (The 0.9.0 audit, below).

### Profiling a hook-heavy Python host

Profile a host whose time goes to Python hooks with `perf`, not
`py-spy --native`: in a smartclock harness run, `py-spy --native`
failed to unwind 58% of its samples through the extension's frames
and the hook dispatch between them, leaving most of the time
unattributed.  `perf record --call-graph dwarf` unwinds the native
frames from their debug information, and with Python 3.12 or later
`python -X perf` (or `PYTHONPERFSUPPORT=1`) names the Python frames
too, so one profile shows the core, the dispatch and the callables
together.  Build the module with debug information for it
(`CARGO_PROFILE_RELEASE_DEBUG=true maturin develop --release`);
sampling needs a `perf_event_paranoid` that allows it.

## The 0.9.0 audit

The 0.9.0 alphas against v0.8.0, kernel by kernel, with `perf stat`
on `benches/examples/iterations.rs` (a fixed count of a kernel's
iterations), pinned to a performance core.  Instruction counts are
exact: the same build gives the same count to within 0.01%, so a
change in them is work, never placement.  Cycles show the rest, and
`perf stat`'s other events say why: on this shared machine criterion's
medians moved 15% to 40% from run to run, where cycles moved 1% to 2%.
5000 iterations each, three interleaved runs, cycles and instructions
in G.

### Store forwarding

From `adcc8fc4` (the self-loop stop, round 12) every instruction took
a store-forwarding stall (`ld_blocks.store_forward`, about one per
emulated instruction, against tens before it).  The run loop's
`spend` stores the last instruction's tail, a `u8`, with a one-byte
store, and the next instruction loaded it four bytes wide, which a
store-to-load forward cannot serve: the load waits for the store to
retire.  The self-loop flag added a field to `Cpu`, the layout moved,
and the compiler widened that load.  The 10% more cycles with the same
instructions that round 12 measured on `core/nop` and `core/moveq`,
and the Python run with no hook falling from 80.8 to 77.4 M
instructions/s (Hooks, above), were this, not placement.  `last_tail`
is now held as a `u32`, so the store is as wide as any load of it:

| Kernel | v0.8.0 | alpha.9 | `last_tail` as `u32` | Stalls before, after |
| --- | --- | --- | --- | --- |
| `core/nop` | 1.31 | 1.48 | 1.38-1.41 | 50.0 M, 40 |
| `core/moveq` | 1.40-1.45 | 1.49-1.51 | 1.48 | 49.9 M, 35 |
| `core/move_indirect` | 1.27 | 1.36 | 1.35 | 13.1 M, 47 |
| `chip/flash_nop` | 0.74 | 0.83 | 0.77 | 7.5 M, 0.14 M |

The rest of each difference from v0.8.0 is host instructions: work
the alphas added.

### The instant an instruction starts at

From `72f5c38a` (`Cycle` split from `Cycles`, 0.9.0) the run loop
computed the instant each instruction starts at, `now + elapsed`,
before every instruction, and `Cycle`'s `+` saturates: +1.9% host
instructions on `core/nop`.  Only a bus cycle, an interrupt's
acknowledge and an exception read the instant, so `Core` now keeps
the run's start and the clocks elapsed apart and adds them when one
of those asks.  Host instructions on 1000 iterations (`perf stat`),
before and after: `core/nop` 1.725 and 1.665 G (-3.5%),
`core/move_indirect` 1.707 and 1.677 G (-1.8%),
`chip/flash_nop` under the PIT's interrupts 1.048 and 1.020 G
(-2.7%), `chip/peripheral_move` 1.238 and 1.236 G.

### The memory path

Two changes made each operand access longer.  `4563a28d` (round 11)
tried the fast tables first, inline, and sent a miss to the slow
path, which looked them up again before going to the bus: +5.5% host
instructions on `chip/peripheral_move`.  And `Memory::read` and
`write`, once inlined into the cycle functions, were now calls of
their own from `access_read` and `access_write`.  A miss now goes
from the slow path straight to the bus or the hooked page, a long
across pages still trying each word's page, and the fast accessors
are always inlined.  Host instructions on 1000 iterations, v0.8.0 /
before / after:

| Kernel | v0.8.0 | Before | After |
| --- | --- | --- | --- |
| `core/move_indirect` | 1.585 | 1.677 | 1.547 |
| `core/add_to_memory` | 1.352 | 1.432 | 1.289 |
| `core/move_displacement` | 1.078 | 1.152 | 1.061 |
| `chip/ram_move` | 0.658 | 0.695 | 0.655 |
| `chip/peripheral_move` | 1.152 | 1.236 | 1.186 |

Either change alone moved some kernels the wrong way (the inlining
alone left `core/move_displacement` at 1.161, the lookup alone
`core/move_indirect` at 1.705): the compiler's inlining shifts with
each.

### Placement

The same machine code can take 11% more cycles where it lands: built
from the same source, `core/nop`'s `run_instructions` was byte for
byte the same in two builds, starting on a 64-byte boundary in one
(1.30 G cycles for 5000 iterations) and 48 bytes past one in the
other (1.45 G).  Built with every function aligned to 64 bytes
(`RUSTFLAGS="-C llvm-args=-align-all-functions=6"`), the second takes
1.31 G.  Stable Rust cannot align one function; the workspace's builds
align them all now (Function alignment, below).  Instruction counts,
which do not move with placement, are what the audit judges work by,
and cycles are compared between builds aligned that way.

### Placement against the interpreter

A Python host's hook calls run the module's code and the interpreter's
in turn, so where one lands against the other moves cycles too.  Two
effects showed up in the 0.9.0 audit's write hook loop (a `move.l`,
`addq`, `bra` loop on the bare `Machine`, a write hook on the store):

- Run to run, in one build.  uv's interpreters
  (python-build-standalone) are linked without PIE: `python3.12`'s code
  sits at the same address in every process, its object allocation and
  deallocation (`_PyObject_Malloc`, `tupledealloc`, `long_dealloc`)
  around `0x1801000` in 3.12.15.  The kernel maps the extension module
  2 MB-aligned at a random base, so its code takes one of eight places
  modulo 16 MB.  Where the module's hook dispatch
  (`MachineView::run_dispatching`, `dispatch`) falls on the same
  addresses modulo 16 MB as that interpreter code, the two evict each
  other's entries in the branch target buffer: `baclears.any` goes from
  0.06 M to 8 M a run and the run takes 10% to 15% more cycles.  One run
  in eight under ASLR lands there; which place is the bad one depends on
  the module's own layout, so alpha.8 had one too, milder.

  How a host tells it hit it: the mode is the whole process's, from the
  import on, so a hook-heavy process runs throughout up to about a
  quarter below its usual rate, where another run of the same build on
  the same input does not.  `perf stat -e baclears.any` shows it
  outright, millions against tens of thousands; the module's base, in
  `/proc/<pid>/maps`, modulo `0x1000000`, names the place.  The
  workaround is to run again, which lands elsewhere seven times in
  eight; when benchmarking, run with ASLR off (`setarch -R`), which
  gives the same place every run, and to compare builds fairly move
  the module through all eight places by mapping 2 MB to 14 MB before
  the import.
- Build to build.  The module's hot code and the interpreter's share the
  uop cache, so a change that moves the module's code moves how many
  uops come from it (`idq.dsb_uops` against `idq.mite_uops`): a no-op
  write hook lost 2.8% to `ac361722`, which changed the watch bits from
  8 to 16 bits wide and 0.05% of host instructions, every seed alike.

### Function alignment

`.cargo/config.toml` builds every function on a 64-byte boundary on
x86_64 (`-C llvm-args=-align-all-functions=6`), not on wasm32, where it
means nothing: the module's place against the uop cache then no longer
moves with each link.  Eight `-C metadata=` seeds a side, each at each
of the module's 8 places (above), the write hook loop in M
instructions/s, the seeds' mean over the places (and the worst place of
any seed):

| Build | Write hook calling `register("A7")` | No-op write hook |
| --- | --- | --- |
| alpha.8 | 9.70 (8.79) | 14.15 (11.20) |
| 18ffdc7d, unaligned | 10.18 (8.15) | 13.63 (12.07) |
| 18ffdc7d, aligned | 10.53 (9.78) | 14.00 (11.88) |

The bindings' own functions aligned alone (as maturin's rustc arguments)
gave 10.74 and 13.82: the core's hot code, not theirs, needs it.  No
hooks and a code hook were within 0.6% aligned or not.  It helps the
native path too: the Rust kernels (`benches/examples/iterations.rs`,
four seeds) took 0.6% (`chip/ram_move`) to 2.7%
(`chip/peripheral_move`) fewer cycles, `demo/mandelbrot` 0.8%, and
varied less from seed to seed.  It costs the extension module 3.8%
stripped (5.35 to 5.55 MB); the wheel, compressed, is the same size.

What it does not reach:

- A `RUSTFLAGS` environment variable replaces it, as it replaces any
  configured rustflags; add the flag to it.
- Cargo reads it from the directory it runs in, this workspace: a crate
  depending on ours from crates.io, and a wheel pip builds from the
  sdist, do not get it.  A native host that wants it adds the flag to
  its own `.cargo/config.toml` or `RUSTFLAGS`.
- It moves the hook dispatch in the module, so the place where it
  aliases the interpreter (above) can move or change strength from one
  build to the next.  That is expected, not a regression; compare
  builds over all eight places.
- It does not steady every benchmark.  `peripherals/port_sensed`, a
  pin a peripheral senses changing at each write, still moved 3% to 5%
  across four function orders with it (2026-11-28), where
  `port_unwired` moved 1%: compare it over several orders
  (`--shuffle-sections`), not one build against another.

### Comparing placements

`scripts/placement-bench.sh BASE CANDIDATE` compares two revisions
across placements, so a difference it reports is the code's, not one
link's.  Opt-in, it gates nothing; x86_64 Linux, with `make python`'s
`.venv` for the Python cases.  For each side it builds `-n` (8)
modules, each relinked with its functions in another order (rust-lld's
`--shuffle-sections`, given to the final link alone, so the build's
own flags, the alignment above among them, stay).  `-C metadata=`
seeds do not do this: across eight of them the hook dispatch stayed
within 0x200 bytes.  It runs each build at each of the module's eight
places (ASLR off, 2 MB to 14 MB mapped before the import), the builds
in rotated order at every place, pinned to `-c` (2), each run once the
CPU and its sibling are idle; `-k` picks the case: `write_register`,
`write`, `code`, `none`, a bare `Machine`'s `move.l`, `addq`, `bra`
loop, or `kernel ARGS` for `benches/examples/iterations.rs` (both
revisions must have it; one place, runs per G cycles with `perf`).
Eight builds a side take about 5 minutes to build and 6 minutes a case
to run.

Reading it: a row a build, its rate at each place, their mean and its
worst place.  The verdict is the difference of the sides' means of the
builds' means, with an exact permutation test over them: `p` is the
share of all splits of the 2N builds into two sides that differ as
much, so with 8 a side `p` below 0.05 says the difference is not the
placements'.  A place much slower than the rest on every build of a
side is the interpreter alias (Placement against the interpreter);
judge it apart, since it follows where the dispatch lands and the
interpreter's build; a Python case's output names the interpreter it
ran under (version, path, and EXEC or DYN, fixed addresses or PIE), so
two runs compare only under the same one.  Work goes under
`target/placement-bench/`.

### Machine clears

The 0.9.0 alphas ran real firmware 1% to 2% slower than v0.8.0 in
cycles, with 0.2% fewer host instructions, and some links ran 2% slower
than others built from the same source.  Eight builds a side, each
with its own `-C metadata=` seed, so each links differently, show what
was different: the alphas took twice v0.8.0's memory-ordering machine
clears (`machine_clears.memory_ordering`; the pipeline flushed and
restarted), and how many twice was moved with the link.  Most were at
one load: the interrupt mask (SR's high byte) that `Core::interrupt`
read at every instruction boundary, just after the indirect call to
`Interrupts::level`.  v0.8.0 read it at the same point and took few
clears there.  The alphas' new fields had moved `Registers` 16 bytes
down in `Cpu`, which took SR off the cache line that holds the stall
and the extra clocks.  Why the load clears is not known for certain:
the processor predicts whether a load may run ahead of older stores
from a table indexed by the load's instruction address, which would explain why
the count moves with the link.  Read before the call, the load takes
next to no clears, whatever the link.  `demo/mandelbrot`, 60 iterations, eight seeds a side, the median
of 5 rotated runs each (cycles in G; clears in M):

| Build | Cycles, seed mean | Seeds' range | Clears |
| --- | --- | --- | --- |
| v0.8.0 | 1.693 | 1.685-1.697 | 0.34-0.35 |
| alpha.10 | 1.699 (+0.3%) | 1.695-1.701 | 0.54-0.68 |
| mask read first | 1.672 (-1.3%) | 1.669-1.674 | 0.29-0.31 |

### Saturating sums

`ca2df4d8` (round 2) made `Cycles`' `+` saturate, as a peripheral's
wait states may be any count: five saturating adds an instruction in
the core (the opcode fetch's stall, each access's, the instruction's
stall and extra clocks, the run's elapsed clocks), +7.6% host
instructions on `core/nop`, +4.7% on the memory kernels.  The core now
bounds what it sums instead: wait states beyond `MOST_WAIT` (2^32
clocks) per bus cycle count as `MOST_WAIT`, and a run never starts
within `HEADROOM` (2^48 clocks) of `Cycle::MAX`, so its sums are plain
adds (PLAN.md, Decisions); `Cycles`' public `+` still saturates.  Host
instructions, v0.8.0 / before / after, 1000 iterations (10 for the
demo):

| Kernel | v0.8.0 | Before | After |
| --- | --- | --- | --- |
| `core/nop` | 1.595 | 1.665 | 1.535 |
| `core/moveq` | 1.755 | 1.825 | 1.695 |
| `core/move_indirect` | 1.585 | 1.547 | 1.470 |
| `core/add_to_memory` | 1.352 | 1.289 | 1.238 |
| `chip/flash_nop` | 0.976 | 1.011 | 0.946 |
| `chip/flash_nop`, PIT interrupting | 0.985 | 1.020 | 0.959 |
| `chip/ram_move` | 0.658 | 0.655 | 0.627 |
| `chip/peripheral_move` | 1.152 | 1.186 | 1.173 |
| `demo/mandelbrot` | 1.558 | 1.606 | 1.529 |

### Hooks from Python

`4f41351a` (round 2) read `Memory::peek` through a function pointer
picking each page's backing, called for each word: a code hook's
`stack_top` and a long's check for a bus that takes it whole paid an
indirect call or two.  It is a generic now, inlined.  With the other
changes above, a `move.l`, `addq`, `bra` loop on the bare `Machine`
from Python, one `run_limited` call (`perf stat`), host instructions
against alpha.8, before (round 14) and after: no hook 5.434, 5.434 and
5.047 G for 20 M instructions; a no-op code hook 2.540, 2.597 and
2.549 G for 1 M; a no-op write hook 1.587, 1.632 and 1.537 G.  The
code hook's remaining 0.4% is its argument's new fields
(`instruction`, `opcode`, round 14).

A hook that reads a register by name (`access.register("A7")`) parsed
the name by comparing it with each of the 16 names in turn, A7 last:
5% to 7% of such a hook's cycles, with many of its uops missing the
uop cache.  It is read from the name's two bytes now.  The same loop
with a write hook calling `register("A7")`, eight `-C metadata=` seeds
a side, each run with its module at each of the 8 placements ASLR
gives it (Placement against the interpreter, above), M instructions/s,
the seeds' mean: alpha.8 9.71, alpha.11 9.36, with the parse 10.20;
every seed of it above every seed of alpha.8.

### A peripheral's read, and the wasm module

`slow_access_read`, past the fast tables' miss, is the compiler's to
inline into `access_read`, which saves a peripheral's read a call:
host instructions on `chip/peripheral_move` 1.152 (v0.8.0), 1.173
before, 1.161 G after, 1000 iterations; the other kernels as before
but `core/move_indirect`, 1.470 to 1.482 G (v0.8.0 1.585).
`chip/peripheral_move` stays 0.8% above v0.8.0 in host instructions,
1% below it in cycles.

The web build's module (wasm-bindgen, name section removed) is 2.646
MB, 655.3 KB gzipped, against v0.8.0's 2.624 MB (646.1 KB) and
alpha.9's 2.588 MB (650.7 KB): the fast accessors inlined into
`access_write` (The memory path) let the compiler inline the operand
write into every instruction handler.  Keeping `Core::write` out of
line brings the module to 2.595 MB (651.5 KB) but costs
`core/add_to_memory` 9% in cycles (3% more than v0.8.0) and
`core/pea_displacement` 2%; inlining `access_write` into an inlined
`write` brings it to 2.581 MB (650.8 KB) but leaves
`core/add_to_memory` 2% and `chip/peripheral_move` 3% more cycles than
v0.8.0.  Native speed was kept.

### The npm package's module

Built in the release profile, the npm package's module (wasm-bindgen,
name section removed) grew to 2.646 MB, 655.3 KB gzipped, against
v0.8.0's 2.624 MB (646.1 KB): the inlining that the native core is
faster for.  `make npm-package` builds it in its own profile instead,
`wasm-release` (Cargo.toml): release in two codegen units.  Native
builds keep the release profile.  The module, and the demo's Mandelbrot
under Node 22 (40 to 60 runs of it on one board, best and total wall
time, and `perf stat` of the whole process), against v0.8.0's package:

| Build | Raw | Gzipped | Best run | Instructions | Cycles |
| --- | --- | --- | --- | --- | --- |
| v0.8.0 (release) | 2.624 MB | 646.1 KB | 13.6-14.8 ms | 1.00 | 1.00 |
| release | 2.646 MB | 655.3 KB | 13.3-13.8 ms | 0.981 | 0.97-0.99 |
| `wasm-release`, 2 units | 2.506 MB | 632.1 KB | 13.3-13.7 ms | 0.989 | 0.98-1.01 |
| 4 units | 2.576 MB | 649.8 KB | 14.0 ms | 0.988 | |
| 1 unit | 2.198 MB | 575.7 KB | 16.4-16.6 ms | 1.094 | 1.17 |
| 1 unit, fat LTO | 2.199 MB | 575.6 KB | 16.5 ms | 1.094 | 1.17 |
| 1 unit, fat LTO, opt-level s | 1.730 MB | 493.1 KB | 17.9-18.1 ms | 1.233 | 1.21 |
| 1 unit, fat LTO, opt-level z | 1.664 MB | 452.5 KB | 27.2-27.8 ms | 1.768 | 1.69 |

Two units is the one smaller than v0.8.0's that runs no slower.
`wasm-opt` (binaryen) is not part of the build.
