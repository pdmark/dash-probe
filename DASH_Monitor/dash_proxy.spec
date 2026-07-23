# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec for dash_proxy.

Build (on Windows):
    pip install -r build-requirements.txt
    pyinstaller --clean --noconfirm dash_proxy.spec

Output layout (onedir):
    dist/dash_proxy/
        dash_proxy.exe          <- launch this
        dash_wall.html          <- served by the proxy at /
        dash_wall_v5.html
        dash_probe_77213.html
        dash_probe_77213_v5.html
        dash_compliance.html
        README.txt
        _internal/              <- bundled deps (PyInstaller managed)

At runtime, place `dash_streams.txt` next to dash_proxy.exe.  The exe will
read it via its default --streams path (resolved to the exe directory for
frozen builds).

Notes:
  * console=False (windowed).  dash_proxy.py redirects stdout/stderr to
    %LOCALAPPDATA%\dash_proxy\dash_proxy.log at startup when there is no
    attached console, so logs are still captured.
  * --top is disabled in this build because curses requires a real console.
    If you want --top, build a second variant with console=True.
"""

from PyInstaller.utils.hooks import collect_submodules

block_cipher = None

# aiohttp and its resolver/cookie helpers pull in modules via import_module;
# PyInstaller's static analysis misses some of them.  Collecting submodules
# is the safest way to cover resolver backends and compression plugins.
hiddenimports = []
hiddenimports += collect_submodules("aiohttp")
hiddenimports += collect_submodules("aiosignal")
hiddenimports += collect_submodules("frozenlist")
hiddenimports += collect_submodules("multidict")
hiddenimports += collect_submodules("yarl")
# windows-curses provides the stdlib `curses` module on Windows.
hiddenimports += ["curses", "_curses"]

# User-editable assets shipped alongside the exe (NOT inside _internal).
# They live at the top level of the dist folder so the static server in
# dash_proxy.py can find them via sys.executable's directory.
datas = [
    ("dash_wall.html", "."),
    ("dash_wall_v5.html", "."),
    ("dash_probe_77213.html", "."),
    ("dash_probe_77213_v5.html", "."),
    ("dash_compliance.html", "."),
    ("README.txt", "."),
]

a = Analysis(
    ["dash_proxy.py"],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # uvloop is POSIX-only; dash_proxy.py imports it inside try/except,
        # but excluding it here keeps the bundle smaller and avoids warnings.
        "uvloop",
        # Tkinter is not used.
        "tkinter",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="dash_proxy",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,                 # UPX often breaks aiohttp wheels; keep off.
    console=False,             # windowed build (no console popup)
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    # icon="dash_proxy.ico",   # uncomment and ship an .ico if desired
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="dash_proxy",
)
