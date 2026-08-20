# PyInstaller spec for the KlarFold / doc-triage desktop app.
# Build with:  pyinstaller packaging/DocTriage.spec --noconfirm
from PyInstaller.utils.hooks import collect_all

datas, binaries, hiddenimports = [], [], []

# Packages that ship native binaries or use dynamic imports PyInstaller can miss.
for pkg in ("pypdfium2", "pypdfium2_raw", "pydantic", "pydantic_core", "pypdf", "PIL"):
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception:
        pass

hiddenimports += ["pytesseract", "httpx", "doc_triage"]

a = Analysis(
    ["klarfold_launcher.py"],
    pathex=[".."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["pytest", "ruff"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="DocTriage",
    debug=False,
    strip=False,
    upx=False,
    console=False,  # windowed app, no console window
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="DocTriage",
)
