//! The RTEMS board (`boards/rtems.toml`) and its three prebuilt images
//! (`firmware/rtems/`), each run from power-on to the halt it shuts
//! down by and its console compared with
//! `tests/golden/rtems-<image>.golden`, CR LF line ends as LF.  Input
//! goes in as `mc683xx-run --bind console=stdio --input-after 1` feeds
//! it: from 1 s of board time on, a byte a 1 ms turn.  Only the text
//! is pinned, not the cycles or instructions.  The goldens come with
//! the images; `UPDATE_GOLDEN=1 cargo test` rewrites them (`console`),
//! for a change to the emulator that is meant to change what the
//! images print.

mod console;

use std::fs;
use std::path::Path;

use mc683xx_board::Board;
use mc683xx_board::Environment;
use mc683xx_board::Options;
use mc683xx_board::signal::Serial;
use mc683xx_board::signal::Signal;
use mc683xx_board::time::Span;
use mc683xx_board::time::Time;
use mc683xx_cpu32::Halt;
use mc683xx_cpu32::Stop;
use mc683xx_mc68331::Mc68331;
use mc683xx_modules::qsm::sci::Frame;

/// The console's run-time endpoint.
const CONSOLE: &str = "console";
/// Board time between turns, a byte of input a turn: `mc683xx-run`'s
/// default `--turn`, 1 ms.
const TURN: Span = Span::from_millis(1);
/// Board time before input goes in, past rx's `ready` (within its
/// first 0.5 s): 1 s.
const INPUT_AFTER: Time = Time::from_secs(1);
/// Board time by which every image has halted: ticker, the longest,
/// halts at about 36.05 s.
const END: Time = Time::from_secs(40);

/// The console's text from power-on to the halt, running `image` (in
/// `boards/`) with `input` typed.
fn run(image: &str, input: &[u8]) -> Vec<u8> {
    let directory = Path::new(env!("CARGO_MANIFEST_DIR"));
    let registry = mc683xx_peripherals::registry();
    let mut options = Options::default();
    options.firmware = Some(directory.join("boards").join(image));
    let mut board = Board::<Mc68331>::read(
        &directory.join("boards/rtems.toml"),
        &options,
        &registry,
        &Environment::default(),
    )
    .unwrap();
    let mut typed = input.iter();
    let mut text = Vec::new();
    let stop = loop {
        assert!(board.now() < END, "{image} did not halt by {END}");
        if board.now() >= INPUT_AFTER
            && let Some(&byte) = typed.next()
        {
            let frame = Serial::untimed(Frame::Data(byte.into()));
            board.send(CONSOLE, Signal::Serial(frame)).unwrap();
        }
        let run = board.run_until(board.now() + TURN).unwrap();
        for (_, signal) in board.take_received(CONSOLE).unwrap() {
            if let Signal::Serial(serial) = signal
                && let Some(data) = serial.frame.data()
            {
                text.push(u8::try_from(data).expect("8-bit frames"));
            }
        }
        if run.stop != Stop::Budget {
            break run.stop;
        }
    };
    assert_eq!(stop, Stop::Halted(Halt::DoubleBusFault), "{image}");
    assert_eq!(typed.len(), 0, "{image}: the input was not all typed");
    text
}

/// Checks `image`'s console, with `input` typed, against its golden.
fn check(image: &str, input: &[u8]) {
    let name = image.strip_suffix(".bin").expect("a .bin image");
    console::check(name, run(image, input));
}

#[test]
fn rtems_hello_prints_its_golden_and_halts() {
    check("rtems-hello.bin", b"");
}

#[test]
fn rtems_ticker_prints_its_golden_and_halts() {
    check("rtems-ticker.bin", b"");
}

#[test]
fn rtems_rx_echoes_its_input_as_its_golden_and_halts() {
    let input = fs::read(Path::new(env!("CARGO_MANIFEST_DIR")).join("firmware/rtems/rx-input.txt"))
        .expect("rx's input");
    check("rtems-rx.bin", &input);
}
