# PyInstaller spec: one-file, windowed Windows EXE.
# Build on Windows:  pyinstaller --clean --noconfirm GroupFilesPro.spec
from PyInstaller.utils.hooks import collect_all

playwright_datas, playwright_binaries, playwright_hidden = collect_all("playwright")

a = Analysis(
    ["app.py"],
    pathex=[],
    binaries=playwright_binaries,
    datas=[("assets", "assets")] + playwright_datas,
    hiddenimports=playwright_hidden,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="GroupFilesPro",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon="assets/icon.ico",
)
