"""The runs and the statistics of scripts/placement-bench.sh, which
builds the sides first and documents the method and the options.

  placement_bench.py WORK BUILDS REPS CPU KERNEL PYTHON CASE
"""

import itertools
import os
import shutil
import statistics
import subprocess
import sys
import time

work, builds_text, reps_text, cpu_text, kernel_text, python, case = sys.argv[1:]
builds, reps, cpu = int(builds_text), int(reps_text), int(cpu_text)
kernel = kernel_text == "yes"
with open(f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list") as listing:
    siblings = listing.read().strip()
sibling = next((int(c) for c in siblings.replace("-", ",").split(",") if int(c) != cpu), cpu)
perf = shutil.which("perf")
slots = [0] if kernel else list(range(8))
probe = os.path.join(os.path.dirname(os.path.abspath(__file__)), "placement_probe.py")

# A run: one build of a side, by its number.
Run = tuple[str, int]


def busy() -> dict[int, float]:
    """The percent busy of the CPU and its sibling over half a second."""

    def snap() -> dict[int, tuple[int, int]]:
        rows = {}
        with open("/proc/stat") as stat:
            for line in stat:
                if line.startswith("cpu") and line[3].isdigit():
                    fields = line.split()
                    values = list(map(int, fields[1:]))
                    rows[int(fields[0][3:])] = (sum(values), values[3] + values[4])
        return rows

    a = snap()
    time.sleep(0.5)
    b = snap()
    return {c: 100 * (1 - (b[c][1] - a[c][1]) / max(1, b[c][0] - a[c][0])) for c in (cpu, sibling)}


def quiet() -> None:
    while True:
        load = busy()
        if load[cpu] < 5 and load[sibling] < 10:
            return


def run(side: str, n: int, slot: int) -> tuple[float, int | None]:
    """One run's rate, higher faster, and its user cycles if perf counts them."""
    out = f"{work}/{side}/build-{n}"
    env = {"PATH": os.environ["PATH"], "PYTHONHASHSEED": "0", "SLOT": str(slot)}
    if kernel:
        command = [f"{out}/iterations"] + case.split()[1:]
    else:
        env["PYTHONPATH"] = f"{out}/site"
        command = [python, "-s", probe, case]
    stat = ["perf", "stat", "-x,", "-e", "cycles:u", "-o", f"{work}/perf.txt"] if perf else []
    start = time.perf_counter()
    result = subprocess.run(
        ["taskset", "-c", str(cpu)] + stat + ["setarch", "-R"] + command,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    elapsed = time.perf_counter() - start
    cycles = None
    if perf:
        # a hybrid processor reports each core type's count
        with open(f"{work}/perf.txt") as counts:
            cycles = sum(
                int(fields[0])
                for fields in (line.split(",") for line in counts)
                if len(fields) > 2 and fields[0].isdigit()
            )
    if kernel:
        # higher is better throughout: runs a G cycles, or a second without perf
        return (1e9 / cycles if cycles else 1 / elapsed), cycles
    rate, module = result.stdout.split()
    assert module.startswith(out), module
    return float(rate), cycles


def permutation(a: list[float], b: list[float]) -> float:
    """The exact two-sided permutation test's p of the means' difference."""
    observed = abs(statistics.mean(b) - statistics.mean(a))
    pool, total, size = a + b, sum(a + b), len(a)
    hits = count = 0
    for chosen in itertools.combinations(range(len(pool)), size):
        first = sum(pool[i] for i in chosen) / size
        second = (total - first * size) / (len(pool) - size)
        count += 1
        hits += abs(second - first) >= observed - 1e-12
    return hits / count


sides = ("base", "candidate")
runs: list[Run] = [(side, n) for side in sides for n in range(1, builds + 1)]
rates: dict[Run, dict[int, list[float]]] = {key: {slot: [] for slot in slots} for key in runs}
cycles: dict[Run, list[int]] = {key: [] for key in runs}
for rep in range(reps):
    for slot in slots:
        shift = (rep * len(slots) + slot) % len(runs)
        for side, n in runs[shift:] + runs[:shift]:
            quiet()
            rate, spent = run(side, n, slot)
            rates[(side, n)][slot].append(rate)
            if spent:
                cycles[(side, n)].append(spent)

unit = ("runs/G cycles" if perf else "runs/s") if kernel else "M instructions/s"
print(f"{case}: {unit}, the median of {reps} at each place; higher is faster")
if not kernel:
    # The interpreter alias depends on the python build (docs/performance.md,
    # Placement against the interpreter), so name the one measured: its
    # executable's ELF type is EXEC (fixed addresses) or DYN (PIE).
    executable, version = subprocess.run(
        [python, "-c", "import platform, sys; print(sys.executable); print(platform.python_version())"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    with open(os.path.realpath(executable), "rb") as binary:
        elf_type = {2: "EXEC", 3: "DYN"}.get(int.from_bytes(binary.read(18)[16:18], "little"), "?")
    print(f"python {version} at {os.path.realpath(executable)}, {elf_type}")
print("build      " + " ".join(f"slot{s:<4d}" for s in slots) + "    mean   worst" + ("  cycles(M)" if perf else ""))
means: dict[str, list[float]] = {side: [] for side in sides}
worsts: dict[str, list[float]] = {side: [] for side in sides}
for side, n in runs:
    medians = [statistics.median(rates[(side, n)][s]) for s in slots]
    means[side].append(statistics.mean(medians))
    worsts[side].append(min(medians))
    tail = f"  {statistics.mean(cycles[(side, n)]) / 1e6:9.1f}" if cycles[(side, n)] else ""
    print(
        f"{side[:4]}-{n:<5d} "
        + " ".join(f"{m:8.3f}" for m in medians)
        + f" {means[side][-1]:7.3f} {worsts[side][-1]:7.3f}"
        + tail
    )

a, b = means["base"], means["candidate"]
print(f"base       mean {statistics.mean(a):.3f} [{min(a):.3f}-{max(a):.3f}]  worst place {min(worsts['base']):.3f}")
print(
    f"candidate  mean {statistics.mean(b):.3f} [{min(b):.3f}-{max(b):.3f}]"
    f"  worst place {min(worsts['candidate']):.3f}"
)
print(
    f"candidate {100 * (statistics.mean(b) / statistics.mean(a) - 1):+.2f}%, "
    f"exact permutation p = {permutation(a, b):.4f} over the builds' means"
)
