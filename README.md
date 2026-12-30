# DocExtract

Turn invoice PDFs into reviewed spreadsheet rows. DocExtract reads each invoice, checks the arithmetic, dates and duplicates with fixed rules, lets a person correct and approve every record beside the original, and exports the approved ones to Excel or CSV.

![Reviewing an invoice whose printed total is wrong](docs/screenshots/review.png)

*The review screen. The printed total is 90.00 too high; the check found it and the value is highlighted on the document.*

## The problem

People who handle supplier invoices retype them into spreadsheets. It is slow, typing errors slip through, and nobody rechecks whether the supplier's own total is right or whether the same invoice arrived twice. Extraction alone does not fix that, because a wrong number that looks plausible is worse than an empty cell. So DocExtract treats extraction as a draft: rules check it, a person decides, and only then is it exported.

## Two modes

| | Demo mode (default) | Live AI mode |
| --- | --- | --- |
| Who reads the fields | A rule-based parser in this repository | A language model from Anthropic or OpenAI |
| API key | Not needed | Needed |
| Data leaves your computer | No | Yes, the text of each PDF goes to the provider |
| Tested | On real PDFs, with measured results below | Against mocked providers only; **not yet measured with a real model** |

Demo mode is not a recording. It parses whatever PDF you give it, so it also makes real mistakes on layouts it does not know. The interface labels every record with the engine that produced it.

## Quick start

You need Python 3.12 or newer.

```bash
git clone https://github.com/mirzaasadijaz/Document-to-Spreadsheet-Extractor.git
cd Document-to-Spreadsheet-Extractor
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m docextract
```

Open <http://localhost:8000> and choose **Load 12 sample invoices**.

Or with Docker:

```bash
docker compose up --build
```

## From invoices to spreadsheet

The files in [`samples/exports`](samples/exports) were made by running this workflow through the interface:

1. **12 fictional invoices in.** They cover seven currencies, English and German labels, five tax set-ups and two pages of line items. See [`samples/invoices`](samples/invoices).
2. **Checked.** Three get errors (a wrong grand total, a wrong line total, a duplicate) and two get warnings.
3. **Reviewed.** Two were corrected, the duplicate was rejected, and the hostile invoice was left unapproved.
4. **10 approved records out** as [`docextract-export.xlsx`](samples/exports/docextract-export.xlsx), with the same data as CSV.

![The invoice summaries sheet, rendered from the exported workbook](docs/screenshots/excel-summary.png)

The workbook has three sheets: invoice summaries, invoice line items and a validation report. Numbers and dates are real numbers and dates, missing values are empty cells, and a column names every field a reviewer corrected.

| Dashboard | Upload and queue | Export |
| --- | --- | --- |
| ![Dashboard](docs/screenshots/dashboard.png) | ![Upload](docs/screenshots/upload.png) | ![Export](docs/screenshots/export.png) |

## What it does

- **Upload:** one or many PDFs by drag and drop. Type, size, integrity, encryption, page count and storage limits are checked, and each file gets its own result.
- **Extract:** invoice number, supplier and address, customer, dates, currency, subtotal, discount, tax, shipping, total, and line items with quantity, unit price and total. Anything not printed stays empty.
- **Trace:** each extracted value is searched for in the document. Found values are highlighted during review; values that are not printed anywhere are flagged.
- **Validate:** required fields, unreadable or ambiguous dates and numbers, line totals, subtotal, tax rate, grand total, date order, and duplicates by file, by supplier and number, or by supplier, date and amount.
- **Review:** edit fields and lines, jump from an issue to its field, approve, reject, reopen, reprocess or delete. Errors block approval unless you accept them explicitly, and any edit withdraws an earlier approval.
- **Export:** Excel or CSV, for one record, a selection or all. Unapproved records are left out unless you ask for them.
- **History:** uploads, edits, decisions and exports are logged.

DocExtract shows no confidence scores. A model's own confidence is not a calibrated probability, so issues come only from checks that can be explained.

