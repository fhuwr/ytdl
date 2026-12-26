import os
import runpy
import sys

sys.dont_write_bytecode = True
base = os.path.dirname(sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__))
scripts = os.path.join(base, "scripts")
sys.path.insert(0, scripts)
runpy.run_path(os.path.join(scripts, "gui.py"), run_name="__main__")
