# doc-triage

Current version: **0.5.0**. See [CHANGELOG.md](CHANGELOG.md) for the complete iteration
history. Run `doc-triage --version` to check the installed version; the GUI also displays
it in the window title.

`doc-triage` is a privacy-first document triage and renaming application for macOS with
both a terminal CLI and a native desktop GUI. It extracts text from PDFs, images, and
text files, asks an Ollama model running on your own Mac for a structured classification,
and organizes files into predictable category folders. Document content is accepted
only by a loopback Ollama URL, so the application cannot accidentally send it to a
remote host.

CLI triage is a dry run unless `--execute` is explicitly supplied, and the GUI always
starts with a non-destructive preview. Executed batches use a durable JSON transaction
manifest and can be rolled back. Files are hashed before execution and again before
rollback to protect modified files from accidental overwrite.

## Requirements

- macOS with Python 3.11 or newer
- Tkinter for the native GUI (included with Python.org's macOS Python installer)
- [Ollama](https://ollama.com/) and a local model
- Tesseract for images and scanned PDFs
- Poppler is recommended for PDF rendering; the packaged `pypdfium2` fallback works
  when Poppler is absent

Install native prerequisites with Homebrew:

```bash
brew install ollama tesseract poppler
ollama serve
ollama pull llama3.2
```

For stronger classification on an Apple Silicon Mac with enough unified memory, use:

```bash
ollama pull qwen2.5:7b
```

Ollama automatically uses Metal acceleration on supported Apple Silicon hardware. The
PDF rendering fallback also installs as a native arm64 wheel, so no Rosetta runtime is
needed.

Check whether the GUI toolkit is present with `python3 -m tkinter`. If that command fails,
install a Tk-enabled Python distribution or Homebrew's `python-tk` formula matching your
Python version. The CLI continues to work without a display.

English and German OCR are supported explicitly. `eng` and `en` select English; `de`,
`deu`, `ger`, or `deutsch` select German; and `eng+de` selects bilingual OCR. German
requires the Tesseract language data (for example, `brew install tesseract-lang`).

## Installation

Using `pipx` keeps the command isolated:

```bash
brew install pipx
pipx install .
doc-triage doctor
doc-triage-gui
```

For development:

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
pytest
```

## Desktop GUI

Launch the native interface with:

```bash
doc-triage-gui
```

The desktop workflow is deliberately two-step:

1. Choose a file or folder and select **Preview Changes**. Extraction and local model
   calls run on a worker thread so the window remains responsive.
2. Inspect the Original Path → Proposed Path table, then select **Execute Plan**. The
   button is unavailable until a valid preview exists and is disabled again whenever a
   setting changes.

The GUI can copy instead of move, cancel between documents during a preview, check local
Ollama/OCR prerequisites, and roll back a manifest. Before execution it verifies that
every source still has the SHA-256 hash recorded during preview. It never creates an
output directory during preview.

## CLI usage

Preview a directory recursively (the default and safest mode):

```bash
doc-triage triage ~/Desktop/Inbox
```

The preview prints an Original Path → Proposed Path table and does not create even the
destination folders. Apply the plan by explicitly selecting execution:

```bash
doc-triage triage ~/Desktop/Inbox --execute
```

By default, output goes to `SOURCE/Organized/<Category>/<Company-or-Sender>/` for a
source directory, or to an `Organized` folder beside a single source file. For example,
a CRIF disclosure is filed as:

```text
Organized/
└── Credit_Reports/
    └── CRIF/
        └── 2026-07-10_CRIF_Creditworthiness_Disclosure.pdf
```

The routing optimizer consolidates related organization names and corrects
high-confidence category drift. For example, CRIF and SCHUFA documents route to
`Credit_Reports/<Provider>`, while German defense ministry and personnel-office variants
consolidate under `Employment/Bundeswehr`.

Choose another root, preserve originals by copying, or disable company subfolders:

```bash
doc-triage triage ~/Desktop/Inbox --output ~/Documents/Filing --copy --execute
doc-triage triage ~/Desktop/Inbox --no-group-by-entity
doc-triage triage statement.pdf --model qwen2.5:7b --execute
doc-triage triage scans/ --ocr-language deu --execute
doc-triage triage mixed-documents/ --ocr-language eng+de --execute
```

An executed run writes `.triage_manifest_<timestamp>.json` in the source directory.
Keep this file until you are satisfied with the result. Revert the entire batch with:

```bash
doc-triage rollback --manifest ~/Desktop/Inbox/.triage_manifest_20260101T120000_000000Z.json
```

For move operations, rollback restores each file to its exact original path. For copy
operations, it removes the generated copy while retaining the original. Rollback refuses
to touch a destination whose SHA-256 hash has changed or to overwrite an occupied
original path.

Useful controls:

```bash
doc-triage triage --help
doc-triage doctor --model llama3.2
doc-triage --version
```

Supported files are PDF, PNG, JPEG, TIFF, BMP, WebP, TXT, TEXT, Markdown, CSV, and LOG.
Symlinks are skipped. Hidden paths are skipped unless `--include-hidden` is supplied,
and files above 100 MiB are skipped unless `--max-file-mb` is changed.

## How classification and naming work

The first three pages of a PDF are read with `pypdf`. If fewer than 50 text characters
are found, the first page is rendered and OCR'd with Tesseract. Images are OCR'd directly.
Extracted text is capped at approximately 2,500 tokens before being sent to Ollama.

Ollama receives a Pydantic-generated JSON schema and must return exactly these fields:

```json
{
  "category": "Invoices",
  "document_date": "2026-01-15",
  "sender_or_entity": "AcmeCorp",
  "summary_title": "Cloud_Services_Invoice",
  "suggested_filename": "2026-01-15_AcmeCorp_Cloud_Services_Invoice.pdf"
}
```

The response is strictly validated. The application then independently reconstructs and
sanitizes the final filename, preserves the source extension, removes path separators
and macOS-unsafe characters, and resolves collisions with `_2`, `_3`, and so on.

## Failure behavior

- Missing Ollama or model: no files are touched and an install/start command is shown.
- Missing Tesseract: native-text documents still work; files that require OCR report a
  per-file error.
- Unreadable or unsupported files: skipped and listed in an error table.
- Permission or mid-transaction failure: completed operations are automatically rolled
  back. The manifest records whether rollback was complete or needs attention.
- Invalid model output: rejected by Pydantic and reported for that file.

The tool never downloads models, language data, or other content at runtime.

## Versioning policy

Every completed change set receives a version number and a dated entry in
`CHANGELOG.md`. Bug fixes increment the patch version, new backward-compatible features
increment the minor version, and breaking changes increment the major version. The
version is defined once in `doc_triage/__init__.py` and is reused by package metadata,
the CLI, and the GUI.
