# LiteParse Benchmarks

The script and the measurements behind the LiteParse choice of `specs/liteparse.md`. Not a test: pytest does not collect it, CI does not run it. Run it from the repository root; outputs go to `.nogit/benchmarks/liteparse/` by default.

| Script | Environment | Measurement |
|---|---|---|
| `run_text.py` | `uv run` (inline dependencies) | Measurements: markitdown against LiteParse without OCR on born-digital PDFs |

The `test/data` PDFs are the default input; pass files or folders for others. No reference markdown exists for them: words are scored against the pdfium text layer (lost and extra text; LiteParse reads the same layer, so this favours it), structure is counted (headings, tables, cells), not scored.

```shell
uv run test/benchmarks/liteparse/run_text.py markitdown
uv run test/benchmarks/liteparse/run_text.py liteparse
uv run test/benchmarks/liteparse/run_text.py score .nogit/benchmarks/liteparse/*
```

Each engine runs in its own process, so the peak RSS is its own.

## Measurements

markitdown against LiteParse 2.21 without OCR (`ocr_enabled=False`, headers and footers kept) on the 9 `test/data` PDFs, 84 pages (`run_text.py`). No reference markdown exists for them: words are scored against the pdfium text layer, structure is counted, not scored. Apple Silicon, warm process, one document at a time.

| Engine | Word P | Word R | Word F1 | Headings | Tables | Cells | Time per page | Peak memory |
|---|---|---|---|---|---|---|---|---|
| markitdown 0.1 | 0.886 | 0.945 | 0.915 | 0 | 195 | 4689 | 57 ms | 185 MB |
| LiteParse 2.21 | 0.994 | 0.991 | 0.993 | 199 | 60 | 4554 | 4 ms | 87 MB |

- LiteParse reads pdfium's text layer itself, so the word scores favour it: they show what markitdown loses, not the exact gap. markitdown's losses are real: undecoded glyphs (`$153(cid:15)960(cid:17)(cid:21)8` on the bank statement) and text dropped from some pages.
- markitdown writes no headings; LiteParse writes 199.
- markitdown over-detects tables: 61 on the one-page tax invoice (a scan with an OCR text layer), mostly empty grids built from layout fragments. LiteParse finds fewer and cleaner ones, though it also keeps some noise (a bank statement header with scrambled codes as rows).
