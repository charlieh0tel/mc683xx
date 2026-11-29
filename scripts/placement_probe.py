"""One timed run for scripts/placement-bench.sh: a bare Machine's
move.l/addq/bra loop with one hook, the Python module moved by SLOT x
2 MB of mappings made before the import.  Prints the rate in M
instructions/s and the module's path."""

import mmap
import os
import struct
import sys
import time

slot = int(os.environ["SLOT"])
hold = mmap.mmap(-1, slot * 0x200000) if slot else None

import mc683xx

COUNT = 3_000_000

case = sys.argv[1]
machine = mc683xx.Machine()
machine.map(0, 0x10000)
# move.l d0,(a0); addq.l #1,d0; bra.s back
machine.poke_bytes(0x1000, struct.pack(">HHH", 0x2080, 0x5280, 0x60FA))
machine.write_register("SR", 0x2700)
machine.write_register("A7", 0x8000)
machine.write_register("A0", 0x6000)


def write(access: mc683xx.MemoryAccess) -> None:
    pass


def write_register(access: mc683xx.MemoryAccess) -> None:
    access.register("A7")


def code(instruction: mc683xx.Instruction) -> None:
    pass


if case == "write":
    machine.add_write_hook(write, 0x6000, 0x6003)
elif case == "write_register":
    machine.add_write_hook(write_register, 0x6000, 0x6003)
elif case == "code":
    machine.add_code_hook(code)
elif case != "none":
    sys.exit(f"no case {case!r}")
start = time.perf_counter()
machine.run_limited(begin=0x1000, instructions=COUNT)
print(COUNT / (time.perf_counter() - start) / 1e6, mc683xx.__file__)
