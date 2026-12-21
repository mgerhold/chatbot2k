# Script benchmark (issue #328)

Measures how well the scripting engine copes with many scripts at the same time. It runs K scripts concurrently
(each runs 10 times, 50 ms apart) through `run_script()`, like chat commands and reward scripts do, and measures how
late a 16 ms ticker on the event loop wakes up ("event loop lag"). While a script blocks the event loop, nothing else
of the bot runs: no chat, no TTS, no overlay updates. The target is a **p99 below 20 ms with 200 concurrent scripts**.

## Run

```bash
uv run python tools/script-bench/bench.py                    # scenario 'eased', K = 10, 50, 200
uv run python tools/script-bench/bench.py --scenario heavy --runs 2
uv run python tools/script-bench/bench.py --k 200 --max-running 2 --yield-interval 50   # try other values
```

`--help` lists all options. Scenarios:

- `eased`: 100 eased positions in a list comprehension (e.g. for an animation), about 2.6 ms per run.
- `heavy`: builds 1,000 numbers, sorts them with a comparison and folds them, about 50 ms per run.

The columns: the wall time of the whole load, the lag of the ticker (p50, p99, max), how many ticks were measured
and how many came more than 20 ms late. A blocked event loop shows up as few ticks with a large lag.

## Compare with another version

The benchmark works with older versions of the engine, too (without `--max-running` and `--yield-interval`). Export
the other version's sources and put them first on the Python path:

```bash
mkdir -p /tmp/main-src && git archive origin/main src/chatbot2k | tar -x -C /tmp/main-src
PYTHONPATH=/tmp/main-src/src uv run python tools/script-bench/bench.py
```

## Results

Measured on 2026-12-20 on a developer machine (WSL2, Python 3.13), before (`main` at b1367e1) and after #328 with
its defaults: yield every 20 steps, at most 3 scripts running at the same time.

`eased`:

| K | before: p99 | before: max | after: p99 | after: max |
|---|---|---|---|---|
| 10 | 14.1 ms | 14.1 ms | 4.0 ms | 4.0 ms |
| 50 | 144.4 ms | 144.4 ms | 4.4 ms | 4.4 ms |
| 200 | 565.3 ms | 565.3 ms | 4.5 ms | 4.9 ms |

`heavy` (`--runs 2`):

| K | before: p99 | before: max | after: p99 | after: max |
|---|---|---|---|---|
| 10 | 474.9 ms | 474.9 ms | 9.6 ms | 9.6 ms |
| 50 | 2,588.8 ms | 2,588.8 ms | 1.6 ms | 11.0 ms |
| 200 | 10,780.2 ms | 10,780.2 ms | 1.4 ms | 29.6 ms |

The wall times stay the same (the work is the same; only one script computes at any moment) and a single run isn't
measurably slower. The few remaining late ticks (up to about 30 ms with `heavy`) are pauses of Python's garbage
collector: they disappear with `gc.disable()`.

How the values were chosen (`eased`, K = 200, p99): the lag grows with the number of running scripts times the steps
between yields. With 4 or more running scripts, garbage collector pauses push single ticks above 20 ms; with 2 or 3 and
20 to 50 steps, p99 stays between 3 and 8 ms. Yielding every 20 steps costs no measurable time.

| running at once | every 20 steps | every 50 steps | every 200 steps |
|---|---|---|---|
| 1 | 1.7 ms | 3.0 ms | 7.1 ms |
| 2 | 3.0 ms | 5.2 ms | 10.4 ms |
| 3 | 4.7 ms | 8.1 ms | |
| 4 | 26.2 ms | 22.3 ms | 49.1 ms |
| 8 | 21.2 ms | 29.1 ms | 53.8 ms |

The default step budget of 200,000 steps: `eased` takes 202 steps (about 14 µs per step), `heavy` 11,392 (about
5 µs per step). 200,000 steps are thus roughly 1 to 3 seconds of computation, far more than any of these scripts
need, and well below the default time limit of 30 s. A run that uses its whole budget keeps one of the 3 slots busy
for that long; the other runs keep going in the other slots.
