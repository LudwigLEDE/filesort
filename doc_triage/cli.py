"""Typer commands and Rich terminal presentation for doc-triage."""

from __future__ import annotations

import shutil
from pathlib import Path
from urllib.parse import urlparse

import typer
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.table import Table
from rich.text import Text

from doc_triage import __version__
from doc_triage.audit import write_audit_reports
from doc_triage.cache import CacheError, TriageCache
from doc_triage.file_ops import (
    FileOperationError,
    create_operations,
    default_manifest_path,
    execute_operations,
    rollback_manifest,
)
from doc_triage.llm import OllamaClient, OllamaError
from doc_triage.parser import available_ocr_languages, normalize_ocr_language
from doc_triage.paths import default_cache_path, default_rules_path
from doc_triage.rules import RulesError, write_example_rules
from doc_triage.service import (
    PlannedDocument,
    PlanningCancelled,
    PlanningOptions,
    TriageServiceError,
    default_output_root,
    discover_documents,
    plan_documents,
)

app = typer.Typer(
    name="doc-triage",
    help="Privately classify and organize documents with a local Ollama model.",
    no_args_is_help=True,
    add_completion=False,
    rich_markup_mode="rich",
)
console = Console()
error_console = Console(stderr=True)


def _version_callback(value: bool) -> None:
    if value:
        console.print(f"doc-triage {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(
        False,
        "--version",
        callback=_version_callback,
        is_eager=True,
        help="Show the installed version and exit.",
    ),
) -> None:
    """Run all document analysis locally; no cloud service is used."""
    del version


def _validate_local_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in {
        "localhost",
        "127.0.0.1",
        "::1",
    }:
        raise typer.BadParameter(
            "--ollama-url must use localhost, 127.0.0.1, or ::1 to protect document privacy"
        )


def _show_plan(documents: list[PlannedDocument], *, copy: bool) -> None:
    table = Table(title="Document triage plan", show_lines=True, expand=True)
    table.add_column("Operation", style="cyan", no_wrap=True)
    table.add_column("Original path", style="yellow", overflow="fold")
    table.add_column("Confidence", no_wrap=True)
    table.add_column("Proposed path", style="green", overflow="fold")
    label = "COPY" if copy else "MOVE"
    for item in documents:
        operation = "DUPLICATE" if item.duplicate_of else label
        confidence_style = {
            "High": "green",
            "Medium": "yellow",
            "Low": "red",
        }.get(item.confidence_label, "white")
        destination = (
            f"Exact duplicate of {item.duplicate_of}"
            if item.duplicate_of
            else str(item.destination)
        )
        table.add_row(
            operation,
            Text(str(item.source)),
            Text(f"{item.confidence:.0%} {item.confidence_label}", style=confidence_style),
            Text(destination),
        )
    console.print(table)


def _show_errors(errors: list[tuple[Path, str]]) -> None:
    if not errors:
        return
    table = Table(title="Files requiring attention", show_lines=True, style="red")
    table.add_column("File", overflow="fold")
    table.add_column("Error", overflow="fold")
    for path, message in errors:
        table.add_row(Text(str(path)), Text(message))
    error_console.print(table)


