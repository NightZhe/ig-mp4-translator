"""用法：python -m pipeline <download|transcribe|translate|render>"""
import importlib
import sys

from .common import run_stage

STAGES = ("download", "transcribe", "translate", "render")

if __name__ == "__main__":
    stage = sys.argv[1] if len(sys.argv) > 1 else ""
    if stage not in STAGES:
        sys.exit(__doc__)
    run_stage(stage, importlib.import_module(f".{stage}", __package__).main)
