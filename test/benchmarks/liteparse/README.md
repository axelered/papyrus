# LiteParse Benchmarks

The script behind the measurements of `specs/liteparse.md`. Not a test: pytest does not collect it, CI does not run it. Run it from the repository root; outputs go to `.nogit/benchmarks/liteparse/` by default.

| Script | Environment | Spec section |
|---|---|---|
| `run_text.py` | `uv run` (inline dependencies) | Measurements: markitdown against LiteParse without OCR on born-digital PDFs |

The `test/data` PDFs are the default input; pass files or folders for others. No reference markdown exists for them: words are scored against the pdfium text layer (lost and extra text; LiteParse reads the same layer, so this favours it), structure is counted (headings, tables, cells), not scored.

```shell
uv run test/benchmarks/liteparse/run_text.py markitdown
uv run test/benchmarks/liteparse/run_text.py liteparse
uv run test/benchmarks/liteparse/run_text.py score .nogit/benchmarks/liteparse/*
```

Each engine runs in its own process, so the peak RSS is its own.