@app.command()
def triage(
    source: Path = typer.Argument(
        ...,
        exists=True,
        readable=True,
        resolve_path=True,
        help="A document or directory to triage.",
    ),
    output: Path | None = typer.Option(
        None,
        "--output",
        "-o",
        help="Destination root. Defaults to an Organized folder beside/inside SOURCE.",
    ),
    dry_run: bool = typer.Option(
        True,
        "--dry-run/--execute",
        help="Preview changes (default), or execute them and write a manifest.",
    ),
    copy: bool = typer.Option(
        False,
        "--copy",
        help="Copy files instead of moving them when --execute is used.",
    ),
    group_by_entity: bool = typer.Option(
        True,
        "--group-by-entity/--no-group-by-entity",
        help="Create a company/sender subfolder inside each category.",
    ),
    recursive: bool = typer.Option(
        True,
        "--recursive/--no-recursive",
        help="Scan subdirectories.",
    ),
    include_hidden: bool = typer.Option(False, help="Include hidden files and directories."),
    model: str = typer.Option("llama3.2", help="Installed Ollama model name."),
    ollama_url: str = typer.Option(
        "http://localhost:11434", help="Loopback-only Ollama API endpoint."
    ),
    ocr_language: str = typer.Option(
        "eng",
        "--ocr-language",
        help="OCR language: eng, de/deu, or combined eng+de.",
    ),
    max_file_mb: int = typer.Option(
        100, min=1, max=10_000, help="Skip files larger than this many MiB."
    ),
    manifest_dir: Path | None = typer.Option(
        None,
        help="Directory for the execution manifest. Defaults to the source directory.",
    ),
    cache: bool = typer.Option(
        True,
        "--cache/--no-cache",
        help="Reuse private local classifications and remembered corrections.",
    ),
    rules: Path | None = typer.Option(
        None,
        "--rules",
        help="JSON file containing validated custom routing rules.",
    ),
) -> None:
    """Classify documents, preview safe names, and optionally organize them."""
    _validate_local_url(ollama_url)
    source = source.resolve(strict=True)
    if output is None:
        output_root = default_output_root(source)
    else:
        output_root = output.expanduser().resolve(strict=False)
    if output_root.exists() and not output_root.is_dir():
        raise typer.BadParameter(f"output is not a directory: {output_root}")
    rules_path = rules.expanduser().resolve(strict=False) if rules else default_rules_path()
    if rules is not None and not rules_path.is_file():
        raise typer.BadParameter(f"rules file does not exist: {rules_path}")
    if rules is None and not rules_path.exists():
        rules_path = None

    try:
        documents, scan_warnings = discover_documents(
            source,
            output_root=output_root,
            recursive=recursive,
            include_hidden=include_hidden,
        )
    except TriageServiceError as exc:
        raise typer.BadParameter(str(exc)) from exc
    for warning in scan_warnings:
        error_console.print(f"[yellow]Warning:[/yellow] {warning}")
    if not documents:
        console.print("[yellow]No supported documents found.[/yellow]")
        raise typer.Exit(code=1)

    client = OllamaClient(base_url=ollama_url, model=model)
    try:
        with console.status(f"Checking local Ollama model [bold]{model}[/bold]…"):
            client.ensure_model_available()
    except OllamaError as exc:
        error_console.print(f"[bold red]Ollama error:[/bold red] {exc}")
        raise typer.Exit(code=2) from exc

    progress = Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=console,
        transient=True,
    )
    with progress:
        task = progress.add_task("Preparing documents…", total=None)
        try:
            result = plan_documents(
                source,
                output_root=output_root,
                client=client,
                options=PlanningOptions(
                    recursive=recursive,
                    include_hidden=include_hidden,
                    ocr_language=ocr_language,
                    max_file_mb=max_file_mb,
                    group_by_entity=group_by_entity,
                    cache_path=default_cache_path() if cache else None,
                    rules_path=rules_path,
                ),
                discovered_documents=documents,
                on_progress=lambda index, total, path: progress.update(
                    task, description=f"Analyzing {index}/{total}: {path.name}"
                ),
            )
        except PlanningCancelled as exc:  # pragma: no cover - CLI has no cancel control
            raise typer.Exit(code=130) from exc
        except (OllamaError, TriageServiceError) as exc:
            error_console.print(f"[bold red]Planning error:[/bold red] {exc}")
            raise typer.Exit(code=2) from exc

    plans = result.paths
    errors = [(failure.path, failure.message) for failure in result.failures]

    _show_plan(result.documents, copy=copy)
    _show_errors(errors)
    if not plans:
        error_console.print("[bold red]No files could be planned.[/bold red]")
        raise typer.Exit(code=1)

    if dry_run:
        console.print(
            "[bold cyan]Dry run:[/bold cyan] no files or directories were changed. "
            "Re-run with [bold]--execute[/bold] to apply this plan."
        )
    else:
        base = (
            manifest_dir.expanduser().resolve(strict=False)
            if manifest_dir is not None
            else (source if source.is_dir() else source.parent)
        )
        manifest_path = default_manifest_path(base)
        try:
            with console.status("Hashing files and executing transaction…"):
                operations = create_operations(plans, copy=copy)
                execute_operations(operations, manifest_path)
                audit_json, audit_html = write_audit_reports(
                    result,
                    directory=base,
                    mode="copy" if copy else "move",
                    manifest=manifest_path,
                )
        except (OSError, FileOperationError) as exc:
            error_console.print(f"[bold red]Transaction failed:[/bold red] {exc}")
            if manifest_path.exists():
                error_console.print(Text(f"Manifest: {manifest_path}"))
            raise typer.Exit(code=2) from exc
        console.print(f"[bold green]Completed {len(plans)} operation(s).[/bold green]")
        console.print("Rollback manifest:", Text(str(manifest_path)))
        console.print("Audit report:", Text(str(audit_html)))
        console.print("Audit data:", Text(str(audit_json)))

    if errors:
        raise typer.Exit(code=1)


