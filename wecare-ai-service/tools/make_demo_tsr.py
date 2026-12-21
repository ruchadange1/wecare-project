"""Create a small SYNTHETIC TSR bundle for testing ingestion when no real TSR is at hand.
It contains invented events (watchdog reset, NIC link down, a crash dump) - not customer data.

    python -m tools.make_demo_tsr        ->  demo\\TSR20260801120000_DEMO001.pl.zip
"""
from pathlib import Path

from tests.tsr_factory import make_tsr

if __name__ == "__main__":
    out = Path("demo")
    out.mkdir(exist_ok=True)
    print(make_tsr(out, "TSR20260801120000_DEMO001.pl.zip"))
