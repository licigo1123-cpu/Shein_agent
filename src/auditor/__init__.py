import sys
from pathlib import Path

sys.dont_write_bytecode = True  # never write __pycache__ into frozen build directories
VENDOR = Path(__file__).resolve().parent / "vendor"
if str(VENDOR) not in sys.path:
    sys.path.insert(0, str(VENDOR))

AGENT_VERSION = "1.0.0"
PROTOCOL_VERSION = "1.3.1"
