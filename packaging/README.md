# Packaging KlarFold / doc-triage as a standalone Windows app

This folder turns the project into a double-click Windows app that needs **no
Python, no virtualenv, and no terminal** to run.

## What the packaged app still needs

The `.exe` bundles Python and all Python libraries, but two things are external
programs it cannot contain and must be present on the PC:

| Requirement | Purpose | Install |
|---|---|---|
| **Ollama** + a model (`qwen2.5:7b`) | local AI classification | `setup_prerequisites.ps1` |
| **Tesseract OCR** | reading *scanned* PDFs (no text layer) | `setup_prerequisites.ps1` |
| Poppler | — | not needed (built-in `pypdfium2` fallback) |

## One-time setup on a PC (installs Ollama, the model, and Tesseract)

```powershell
powershell -ExecutionPolicy Bypass -File .\packaging\setup_prerequisites.ps1
```

Re-running is safe — anything already installed is skipped. The big step is the
~4.7 GB model download.

## Building the .exe

From the repo root, in the project virtualenv:

```powershell
.\.venv\Scripts\pip.exe install pyinstaller
.\.venv\Scripts\pyinstaller.exe packaging\DocTriage.spec --noconfirm --distpath dist --workpath build\pyi
```

Result: `dist\DocTriage\DocTriage.exe` (a folder with the exe plus bundled
libraries). Double-click `DocTriage.exe` to launch. You can move or zip the whole
`dist\DocTriage\` folder to another PC — just run the prerequisite script there
first.

## Files here

- `klarfold_launcher.py` — entry point PyInstaller compiles (calls `doc_triage.gui.main`).
- `DocTriage.spec` — PyInstaller build recipe (handles native deps: pypdfium2, pydantic_core, Pillow).
- `setup_prerequisites.ps1` — installs Ollama + model + Tesseract via winget.
