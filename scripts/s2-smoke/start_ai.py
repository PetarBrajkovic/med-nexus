import os
from pathlib import Path
import runpy
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ai-service"))
from app import ollama

ollama.OLLAMA_URL = os.environ["S2_OLLAMA_URL"]
runpy.run_module("app", run_name="__main__")
