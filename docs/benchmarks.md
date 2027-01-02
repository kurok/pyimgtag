# Benchmarks

`python -m benchmarks` times duplicate grouping, image hashing, search, face matching and events on large made-up libraries. It also checks that every implementation gives the same result. It is for people who change this code, and it is not part of the installed package.

Run it from a checkout with the development install (`pip install -e ".[dev]"`). It uses fixed random seeds, temporary databases and an empty home folder. It needs no model and no network, and it does not open your photos or your database.

```bash
python -m benchmarks --quick            # small inputs, about 15 seconds
python -m benchmarks                    # all sizes, a few minutes
python -m benchmarks --list             # the case IDs
python -m benchmarks group/ search/     # only cases whose ID contains one of these
python -m benchmarks --backend indexed  # only one implementation
```

Exit code 1 means a wrong result: a case did not give what it must, or two implementations disagree. Exit code 2 is a wrong option. Slow is never an error.

## Compare two versions

Run both on the same machine, with nothing else busy. `PYTHONPATH` picks the source that is measured:

```bash
PYTHONPATH=/path/to/old/src python -m benchmarks --json before.json
python -m benchmarks --json after.json --compare before.json
```

A case is called faster or slower only when its median moved by at least 20 % and the samples of the two runs do not overlap. Short cases can still differ by chance, so run a surprising one again. Look at the small inputs too: a method that wins with 100,000 photos can lose with 16. The **Result** column says whether both versions returned the same data.

The report names the commit, the machine, the load when the run started and the versions of the packages. If one of those differs between the runs, the comparison says so, except for the load: check that one yourself.

## What the numbers mean

- Each case runs in a new process.
- **First call** includes what is loaded on first use, such as SciPy for hashing. The disk cache is not emptied, so it is not a cold disk.
- **Median** and **Min to max** are over the warm samples after it, five by default. Times are milliseconds for one call. Short calls are repeated within a sample.
- **Peak memory** is for the whole process up to the end of the first call, in MB. **Before the call** is the peak that loading the code and making the input had reached. If both are equal, the call needed no more than that. The `scan/cached-` and `scan/write-plan-` cases do the same work once while they prepare, so for them only **Peak memory** says something. Windows has no number here.

| Cases | What is timed |
|---|---|
| `group/` | The grouping function alone. `pairs` compares all pairs, so it only gets small inputs |
| `hash/` | Reading and hashing 3-megapixel JPEG files |
| `run-dedup/` | The duplicate step of `run --dedup`: hashing and grouping |
| `scan/` | A `dedup scan` with all hashes stored, and its database read and write alone |
| `faces/` | `faces match-references` after the references are read |
| `search/` | Ranking stored vectors, for all photos or a filtered part |
| `events/` | `events detect` storing the same events again |

## Try it with your own photos

```bash
python -m benchmarks --photos ~/Pictures/some-folder --limit 1000
```

This hashes and groups the photos of a folder. It only reads them. The report has totals and times, and no file name, path or hash. Without `--limit` it uses at most 1,000 photos.

## Add an implementation

Add it to `GROUPERS` in `benchmarks/cases.py`. It is then measured next to the others in the `group/` cases and with `--photos`, and `tests/test_benchmarks.py` compares it with checking all pairs. Those tests run in the normal CI and never check a time.

The other cases, marked `[current]`, call the command code as it is. To see what a new implementation does for a whole command, use it in the code and [compare two versions](#compare-two-versions).