## How it works

```mermaid
flowchart LR
    subgraph Browser
        UI[Interface]
    end
    subgraph Server [FastAPI server]
        API[API and access checks] --> Q[Background queue]
        Q --> P[PDF worker<br/>separate process]
        P --> E{Engine}
        E -->|demo| R[Rule-based parser]
        E -->|live| L[LLM provider]
        R --> N[Normalise dates,<br/>numbers, currency]
        L --> N
        N --> T[Trace values<br/>to the document]
        T --> DB[(SQLite)]
        DB --> V[Validation rules]
        V --> API
        DB --> X[Excel and CSV]
    end
    UI <--> API
    X --> UI
```

An engine only copies text: it returns each value exactly as printed, in a strict Pydantic schema. Converting `1.234,56 €` or `03/04/2026` into a number or date happens in ordinary code that can be tested and that reports ambiguity instead of hiding it. That is also why a model's rewording or invention shows up: the value it returns must exist in the PDF.

Validation runs whenever a record is read, not once. If you delete or reject an invoice, the duplicate warning on its copy disappears.

| Path | Contents |
| --- | --- |
| `docextract/pdf_worker.py`, `pdf.py` | Upload checks, text extraction, page images |
| `docextract/extraction/` | Rule-based parser and AI providers |
| `docextract/normalize.py`, `validation.py`, `evidence.py` | Conversion, checks, tracing |
| `docextract/service.py`, `storage.py`, `app.py` | Workflow, database, HTTP API |
| `docextract/exports.py` | Excel and CSV |
| `docextract/static/` | Interface in plain JavaScript, no build step |
| `samples/`, `scripts/generate_samples.py` | Fictional invoices, reference data and their generator |
| `evaluation/` | Evaluation script and results |

## Evaluation

Results for the **demo engine, without AI**, from [`evaluation/results/demo.md`](evaluation/results/demo.md):

| Measure | Demo set | Held-out layouts |
| --- | --- | --- |
| Documents (digital PDF) | 12 | 4 |
| Field-level accuracy | 100.0% (416/416) | 64.6% (62/96) |
| Missing-field detection, precision / recall | 100.0% / 100.0% (26 correct) | 55.0% / 100.0% (11 correct) |
| Validation issues, precision / recall | 100.0% / 100.0% (5 correct) | 28.6% / 100.0% (2 correct) |
| Duplicates, precision / recall | 100.0% / 100.0% (1 correct) | n/a / n/a (0 correct) |
| Manual corrections, total (mean per document) | 0 (0) | 34 (8.5) |
| Documents needing no correction | 12 of 12 | 1 of 4 |
| Latency per document, median / max | 154 ms / 296 ms | 150 ms / 213 ms |

How to read this:

- The parser was developed against the demo set, so 100% there shows only that the pipeline works end to end. It says nothing about new invoices.
- The held-out column is the more honest one. Those four layouts were run once after the parser was finished, and the parser was not changed afterwards. They were still written by the same author, and four documents is a very small sample.
- On the held-out set, 33 of the 34 wrong fields were left empty and one was a description with extra text, which was flagged for review. No wrong amount or date was filled in.
- The low validation precision on held-out layouts comes from "missing" warnings about fields the parser did not find.
- There is no OCR, so there are no OCR results. There are no live AI results, because no provider was called.
- Latency was measured on a 4-core cloud machine and will differ on yours.

Reproduce it, or measure a real model (this costs money at your provider):

```bash
python evaluation/evaluate.py
python evaluation/evaluate.py --engine live
```

The reference data in [`samples/reference`](samples/reference) records what is printed on each PDF, mistakes included. Tests confirm that every reference value appears in its PDF and that the expected issues follow from the printed values.

## Configuration

Settings are environment variables. With Docker Compose, copy `.env.example` to `.env`. Without Docker, set them in your shell; the app does not read `.env` itself.

