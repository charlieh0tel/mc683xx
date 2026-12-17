"""The chip from Python: a ROM on CSBOOT, RAM on CS0, a Python peripheral
on CS1, and small programs that reach them."""

import re
import struct

import pytest

import mc683xx

# The SIM's registers with MM set (MC68331UM D.3).
SIM = 0xFFFA00
# CSBAR0 and CSOR0; CSBAR1 and CSOR1 (MC68331UM Table D-3).
CSBAR0, CSOR0, CSBAR1, CSOR1 = SIM + 0x4C, SIM + 0x4E, SIM + 0x50, SIM + 0x52
# CSOR: both bytes, read and write, fast termination, supervisor and
# user space (MC68331UM D.3.26).
CSOR_FAST = 0x7BB0
# CSBAR's base field holds ADDR[23:11] from bit 3; BLKSZ 011 is 64
# Kbytes (MC68331UM D.3.25, Table 4-21).
BLOCK_64K = 0b011
RAM_BASE = 0x100000
PERIPHERAL_BASE = 0x200000

ROM_BYTES = 64 << 10
RAM_BYTES = 64 << 10
STACK = RAM_BASE + RAM_BYTES
START = 0x400
# Where the bus error and level 7 autovector handlers start.
BUS_ERROR_HANDLER = 0x800
LEVEL_7_HANDLER = 0x900
# Vector numbers (CPU32RM Table 6-1).
BUS_ERROR = 2
HARDWARE_BREAKPOINT = 12
LEVEL_7_AUTOVECTOR = 31

# Opcodes (CPU32RM 4).
NOP = 0x4E71
MOVEQ = 0x7000
MOVE_WORD_IMMEDIATE_TO_ABSOLUTE = 0x33FC
MOVE_WORD_D0_TO_ABSOLUTE = 0x33C0
MOVE_WORD_ABSOLUTE_TO_D1 = 0x3239


def csbar(base: int) -> int:
    return base >> 8 | BLOCK_64K


def store_word(address: int, value: int) -> list[int]:
    return [MOVE_WORD_IMMEDIATE_TO_ABSOLUTE, value, address >> 16, address & 0xFFFF]


# RAM on CS0 and the peripheral on CS1.
WIRING = (
    store_word(CSBAR0, csbar(RAM_BASE))
    + store_word(CSOR0, CSOR_FAST)
    + store_word(CSBAR1, csbar(PERIPHERAL_BASE))
    + store_word(CSOR1, CSOR_FAST)
)


