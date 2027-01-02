# Optional pHash grouper

This source-only PyO3 extension is separate from the default Python package.
Build it with stable Rust and Python 3.12 or later in a development environment
with pyimgtag and its test dependencies installed. From the repository root run

```sh
cargo test --locked --manifest-path native/Cargo.toml
python -m pip install ./native
python -c 'from pyimgtag_phash import group64_v1'
PYIMGTAG_RUST_DEDUP=1 python -m pytest -n 0 -q tests/test_dedup_groups.py tests/test_dedup.py tests/test_commands_dedup.py tests/test_commands_run.py
```

Python normalizes hashes, collapses exact repeats and selects the band plan.
For one batch of 512 to 1,048,576 distinct 16-digit hex hashes, thresholds
2 through 31 and 3 to 8 bands are eligible. Threshold 2 needs at least 2,048
hashes to amortize the larger table. All other cases use Python. The versioned
entry point returns a root index for each distinct hash. An unavailable import
falls back to Python. Errors during grouping propagate before plan replacement.

The native pass copies integers to an owned vector and releases the GIL.
It indexes one band at a time with at most 16 MiB of bucket heads, plus
16 bytes per hash for values, parent indices and links, and a small list of
XOR masks. Python input and result objects use additional memory. Dense
buckets can still require quadratic work. No paths or image data cross the
native boundary.

To compare timings, repeat the same cached scan with the environment variable
unset and set to 1. Use a disposable test database because scans rebuild the
unresolved plan. Compare ordered group members and kinds as well as elapsed
time. The default install and the Python fallback do not need Rust.
