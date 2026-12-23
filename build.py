# -*- coding: utf-8 -*-
"""Build the standalone exe: python build.py"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
cmd = [sys.executable, "-m", "PyInstaller",
       "--noconfirm", "--onefile", "--noconsole", "--uac-admin",
       "--name", "TaskManagerPlus", "--icon", "app.ico",
       "--distpath", ".", "--workpath", "_build", "--specpath", ".",
       "app_native.py"]
print(">", " ".join(cmd), flush=True)
sys.exit(subprocess.call(cmd, cwd=ROOT))