@app.command()
def rollback(
    manifest: Path = typer.Option(
        ...,
        "--manifest",
        "-m",
        exists=True,
        file_okay=True,
        dir_okay=False,
        readable=True,
        resolve_path=True,
        help="Manifest generated by an executed triage transaction.",
    ),
) -> None:
    """Safely restore moved files, or remove copies, using a transaction manifest."""
    try:
        with console.status("Validating hashes and rolling back…"):
            count = rollback_manifest(manifest)
    except (OSError, FileOperationError) as exc:
        error_console.print(f"[bold red]Rollback failed:[/bold red] {exc}")
        raise typer.Exit(code=2) from exc
    if count:
        console.print(f"[bold green]Rolled back {count} operation(s).[/bold green]")
    else:
        console.print("[yellow]This transaction was already rolled back.[/yellow]")


@app.command()
def doctor(
    model: str = typer.Option("llama3.2", help="Ollama model to check."),
    ollama_url: str = typer.Option("http://localhost:11434", help="Loopback Ollama endpoint."),
    ocr_language: str = typer.Option(
        "eng", "--ocr-language", help="OCR language to check: eng, de, or eng+de."
    ),
) -> None:
    """Check local OCR, PDF rendering, and Ollama prerequisites."""
    _validate_local_url(ollama_url)
    table = Table(title="doc-triage local prerequisites")
    table.add_column("Component")
    table.add_column("Status")
    table.add_column("Details", overflow="fold")

    tesseract = shutil.which("tesseract")
    requested_languages = set(normalize_ocr_language(ocr_language).split("+"))
    installed_languages = available_ocr_languages() if tesseract else set()
    missing_languages = requested_languages - installed_languages
    if not tesseract:
        tesseract_details = "Install with: brew install tesseract"
    elif missing_languages:
        missing = ", ".join(sorted(missing_languages))
        tesseract_details = (
            f"Missing language data: {missing}; install with: brew install tesseract-lang"
        )
    else:
        installed = ", ".join(sorted(installed_languages))
        tesseract_details = f"{tesseract}; installed languages: {installed}"
    table.add_row(
        "Tesseract OCR",
        "OK" if tesseract and not missing_languages else "MISSING",
        tesseract_details,
    )
    pdftoppm = shutil.which("pdftoppm")
    table.add_row(
        "Poppler",
        "OK" if pdftoppm else "OPTIONAL",
        pdftoppm or "pypdfium2 fallback is installed; Poppler: brew install poppler",
    )
    try:
        OllamaClient(base_url=ollama_url, model=model, timeout=10).ensure_model_available()
        table.add_row("Ollama", "OK", f"Local model {model!r} is available")
        ollama_ok = True
    except OllamaError as exc:
        table.add_row("Ollama", "ERROR", str(exc))
        ollama_ok = False
    console.print(table)
    if not tesseract or missing_languages or not ollama_ok:
        raise typer.Exit(code=1)


@app.command("init-rules")
def init_rules(
    path: Path | None = typer.Option(
        None,
        "--path",
        help="Destination for an editable example rules file.",
    ),
    force: bool = typer.Option(False, "--force", help="Replace an existing rules file."),
) -> None:
    """Create a validated custom-rules template."""
    target = (path or default_rules_path()).expanduser().resolve(strict=False)
    if target.exists() and not force:
        error_console.print(f"[yellow]Rules file already exists:[/yellow] {target}")
        raise typer.Exit(code=1)
    try:
        write_example_rules(target)
    except (OSError, RulesError) as exc:
        error_console.print(f"[bold red]Could not create rules:[/bold red] {exc}")
        raise typer.Exit(code=2) from exc
    console.print("Created rules template:", Text(str(target)))


@app.command("cache-info")
def cache_info() -> None:
    """Show private local cache and correction-memory statistics."""
    path = default_cache_path()
    try:
        with TriageCache(path) as cache:
            stats = cache.stats()
    except CacheError as exc:
        error_console.print(f"[bold red]Cache error:[/bold red] {exc}")
        raise typer.Exit(code=2) from exc
    table = Table(title="KlarFold local memory")
    table.add_column("Database")
    table.add_column("Classifications", justify="right")
    table.add_column("Corrections", justify="right")
    table.add_row(str(path), str(stats["classifications"]), str(stats["corrections"]))
    console.print(table)
