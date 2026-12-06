"""Unit tests. The service modules live in app/ and import each other by bare name, as they do in the image."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
