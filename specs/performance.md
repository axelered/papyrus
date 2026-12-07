# Performance

Where request latency goes, how it is measured, and the decisions that keep cold costs off the request path.
Covers the pool services of `specs/architecture.md` (render, markdown, convert), detection and the browser of
`specs/browser.md`. The measurements: `scripts/bench.md`.

## Goals

- Every latency claim comes from a measurement in the Linux image, never from reading code.
- Cold costs (process start, imports, lazy libraries, browser launch) stay off the request path where cheap to do.
- Hot costs are the floor: the work itself, measured per operation.

## Measuring

| Tool | Measures | How |
|---|---|---|
| `PAPYRUS_TIMING=true` | Per request stages, end to end | `Server-Timing` header and one log line per request (`server/utils/timing.py`), on in `docker/dev` |
| `scripts/bench.py` | Cold and hot latency per service operation | `docker exec papyrus-dev python -m scripts.bench`, prints the markdown table of `scripts/bench.md` |

- Wrap new service steps and route stages in `stage('<name>')`; names are HTTP tokens, `browser.*` for the browser.
- Bench method: a fresh service with one worker per operation, `cold` is its first call, `hot` the median of the
  next 3 on the same worker. The forkserver is started before measuring, it boots once per server process.
- Bench samples are tiny (`test/fixtures/samples`): the numbers isolate fixed costs, not document size.
- The bench keeps server imports inside functions: spawn and forkserver import `__main__` into every worker.
- Compare before and after by mounting a `git worktree` of the old revision as `/app/server` in `papyrus:dev`.

## Decisions

- Workers import without the app: pool workers import their task's module, and importing the `server` package
  built the app and FastAPI, about 1.5s per cold worker. The ASGI entrypoint is `server/main.py`
  (`server.main:app`), `server/__init__.py` stays empty, and `server.utils.problem` imports FastAPI inside the
  functions that need it.
- Services warm at startup (Warm services): worker imports, LibreOffice init, the Magika model and the Chromium
  launch move to boot, so boot memory and failures match steady state and first requests skip the cold cost.
- Services keep their pool by composition (no `PoolService`): the pool's generic `run` stays private and the
  browser has no pool.
- Initializers are top-level module functions (pickled into workers, never bound methods) that call the same lazy
  setup the task functions use, so lazy and warm paths share code. pebble reruns them for every replaced worker
  (`max_tasks` recycle, timeout kill), off the request path.
- The pebble initializer never raises: in pebble 5.2.3 a raising initializer fails pending tasks with
  `BrokenProcessPool` and leaves the pool dead for good. The pool's wrapper logs the error and stores the first
  `<type>: <message>` in shared memory, and `start()` raises `PoolFailed('<name> worker initialization failed
  (<error>)')`, so the cause reaches the parent log.
- Readiness comes from a shared semaphore released by each initializer, not probe tasks: pebble spawns every
  worker on the first `schedule`, and no-op probes until every pid answers need hundreds of rounds and count
  against `max_tasks`.
- `utils/` never imports `server.errors`: the pool raises its own `PoolTimeout` and `PoolFailed` and lets
  `ProblemError` through; `pool_errors()` in `services/base.py`, used once around each service's `run`, maps them
  to `504 processing_timeout` and `500 processing_failed`.

## Warm services

- Config: `workers.warmup: bool = true`. `false` keeps everything lazy, for local development and `--reload`.
  todo: per-service warmup with the per-service sizing in YAML.
- `ProcessPool.start()` returns once every worker has run its initializer. `run()` still starts an unstarted pool
  lazily, and the initializer then runs in lazy workers too. A recycled worker whose initializer fails stays up
  and its tasks retry the lazy setup, so failures after boot surface per request.
- `Service.__aenter__` does not warm: the registry owns the switch and warms services concurrently.

| Service | Warm-up |
|---|---|
| markdown | pool workers import markitdown and chonkie and build the converter |
| convert | pool workers start LibreOffice (about 330 MB per worker at boot) |
| render | pool workers import pypdfium2 and Pillow |
| detect | loads `Magika()` in a thread |
| browser | launches Chromium; costs one context of the `recycle_after` budget |

- Lifespan (`factory.py`): one `AsyncExitStack` closes the HTTP fetcher and the services in reverse order,
  exception safe. `ConvertService.aclose()` also removes the profiles root.
- `Services.warm()` runs every `warm()` concurrently (the first failure cancels the others) under one 120s timeout,
  and logs on `papyrus.startup`: `warming <names>`, `<name> warm in <s>s` per service, `services warm in <s>s`. Off
  logs `warmup off, services start on first use`.
- Failure: any `warm()` error (logged as `<name> warmup failed`) or the timeout (naming the unfinished services)
  fails startup, the process exits non-zero and the orchestrator keeps the previous version.

## Tests

- `test/test_app.py` imports every worker module in a fresh interpreter and fails on `fastapi` or `server.factory`
  in `sys.modules`.
- Services built directly stay lazy; the app fixtures set `warmup: false`, a `full` test boots every real service
  warm.

## Known Issues

- `processes: auto` starts one worker per CPU and pebble hands a task to any idle worker: with `warmup: false`, up
  to `processes` requests per pool pay the cold cost, again after every `max_tasks` recycle and every `--reload`.
- Logging is not configured in pool workers: their records (initializer failures included) reach the last resort
  stderr handler as plain text, ignoring `PAPYRUS_LOG_FORMAT`. todo: configure logging in pool workers.
- An initializer that crashes or hangs the worker (segfault, deadlock) stores no error; startup then fails at the
  warmup timeout, naming the service.
- Website thumbnails pre-fetch the HTML with httpx and the browser fetches it again (about 0.6s), and the catch-all
  `context.route` sends every subresource through Python, disabling the HTTP cache (`TODO.md`, Performance).
- HTML thumbnails capture a lossless PNG up to 1280x2160 that the render worker decodes again. todo: capture webp
  or downscale through the CDP clip scale.
- A cold worker still imports pydantic for `ImageFormat`, `MAX_IMAGE_SIDE` and `Fit` (about 0.25s). todo: worker
  types without pydantic, only worth it with `workers.warmup: false`.
