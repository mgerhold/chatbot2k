# Script benchmark (issues #328 and #517)

Measures how well the scripting engines cope with many scripts at the same time. It runs K scripts concurrently
(each runs 10 times, 50 ms apart) through the shared run supervision (`supervise_run()`, with the concurrency cap),
like chat commands and reward scripts do, and measures how late a 16 ms ticker on the event loop wakes up ("event loop
lag"). While a script blocks the event loop, nothing else of the bot runs: no chat, no TTS, no overlay updates. The
target is a **p99 below 20 ms with 200 concurrent scripts**.

Every scenario exists twice: in the current language (engine `old`, `chatbot2k.scripting_engine`) and in the new
language of #491 (engine `v3`, the closure compiler in `chatbot2k.scripting`). Both versions compute the same output
(a unit test checks this). The new engine runs with its real built-ins (#518) and a small host that collects the
output of `log`.

## Run

```bash
uv run python tools/script-bench/bench.py                          # scenario 'eased', both engines, K = 10, 50, 200
uv run python tools/script-bench/bench.py --scenario all --k       # all scenarios, only the time of a single run
uv run python tools/script-bench/bench.py --scenario heavy --engine v3 --runs 2
uv run python tools/script-bench/bench.py --k 200 --max-running 2 --yield-interval 50   # try other values
```

`--help` lists all options. `--yield-interval` sets the steps between yields of the engine that is measured (the old
engine's `ExecutionBudget.yield_interval`, the new engine's `Run(yield_interval=…)`). Scenarios:

- `eased`: 100 eased positions in a list comprehension (`map` in the new language), e.g. for an animation.
- `heavy`: builds 1,000 numbers, sorts them with a comparison and folds them.
- `loop`: a loop of 1,000 iterations with arithmetic and a branch (`WHILE` in the old language, `for` in the new one).
- `strings`: builds a text of 300 parts in a loop.

The output gives the median time of one run per engine and the ratio, then a table per engine: the wall time of the
whole load, the lag of the ticker (p50, p99, max), how many ticks were measured and how many came more than 20 ms
late. A blocked event loop shows up as few ticks with a large lag.

## Compare with another version

The old engine's scenarios work with older versions of the engine, too (without `--max-running` and
`--yield-interval`). Export the other version's sources, put them first on the Python path and measure only the old
engine:

```bash
mkdir -p /tmp/main-src && git archive origin/main src/chatbot2k | tar -x -C /tmp/main-src
PYTHONPATH=/tmp/main-src/src uv run python tools/script-bench/bench.py --engine old
```

## Results: the new language (#517)

Measured on 2026-12-27 on a developer machine (WSL2, Python 3.13) with the defaults: the old engine yields every 20
steps, the new one every 200 steps, at most 3 scripts compute at the same time. The ratios are what to compare across
machines; the absolute times are this machine's.

A single run (median of 50):

| scenario | old | v3 | v3 is … as fast |
|---|---|---|---|
| `eased` | 2.55 ms | 0.108 ms | 23x |
| `heavy` | 54.4 ms | 6.41 ms | 8.5x |
| `loop` | 31.1 ms | 0.773 ms | 40x |
| `strings` | 11.7 ms | 0.205 ms | 57x |

The goal of the spec (§7.2) is met: at least the throughput of the old engine on every scenario, and a clear gain on
loops and string building. `heavy` gains least: most of its time is spent in `sort_by`, whose comparisons call a lambda
(about 0.5 µs per call) through Python's `sorted()`.

Under load, the lag of the ticker with K = 200 (2,000 runs):

| scenario | old: wall | old: p99 | old: max | v3: wall | v3: p99 | v3: max |
|---|---|---|---|---|---|---|
| `eased` | 5.83 s | 7.0 ms | 71.0 ms | 0.56 s | 2.1 ms | 2.1 ms |
| `heavy` | 114.7 s | 2.5 ms | 84.7 ms | 11.8 s | 28.8 ms | 29.1 ms |
| `loop` | 51.5 s | 1.9 ms | 4.0 ms | 1.77 s | 0.9 ms | 1.0 ms |
| `strings` | 19.1 s | 4.1 ms | 5.1 ms | 0.65 s | 1.5 ms | 1.5 ms |

With K = 10 and 50 the picture is the same (`heavy`: p99 19.0 ms and 28.4 ms; all others below 2.1 ms).

`heavy` missed the target in this first measurement, with stand-ins for the built-ins: its `main` has no loop, so it
was synchronous code without a yield point, and one run computed for about 6 ms in one piece (inside `sort_by`).
With the real built-ins of #518, a call of a higher-order built-in outside a lambda is a yield point (decided
2026-12-27, #491) and the built-in pauses every 100 elements or comparisons. Measured again on 2026-12-27 (K = 200):
`heavy` takes 4.9 ms per run (10.9x as fast as the old engine), with a p99 lag of **2.9 ms** (max 17.9 ms) instead of
28.8 ms; with K = 10 and 50 the p99 is 1.3 ms and 3.0 ms.

### The yield interval

The new engine takes about 0.25 µs per step (`loop`: 0.75 ms for about 3,000 steps), the old one about 10 µs. A yield
costs about 2 µs. A single run of `loop` (median of 100) with different intervals:

| steps between yields | 10 | 20 | 50 | 100 | 200 | 500 | 1,000 | never |
|---|---|---|---|---|---|---|---|---|
| `loop` | 1.19 ms | 1.03 ms | 0.97 ms | 0.85 ms | 0.80 ms | 0.78 ms | 0.76 ms | 0.75 ms |

The old engine's 20 steps would cost the new one about 35 % of its time in loops; 200 steps cost about 7 % and block
the event loop for about 50 µs per slice. Under load (`loop`, K = 200), the interval trades wall time against lag:

| steps between yields | wall | lag p50 | lag p99 |
|---|---|---|---|
| 20 | 2.64 s | 0.2 ms | 1.6 ms |
| 200 | 2.27 s | 0.6 ms | 1.1 ms |
| 1,000 | 1.74 s | 1.6 ms | 2.8 ms |

All three stay far below the target (single late ticks of `strings` and `heavy` appear with every interval: they are
pauses of the garbage collector and the synchronous `sort_by`, see above). The new engine's default is **200 steps**
(`chatbot2k.scripting.runtime.run.YIELD_INTERVAL_STEPS`): the lag stays around 1 ms and yielding costs little.

**Higher-order built-ins (#518)** cost about 0.4 to 1 µs per element with a small lambda (`map`, `fold`: 0.4 to 0.5
µs; the `eased` lambda with a `let` and 6 operations: 1 µs), about as much as 2 to 4 steps. Yielding every **100
elements** gives slices of about 50 to 100 µs, like the 200 steps of the yield interval. Simplest: let them check the
run's step counter after each element (`run.left <= run.yield_at`, then `await run.pause()`), since each element
already counts at least 2 steps (the element and the lambda call); then the yield interval covers both.

### A yield before each run

The first measurement showed `heavy` at a p99 of 1.3 s with K = 200: a synchronous run holds its slot of the
concurrency cap only while it computes, without ever giving the event loop a turn, so all runs that became ready at the
same moment ran back to back (200 runs × 6 ms). Now every run of compiled code yields once after it got its slot
(`CompiledScript.run`), so further runs queue for the slots and at most 3 runs compute per turn of the event loop.

## Results: the old engine under load (#328)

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