| Variable | Default | Meaning |
| --- | --- | --- |
| `DOCEXTRACT_MODE` | `demo` | `demo` or `live` |
| `LLM_PROVIDER` | `anthropic` | `anthropic` or `openai` |
| `LLM_MODEL` | `claude-opus-5-6` | Model name; required for `openai` |
| `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` | | Key for the chosen provider |
| `DOCEXTRACT_ACCESS_TOKEN` | | Requires sign-in when set |
| `DOCEXTRACT_ALLOWED_HOSTS` | `localhost,127.0.0.1` | Host names the server answers to |
| `DOCUMENT_RETENTION_HOURS` | `24` | When original PDFs are deleted |
| `MAX_FILE_MB`, `MAX_PAGES` | `10`, `20` | Limits per file |

[`.env.example`](.env.example) lists the rest. To try live mode:

```bash
export DOCEXTRACT_MODE=live
export ANTHROPIC_API_KEY=...
python -m docextract
```

The default Claude model needs an account that allows 30-day data retention at the provider. Check your provider's data terms before sending real invoices.

## Tests

```bash
pip install -r requirements-dev.txt
ruff check .
pytest
```

The suite has 190 tests: uploads, PDF parsing, extraction, schema, missing fields, wrong totals, duplicates, approval, exports, formula injection, provider failures, access control and deletion. AI providers are mocked, so no key is needed. GitHub Actions runs the tests on Python 3.12 and 3.13, runs the evaluation, and builds the Docker image and processes the samples in it.

## Hosting a demo

The app is one container that listens on `PORT` and answers health checks at `/healthz`, so any container host works. It has not been deployed anywhere. Before exposing it:

1. Set `DOCEXTRACT_ACCESS_TOKEN`, or keep it open only with fictional documents. All visitors share one workspace.
2. Set `DOCEXTRACT_ALLOWED_HOSTS` to your domain. Other host names are refused, so include `127.0.0.1` if your host's health check uses it.
3. Serve it over HTTPS and set `DOCEXTRACT_SECURE_COOKIES=true`.
4. Mount a volume at `/data` to keep records across restarts, or leave it out for a demo that resets.
5. Run a single instance. The queue and database are local to it.

## Security and privacy

- **Untrusted PDFs** are opened only in a separate process with time, CPU and memory limits (memory and CPU limits need Linux or macOS). It gets no API keys, and embedded scripts or files are never run.
- **Prompt injection:** the model has no tools, document text is fenced as data, replies must fit the schema, and values are traced back to the PDF. Text that looks like instructions to an AI is flagged. A person still approves every record.
- **Spreadsheet formula injection:** in Excel files, text is always stored as text. In CSV, text starting with `=`, `+`, `-`, `@` or similar gets a leading apostrophe.
- **Access:** the server listens on localhost by default. An optional token adds sign-in with a signed, HTTP-only cookie. Cross-site requests and unknown host names are refused, and the interface runs under a strict content security policy.
- **Retention:** original PDFs are deleted after 24 hours by default. Deleting a document removes its PDF, its record and its name in the history. The extracted fields of other documents stay until you delete them.
- **Errors** shown to users contain no paths, keys or provider details.

## Limitations

- Invoices only. Receipts and purchase orders are not supported.
- Digital PDFs only. Scans are detected and refused; there is no OCR.
- Demo mode knows common English, German and some French labels, and needs a clear table header to read line items.
- Live mode has not been run against a real model yet.
- One shared workspace with one access token: no user accounts or roles.
- A lone `$` or `¥` is read as USD or JPY with a warning, because several currencies share the symbol.
- Invoices with several tax rates get a total tax amount but no per-rate check.
- PyMuPDF is licensed under the AGPL or a commercial licence. Check its terms before using this in a closed product.

## Author

Built by Asad ([@mirzaasadijaz](https://github.com/mirzaasadijaz)).

All companies, people and invoices in this repository are fictional. The interface uses the IBM Plex fonts under the [SIL Open Font License](docextract/static/fonts/OFL-LICENSE.txt).
