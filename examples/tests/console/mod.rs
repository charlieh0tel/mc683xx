//! A console's text checked against its golden, in `tests/golden/`:
//! CR LF line ends as LF.  `UPDATE_GOLDEN=1 cargo test` rewrites the
//! golden instead (the convention of the snapshot goldens,
//! `snapshot-golden`).

use std::env;
use std::fs;
use std::path::Path;

/// The variable that asks a run to write the goldens.
const UPDATE: &str = "UPDATE_GOLDEN";

/// Checks `text`, a console's bytes, against golden `name`
/// (`tests/golden/<name>.golden`): every LF follows a CR, and the text,
/// its CR LF as LF, is the golden's.
pub(crate) fn check(name: &str, text: Vec<u8>) {
    let text = String::from_utf8(text).expect("ASCII");
    assert_eq!(
        text.matches('\n').count(),
        text.matches("\r\n").count(),
        "{name}: a line ends without a CR"
    );
    let text = text.replace("\r\n", "\n");
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/golden")
        .join(format!("{name}.golden"));
    if env::var_os(UPDATE).is_some() {
        fs::write(&path, &text).expect("writes the golden");
        return;
    }
    let golden = fs::read_to_string(&path)
        .unwrap_or_else(|_| panic!("no golden {}: run {UPDATE}=1 cargo test", path.display()));
    assert!(
        text == golden,
        "{name}'s console differs from {}; if the change is meant, \
         regenerate it with {UPDATE}=1 cargo test\n--- found ---\n{text}",
        path.display()
    );
}
