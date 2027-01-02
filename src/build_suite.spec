# -*- mode: python ; coding: utf-8 -*-
import os

BASE = os.path.abspath(os.getcwd())

a = Analysis(
    ['launcher.py'],
    pathex=[BASE],
    binaries=[],
    datas=[
        ('web/index.html', 'web'),
        ('web/docu.html', 'web'),
        ('web/compress.html', 'web'),
        ('web/client.html', 'web'),
        ('web/widget.html', 'web'),
        ('web/reverse.html', 'web'),
        ('detect.html', '.'),
        ('config.seed.json', '.'),
        ('watch.seed.json', '.'),
        ('online_sources.json', '.'),
    ],
    hiddenimports=['bili_detect', 'toolbox_server', 'imageio_ffmpeg'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'unittest', 'pydoc_data', 'PyQt5', 'PySide2', 'matplotlib',
              'numpy', 'pandas', 'scipy', 'PIL', 'pytest', 'setuptools', 'pip', 'wheel'],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='B站工具箱',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    icon='app.ico',
)
