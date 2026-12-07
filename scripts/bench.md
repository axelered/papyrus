# Performance Measurements

The measurements behind `specs/performance.md`, taken with `bench.py` (`docker exec papyrus-dev python -m
scripts.bench`) and `PAPYRUS_TIMING=true`; the method is in the spec, Measuring.

## Baseline

Linux image (`papyrus:dev`), Python 3.14.10, 32 CPUs, mean of two passes, milliseconds.

| Service | Operation | Cold before | Cold after | Hot |
|---|---|---:|---:|---:|
| detect | png | 74 | 89 | 5 |
| render | png 1600x1200 to webp 256 | 2211 | 955 | 70 |
| render | pdf A4 to webp 256 | 2150 | 906 | 5 |
| markdown | html | 3510 | 2345 | 16 |
| markdown | html with chunking | 3587 | 2766 | 18 |
| markdown | docx | 3137 | 2079 | 11 |
| convert | docx page 1 to pdf | 2536 | 1259 | 44 |
| browser | html screenshot 1280x800 | 836 | 895 | 128 |

- "before" is the revision before the worker import fix below, "after" includes it. Hot times did not change.
- detect and browser run in the server process, so the fix does not apply to them; their deltas are noise.
- `processes: auto` starts one worker per CPU and pebble hands a task to any idle worker, so up to `processes`
  requests per pool pay the cold cost, again after every `max_tasks` recycle and every `--reload`.

### Website Thumbnail

One remote `POST /v1/thumbnail` with a cold render worker, before the fix:

```
parse 0.1, materialize 591, detect 7, browser.acquire 0, browser.context 14, browser.goto 1625,
browser.capture 92, browser.close 9, screenshot 1836, render 1698, total 4136
```

`render` was the cold worker import, `materialize` the httpx pre-fetch of the HTML the browser loads again.

## Results

- Worker imports without the app: about 1.2s less per cold render, markdown and convert worker.
- Warm services in the image, `processes: 2`: detect 0.18s, browser 0.78s, render 1.19s, convert 1.24s, markdown
  2.92s, startup 2.92s longer; first requests no longer pay the cold column of the baseline.

## Remaining Cold Costs

Incremental imports of a cold worker in the image after the fix:

| Import | ms | Note |
|---|---:|---|
| `pebble` | 411 | pebble's own worker loop, paid by every worker regardless |
| `server.types.common` | 252 | pydantic models, needed for `ImageFormat` and `MAX_IMAGE_SIDE` |
| `markitdown` | 1234 | markdown workers only, includes magika and onnxruntime |
| `chonkie` | 224 | markdown workers with chunking |
| `pypdfium2` | 80 | render workers on the first pdf |
