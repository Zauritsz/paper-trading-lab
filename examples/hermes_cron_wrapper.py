"""Example wrapper for schedulers that can only run a script file (e.g. the Hermes agent's `--script` cron jobs).

Any scheduler works: cron, Windows Task Scheduler, systemd timers. Just run `python paper_engine.py` every 5 minutes.
Edit REPO to point at your checkout. Prints nothing when idle (empty output = silent run)."""
import runpy
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent  # or set an absolute path
sys.path.insert(0, str(REPO))
sys.argv = ["paper_engine.py"]
runpy.run_path(str(REPO / "paper_engine.py"), run_name="__main__")
