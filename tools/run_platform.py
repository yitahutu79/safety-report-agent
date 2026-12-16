"""Single user-facing platform; private workers are managed automatically."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from safety_report.platform_server import main

if __name__ == '__main__':
    main()