def rom(program: list[int]) -> bytes:
    """A ROM of NOPs: the reset vectors, the bus error and level 7
    autovectors, and `program` at START."""
    image = bytearray(struct.pack(">H", NOP) * (ROM_BYTES // 2))
    struct.pack_into(">II", image, 0, STACK, START)
    struct.pack_into(">I", image, 4 * BUS_ERROR, BUS_ERROR_HANDLER)
    struct.pack_into(">I", image, 4 * LEVEL_7_AUTOVECTOR, LEVEL_7_HANDLER)
    struct.pack_into(f">{len(program)}H", image, START, *program)
    return bytes(image)


class Recorder:
    """Records its cycles; reads as `value`."""

    def __init__(self, value: int = 0) -> None:
        self.value = value
        self.reads: list[tuple[str | None, int, int]] = []
        self.writes: list[tuple[str | None, int, int, int]] = []
        self.resets: list[int] = []

    def read(self, cycle: mc683xx.BusCycle) -> int:
        self.reads.append((cycle.select, cycle.address, cycle.size))
        return self.value

    def write(self, cycle: mc683xx.BusCycle, value: int) -> None:
        self.writes.append((cycle.select, cycle.address, cycle.size, value))

    def reset(self, now: int) -> None:
        self.resets.append(now)


class Register:
    """Reads as the last word written, which it saves."""

    def __init__(self) -> None:
        self.value = 0

    def read(self, cycle: mc683xx.BusCycle) -> int:
        return self.value

    def write(self, cycle: mc683xx.BusCycle, value: int) -> None:
        self.value = value

    def save(self) -> bytes:
        return struct.pack(">H", self.value)

    def restore(self, snapshot: bytes) -> None:
        (self.value,) = struct.unpack(">H", snapshot)


class Fixed:
    """A model with no state: an empty snapshot."""

    def save(self) -> bytes:
        return b""

    def restore(self, snapshot: bytes) -> None:
        if snapshot:
            raise ValueError("not a Fixed snapshot")


class Faulting(Recorder):
    def read(self, cycle: mc683xx.BusCycle) -> int:
        raise mc683xx.BusError()


class Broken(Recorder):
    def read(self, cycle: mc683xx.BusCycle) -> int:
        return 1 // 0


class Alarm:
    """A model whose interrupt output asserts at `at`."""

    def __init__(self, at: int) -> None:
        self.at = at
        self.now = 0
        self.advanced: list[int] = []

    def next_event(self) -> int | None:
        return self.at if self.now < self.at else None

    def advance(self, now: int) -> None:
        self.now = now
        self.advanced.append(now)

    def interrupt_request(self) -> bool:
        return self.now >= self.at


def foreign_peripheral() -> mc683xx.PeripheralId:
    """A peripheral id no test's builder gave: another builder's, past
    theirs."""
    other = mc683xx.Builder()
    return [other.unwired_peripheral(Recorder()) for _ in range(16)][-1]


def foreign_memory() -> mc683xx.MemoryId:
    """A memory id no test's builder gave: another builder's, past
    theirs."""
    other = mc683xx.Builder()
    return [other.fixed_memory(bytes(2048), base * 2048) for base in range(16)][-1]


def board(
    program: list[int], peripheral: mc683xx.MappedPeripheral
) -> tuple[mc683xx.Builder, mc683xx.MemoryId, mc683xx.PeripheralId]:
    builder = mc683xx.Builder()
    builder.memory(rom(program), ["CSBOOT"], writable=False)
    ram = builder.memory(bytes(RAM_BYTES), ["CS0"])
    number = builder.peripheral(peripheral, ["CS1"])
    return builder, ram, number


def test_a_program_reaches_the_peripheral() -> None:
    program = WIRING + [
        MOVEQ | 0x42,
        MOVE_WORD_D0_TO_ABSOLUTE, PERIPHERAL_BASE >> 16, 0x0010,
        MOVE_WORD_ABSOLUTE_TO_D1, PERIPHERAL_BASE >> 16, 0x0020,
    ]
    peripheral = Recorder(0xBEEF)
    builder, _, number = board(program, peripheral)
    chip = builder.build()
    assert chip.read_register("PC") == START
    assert chip.read_register("SSP") == STACK
    assert chip.peripheral(number) is peripheral
    assert peripheral.resets == [0]
    run = chip.run_for(2000)
    assert run.stop == mc683xx.Stop.Budget()
    assert run.cycles >= 2000
    assert chip.now == run.cycles
    assert peripheral.writes == [("CS1", PERIPHERAL_BASE + 0x10, 2, 0x42)]
    assert peripheral.reads == [("CS1", PERIPHERAL_BASE + 0x20, 2)]
    assert chip.read_register("D1") == 0xBEEF
    assert chip.registers()["D0"] == 0x42


def test_bus_error_from_a_peripheral_takes_the_exception() -> None:
    program = WIRING + [MOVE_WORD_ABSOLUTE_TO_D1, PERIPHERAL_BASE >> 16, 0x0020]
    builder, ram, _ = board(program, Faulting())
    chip = builder.build()
    chip.run_for(2000)
    assert chip.halted is None
    assert chip.read_register("PC") > BUS_ERROR_HANDLER
    # a format $C frame: its format and vector word at SP + 6 (CPU32RM
    # 6.4.3)
    sp = chip.read_register("A7")
    (word,) = struct.unpack(">H", chip.memory(ram, sp - RAM_BASE + 6, 2))
    assert word == 0xC000 | 4 * BUS_ERROR


def test_a_peripheral_exception_is_raised_by_run() -> None:
    program = WIRING + [MOVE_WORD_ABSOLUTE_TO_D1, PERIPHERAL_BASE >> 16, 0x0020]
    builder, _, _ = board(program, Broken())
    chip = builder.build()
    chip.write_register("D1", 0xFFFF)
    with pytest.raises(ZeroDivisionError):
        chip.run_for(2000)
    # The run stopped once the instruction ended, the bus not faulted:
    # the read undriven, 0, and no bus error taken.
    assert chip.read_register("PC") == START + 2 * len(program)
    assert chip.read_register("D1") == 0
    assert chip.now < 2000
    # once
    run = chip.run_for(100)
    assert run.stop == mc683xx.Stop.Budget()


class BrokenWrite(Recorder):
    def write(self, cycle: mc683xx.BusCycle, value: int) -> None:
        raise ZeroDivisionError


# MOVE.W (RAM_BASE).L,(PERIPHERAL_BASE + $20).L
RAM_TO_PERIPHERAL = [0x33F9, RAM_BASE >> 16, 0, PERIPHERAL_BASE >> 16, 0x0020]


def test_a_peripheral_exception_where_a_hook_stops_the_run_leaves_no_request() -> None:
    # the read's hook stops the run, the write raises
    builder, _, _ = board(WIRING + RAM_TO_PERIPHERAL, BrokenWrite())
    stop = builder.stop_request()
    chip = builder.build()
    hook = chip.add_read_hook(lambda access: True, RAM_BASE, RAM_BASE + 1)
    with pytest.raises(ZeroDivisionError):
        chip.run_for(2000)
    assert not stop.pending
    assert chip.remove_hook(hook)
    assert chip.run_for(100).stop == mc683xx.Stop.Budget()


class AskingBrokenWrite(Recorder):
    """Asks the run to stop through `stop`, then raises, at each write."""

    stop: mc683xx.StopRequest | None = None

    def write(self, cycle: mc683xx.BusCycle, value: int) -> None:
        assert self.stop is not None
        self.stop.request()
        raise ZeroDivisionError


def test_a_host_s_stop_asked_with_a_peripheral_exception_stays_pending() -> None:
    peripheral = AskingBrokenWrite()
    builder, _, _ = board(WIRING + RAM_TO_PERIPHERAL, peripheral)
    peripheral.stop = builder.stop_request()
    chip = builder.build()
    hook = chip.add_read_hook(lambda access: True, RAM_BASE, RAM_BASE + 1)
    with pytest.raises(ZeroDivisionError):
        chip.run_for(2000)
    assert peripheral.stop.pending
    assert chip.remove_hook(hook)
    run = chip.run_for(100)
    assert (run.stop, run.cycles) == (mc683xx.Stop.Requested(), 0)
    assert not peripheral.stop.pending


def test_tracing_sees_peripheral_cycles_and_exceptions() -> None:
    program = WIRING + [
        MOVE_WORD_ABSOLUTE_TO_D1, PERIPHERAL_BASE >> 16, 0x0020,
    ]
    builder, _, _ = board(program, Faulting())
    chip = builder.build()
    chip.set_tracing(bus_cycles=True, exceptions=True)
    chip.run_for(2000)
    events = chip.take_events()
    cycles = [e for e in events if isinstance(e, mc683xx.Event.BusCycle)]
    # the four chip-select writes, then the peripheral's bus error
    assert [(e.address, e.write) for e in cycles[:4]] == [
        (CSBAR0, True), (CSOR0, True), (CSBAR1, True), (CSOR1, True),
    ]
    assert (cycles[4].address, cycles[4].value, cycles[4].bus_error) == (
        PERIPHERAL_BASE + 0x20,
        0,
        True,
    )
    exceptions = [e for e in events if isinstance(e, mc683xx.Event.Exception)]
    assert exceptions[0].vector == BUS_ERROR
    assert exceptions[0].handler == BUS_ERROR_HANDLER
    match exceptions[0]:
        case mc683xx.Event.Exception(_, _, _, _, stack, level):
            assert (stack, level) == (chip.read_register("SSP"), None)
        case other:
            pytest.fail(f"not an exception: {other}")
    assert chip.instructions > 5


def test_a_model_interrupts_on_time() -> None:
    builder, _, _ = board(WIRING, Recorder())
    alarm = Alarm(5000)
    number = builder.unwired_peripheral(alarm)
    builder.set_interrupt(number, 7)
    builder.set_autovector(7)
    chip = builder.build()
    chip.run_for(4000)
    assert chip.read_register("PC") < LEVEL_7_HANDLER
    chip.run_for(4000)
    # a quantum ends at its event, past it by at most an instruction
    assert [now - 5000 for now in alarm.advanced if 5000 <= now < 5100] == [1]
    assert chip.read_register("PC") > LEVEL_7_HANDLER


def test_the_irq_pins() -> None:
    builder, _, _ = board(WIRING, Recorder())
    builder.set_autovector(7)
    chip = builder.build()
    chip.run_for(1000)
    chip.set_tracing(exceptions=True)
    chip.set_interrupt_pin(7, True)
    chip.run_for(1000)
    assert chip.read_register("PC") > LEVEL_7_HANDLER
    levels = [e.level for e in chip.take_events() if isinstance(e, mc683xx.Event.Exception)]
    assert levels[0] == 7
    with pytest.raises(ValueError):
        chip.set_interrupt_pin(0, True)


def test_resets_are_events() -> None:
    peripheral = Recorder()
    builder, _, _ = board([NOP], peripheral)
    chip = builder.build()
    chip.run_for(100)
    chip.reset()
    first, second = chip.take_events()
    assert isinstance(first, mc683xx.Event.Reset) and isinstance(second, mc683xx.Event.Reset)
    assert (first.now, first.cause) == (0, mc683xx.ResetCause.POWER_ON)
    assert second.cause == mc683xx.ResetCause.EXTERNAL
    assert peripheral.resets == [0, second.now]
    assert chip.take_events() == []


def test_an_event_the_bindings_cannot_convert_is_unknown() -> None:
    event = mc683xx.Event.Unknown(5, "reset (power-on)")
    assert isinstance(event, mc683xx.Event)
    assert (event.now, event.text) == (5, "reset (power-on)")
    match event:
        case mc683xx.Event.Unknown(now, text):
            assert (now, text) == (5, "reset (power-on)")
        case _:
            raise AssertionError(event)


def test_a_reset_with_breakpoint_enters_background_mode_before_the_first_instruction() -> None:
    builder, _, _ = board([NOP], Recorder())
    chip = builder.build()
    assert chip.background is None
    chip.reset_with_breakpoint()
    assert chip.background == mc683xx.Entry.Breakpoint()
    assert chip.read_register("PC") == START
    instructions = chip.instructions
    run = chip.run_for(100)
    assert run.stop == mc683xx.Stop.Background(mc683xx.Entry.Breakpoint())
    assert (chip.read_register("PC"), chip.instructions) == (START, instructions)


def test_go_resumes_and_halt_stops() -> None:
    builder, _, _ = board([NOP], Recorder())
    chip = builder.build()
    chip.reset_with_breakpoint()
    chip.go()
    assert chip.background is None
    assert chip.run_for(100).stop == mc683xx.Stop.Budget()
    pc = chip.read_register("PC")
    assert pc > START
    assert chip.halt() == mc683xx.Entry.Breakpoint()
    assert chip.background == mc683xx.Entry.Breakpoint()
    assert chip.run_for(100).stop == mc683xx.Stop.Background(mc683xx.Entry.Breakpoint())
    assert chip.read_register("PC") == pc


def test_step_runs_one_instruction() -> None:
    builder, _, _ = board([NOP], Recorder())
    chip = builder.build()
    chip.reset_with_breakpoint()
    assert chip.step() == mc683xx.Entry.Breakpoint()
    assert chip.read_register("PC") == START + 2
    assert chip.background == mc683xx.Entry.Breakpoint()


def test_bkpt_halts_with_background_mode_and_is_vector_12_without() -> None:
    # the stack in RAM, wired
    builder, _, _ = board(WIRING + [NOP] * 8, Recorder())
    chip = builder.build()
    chip.run_for(2000)
    chip.set_tracing(exceptions=True)
    # background mode disabled: a hardware breakpoint, taken on the next
    # run, its acknowledge cycle answered by no one (CPU32RM 6.2.6)
    assert chip.assert_breakpoint() is False
    assert chip.background is None
    chip.run_for(10)
    exceptions = [e for e in chip.take_events() if isinstance(e, mc683xx.Event.Exception)]
    assert exceptions[0].vector == HARDWARE_BREAKPOINT
    chip.reset_with_breakpoint()
    chip.go()
    chip.run_for(100)
    assert chip.assert_breakpoint() is True
    assert chip.background == mc683xx.Entry.Breakpoint()


def test_background_controls_need_background_mode() -> None:
    builder, _, _ = board([NOP], Recorder())
    chip = builder.build()
    # the power-on reset leaves background mode disabled
    with pytest.raises(mc683xx.TargetError, match="not enabled"):
        chip.halt()
    with pytest.raises(mc683xx.TargetError, match="not in background mode"):
        chip.go()
    with pytest.raises(mc683xx.TargetError, match="not in background mode"):
        chip.step()
    chip.reset_with_breakpoint()
    chip.go()
    with pytest.raises(mc683xx.TargetError):
        chip.go()
    # RESET with BKPT high disables it again
    chip.reset()
    with pytest.raises(mc683xx.TargetError, match="not enabled"):
        chip.halt()
    assert chip.background is None


def test_the_builder_s_ids_are_opaque() -> None:
    builder, ram, number = board([NOP], Recorder())
    assert isinstance(ram, mc683xx.MemoryId)
    assert isinstance(number, mc683xx.PeripheralId)
    shown = str(ram).removeprefix("memory ")
    assert int(shown) >= 0 and repr(ram) == f"MemoryId({shown})"
    assert str(number).startswith("peripheral ")
    with pytest.raises(TypeError):
        builder.set_interrupt(0, 1)  # type: ignore[arg-type]
    chip = builder.build()
    assert len({ram, ram}) == 1
    with pytest.raises(TypeError):
        chip.memory(0)  # type: ignore[arg-type]
    other = mc683xx.Builder()
    foreign = [other.unwired_peripheral(Recorder()) for _ in range(2)][-1]
    with pytest.raises(KeyError, match="no peripheral"):
        chip.peripheral(foreign)


def test_registers_and_memory() -> None:
    builder, ram, _ = board([NOP], Recorder())
    chip = builder.build()
    chip.write_register("d3", 0xDEADBEEF)
    assert chip.read_register("D3") == 0xDEADBEEF
    chip.write_register("CCR", 0x1F)
    assert chip.read_register("SR") & 0xFF == 0x1F
    with pytest.raises(ValueError):
        chip.write_register("SR", 0x10000)
    with pytest.raises(ValueError):
        chip.read_register("D8")
    chip.set_memory(ram, 0x10, b"\x01\x02")
    assert chip.memory(ram, 0x10, 2) == b"\x01\x02"
    assert len(chip.memory(ram)) == RAM_BYTES
    assert chip.memory(ram, RAM_BYTES - 2) == chip.memory(ram)[-2:]
    with pytest.raises(IndexError):
        chip.memory(ram, RAM_BYTES - 1, 2)
    with pytest.raises(IndexError):
        chip.memory(ram, RAM_BYTES + 1)
    with pytest.raises(IndexError):
        chip.set_memory(ram, RAM_BYTES - 1, b"\x00\x00")
    other = mc683xx.Builder()
    foreign = [other.fixed_memory(bytes(2048), base * 2048) for base in range(3)][-1]
    with pytest.raises(KeyError, match="no memory"):
        chip.memory(foreign)
    assert chip.system_hz == 32768 * 256


def test_wiring_mistakes() -> None:
    builder = mc683xx.Builder()
    with pytest.raises(ValueError):
        builder.memory(bytes(100), ["CSBOOT"])
    with pytest.raises(ValueError):
        builder.memory(bytes(2048), ["CS11"])
    builder.memory(bytes(2048), ["CSBOOT"])
    with pytest.raises(ValueError):
        builder.peripheral(Recorder(), ["CSBOOT"])
    with pytest.raises(TypeError):
        builder.peripheral(object(), ["CS2"])  # type: ignore[arg-type]
    with pytest.raises(KeyError):
        builder.set_interrupt(foreign_peripheral(), 1)
    with pytest.raises(ValueError):
        mc683xx.Builder(reference_hz=32768, external_hz=16_000_000)
    with pytest.raises(ValueError):
        mc683xx.Builder(reference_hz=4_194_304)
    builder.build()
    with pytest.raises(RuntimeError):
        builder.build()


def test_an_external_clock() -> None:
    builder = mc683xx.Builder(external_hz=16_000_000)
    builder.memory(rom([NOP]), ["CSBOOT"], writable=False)
    assert builder.build().system_hz == 16_000_000


# The QSM's and GPT's registers with MM set (MC68331UM Table D-1).
QSM = 0xFFFC00
GPT = 0xFFF900
# SCCR0, SCCR1, SCSR, SCDR (QSMRM 5.2).
SCCR0, SCCR1, SCSR, SCDR = QSM + 0x08, QSM + 0x0A, QSM + 0x0C, QSM + 0x0E
# SCCR1 TE and RE; SCSR RDRF (QSMRM 5.2.2, 5.2.3).
SCCR1_TE_RE = 0x000C
SCSR_RDRF = 0x0040
# PORTQS, PQSPAR and DDRQS, SPCR0, SPCR1, receive, transmit and
# command RAM (QSMRM 4.2).
PORTQS, PQSPAR, SPCR0, SPCR1 = QSM + 0x15, QSM + 0x16, QSM + 0x18, QSM + 0x1A
RECEIVE_RAM, TRANSMIT_RAM, COMMAND_RAM = QSM + 0x100, QSM + 0x120, QSM + 0x140
# TCTL1 in the upper byte of its word, TOC2 (GPTRM 3.3).
TCTL1, TOC2 = GPT + 0x1E, GPT + 0x16
# TCTL1 OM2:OL2 01: toggle OC2's pin; OC2 is PGP4 (GPTRM 3.3.2).
TCTL1_OC2_TOGGLE = 0x0100
OC2_PIN = 0x10

MOVE_BYTE_IMMEDIATE_TO_ABSOLUTE = 0x13FC
MOVE_BYTE_D0_TO_ABSOLUTE = 0x13C0
MOVE_WORD_ABSOLUTE_TO_D0 = 0x3039
ANDI_WORD_D1 = 0x0241
BEQ_SHORT = 0x6700
BRA_SHORT = 0x6000
DBRA_D3 = 0x51CB


def store_byte(address: int, value: int) -> list[int]:
    return [MOVE_BYTE_IMMEDIATE_TO_ABSOLUTE, value, address >> 16, address & 0xFFFF]


def load_word(address: int, register: int) -> list[int]:
    return [MOVE_WORD_ABSOLUTE_TO_D0 | register << 9, address >> 16, address & 0xFFFF]


def short_branch(opcode: int, words_back: int) -> int:
    """A short branch to `words_back` words before the word after it."""
    return opcode | (-2 * words_back) & 0xFF


def booting(program: list[int]) -> mc683xx.Builder:
    builder = mc683xx.Builder()
    builder.memory(rom(program), ["CSBOOT"], writable=False)
    return builder


def test_the_sci_echoes_what_the_host_sends() -> None:
    # SCBR 1; TE and RE; then each frame received is sent back
    poll = load_word(SCSR, 1) + [ANDI_WORD_D1, SCSR_RDRF]
    poll += [short_branch(BEQ_SHORT, len(poll) + 1)]
    echo = load_word(SCDR, 0) + [MOVE_BYTE_D0_TO_ABSOLUTE, (SCDR + 1) >> 16, (SCDR + 1) & 0xFFFF]
    loop = poll + echo
    program = store_word(SCCR0, 1) + store_word(SCCR1, SCCR1_TE_RE) + loop
    program += [short_branch(BRA_SHORT, len(loop) + 1)]
    chip = booting(program).build()
    chip.run_for(1000)
    assert chip.take_sci_transmitted() == []
    chip.sci_receive(mc683xx.Frame.Data(0x21))
    chip.run_for(2000)
    sent = chip.take_sci_transmitted()
    assert [frame for _, frame in sent] == [mc683xx.Frame.Data(0x21)]
    match sent[0][1]:
        case mc683xx.Frame.Data(data):
            assert data == sent[0][1].data == 0x21
        case _:
            pytest.fail("Frame.Data did not match positionally")
    assert sent[0][0] <= chip.now
    with pytest.raises(ValueError):
        chip.sci_receive(mc683xx.Frame.Data(0x200))
    # a break of any length is one zero, echoed once
    chip.run_for(1000)
    chip.take_sci_transmitted()
    chip.sci_receive(mc683xx.Frame.Break())
    chip.sci_receive_break(5000)
    chip.run_for(10000)
    assert [frame for _, frame in chip.take_sci_transmitted()] == [mc683xx.Frame.Data(0)]
    with pytest.raises(OverflowError):
        chip.sci_receive_break(-1)


class Peripheral:
    """A QSPI peripheral answering `value`."""

    def __init__(self, value: int) -> None:
        self.value = value
        self.transfers: list[tuple[int, int, int]] = []
        self.levels: list[int] = []
        self.clocks: list[mc683xx.QspiClock] = []
        self.transfer_clocks: list[mc683xx.QspiClock] = []

    def transfer(self, transfer: mc683xx.QspiTransfer) -> int:
        self.transfers.append((transfer.chip_selects, transfer.out, transfer.bits))
        self.transfer_clocks.append(transfer.clock)
        return self.value

    def set_chip_selects(self, levels: int, now: int) -> None:
        self.levels.append(levels)

    def set_clock(self, clock: mc683xx.QspiClock, now: int) -> None:
        self.clocks.append(clock)


def test_a_qspi_transfer_reaches_the_peripheral() -> None:
    # PCS[3:0], MOSI and MISO the QSPI's, PCS[3:0], SCK and MOSI outputs,
    # PCS high; one entry to PCS 0101, BITSE clear: 8 bits
    # at SPBR 2; then a wait and RR[0] to D2 (QSMRM 4.3)
    program = (
        store_byte(PORTQS, 0x78)
        + store_word(PQSPAR, 0x7b7e)
        + store_word(TRANSMIT_RAM, 0x1234)
        + store_byte(COMMAND_RAM, 0b0101)
        + store_word(SPCR0, 0x8002)
        + store_word(SPCR1, 0x8000)
        + [MOVEQ | 3 << 9 | 20, DBRA_D3, 0xFFFE]
        + load_word(RECEIVE_RAM, 2)
    )
    builder = booting(program)
    peripheral = Peripheral(0xEF)
    builder.set_qspi(peripheral)
    chip = builder.build()
    chip.run_for(5000)
    assert chip.qspi_peripheral() is peripheral
    assert peripheral.transfers == [(0b0101, 0x34, 8)]
    assert 0b0101 in peripheral.levels
    assert chip.read_register("D2") & 0xFFFF == 0xEF
    driven, _ = chip.outputs(mc683xx.Port.QS)
    assert driven & 0x78 == 0x78
    assert chip.qspi_chip_selects == peripheral.levels[-1]
    # CPOL and CPHA clear, SPBR 2: an SCK period of 4 clocks (QSMRM 4.3.1)
    [clock] = peripheral.clocks
    assert clock.polarity == mc683xx.ClockPolarity.IDLE_LOW
    assert clock.phase == mc683xx.ClockPhase.CAPTURE_LEADING
    assert (clock.period, clock.system_clock_nanohertz) == (4, chip.system_hz * 1_000_000_000)
    assert clock.baud_nanohertz == chip.system_hz * 1_000_000_000 // 4
    [carried] = peripheral.transfer_clocks
    assert (carried.polarity, carried.phase, carried.period) == (
        clock.polarity,
        clock.phase,
        clock.period,
    )
    chip.set_pins(mc683xx.Port.QS, 0xFF, 0xFF)
    with pytest.raises(ValueError, match="port C has no inputs"):
        chip.set_pins(mc683xx.Port.C, 0xFF, 0xFF)
    with pytest.raises(TypeError):
        mc683xx.Builder().set_qspi(object())  # type: ignore[arg-type]


class EntryPeripheral:
    """A QSPI peripheral that keeps each transfer's queue entry."""

    def __init__(self) -> None:
        self.transfers: list[tuple[int, int, int, int]] = []

    def transfer(self, transfer: mc683xx.QspiTransfer) -> int:
        self.transfers.append((transfer.entry, transfer.chip_selects, transfer.out, transfer.bits))
        return 0


def test_a_qspi_peripheral_is_told_the_entry() -> None:
    # one entry, 3: NEWQP and ENDQP in SPCR2 (QSMRM 4.2.4)
    spcr2, entry = QSM + 0x1C, 3
    program = (
        store_byte(PORTQS, 0x78)
        + store_word(PQSPAR, 0x7b7e)
        + store_word(TRANSMIT_RAM + 2 * entry, 0x1234)
        + store_byte(COMMAND_RAM + entry, 0b0101)
        + store_word(spcr2, entry << 8 | entry)
        + store_word(SPCR0, 0x8002)
        + store_word(SPCR1, 0x8000)
    )
    builder = booting(program)
    peripheral = EntryPeripheral()
    builder.set_qspi(peripheral)
    chip = builder.build()
    chip.run_for(5000)
    assert peripheral.transfers == [(entry, 0b0101, 0x34, 8)]


def test_the_host_masters_the_qspi_as_a_slave() -> None:
    # MISO an output, MOSI and PCS0/SS inputs; BITS 8, slave; ENDQP 0
    # (MC68331UM 6.3.5.3)
    program = (
        store_word(PQSPAR, 0x0B01)
        + store_word(TRANSMIT_RAM, 0x00C3)
        + store_word(SPCR0, 0x2000)
        + store_word(SPCR1, 0x8000)
    )
    chip = booting(program).build()
    chip.run_for(1000)
    chip.set_qspi_slave_select(True)
    start = chip.now
    assert chip.qspi_slave_shift(0x5A, 8, 10) == (0xC3, 0xFF)
    assert chip.now >= start + 80
    # the queue ended at ENDQP: nothing more is driven
    assert chip.qspi_slave_shift(0x5A, 8, 10) == (0, 0)
    chip.set_qspi_slave_select(False)
    with pytest.raises(ValueError):
        chip.qspi_slave_shift(0x100, 8, 10)
    with pytest.raises(ValueError):
        chip.qspi_slave_shift(0, 17, 10)


def test_a_gpt_output_compare_toggles_its_pin() -> None:
    # OC2 toggles at TCNT $1000; TCNT counts the system clock / 4
    program = store_word(TCTL1, TCTL1_OC2_TOGGLE) + store_word(TOC2, 0x1000)
    chip = booting(program).build()
    chip.run_for(4 * 0x1000 - 1000)
    assert chip.outputs(mc683xx.Port.GP) == (OC2_PIN, 0)
    chip.set_report_pwm_edges(mc683xx.Channel.B, True)
    chip.run_for(2000)
    assert chip.outputs(mc683xx.Port.GP) == (OC2_PIN, OC2_PIN)
    # the compare takes OC2's pin from PORTGP
    assert chip.port(mc683xx.Port.GP).assignment == OC2_PIN
    changes = [change for change in chip.take_port_changes() if change[1] == mc683xx.Port.GP]
    assert [change[1:] for change in changes] == [
        (mc683xx.Port.GP, OC2_PIN, 0),
        (mc683xx.Port.GP, OC2_PIN, OC2_PIN),
    ]
    assert changes[-1][0] == 4 * 0x1000
    assert chip.take_port_changes() == []
    # PWMB's duty out of reset is 0: low, no edge
    assert chip.take_pwm_changes() == []
    with pytest.raises(TypeError):
        chip.set_report_pwm_edges("B", True)  # type: ignore[arg-type]
    chip.schedule_gpt_input(chip.now + 100, mc683xx.Input.PAI, False)
    chip.schedule_gpt_input(chip.now + 200, mc683xx.Input.PCLK, False)
    with pytest.raises(TypeError):
        chip.schedule_gpt_input(0, "PGP7", True)  # type: ignore[arg-type]
    chip.run_for(300)
    assert isinstance(chip.pwm(mc683xx.Channel.A), mc683xx.Output)
    # PWMB's duty out of reset is 0: low
    assert chip.pwm(mc683xx.Channel.B) == mc683xx.Output.Level(False)
    assert chip.pwm_level(mc683xx.Channel.B) is False
    oc1 = chip.oc1()
    assert isinstance(oc1, mc683xx.Output.Level)
    assert oc1 == mc683xx.Output.Level(level=oc1.level)
    chip.set_pins(mc683xx.Port.GP, 0xFF, 0xFF)
    assert chip.port(mc683xx.Port.GP).pins == 0xFF
    chip.set_gpt_input(mc683xx.Input.PAI, True)
    chip.set_gpt_input(mc683xx.Input.PCLK, True)


# PORTGP in the lower byte of DDRGP's word, PGP0 an output; PWMC with
# F1A, FPWMA set forcing PWMA high (GPTRM 3.3.4, 6.3.1).
PORTGP_WORD = GPT + 0x06
DDRGP_PGP0_HIGH = 0x0101
DDRGP_PGP0_LOW = 0x0100
PWMC_WORD = GPT + 0x24
PWMC_F1A = 0x0200
PWMC_F1A_FPWMA = 0x0202
PGP0 = 0x01


@pytest.mark.parametrize("pwm_first", [True, False])
def test_output_changes_keep_the_order_of_a_pwm_edge_and_a_port_gp_change(pwm_first: bool) -> None:
    chip = mc683xx.Builder().build()
    chip.set_report_pwm_edges(mc683xx.Channel.A, True)
    chip.bus_write(PORTGP_WORD, 2, DDRGP_PGP0_HIGH)
    chip.bus_write(PWMC_WORD, 2, PWMC_F1A)
    chip.take_output_changes()
    writes = [(PWMC_WORD, PWMC_F1A_FPWMA), (PORTGP_WORD, DDRGP_PGP0_LOW)]
    for address, value in writes if pwm_first else reversed(writes):
        chip.bus_write(address, 2, value)
    now = chip.now
    pwm = (now, mc683xx.Channel.A, True)
    port = (now, mc683xx.Port.GP, PGP0, 0)
    assert chip.take_output_changes() == ([pwm, port] if pwm_first else [port, pwm])
    assert chip.take_port_changes() == []
    assert chip.take_pwm_changes() == []


def test_each_take_leaves_what_the_others_give() -> None:
    chip = mc683xx.Builder().build()
    chip.set_report_pwm_edges(mc683xx.Channel.A, True)
    chip.bus_write(PORTGP_WORD, 2, DDRGP_PGP0_HIGH)
    chip.bus_write(PWMC_WORD, 2, PWMC_F1A)
    chip.take_output_changes()
    chip.bus_write(PWMC_WORD, 2, PWMC_F1A_FPWMA)
    chip.bus_write(PORTGP_WORD, 2, DDRGP_PGP0_LOW)
    now = chip.now
    assert chip.take_port_changes() == [(now, mc683xx.Port.GP, PGP0, 0)]
    assert chip.take_pwm_changes() == [(now, mc683xx.Channel.A, True)]
    assert chip.take_output_changes() == []


# TMSK2 in the lower byte of its word; CPROUT with CPR %011, TCNT's
# clock, the system clock / 32, on OC1, PGP3 (GPTRM 5.1, 7.1.3.1).
TMSK = GPT + 0x20
TMSK2_CPROUT_CPR_32 = 0x000B
CPR_32_DIVISOR = 32
OC1_PIN = 0x08


def test_cprout_edges_come_at_tcnts_clock() -> None:
    chip = booting(store_word(TMSK, TMSK2_CPROUT_CPR_32)).build()
    chip.run_for(1000)
    assert chip.take_port_changes()[-1][1:] == (mc683xx.Port.GP, OC1_PIN, 0)
    chip.set_report_oc1_clock_edges(True)
    chip.run_for(10 * CPR_32_DIVISOR)
    ports = chip.take_port_changes()
    assert {(port, driven) for _, port, driven, _ in ports} == {(mc683xx.Port.GP, OC1_PIN)}
    assert chip.take_pwm_changes() == []
    rises = [now for now, _, _, levels in ports if levels]
    falls = [now for now, _, _, levels in ports if not levels]
    assert len(rises) >= 9
    assert all(now % CPR_32_DIVISOR == rises[0] % CPR_32_DIVISOR for now in rises)
    assert falls[: len(rises)] == [now + 1 for now in rises][: len(falls)]
    chip.set_report_oc1_clock_edges(False)


def test_every_rsr_cause_is_a_reset_cause() -> None:
    builder, _, number = board([NOP], Recorder())
    causes = [
        mc683xx.ResetCause.EXTERNAL,
        mc683xx.ResetCause.POWER_ON,
        mc683xx.ResetCause.WATCHDOG,
        mc683xx.ResetCause.HALT_MONITOR,
        mc683xx.ResetCause.SYSTEM,
        mc683xx.ResetCause.LOSS_OF_CLOCK,
        mc683xx.ResetCause.TEST,
    ]
    assert len(set(causes)) == 7
    builder.set_reset_scope(number, causes)


def test_a_reset_scope_keeps_a_peripheral_out_of_the_watchdog_reset() -> None:
    peripheral, kept = Recorder(), Recorder()
    builder, _, _ = board([NOP], peripheral)
    number = builder.unwired_peripheral(kept)
    causes = [
        mc683xx.ResetCause.POWER_ON,
        mc683xx.ResetCause.EXTERNAL,
    ]
    builder.set_reset_scope(number, causes)
    with pytest.raises(KeyError):
        builder.set_reset_scope(foreign_peripheral(), causes)
    chip = builder.build()
    # the watchdog's 2^9 EXTAL periods at 256 clocks
    chip.run_for(512 * 256 + 100)
    chip.reset()
    events = chip.take_events()
    resets = [event for event in events if isinstance(event, mc683xx.Event.Reset)]
    assert resets == events
    assert [event.cause for event in resets] == [
        mc683xx.ResetCause.POWER_ON,
        mc683xx.ResetCause.WATCHDOG,
        mc683xx.ResetCause.EXTERNAL,
    ]
    assert len(peripheral.resets) == 3
    assert kept.resets == [0, resets[2].now]


# Port E's registers and PE0 (MC68331UM Table D-3, D.3.6 to D.3.8).
PORTE0, DDRE, PEPAR = SIM + 0x10, SIM + 0x14, SIM + 0x16
PE0 = 0x01


def test_the_host_sees_a_pulse_on_a_port_pin() -> None:
    program = (
        store_word(PEPAR, 0xFF & ~PE0)
        + store_word(DDRE, PE0)
        + store_word(PORTE0, PE0)
        + store_word(PORTE0, 0)
    )
    chip = board(program, Recorder())[0].build()
    chip.run_for(1000)
    assert chip.outputs(mc683xx.Port.E) == (PE0, 0)
    assert chip.outputs(mc683xx.Port.C) == (0, 0)
    assert chip.outputs(mc683xx.Port.F) == (0, 0)
    assert chip.port(mc683xx.Port.E) == mc683xx.PortState(0, PE0, 0xFF & ~PE0, 0xFF)
    changes = chip.take_port_changes()
    assert [change[1:] for change in changes] == [
        (mc683xx.Port.E, PE0, 0),
        (mc683xx.Port.E, PE0, PE0),
        (mc683xx.Port.E, PE0, 0),
    ]
    assert changes[0][0] < changes[1][0] < changes[2][0]
    assert chip.take_port_changes() == []


# Where WIRING ends and the program after it starts.
AFTER_WIRING = START + 2 * len(WIRING)
ADDQ_WORD_1_D0 = 0x5240
# The RAM page the hook tests use, the first: 2 Kbytes.
PAGE_BYTES = 2048
RAM_WORD = RAM_BASE + 0x10


def ram_round_trip() -> list[int]:
    """Writes D0 to RAM_WORD, then reads it back into D1."""
    return WIRING + [
        MOVE_WORD_D0_TO_ABSOLUTE, RAM_WORD >> 16, RAM_WORD & 0xFFFF,
        MOVE_WORD_ABSOLUTE_TO_D1, RAM_WORD >> 16, RAM_WORD & 0xFFFF,
    ]


def test_a_code_hook_stops_before_its_instruction() -> None:
    builder, ram, _ = board(ram_round_trip(), Recorder())
    chip = builder.build()
    chip.write_register("A7", RAM_BASE + 0x100)
    chip.set_memory(ram, 0x100, struct.pack(">I", 0xCAFEF00D))
    seen: list[mc683xx.Instruction] = []

    def at(instruction: mc683xx.Instruction) -> bool:
        seen.append(instruction)
        return True

    hook = chip.add_code_hook(at, AFTER_WIRING, AFTER_WIRING)
    assert re.fullmatch(r"HookId\(\d+\)", repr(hook))
    assert str(hook) == "hook " + repr(hook).removeprefix("HookId(").removesuffix(")")
    run = chip.run_for(2000)
    assert run.stop == mc683xx.Stop.Hook(hook)
    assert isinstance(run.stop, mc683xx.Stop.Hook) and run.stop.hook == hook
    assert chip.read_register("PC") == AFTER_WIRING
    (instruction,) = seen
    assert instruction.pc == AFTER_WIRING
    assert instruction.registers["A7"] == RAM_BASE + 0x100
    assert instruction.register("a7") == RAM_BASE + 0x100
    assert instruction.stack_top == 0xCAFEF00D
    # the next run executes it, its hook not called again
    run = chip.run_for(2000)
    assert run.stop == mc683xx.Stop.Budget()
    assert len(seen) == 1
    assert chip.remove_hook(hook)
    assert not chip.remove_hook(hook)


def test_a_block_hook_sees_a_handler_start() -> None:
    builder, _, _ = board(WIRING + [MOVE_WORD_ABSOLUTE_TO_D1, PERIPHERAL_BASE >> 16, 0x0020], Faulting())
    chip = builder.build()
    starts: list[int] = []

    def start(i: mc683xx.Instruction) -> bool:
        starts.append(i.pc)
        return i.pc == BUS_ERROR_HANDLER

    hook = chip.add_block_hook(start)
    run = chip.run_for(2000)
    assert run.stop == mc683xx.Stop.Hook(hook)
    # the first block from reset, then the handler's
    assert starts == [START, BUS_ERROR_HANDLER]
    assert chip.read_register("PC") == BUS_ERROR_HANDLER


def test_a_pc_write_after_a_stop_starts_a_block() -> None:
    builder, _, _ = board(ram_round_trip(), Recorder())
    chip = builder.build()
    starts: list[int] = []

    def start(i: mc683xx.Instruction) -> bool:
        starts.append(i.pc)
        return False

    chip.add_block_hook(start)
    hook = chip.add_code_hook(lambda i: True, AFTER_WIRING, AFTER_WIRING)
    assert chip.run_for(2000).stop == mc683xx.Stop.Hook(hook)
    assert starts == [START]
    second_move = AFTER_WIRING + 6
    chip.write_register("PC", second_move)
    chip.run_for(2000)
    assert starts[:2] == [START, second_move]


def test_a_chip_s_opcode_hook_stops_before_its_opcode_alone() -> None:
    builder, _, _ = board(ram_round_trip(), Recorder())
    chip = builder.build()
    seen: list[int | None] = []

    def at(instruction: mc683xx.Instruction) -> bool:
        seen.append(instruction.opcode)
        return True

    hook = chip.add_code_hook(at, opcode=(0xFFFF, MOVE_WORD_ABSOLUTE_TO_D1))
    run = chip.run_for(2000)
    assert run.stop == mc683xx.Stop.Hook(hook)
    assert seen == [MOVE_WORD_ABSOLUTE_TO_D1]
    assert chip.read_register("PC") == AFTER_WIRING + 6


def test_a_chip_s_coverage_records_its_instructions() -> None:
    builder, _, _ = board(ram_round_trip(), Recorder())
    chip = builder.build()
    coverage = chip.add_coverage(START, START + 0xFF, "execute")
    written = chip.add_coverage(RAM_BASE, RAM_BASE + PAGE_BYTES - 1, "write")
    chip.run_for(2000)
    covered = chip.coverage(coverage)
    assert covered is not None and START in covered
    assert all(START <= address <= START + 0xFF and address % 2 == 0 for address in covered)
    assert chip.remove_coverage(coverage) == covered
    assert chip.coverage(written) == {RAM_WORD, RAM_WORD + 1}
    assert chip.coverage(coverage) is None


def test_memory_hooks_see_reads_and_writes() -> None:
    builder, _, _ = board(ram_round_trip(), Recorder())
    chip = builder.build()
    chip.write_register("D0", 0x1234)
    writes: list[mc683xx.MemoryAccess] = []
    reads: list[mc683xx.MemoryAccess] = []

    def write(a: mc683xx.MemoryAccess) -> bool:
        writes.append(a)
        return True

    write_hook = chip.add_write_hook(write, RAM_BASE, RAM_BASE + PAGE_BYTES - 1)
    chip.add_read_hook(lambda a: reads.append(a), RAM_BASE, RAM_BASE + PAGE_BYTES - 1)
    run = chip.run_for(2000)
    assert run.stop == mc683xx.Stop.Hook(write_hook)
    assert [(a.address, a.size, a.value) for a in writes] == [(RAM_WORD, 2, 0x1234)]
    assert writes[0].function_code == mc683xx.FunctionCode.SUPERVISOR_DATA
    assert str(writes[0].function_code) == "supervisor-data"
    # the registers are the bare Machine's alone
    assert writes[0].registers is None and writes[0].register("D0") is None
    assert reads == []
    chip.run_for(2000)
    assert [(a.address, a.size, a.value) for a in reads] == [(RAM_WORD, 2, 0x1234)]
    assert chip.read_register("D1") == 0x1234


def test_a_pre_read_hook_answers_a_read_of_ram_and_peeks_it() -> None:
    builder, _, _ = board(ram_round_trip(), Recorder())
    chip = builder.build()
    chip.write_register("D0", 0x1234)
    seen: list[tuple[int, int, bytes, bytes]] = []

    def answer(read: mc683xx.PendingRead, data: bytearray) -> None:
        seen.append((read.address, read.size, bytes(data), read.peek_bytes(RAM_WORD, 2)))
        data[:] = b"\xab\xcd"

    chip.add_pre_read_hook(answer, RAM_BASE, RAM_BASE + PAGE_BYTES - 1)
    chip.run_for(4000)
    assert seen == [(RAM_WORD, 2, b"\x12\x34", b"\x12\x34")]
    assert chip.read_register("D1") == 0xABCD
    assert chip.peek_bytes(RAM_WORD, 2) == b"\x12\x34"


def test_a_pre_write_hook_replaces_a_write_to_ram() -> None:
    builder, _, _ = board(ram_round_trip(), Recorder())
    chip = builder.build()
    chip.write_register("D0", 0x1234)
    seen: list[tuple[int, int, bytes, bool]] = []

    def replace(write: mc683xx.PendingWrite, data: bytearray) -> None:
        seen.append((write.address, write.size, bytes(data), write.stacking))
        data[:] = b"\xab\xcd"

    chip.add_pre_write_hook(replace, RAM_BASE, RAM_BASE + PAGE_BYTES - 1)
    chip.run_for(4000)
    assert (RAM_WORD, 2, b"\x12\x34", False) in seen
    assert chip.read_register("D1") == 0xABCD
    assert chip.peek_bytes(RAM_WORD, 2) == b"\xab\xcd"


def test_an_invalid_hook_and_an_exception_hook_see_a_bus_error() -> None:
    builder, _, _ = board(WIRING + [MOVE_WORD_ABSOLUTE_TO_D1, PERIPHERAL_BASE >> 16, 0x0020], Faulting())
    chip = builder.build()
    invalid: list[mc683xx.InvalidAccess] = []
    entered: list[mc683xx.ExceptionEntry] = []
    chip.add_invalid_hook(invalid.append)

    def enter(e: mc683xx.ExceptionEntry) -> bool:
        entered.append(e)
        return True

    hook = chip.add_exception_hook(enter)
    run = chip.run_for(2000)
    assert run.stop == mc683xx.Stop.Hook(hook)
    (access,) = invalid
    assert (access.address, access.size, access.kind, access.value, access.reason) == (
        PERIPHERAL_BASE + 0x20, 2, mc683xx.BusCycleKind.READ, None, mc683xx.Invalid.BUS_ERROR,
    )
    (entry,) = entered
    assert (entry.vector, entry.handler, entry.level) == (BUS_ERROR, BUS_ERROR_HANDLER, None)
    assert entry.stack == chip.read_register("SSP")
    # stopped with the handler not yet run
    assert chip.read_register("PC") == BUS_ERROR_HANDLER


def test_an_exception_return_hook_installs_and_goes() -> None:
    builder, _, _ = board(WIRING + [short_branch(BRA_SHORT, 1)], Faulting())
    chip = builder.build()
    returned: list[mc683xx.ExceptionReturn] = []
    hook = chip.add_exception_return_hook(returned.append)
    chip.run_for(1000)
    assert returned == []
    assert chip.remove_hook(hook)
    assert not chip.remove_hook(hook)


def test_an_invalid_hook_stops_once_the_exception_is_taken() -> None:
    builder, _, _ = board(WIRING + [MOVE_WORD_ABSOLUTE_TO_D1, PERIPHERAL_BASE >> 16, 0x0020], Faulting())
    chip = builder.build()
    hook = chip.add_invalid_hook(lambda a: True)
    assert chip.run_for(2000).stop == mc683xx.Stop.Hook(hook)
    assert chip.read_register("PC") == BUS_ERROR_HANDLER


def test_a_hook_exception_is_raised_by_run() -> None:
    builder, _, _ = board(ram_round_trip(), Recorder())
    chip = builder.build()

    def broken(instruction: mc683xx.Instruction) -> None:
        raise ZeroDivisionError

    chip.add_code_hook(broken, AFTER_WIRING, AFTER_WIRING)
    with pytest.raises(ZeroDivisionError):
        chip.run_for(2000)
    assert chip.read_register("PC") == AFTER_WIRING
    # once, and the next run is not stopped by it
    assert chip.run_for(2000).stop == mc683xx.Stop.Budget()
    with pytest.raises(TypeError):
        chip.add_code_hook(42)  # type: ignore[arg-type]


def test_a_hook_cannot_call_into_the_running_chip() -> None:
    builder, _, _ = board(ram_round_trip(), Recorder())
    chip = builder.build()

    def read_d0(i: mc683xx.Instruction) -> None:
        chip.read_register("D0")

    chip.add_code_hook(read_d0, AFTER_WIRING, AFTER_WIRING)
    # the chip is borrowed by its run
    with pytest.raises(RuntimeError):
        chip.run_for(2000)
    assert chip.read_register("PC") == AFTER_WIRING


def test_a_write_to_a_protected_page_is_a_bus_error() -> None:
    builder, _, _ = board(ram_round_trip(), Recorder())
    chip = builder.build()
    chip.protect(mc683xx.Space.SUPERVISOR, RAM_BASE, PAGE_BYTES, "rx")
    invalid: list[mc683xx.InvalidAccess] = []

    def refuse(a: mc683xx.InvalidAccess) -> bool:
        invalid.append(a)
        return True

    chip.add_invalid_hook(refuse)
    chip.run_for(2000)
    (access,) = invalid
    assert (access.address, access.kind, access.reason) == (
        RAM_WORD, mc683xx.BusCycleKind.WRITE, mc683xx.Invalid.PROTECTED,
    )
    assert chip.read_register("PC") == BUS_ERROR_HANDLER
    with pytest.raises(ValueError):
        chip.protect(mc683xx.Space.USER, RAM_BASE, 100, "r")
    with pytest.raises(ValueError):
        chip.protect(mc683xx.Space.USER, RAM_BASE, PAGE_BYTES, "rq")


def counting(
    *models: object, qspi: mc683xx.SpiPeripheral | None = None
) -> tuple[mc683xx.Mc68331, mc683xx.MemoryId, mc683xx.PeripheralId]:
    """A loop that counts D0 and stores it in RAM and to the peripheral, a
    `Register`, whose cycles the trace sees; `models` on no pin, `qspi`
    on the QSPI.  The chip, the RAM's id and the `Register`'s."""
    loop = [
        ADDQ_WORD_1_D0,
        MOVE_WORD_D0_TO_ABSOLUTE, RAM_WORD >> 16, RAM_WORD & 0xFFFF,
        MOVE_WORD_D0_TO_ABSOLUTE, PERIPHERAL_BASE >> 16, 0x0010,
    ]
    builder, ram, register = board(
        WIRING + loop + [short_branch(BRA_SHORT, len(loop) + 1)], Register()
    )
    for model in models:
        builder.unwired_peripheral(model)
    if qspi is not None:
        builder.set_qspi(qspi)
    chip = builder.build()
    chip.set_tracing(bus_cycles=True, exceptions=True)
    return chip, ram, register


def traced(
    chip: mc683xx.Mc68331, ram: mc683xx.MemoryId, budget: int
) -> tuple[list[tuple[int, int, bool, int]], dict[str, int], int, bytes]:
    chip.run_for(budget)
    cycles = [
        (e.now, e.address, e.write, e.value)
        for e in chip.take_events()
        if isinstance(e, mc683xx.Event.BusCycle)
    ]
    return cycles, chip.registers(), chip.now, chip.memory(ram)


def test_a_restored_chip_runs_the_same() -> None:
    chip, ram, _ = counting()
    chip.run_for(3000)
    chip.take_events()
    snapshot = chip.save()
    assert isinstance(snapshot, bytes)
    first = traced(chip, ram, 5000)
    assert len(first[0]) > 20
    chip.restore(snapshot)
    assert traced(chip, ram, 5000) == first
    # and into another chip built the same way
    other, other_ram, _ = counting()
    other.run_for(1234)
    other.take_events()
    other.restore(snapshot)
    assert traced(other, other_ram, 5000) == first


def test_a_snapshot_holds_the_peripherals() -> None:
    chip, _, register = counting()
    chip.run_for(3000)
    peripheral = chip.peripheral(register)
    assert isinstance(peripheral, Register)
    snapshot = chip.save()
    value = peripheral.value
    assert value > 0
    chip.run_for(3000)
    assert peripheral.value != value
    chip.restore(snapshot)
    assert peripheral.value == value


def test_a_peripheral_without_save_fails_the_save_naming_it() -> None:
    chip, _, _ = counting(Fixed(), Recorder())
    with pytest.raises(mc683xx.StateError, match="^peripheral 2: a Python peripheral cannot save its state$"):
        chip.save()
    saving, _, _ = counting(Fixed(), Fixed())
    with pytest.raises(mc683xx.StateError, match="^peripheral 2: "):
        chip.restore(saving.save())


class SaveOnly:
    """A model, on the bus or the QSPI, with `save` but no `restore`."""

    def transfer(self, transfer: mc683xx.QspiTransfer) -> int:
        return 0

    def save(self) -> bytes:
        return b""


class RestoreOnly:
    """A model, on the bus or the QSPI, with `restore` but no `save`."""

    def transfer(self, transfer: mc683xx.QspiTransfer) -> int:
        return 0

    def restore(self, snapshot: bytes) -> None:
        pass


def test_a_peripheral_with_save_or_restore_alone_cannot_save() -> None:
    for half in (SaveOnly(), RestoreOnly()):
        chip, _, _ = counting(Fixed(), half)
        chip.run_for(3000)
        before = chip.registers()
        with pytest.raises(
            mc683xx.StateError, match="^peripheral 2: a Python peripheral cannot save its state$"
        ):
            chip.save()
        saving, _, _ = counting(Fixed(), Fixed())
        with pytest.raises(mc683xx.StateError, match="^peripheral 2: "):
            chip.restore(saving.save())
        assert chip.registers() == before
    for half in (SaveOnly(), RestoreOnly()):
        chip, _, _ = counting(qspi=half)
        with pytest.raises(
            mc683xx.StateError, match="^the QSPI peripheral: a Python peripheral cannot save its state$"
        ):
            chip.save()
        saving, _, _ = counting(qspi=Tally())
        with pytest.raises(mc683xx.StateError, match="^the QSPI peripheral: "):
            chip.restore(saving.save())


def test_a_keyboard_interrupt_in_a_restore_is_raised_and_changes_nothing() -> None:
    class Interrupted(Fixed):
        def restore(self, snapshot: bytes) -> None:
            raise KeyboardInterrupt

    chip, _, _ = counting(Fixed(), Interrupted())
    chip.run_for(3000)
    snapshot = chip.save()
    chip.run_for(3000)
    before = chip.save()
    with pytest.raises(KeyboardInterrupt):
        chip.restore(snapshot)
    assert chip.save() == before


def test_an_exception_a_peripheral_save_raises_is_raised() -> None:
    class Raising(Fixed):
        def save(self) -> bytes:
            raise ZeroDivisionError

    chip, _, _ = counting(Raising())
    with pytest.raises(ZeroDivisionError):
        chip.save()


def test_a_restore_into_another_count_of_peripherals_is_refused_and_changes_nothing() -> None:
    chip, _, _ = counting()
    chip.run_for(3000)
    snapshot = chip.save()
    other, other_ram, _ = counting(Fixed())
    other.run_for(1234)
    before = other.save()
    with pytest.raises(mc683xx.StateError, match="peripherals"):
        other.restore(snapshot)
    assert other.save() == before


def test_a_peripheral_that_refuses_its_snapshot_leaves_the_chip_as_it_was() -> None:
    class Built:
        """A model that takes only a snapshot of its own build."""

        def __init__(self, build: bytes) -> None:
            self.build = build

        def save(self) -> bytes:
            return self.build

        def restore(self, snapshot: bytes) -> None:
            if snapshot != self.build:
                raise ValueError("another build's snapshot")

    model = Built(b"a")
    chip, _, register = counting(model)
    chip.run_for(3000)
    snapshot = chip.save()
    chip.run_for(3000)
    model.build = b"b"
    before = chip.save()
    peripheral = chip.peripheral(register)
    assert isinstance(peripheral, Register)
    value = peripheral.value
    with pytest.raises(ValueError, match="another build's snapshot"):
        chip.restore(snapshot)
    assert chip.save() == before
    assert peripheral.value == value


class Tally:
    """A QSPI peripheral that answers each transfer with a count of
    them, which it saves."""

    def __init__(self, count: int = 0) -> None:
        self.count = count

    def transfer(self, transfer: mc683xx.QspiTransfer) -> int:
        self.count += 1
        return self.count & 0xFF

    def save(self) -> bytes:
        return struct.pack(">H", self.count)

    def restore(self, snapshot: bytes) -> None:
        if len(snapshot) != 2:
            raise ValueError("not a Tally snapshot")
        (self.count,) = struct.unpack(">H", snapshot)


def test_a_snapshot_holds_the_qspi_peripheral() -> None:
    tally = Tally(3)
    chip, _, _ = counting(qspi=tally)
    chip.run_for(3000)
    snapshot = chip.save()
    tally.count = 9
    chip.run_for(3000)
    chip.restore(snapshot)
    assert tally.count == 3
    other_tally = Tally(5)
    other, _, _ = counting(qspi=other_tally)
    other.restore(snapshot)
    assert other_tally.count == 3
    assert other.save() == snapshot


def test_a_qspi_peripheral_without_save_fails_the_save_naming_it() -> None:
    chip, _, _ = counting(qspi=Peripheral(0))
    with pytest.raises(
        mc683xx.StateError, match="^the QSPI peripheral: a Python peripheral cannot save its state$"
    ):
        chip.save()
    saving, _, _ = counting(qspi=Tally())
    with pytest.raises(mc683xx.StateError, match="^the QSPI peripheral: "):
        chip.restore(saving.save())


def test_a_snapshot_with_another_qspi_attachment_is_refused() -> None:
    with_qspi, _, _ = counting(qspi=Tally())
    chip, _, _ = counting()
    before = chip.save()
    with pytest.raises(mc683xx.StateError, match="the QSPI peripheral"):
        chip.restore(with_qspi.save())
    assert chip.save() == before


def test_a_qspi_peripheral_that_refuses_its_snapshot_leaves_the_chip_as_it_was() -> None:
    class Refusing(Tally):
        """Takes back only its own snapshot."""

        def restore(self, snapshot: bytes) -> None:
            if snapshot != self.save():
                raise ValueError("refused")

    tally = Tally(4)
    saving, _, _ = counting(qspi=tally)
    saving.run_for(3000)
    snapshot = saving.save()
    refusing = Refusing(7)
    chip, _, register = counting(qspi=refusing)
    chip.run_for(1234)
    before = chip.save()
    peripheral = chip.peripheral(register)
    assert isinstance(peripheral, Register)
    value = peripheral.value
    with pytest.raises(ValueError, match="refused"):
        chip.restore(snapshot)
    assert chip.save() == before
    assert peripheral.value == value
    assert refusing.count == 7


def test_a_snapshot_of_another_format_is_refused() -> None:
    chip, _, _ = counting()
    snapshot = bytearray(chip.save())
    with pytest.raises(mc683xx.StateError):
        chip.restore(b"")
    snapshot[0] ^= 1
    with pytest.raises(ValueError):
        chip.restore(bytes(snapshot))


def mapped(
    peripheral: mc683xx.MappedPeripheral,
) -> tuple[mc683xx.Mc68331, mc683xx.MemoryId, mc683xx.PeripheralId]:
    """The board with RAM and the peripheral mapped by the host's own
    cycles, not the firmware's."""
    builder, ram, number = board([0x60FE], peripheral)
    chip = builder.build()
    for address, value in ((CSBAR0, csbar(RAM_BASE)), (CSOR0, CSOR_FAST), (CSBAR1, csbar(PERIPHERAL_BASE)), (CSOR1, CSOR_FAST)):
        chip.bus_write(address, 2, value)
    return chip, ram, number


def test_the_host_reaches_memory_and_peripherals_through_the_decode() -> None:
    peripheral = Recorder(0xBEEF)
    chip, ram, _ = mapped(peripheral)
    now = chip.now
    chip.bus_write(RAM_BASE, 4, 0x12345678)
    assert chip.memory(ram, 0, 4) == b"\x12\x34\x56\x78"
    assert chip.bus_read(RAM_BASE, 4) == 0x12345678
    assert chip.peek(RAM_BASE + 2, 2) == 0x5678
    assert chip.peek(RAM_BASE + 2, 2, mc683xx.FunctionCode.SUPERVISOR_PROGRAM) == 0x5678
    assert chip.peek(CSBAR1, 2) == csbar(PERIPHERAL_BASE)
    assert chip.bus_read(PERIPHERAL_BASE + 4, 2) == 0xBEEF
    chip.bus_write(PERIPHERAL_BASE + 1, 1, 0x42)
    with pytest.raises(mc683xx.UnpeekableError) as raised:
        chip.peek(PERIPHERAL_BASE, 2)
    assert raised.value.address == PERIPHERAL_BASE
    with pytest.raises(mc683xx.BusCycleError):
        chip.peek(PERIPHERAL_BASE, 2)
    assert peripheral.reads == [("CS1", PERIPHERAL_BASE + 4, 2)]
    assert peripheral.writes == [("CS1", PERIPHERAL_BASE + 1, 1, 0x42)]
    assert chip.now == now


class Window:
    """A peripheral of bytes a debugger peeks and pokes with no cycle."""

    def __init__(self) -> None:
        self.held = bytearray(8)
        self.cycles = 0

    def read(self, cycle: mc683xx.BusCycle) -> int:
        self.cycles += 1
        return 0

    def write(self, cycle: mc683xx.BusCycle, value: int) -> None:
        self.cycles += 1

    def peek(self, cycle: mc683xx.BusCycle, length: int) -> bytes | None:
        assert (cycle.size, cycle.select) == (1, "CS1")
        at = cycle.address % 8
        return bytes(self.held[at : at + length])

    def poke(self, cycle: mc683xx.BusCycle, data: bytes) -> bool:
        at = cycle.address % 8
        self.held[at : at + len(data)] = data
        return True


def test_a_peek_and_a_poke_reach_a_peripheral_with_no_cycle() -> None:
    window = Window()
    chip, _, _ = mapped(window)
    chip.poke(PERIPHERAL_BASE, 2, 0x1234)
    assert chip.peek(PERIPHERAL_BASE, 2) == 0x1234
    assert window.held[:2] == b"\x12\x34" and window.cycles == 0
    chip.poke_bytes(PERIPHERAL_BASE + 2, b"\x56\x78\x9a")
    assert chip.peek_bytes(PERIPHERAL_BASE, 5) == b"\x12\x34\x56\x78\x9a"
    chip.poke(RAM_BASE, 4, 0x55667788)
    assert chip.bus_read(RAM_BASE, 4) == 0x55667788
    assert chip.peek_bytes(RAM_BASE, 4) == b"\x55\x66\x77\x88"
    with pytest.raises(mc683xx.UnpeekableError):
        chip.poke(CSBAR1, 2, 0)
    declining, _, _ = mapped(Recorder(0xBEEF))
    with pytest.raises(mc683xx.UnpeekableError):
        declining.poke(PERIPHERAL_BASE, 1, 0)


def test_host_cycle_mistakes() -> None:
    chip, _, _ = mapped(Faulting())
    with pytest.raises(mc683xx.BusError, match="bus error at 0x"):
        chip.bus_read(PERIPHERAL_BASE, 2)
    assert issubclass(mc683xx.BusError, mc683xx.BusCycleError)
    for mistake in (
        lambda: chip.bus_read(RAM_BASE + 1, 2),
        lambda: chip.bus_read(RAM_BASE, 3),
        lambda: chip.bus_write(RAM_BASE, 1, 0x100),
    ):
        with pytest.raises(ValueError):
            mistake()
    with pytest.raises(TypeError):
        chip.peek(RAM_BASE, 2, 5)  # type: ignore[arg-type]


def test_a_peripheral_exception_in_a_peek_or_poke_is_raised_at_once() -> None:
    class Raising(Recorder):
        def peek(self, cycle: mc683xx.BusCycle, length: int) -> bytes | None:
            raise ZeroDivisionError

        def poke(self, cycle: mc683xx.BusCycle, data: bytes) -> bool:
            raise KeyError("no poke")

    chip, _, _ = mapped(Raising())
    with pytest.raises(ZeroDivisionError):
        chip.peek(PERIPHERAL_BASE, 2)
    with pytest.raises(ZeroDivisionError):
        chip.peek_bytes(PERIPHERAL_BASE, 4)
    with pytest.raises(KeyError):
        chip.poke(PERIPHERAL_BASE, 2, 0)
    with pytest.raises(KeyError):
        chip.poke_bytes(PERIPHERAL_BASE, b"\x00")
    # each raised already: no stop is left for the next run
    assert chip.run_for(100).stop == mc683xx.Stop.Budget()


def test_a_peripheral_exception_is_raised_by_the_host_cycle() -> None:
    chip, _, _ = mapped(Broken())
    with pytest.raises(ZeroDivisionError):
        chip.bus_read(PERIPHERAL_BASE, 2)
    assert chip.run_for(100).stop == mc683xx.Stop.Budget()


def test_runs_until_rising_targets_are_one_long_run() -> None:
    long, _, _ = mapped(Recorder())
    long.run_until(20_000)
    short, _, _ = mapped(Recorder())
    for target in range(0, 20_001, 7):
        short.run_until(target)
    short.run_until(20_000)
    assert (short.now, short.registers(), short.instructions) == (long.now, long.registers(), long.instructions)
    assert long.now >= 20_000
    assert long.run_until(0).cycles == 0


def test_enums_and_values_hash_as_they_compare() -> None:
    def values() -> list[object]:
        return [
            mc683xx.Stop.Budget(),
            mc683xx.Stop.Halted(mc683xx.Halt.DOUBLE_BUS_FAULT),
            mc683xx.Halt.DOUBLE_BUS_FAULT,
            mc683xx.ResetCause.WATCHDOG,
            mc683xx.Space.USER,
            mc683xx.BusCycleKind.READ,
            mc683xx.Invalid.PROTECTED,
            mc683xx.FaultCause.BUS_ERROR,
            mc683xx.ClockPolarity.IDLE_LOW,
            mc683xx.ClockPhase.CHANGE_LEADING,
            mc683xx.Ending.DETACHED,
            mc683xx.Frame.Data(0x41),
            mc683xx.Output.Level(True),
            mc683xx.Serial(mc683xx.Frame.Data(0x41), 9600, 10),
            mc683xx.Channel.A,
            mc683xx.Port.F,
            mc683xx.PortState(1, 2, 3, 4),
            mc683xx.Role.IACK,
            mc683xx.Lane.UPPER,
        ]

    for one, other in zip(values(), values()):
        assert one == other and hash(one) == hash(other)
    assert len(set(values())) == len(values())
    assert {mc683xx.Ending.DETACHED: 1}[mc683xx.Ending.DETACHED] == 1


def test_a_halted_chip_spends_a_long_run_as_time() -> None:
    # A boot peripheral that ends every cycle in a bus error faults the
    # reset vectors (CPU32RM 6.2.1): the chip halts at once, and a run
    # longer than one quantum spends all of it.
    builder = mc683xx.Builder()
    builder.peripheral(Faulting(), ["CSBOOT"])
    chip = builder.build()
    assert chip.halted is not None
    run = chip.run_for(1_000_000)
    assert run.stop == mc683xx.Stop.Halted(mc683xx.Halt.DOUBLE_BUS_FAULT)
    assert run.cycles == 1_000_000


# CSBAR2, CSOR2 and PEPAR (MC68331UM Table D-3, D.3.8); CS2's option
# externally terminated, as CSOR's DSACK field %1111 (SIMRM 7.10.3).
CSBAR2, CSOR2, PEPAR_REGISTER = SIM + 0x54, SIM + 0x56, SIM + 0x16
CSOR_EXTERNAL = 0x7BF0
DSACK_BASE = 0x600000


def test_a_peripheral_s_unassigned_dsack_is_an_event() -> None:
    builder = booting([])
    number = builder.peripheral(Recorder(0x1234), ["CS2"])
    builder.set_dsack(number, mc683xx.Dsack.BOTH)
    with pytest.raises(KeyError):
        builder.set_dsack(foreign_peripheral(), mc683xx.Dsack.DSACK0)
    chip = builder.build()
    chip.bus_write(CSBAR2, 2, DSACK_BASE >> 8)
    chip.bus_write(CSOR2, 2, CSOR_EXTERNAL)
    assert chip.bus_read(DSACK_BASE, 2) == 0x1234
    # PEPAR 0: PE0 and PE1 port E pins, so no DSACK ends the cycle
    # (SIMRM 9.1), and with no bus monitor nothing does
    chip.bus_write(PEPAR_REGISTER, 2, 0)
    chip.take_events()
    with pytest.raises(mc683xx.BusError):
        chip.bus_read(DSACK_BASE, 2)
    [event] = chip.take_events()
    assert isinstance(event, mc683xx.Event.Dsack)
    assert (event.now, event.fault) == (0, mc683xx.DsackFault.Unassigned("CS2"))


class Reset:
    """A QSPI peripheral that records its resets."""

    def __init__(self) -> None:
        self.resets: list[int] = []

    def transfer(self, transfer: mc683xx.QspiTransfer) -> int:
        return 0

    def reset(self, now: int) -> None:
        self.resets.append(now)


def test_the_qspi_reset_scope_limits_the_qspi_peripheral_s_resets() -> None:
    def resets(scope: list[mc683xx.ResetCause] | None) -> int:
        builder = booting([])
        peripheral = Reset()
        builder.set_qspi(peripheral)
        if scope is not None:
            builder.set_qspi_reset_scope(scope)
        chip = builder.build()
        chip.reset()
        return len(peripheral.resets)

    assert resets(None) == 2, "power-on and RESET"
    assert resets([mc683xx.ResetCause.EXTERNAL]) == 1
    assert resets([]) == 0


def test_a_reset_for_a_cause_sets_rsr_to_it() -> None:
    # RSR, $YFFA07 (MC68331UM D.3.4): one bit per cause
    rsr = 0xFFFA07
    for cause, bit in [
        (mc683xx.ResetCause.EXTERNAL, 0x80),
        (mc683xx.ResetCause.POWER_ON, 0x40),
        (mc683xx.ResetCause.WATCHDOG, 0x20),
        (mc683xx.ResetCause.SYSTEM, 0x02),
    ]:
        chip = booting([]).build()
        chip.run_for(1000)
        chip.take_events()
        chip.reset_for(cause)
        assert chip.peek(rsr, 1) == bit
        [event] = chip.take_events()
        assert isinstance(event, mc683xx.Event.Reset) and event.cause == cause


class Stopping(Alarm):
    """At `at`, asks the run through `request` (a stop or a sync)."""

    def __init__(self, at: int, request: mc683xx.StopRequest | mc683xx.SyncRequest) -> None:
        super().__init__(at)
        self.request = request

    def advance(self, now: int) -> None:
        super().advance(now)
        if now >= self.at:
            self.request.request()


def test_a_peripheral_s_stop_and_sync_requests_end_the_run() -> None:
    builder = booting([])
    builder.unwired_peripheral(Stopping(1000, builder.stop_request()))
    chip = builder.build()
    run = chip.run_for(10_000)
    assert run.stop == mc683xx.Stop.Requested()
    assert 1000 <= chip.now < 10_000

    builder = booting([])
    builder.unwired_peripheral(Stopping(1000, builder.sync_request()))
    chip = builder.build()
    run = chip.run_for(10_000)
    assert run.stop == mc683xx.Stop.Budget()
    assert 1000 <= run.cycles < 10_000


class Switch:
    """Diverts `memory` to `peripheral` while written nonzero: a flash's
    command logic."""

    def __init__(
        self, diversion: mc683xx.Diversion, memory: mc683xx.MemoryId, peripheral: mc683xx.PeripheralId
    ) -> None:
        self.diversion = diversion
        self.memory = memory
        self.peripheral = peripheral

    def read(self, cycle: mc683xx.BusCycle) -> int:
        return 0

    def write(self, cycle: mc683xx.BusCycle, value: int) -> None:
        if value:
            self.diversion.divert(self.memory, self.peripheral)
        else:
            self.diversion.release(self.memory)


# CS1 at $200000 and CS2 at $300000, fast (MC68331UM Table D-3).
DIVERTED_BASE, SWITCH_BASE = 0x200000, 0x300000


def test_a_peripheral_diverts_a_memory_to_another_and_back() -> None:
    program = (
        store_word(CSBAR1, csbar(DIVERTED_BASE))
        + store_word(CSOR1, CSOR_FAST)
        + store_word(CSBAR2, csbar(SWITCH_BASE))
        + store_word(CSOR2, CSOR_FAST)
        + load_word(DIVERTED_BASE, 0)
        + store_word(SWITCH_BASE, 1)
        + load_word(DIVERTED_BASE, 1)
        + store_word(SWITCH_BASE, 0)
        + load_word(DIVERTED_BASE, 2)
    )
    builder = booting(program)
    memory = builder.memory(bytes([0x11]) * 2048, ["CS1"], writable=False)
    switch = Switch(builder.diversion(), memory, builder.unwired_peripheral(Recorder(0xBEEF)))
    builder.peripheral(switch, ["CS2"])
    chip = builder.build()
    chip.run_for(2000)
    assert [chip.read_register(f"D{n}") & 0xFFFF for n in range(3)] == [0x1111, 0xBEEF, 0x1111]
    with pytest.raises(KeyError):
        switch.diversion.release(foreign_memory())


def test_a_host_with_no_board_takes_port_qs_changes() -> None:
    # PQSPAR clear (port QS is I/O out of reset), DDRQS bit 1 an
    # output, then PORTQS bit 1 low and high (QSMRM 3.5)
    chip, _, _ = mapped(Recorder())
    chip.bus_write(QSM + 0x17, 1, 0x02)
    chip.bus_write(QSM + 0x15, 1, 0x00)
    chip.bus_write(QSM + 0x15, 1, 0x02)
    changes = chip.take_port_changes()
    qs = mc683xx.Port.QS
    assert [levels & 0x02 for (_, port, driven, levels) in changes if port == qs and driven & 0x02][-2:] == [0, 2]
    assert chip.take_port_changes() == []


class Narrow(Recorder):
    """A Recorder whose DSACK is 8 bits at even words, 16 at odd ones."""

    def read(self, cycle: mc683xx.BusCycle) -> int:
        super().read(cycle)
        return self.value & (0xFF if cycle.size == 1 else 0xFFFF)

    def dsack_port(self, cycle: mc683xx.BusCycle) -> int | None:
        return 8 if cycle.address & 2 == 0 else 16


class Directions(Recorder):
    """A Recorder that notes each cycle's direction as its DSACK is asked."""

    def __init__(self) -> None:
        super().__init__()
        self.asked: list[bool] = []

    def wait_states(self, cycle: mc683xx.BusCycle) -> int | None:
        self.asked.append(cycle.write)
        return 0


def test_a_peripheral_sees_the_direction_before_its_dsack() -> None:
    window = 0x800000
    builder = mc683xx.Builder()
    builder.memory(rom([0x60FE]), ["CSBOOT"], writable=False)
    peripheral = Directions()
    builder.bus_peripheral(peripheral, windows=[(window, 0x100)], dsack=mc683xx.Dsack.DSACK1)
    chip = builder.build()
    chip.bus_read(window, 2)
    chip.bus_write(window, 2, 0xABCD)
    assert peripheral.asked == [False, True]


class Slow(Recorder):
    """A Recorder that waits more wait states than a byte holds."""

    def wait_states(self, cycle: mc683xx.BusCycle) -> int | None:
        return 300


def test_a_peripheral_waits_more_than_255_wait_states() -> None:
    window = 0x800000
    builder = mc683xx.Builder()
    builder.memory(rom([0x60FE]), ["CSBOOT"], writable=False)
    builder.bus_peripheral(Slow(0x1234), windows=[(window, 0x100)], dsack=mc683xx.Dsack.DSACK1)
    chip = builder.build()
    assert chip.bus_read(window, 2) == 0x1234


def test_a_bus_peripheral_decodes_its_own_window() -> None:
    window = 0x800000
    builder = mc683xx.Builder()
    builder.memory(rom([0x60FE]), ["CSBOOT"], writable=False)
    peripheral = Narrow(0x1234)
    number = builder.bus_peripheral(
        peripheral, windows=[(window, 0x100)], acknowledges=[4], dsack=mc683xx.Dsack.DSACK1
    )
    with pytest.raises(ValueError):
        builder.bus_peripheral(Recorder(), windows=[(0xFFFF00, 0x200)], dsack=mc683xx.Dsack.DSACK1)
    with pytest.raises(ValueError):
        builder.bus_peripheral(Recorder(), acknowledges=[0], dsack=mc683xx.Dsack.DSACK1)
    chip = builder.build()
    assert chip.peripheral(number) is peripheral
    chip.bus_read(window, 2)
    chip.bus_read(window + 2, 2)
    assert peripheral.reads == [
        (None, window, 1),
        (None, window + 1, 1),
        (None, window + 2, 2),
    ], "no select; DSACK0 splits the even word"


def test_a_fault_stop_ends_the_chip_s_run_with_the_instruction_undone() -> None:
    # MOVE.W $401,D0: an odd address (CPU32RM 6.2.3)
    chip = booting(load_word(START + 1, 0)).build()
    assert not chip.stops_on_fault
    chip.set_stop_on_fault(True)
    assert chip.stops_on_fault
    run = chip.run_for(1000)
    assert run.stop == mc683xx.Stop.Fault()
    fault = chip.fault_stop
    assert (fault.kind, fault.cause) == (mc683xx.BusCycleKind.READ, mc683xx.FaultCause.ADDRESS_ERROR)
    assert (fault.address, fault.pc) == (START + 1, START)
    assert chip.registers()["PC"] == START
    chip.set_stop_on_fault(False)
    assert chip.run_for(1000).stop != mc683xx.Stop.Fault()
    assert chip.fault_stop is None


def test_a_chip_s_run_ends_at_a_self_loop_with_the_setting() -> None:
    chip = booting([NOP, short_branch(BRA_SHORT, 1)]).build()
    assert not chip.stops_at_self_loop
    chip.set_stop_at_self_loop(True)
    assert chip.stops_at_self_loop
    run = chip.run_for(100_000)
    assert run.stop == mc683xx.Stop.SelfLoop()
    assert repr(run.stop) == "Stop.SelfLoop()" and str(run.stop) == "self-loop"
    assert run.cycles < 100_000
    chip.set_stop_at_self_loop(False)
    assert chip.run_for(1000).stop == mc683xx.Stop.Budget()


def test_port_changes_written_in_one_instruction_come_in_port_order() -> None:
    # MOVEM.W D0-D5,-(A0) from the SIM's port block writes its registers
    # downward in one instruction: port F's before port E's, all stamped
    # with the instruction's start, so the SIM records F first
    image = bytearray(2048)
    struct.pack_into(">II", image, 0, 0x800, 0x400)
    struct.pack_into(">HHH", image, 0x400, 0x48A0, 0xFC00, 0x4E71)
    builder = mc683xx.Builder()
    builder.memory(bytes(image), ["CSBOOT"])
    chip = builder.build()
    chip.take_port_changes()
    chip.write_register("A0", 0xFFFA20)
    for i in range(6):
        chip.write_register(f"D{i}", 0xFF if i in (0, 4) else 0)
    chip.run_for(1)
    order = [mc683xx.Port.C, mc683xx.Port.E, mc683xx.Port.F, mc683xx.Port.GP, mc683xx.Port.QS]
    keys = [(change[0], order.index(change[1])) for change in chip.take_port_changes()]
    assert len({port for _, port in keys}) > 1
    assert keys == sorted(keys)


def test_a_chip_hook_result_not_a_bool_or_none_raises_type_error() -> None:
    builder, _, _ = board(ram_round_trip(), Recorder())
    chip = builder.build()
    chip.add_code_hook(lambda instruction: 1)  # type: ignore[arg-type,return-value]
    with pytest.raises(TypeError, match="True, False or None"):
        chip.run_for(4000)
