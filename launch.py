#!/usr/bin/env python3
"""Launch the original local studio bridge without redeploying GPU workers."""
import pathlib
import runpy
import sys

root = pathlib.Path(__file__).resolve().parent
sys.argv = [str(root / "local_bridge.py"), str(root / "hosted-media-studio-v3.1.html"), *sys.argv[1:]]
runpy.run_path(str(root / "local_bridge.py"), run_name="__main__")
