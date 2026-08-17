"""Native Tk/ttk desktop interface for the offline doc-triage engine."""

from __future__ import annotations

import queue
import shutil
import sys
import threading
from collections.abc import Callable
from pathlib import Path

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
except ImportError as exc:  # pragma: no cover - depends on the Python distribution
    raise RuntimeError(
        "Tkinter is not installed. Install the Tk-enabled Python distribution for macOS."
    ) from exc

from doc_triage import __version__
from doc_triage.file_ops import (
    FileOperationError,
    create_operations,
    default_manifest_path,
    execute_operations,
    rollback_manifest,
    sha256_file,
)
from doc_triage.llm import OllamaClient, OllamaError
from doc_triage.service import (
    PlannedDocument,
    PlanningCancelled,
    PlanningOptions,
    PlanningResult,
    TriageServiceError,
    default_output_root,
    plan_documents,
)

OLLAMA_URL = "http://localhost:11434"


class DocTriageGUI:
    """Responsive desktop frontend; all OCR and model work runs off the UI thread."""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(f"doc-triage {__version__}")
        self.root.geometry("1120x760")
        self.root.minsize(880, 620)

        self.source_var = tk.StringVar()
        self.output_var = tk.StringVar()
        self.model_var = tk.StringVar(value="llama3.2")
        self.language_var = tk.StringVar(value="eng")
        self.max_size_var = tk.StringVar(value="100")
        self.recursive_var = tk.BooleanVar(value=True)
        self.hidden_var = tk.BooleanVar(value=False)
        self.copy_var = tk.BooleanVar(value=False)
        self.status_var = tk.StringVar(value="Choose a document or folder to begin.")

        self._events: queue.Queue[tuple[str, object]] = queue.Queue()
        self._cancel_event = threading.Event()
        self._worker: threading.Thread | None = None
        self._busy_kind: str | None = None
        self._plans: list[PlannedDocument] = []
        self._preview_signature: tuple[object, ...] | None = None

        self._configure_style()
        self._build_layout()
        self._bind_invalidation()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(100, self._drain_events)

    def _configure_style(self) -> None:
        style = ttk.Style(self.root)
        if "aqua" in style.theme_names():
            style.theme_use("aqua")
        style.configure("Title.TLabel", font=("Helvetica Neue", 22, "bold"))
        style.configure("Subtitle.TLabel", foreground="#555555")
        style.configure("Treeview", rowheight=28)
        style.configure("Primary.TButton", font=("Helvetica Neue", 12, "bold"))

    def _build_layout(self) -> None:
        container = ttk.Frame(self.root, padding=20)
        container.grid(row=0, column=0, sticky="nsew")
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        container.columnconfigure(0, weight=1)
        container.rowconfigure(4, weight=1)

        header = ttk.Frame(container)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 16))
        header.columnconfigure(0, weight=1)
        ttk.Label(header, text="doc-triage", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(
            header,
            text="Private, offline document organization with local Ollama",
            style="Subtitle.TLabel",
        ).grid(row=1, column=0, sticky="w", pady=(2, 0))
        ttk.Label(header, text="No document data leaves this Mac").grid(
            row=0, column=1, rowspan=2, sticky="e"
        )

        paths = ttk.LabelFrame(container, text="Documents", padding=12)
        paths.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        paths.columnconfigure(1, weight=1)
        ttk.Label(paths, text="Source").grid(row=0, column=0, sticky="w", padx=(0, 10))
        ttk.Entry(paths, textvariable=self.source_var).grid(row=0, column=1, sticky="ew")
        ttk.Button(paths, text="Choose File…", command=self._choose_file).grid(
            row=0, column=2, padx=(8, 4)
        )
        ttk.Button(paths, text="Choose Folder…", command=self._choose_folder).grid(row=0, column=3)
        ttk.Label(paths, text="Output").grid(
            row=1, column=0, sticky="w", padx=(0, 10), pady=(10, 0)
        )
        ttk.Entry(paths, textvariable=self.output_var).grid(
            row=1, column=1, sticky="ew", pady=(10, 0)
        )
        ttk.Button(paths, text="Choose Folder…", command=self._choose_output).grid(
            row=1, column=2, columnspan=2, sticky="e", pady=(10, 0)
        )

        options = ttk.LabelFrame(container, text="Local processing", padding=12)
        options.grid(row=2, column=0, sticky="ew", pady=(0, 12))
        for column in (1, 3, 5):
            options.columnconfigure(column, weight=1)
        ttk.Label(options, text="Ollama model").grid(row=0, column=0, sticky="w")
        ttk.Combobox(
            options,
            textvariable=self.model_var,
            values=("llama3.2", "qwen2.5:7b"),
        ).grid(row=0, column=1, sticky="ew", padx=(8, 20))
        ttk.Label(options, text="OCR language").grid(row=0, column=2, sticky="w")
        ttk.Entry(options, textvariable=self.language_var, width=10).grid(
            row=0, column=3, sticky="ew", padx=(8, 20)
        )
        ttk.Label(options, text="Maximum MiB").grid(row=0, column=4, sticky="w")
        ttk.Spinbox(options, textvariable=self.max_size_var, from_=1, to=10_000, width=8).grid(
            row=0, column=5, sticky="ew", padx=(8, 0)
        )

        checks = ttk.Frame(options)
        checks.grid(row=1, column=0, columnspan=6, sticky="ew", pady=(12, 0))
        ttk.Checkbutton(checks, text="Scan subfolders", variable=self.recursive_var).pack(
            side="left"
        )
        ttk.Checkbutton(checks, text="Include hidden files", variable=self.hidden_var).pack(
            side="left", padx=(18, 0)
        )
        ttk.Checkbutton(checks, text="Copy files instead of moving", variable=self.copy_var).pack(
            side="left", padx=(18, 0)
        )

        actions = ttk.Frame(container)
        actions.grid(row=3, column=0, sticky="ew", pady=(0, 12))
        self.preview_button = ttk.Button(
            actions, text="1. Preview Changes", style="Primary.TButton", command=self._preview
        )
        self.preview_button.pack(side="left")
        self.execute_button = ttk.Button(
            actions,
            text="2. Execute Plan",
            style="Primary.TButton",
            command=self._execute,
            state="disabled",
        )
        self.execute_button.pack(side="left", padx=(8, 0))
        self.cancel_button = ttk.Button(
            actions, text="Cancel", command=self._cancel, state="disabled"
        )
        self.cancel_button.pack(side="left", padx=(8, 0))
        self.rollback_button = ttk.Button(
            actions, text="Rollback Manifest…", command=self._rollback
        )
        self.rollback_button.pack(side="right")
        self.doctor_button = ttk.Button(actions, text="Check Setup", command=self._doctor)
        self.doctor_button.pack(side="right", padx=(0, 8))

        results = ttk.LabelFrame(container, text="Preview", padding=8)
        results.grid(row=4, column=0, sticky="nsew")
        results.columnconfigure(0, weight=1)
        results.rowconfigure(0, weight=1)
        columns = ("original", "category", "date", "proposed", "status")
        self.tree = ttk.Treeview(results, columns=columns, show="headings", selectmode="browse")
        headings = {
            "original": "Original path",
            "category": "Category",
            "date": "Document date",
            "proposed": "Proposed path",
            "status": "Status",
        }
        widths = {"original": 270, "category": 110, "date": 105, "proposed": 350, "status": 85}
        for name in columns:
            self.tree.heading(name, text=headings[name])
            self.tree.column(
                name,
                width=widths[name],
                minwidth=70,
                stretch=name in {"original", "proposed"},
            )
        self.tree.grid(row=0, column=0, sticky="nsew")
        vertical = ttk.Scrollbar(results, orient="vertical", command=self.tree.yview)
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal = ttk.Scrollbar(results, orient="horizontal", command=self.tree.xview)
        horizontal.grid(row=1, column=0, sticky="ew")
        self.tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)

        footer = ttk.Frame(container)
        footer.grid(row=5, column=0, sticky="ew", pady=(12, 0))
        footer.columnconfigure(0, weight=1)
        ttk.Label(footer, textvariable=self.status_var).grid(row=0, column=0, sticky="w")
        self.progress = ttk.Progressbar(footer, mode="indeterminate", length=180)
        self.progress.grid(row=0, column=1, sticky="e")

    def _bind_invalidation(self) -> None:
        variables = (
            self.source_var,
            self.output_var,
            self.model_var,
            self.language_var,
            self.max_size_var,
            self.recursive_var,
            self.hidden_var,
            self.copy_var,
        )
        for variable in variables:
            variable.trace_add("write", self._invalidate_preview)

    def _invalidate_preview(self, *_args: object) -> None:
        if self._plans and self._busy_kind is None:
            self._plans = []
            self._preview_signature = None
            self.execute_button.configure(state="disabled")
            self.status_var.set("Settings changed. Generate a new preview before executing.")

    def _choose_file(self) -> None:
        path = filedialog.askopenfilename(
            title="Choose a document",
            filetypes=(
                (
                    "Supported documents",
                    "*.pdf *.png *.jpg *.jpeg *.tif *.tiff *.bmp *.webp "
                    "*.txt *.text *.md *.csv *.log",
                ),
                ("All files", "*"),
            ),
        )
        if path:
            self.source_var.set(path)
            self.output_var.set("")

    def _choose_folder(self) -> None:
        path = filedialog.askdirectory(title="Choose a folder of documents", mustexist=True)
        if path:
            self.source_var.set(path)
            self.output_var.set("")

    def _choose_output(self) -> None:
        path = filedialog.askdirectory(title="Choose the organization destination")
        if path:
            self.output_var.set(path)

    def _settings(self) -> tuple[Path, Path, PlanningOptions, str]:
        source_text = self.source_var.get().strip()
        if not source_text:
            raise TriageServiceError("Choose a source document or folder first.")
        source = Path(source_text).expanduser().resolve(strict=True)
        output_text = self.output_var.get().strip()
        output = (
            Path(output_text).expanduser().resolve(strict=False)
            if output_text
            else default_output_root(source)
        )
        if output.exists() and not output.is_dir():
            raise TriageServiceError(f"Output is not a directory: {output}")
        try:
            max_size = int(self.max_size_var.get())
        except ValueError as exc:
            raise TriageServiceError("Maximum file size must be a whole number.") from exc
        if not 1 <= max_size <= 10_000:
            raise TriageServiceError("Maximum file size must be between 1 and 10,000 MiB.")
        model = self.model_var.get().strip()
        language = self.language_var.get().strip()
        if not model or not language:
            raise TriageServiceError("Model and OCR language must not be blank.")
        options = PlanningOptions(
            recursive=self.recursive_var.get(),
            include_hidden=self.hidden_var.get(),
            ocr_language=language,
            max_file_mb=max_size,
        )
        return source, output, options, model

    def _signature(self) -> tuple[object, ...]:
        return (
            self.source_var.get(),
            self.output_var.get(),
            self.model_var.get(),
            self.language_var.get(),
            self.max_size_var.get(),
            self.recursive_var.get(),
            self.hidden_var.get(),
            self.copy_var.get(),
        )

    def _start_worker(
        self, kind: str, target: Callable[[], None], *, cancellable: bool = False
    ) -> None:
        if self._busy_kind is not None:
            return
        self._busy_kind = kind
        self._cancel_event.clear()
        self.preview_button.configure(state="disabled")
        self.execute_button.configure(state="disabled")
        self.rollback_button.configure(state="disabled")
        self.doctor_button.configure(state="disabled")
        self.cancel_button.configure(state="normal" if cancellable else "disabled")
        self.progress.start(12)

        def run() -> None:
            try:
                target()
            except PlanningCancelled:
                self._events.put(("cancelled", None))
            except (
                OSError,
                ValueError,
                TriageServiceError,
                OllamaError,
                FileOperationError,
            ) as exc:
                self._events.put(("error", str(exc)))
            except Exception as exc:  # pragma: no cover - final UI safety net
                self._events.put(("error", f"Unexpected error: {exc}"))

        self._worker = threading.Thread(target=run, name=f"doc-triage-{kind}", daemon=True)
        self._worker.start()

    def _finish_worker(self) -> None:
        self._busy_kind = None
        self._worker = None
        self.progress.stop()
        self.preview_button.configure(state="normal")
        self.rollback_button.configure(state="normal")
        self.doctor_button.configure(state="normal")
        self.cancel_button.configure(state="disabled")
        if self._plans and self._preview_signature == self._signature():
            self.execute_button.configure(state="normal")

    def _preview(self) -> None:
        try:
            source, output, options, model = self._settings()
        except (OSError, TriageServiceError) as exc:
            messagebox.showerror("Cannot preview", str(exc), parent=self.root)
            return
        signature = self._signature()
        self._plans = []
        self._preview_signature = None
        self.tree.delete(*self.tree.get_children())
        self.status_var.set(f"Checking local model {model}…")

        def work() -> None:
            client = OllamaClient(base_url=OLLAMA_URL, model=model)
            client.ensure_model_available()
            result = plan_documents(
                source,
                output_root=output,
                client=client,
                options=options,
                on_progress=lambda index, total, path: self._events.put(
                    ("progress", (index, total, path.name))
                ),
                is_cancelled=self._cancel_event.is_set,
            )
            self._events.put(("preview_done", (result, signature)))

        self._start_worker("preview", work, cancellable=True)

    def _execute(self) -> None:
        if not self._plans or self._preview_signature != self._signature():
            messagebox.showwarning(
                "Preview required",
                "Generate a current preview before executing.",
                parent=self.root,
            )
            return
        copy = self.copy_var.get()
        action = "copy" if copy else "move"
        if not messagebox.askyesno(
            "Execute document plan",
            f"{action.title()} {len(self._plans)} document(s)?\n\n"
            "A rollback manifest will be written before any file operation.",
            parent=self.root,
        ):
            return
        plans = list(self._plans)
        source = Path(self.source_var.get()).expanduser().resolve(strict=True)
        base = source if source.is_dir() else source.parent
        manifest_path = default_manifest_path(base)
        self.status_var.set("Verifying hashes and executing the transaction…")

        def work() -> None:
            for item in plans:
                if sha256_file(item.source) != item.original_sha256:
                    raise FileOperationError(
                        f"{item.source} changed after preview. Generate a new preview."
                    )
            operations = create_operations(
                [(item.source, item.destination) for item in plans], copy=copy
            )
            execute_operations(operations, manifest_path)
            self._events.put(("execute_done", (len(plans), manifest_path)))

        self._start_worker("execute", work)

    def _rollback(self) -> None:
        initial = self.source_var.get().strip()
        candidate = Path(initial).expanduser() if initial else None
        base = (
            candidate
            if candidate and candidate.is_dir()
            else candidate.parent
            if candidate
            else None
        )
        recent = sorted(base.glob(".triage_manifest_*.json"), reverse=True) if base else []
        manifest = ""
        if recent and messagebox.askyesno(
            "Use latest manifest?",
            f"Use the most recent manifest?\n\n{recent[0]}\n\n"
            "Choose No to browse for a different manifest.",
            parent=self.root,
        ):
            manifest = str(recent[0])
        else:
            manifest = filedialog.askopenfilename(
                title="Choose a doc-triage manifest",
                initialdir=str(base) if base else None,
                filetypes=(
                    ("Triage manifests", ".triage_manifest_*.json"),
                    ("JSON", "*.json"),
                ),
            )
        if not manifest:
            return
        if not messagebox.askyesno(
            "Rollback transaction",
            "Restore all unchanged files recorded by this manifest?",
            parent=self.root,
        ):
            return
        manifest_path = Path(manifest)
        self.status_var.set("Validating hashes and rolling back…")

        def work() -> None:
            count = rollback_manifest(manifest_path)
            self._events.put(("rollback_done", count))

        self._start_worker("rollback", work)

    def _doctor(self) -> None:
        model = self.model_var.get().strip() or "llama3.2"
        self.status_var.set("Checking local prerequisites…")

        def work() -> None:
            tesseract = shutil.which("tesseract")
            poppler = shutil.which("pdftoppm")
            OllamaClient(base_url=OLLAMA_URL, model=model, timeout=10).ensure_model_available()
            details = [f"Ollama model {model}: ready"]
            details.append(f"Tesseract OCR: {tesseract}" if tesseract else "Tesseract OCR: missing")
            details.append(
                f"Poppler: {poppler}"
                if poppler
                else "Poppler: optional fallback (pypdfium2) will be used"
            )
            self._events.put(("doctor_done", "\n".join(details)))

        self._start_worker("doctor", work)

    def _cancel(self) -> None:
        if self._busy_kind == "preview":
            self._cancel_event.set()
            self.cancel_button.configure(state="disabled")
            self.status_var.set("Cancelling after the current document…")

    def _show_preview(self, result: PlanningResult, signature: tuple[object, ...]) -> None:
        self.tree.delete(*self.tree.get_children())
        self._plans = result.documents
        self._preview_signature = signature
        for item in result.documents:
            self.tree.insert(
                "",
                "end",
                values=(
                    str(item.source),
                    item.classification.category,
                    item.classification.document_date,
                    str(item.destination),
                    "OCR" if item.used_ocr else "Ready",
                ),
            )
        for failure in result.failures:
            self.tree.insert(
                "",
                "end",
                values=(str(failure.path), "—", "—", failure.message, "Error"),
                tags=("error",),
            )
        self.tree.tag_configure("error", foreground="#b00020")
        message = f"Previewed {len(result.documents)} document(s)"
        if result.failures:
            message += f"; {len(result.failures)} require attention"
        if result.warnings:
            message += f"; {len(result.warnings)} scan warning(s)"
        self.status_var.set(message + ". No files were changed.")
        if not result.documents:
            messagebox.showwarning(
                "Nothing to execute",
                "No supported documents could be planned. Review the error rows.",
                parent=self.root,
            )

    def _drain_events(self) -> None:
        try:
            while True:
                event, payload = self._events.get_nowait()
                if event == "progress":
                    index, total, name = payload  # type: ignore[misc]
                    self.status_var.set(f"Analyzing {index}/{total}: {name}")
                elif event == "preview_done":
                    result, signature = payload  # type: ignore[misc]
                    self._finish_worker()
                    self._show_preview(result, signature)
                elif event == "execute_done":
                    count, manifest = payload  # type: ignore[misc]
                    for item in self.tree.get_children():
                        values = list(self.tree.item(item, "values"))
                        if values and values[-1] != "Error":
                            values[-1] = "Completed"
                            self.tree.item(item, values=values)
                    self._plans = []
                    self._preview_signature = None
                    self._finish_worker()
                    self.status_var.set(f"Completed {count} operation(s). Manifest: {manifest}")
                    messagebox.showinfo(
                        "Document triage complete",
                        f"Completed {count} operation(s).\n\nRollback manifest:\n{manifest}",
                        parent=self.root,
                    )
                elif event == "rollback_done":
                    self._finish_worker()
                    count = int(payload)
                    self.status_var.set(f"Rolled back {count} operation(s).")
                    messagebox.showinfo(
                        "Rollback complete",
                        f"Rolled back {count} operation(s).",
                        parent=self.root,
                    )
                elif event == "doctor_done":
                    self._finish_worker()
                    self.status_var.set("Local setup check completed.")
                    messagebox.showinfo("Local setup", str(payload), parent=self.root)
                elif event == "cancelled":
                    self._finish_worker()
                    self.status_var.set("Preview cancelled. No files were changed.")
                elif event == "error":
                    self._finish_worker()
                    self.status_var.set("Operation failed. No unsafe overwrite was performed.")
                    messagebox.showerror("doc-triage error", str(payload), parent=self.root)
        except queue.Empty:
            pass
        self.root.after(100, self._drain_events)

    def _on_close(self) -> None:
        if self._busy_kind is not None:
            messagebox.showwarning(
                "Operation in progress",
                "Wait for the current operation to finish. Preview operations can be cancelled.",
                parent=self.root,
            )
            return
        self.root.destroy()


def main() -> None:
    """Launch the native desktop application."""
    try:
        root = tk.Tk()
    except tk.TclError as exc:  # pragma: no cover - requires a broken/headless Tk runtime
        print(f"Could not start doc-triage GUI: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    DocTriageGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
