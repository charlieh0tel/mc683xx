# RTEMS images

Three prebuilt RTEMS 6.3 programs for the `m68k/gen68331` BSP, run on
`boards/rtems.toml`.  They are not under this project's license:
`NOTICE` has their licenses (with `GPL-2.0.txt`), and both go wherever
the images go.

| Path | What |
| --- | --- |
| `../../boards/rtems.toml` | The board: 512 Kbyte ROM, 512 Kbyte RAM, the SCI on a console |
| `../../boards/rtems-hello.bin` | RTEMS's `hello` sample: boot and polled console output |
| `../../boards/rtems-ticker.bin` | RTEMS's `ticker` sample: three tasks woken by the PIT's clock tick |
| `../../boards/rtems-rx.bin` | An SCI test: interrupt-driven input and output through termios |
| `rx-input.txt` | What to type at `rtems-rx.bin` |
| `../../tests/golden/rtems-*.golden` | Each program's console, CR LF line ends as LF |
| `NOTICE`, `GPL-2.0.txt` | The licenses of what the images hold |

`tests/rtems.rs` runs each image and compares its console with its
golden.

## Running

From the repository's root:

```text
cargo run --release -p mc683xx-run -- examples/boards/rtems.toml \
    --bind console=stdout
cargo run --release -p mc683xx-run -- examples/boards/rtems.toml \
    --firmware examples/boards/rtems-ticker.bin --bind console=stdout
cargo run --release -p mc683xx-run -- examples/boards/rtems.toml \
    --firmware examples/boards/rtems-rx.bin --bind console=stdio \
    --input-after 1 <examples/firmware/rtems/rx-input.txt
```

Each shuts down by halting the CPU (a double bus fault), so the exit
status is 3 and standard error ends with `reason=halted`:

| Image | Board time | Cycles | Instructions |
| --- | --- | --- | --- |
| hello | 0.650 s | 10901740 | 1013185 |
| ticker | 36.047 s | 604774781 | 3669129 |
| rx | 1.357 s | 22758885 | 1079092 |

Each takes 0.2 s or less in a release build.

- rx has to be ready before its input arrives: `--input-after 1` waits
  past its `ready`, which comes within the first 0.5 s.
- With `console=stdio`, the runner reads piped input to its end before
  the run goes on; give it `</dev/null` if there is none.
- The console holds RTEMS's commit and the tools' versions, so another
  build of RTEMS needs new goldens.

## How the images were built

- RTEMS: <https://github.com/charlieh0tel/rtems>, branch `mc683xx`,
  commit 33d244fb4153c5a0250ecbfc0605e4ddc073e035: tag 6.3
  (de23ff5960decc2db58e75188a0ca28f4c6864d8) and the BSP's commits.
  Its version string reads 6.0.0.
- Toolchain: RTEMS Source Builder tag 6.3, commit
  10b4e2fa2358c884a086840e5a14f8ffafbb29d2, build set `6/rtems-m68k`:
  GCC 13.3.0, newlib 1b3dcfd, binutils 2.43.
- RTEMS with `-Os`, rx with `-O2`.
- Each image is the program's `m68k-rtems6-objcopy -O binary`, with
  nothing stripped.  It starts with the vector table.

The build scripts, the BSP notes and rx's source (`harness/rx/rx.c`)
are in <https://github.com/charlieh0tel/rtems-gen68331>; its
`example/README.md` has the steps to rebuild the images.

SHA-256:

```text
a44b7e200fb993a7c8ae759dcc81399e68f561dddd8f5c096e2eca405cc2f869  rtems-hello.bin
076c778e5cf052748294dd4d7e5999b98b2dcefc6a41bf0aa59982a5ec756785  rtems-ticker.bin
1d7f917b8ed0fab2a8657a480b97e0a1590fdbcc7f5f381f5ad012708cbac6b6  rtems-rx.bin
```
