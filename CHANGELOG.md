# Changelog

All notable changes to `doc-triage` are recorded here. The project follows
[Semantic Versioning](https://semver.org/):

- **Patch** (`0.3.0` → `0.3.1`): bug fixes and compatibility corrections.
- **Minor** (`0.3.0` → `0.4.0`): backward-compatible features or meaningful UI changes.
- **Major** (`0.x` → `1.0.0` and beyond): breaking CLI, manifest, or workflow changes.

## 0.5.0 — 2026-08-17

### Added

- Organization-family consolidation so related sender variants share one folder.
- High-confidence category routing for credit bureaus, Bundeswehr, tax authorities,
  banks, insurers, health insurers, hospitals, and clinics.
- Unicode-aware routing keys for German organization names.

### Changed

- CRIF, SCHUFA, Experian, and Equifax always route to `Credit_Reports/<Provider>`.
- Bundeswehr ministry and personnel-office variants consolidate under
  `Employment/Bundeswehr` instead of fragmenting across Personal and Contracts.
- Folder optimization now corrects obvious model category drift after classification.

## 0.4.0 — 2026-08-17

### Added

- Company/sender subfolders inside every document category, enabled by default.
- Stable category normalization, including `Credit_Reports` for CRIF, SCHUFA,
  Experian, Equifax, and similar credit-bureau documents.
- Canonical organization names with common legal suffixes such as GmbH, AG, Ltd,
  LLC, and Inc removed from folder and filename components.
- CLI `--group-by-entity/--no-group-by-entity` control and a matching GUI checkbox.

### Changed

- The default layout is now `Category/Company-or-Sender/Filename` rather than
  `Category/Filename`.
- The Ollama prompt now uses a fixed filing taxonomy and explicitly recognizes
  credit-report providers.

## 0.3.0 — 2026-08-17

### Added

- English (`eng`/`en`) and German (`de`/`deu`) OCR aliases.
- Combined bilingual OCR through `eng+de`.
- Installed-language checks in CLI and GUI setup diagnostics.
- A single-source versioning configuration and this changelog.

### Changed

- German aliases are normalized to Tesseract's canonical `deu` code.
- Missing OCR language data now produces a clear installation message.

## 0.2.1 — 2026-08-17

### Fixed

- Ollama 0.32 structured-output requests no longer fail with `failed to parse grammar`.
- Small-model filename formatting drift is rebuilt and revalidated locally.
- Server-level Ollama errors stop a batch instead of being repeated for every document.

## 0.2.0 — 2026-08-17

### Added

- Native Tk/ttk desktop GUI through the `doc-triage-gui` command.
- Threaded previews, execution confirmation, setup diagnostics, and GUI rollback.
- Shared UI-neutral discovery and planning service used by the CLI and GUI.
- Preview-time SHA-256 snapshots and settings invalidation.

## 0.1.0 — 2026-08-17

### Added

- Initial privacy-first `doc-triage` CLI.
- PDF extraction, image OCR, and scanned-PDF OCR fallback.
- Strict Pydantic classification output through local Ollama.
- Dry-run previews, safe path sanitization, collision handling, manifests, and rollback.
