# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
import sys

block_cipher = None

datas = [
    ('ui', 'ui'),
    ('assets', 'assets'),
]

hiddenimports = [
    'uvicorn',
    'uvicorn.logging',
    'uvicorn.loops',
    'uvicorn.loops.auto',
    'uvicorn.protocols',
    'uvicorn.protocols.http',
    'uvicorn.protocols.http.auto',
    'uvicorn.protocols.http.h11_impl',
    'uvicorn.protocols.websockets',
    'uvicorn.protocols.websockets.auto',
    'uvicorn.lifespan',
    'uvicorn.lifespan.on',
    'webview',
    'webview.platforms.winforms',
    'clr',
    'clr_loader',
    'pythonnet',
    'pythoncom',
    'pywintypes',
    'win32com',
    'win32com.server.policy',
    'win32com.shell',
    'win32com.shell.shell',
    'win32com.shell.shellcon',
    'win32pdh',
    'psutil',
    'fastapi',
    'starlette',
    'starlette.staticfiles',
    'starlette.responses',
    'pydantic',
    'core.version',
    'core.lifecycle',
    'core.processes',
    'core.startup',
    'core.uninstaller',
    'core.trash',
    'core.repair',
    'core.manager',
    'core.battery',
    'core.tray',
    'core.game_monitor',
    'core.fps_capture',
    'core.software_updater',
    'email.mime.text',
    'email.mime.multipart',
]

a = Analysis(
    ['app.py'],
    pathex=['.'],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'matplotlib', 'scipy', 'numpy', 'IPython'],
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
    name='PulsePC',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='assets/pulsepc.ico',
    uac_admin=True,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='PulsePC',
)
