"""Write the config.toml that the adapter makes from a manifest."""

import json
import sys
from pathlib import Path

from adapter import load
from host_engine import AdapterContext

manifest, output = map(Path, sys.argv[1:])
output.write_text(load(json.loads(manifest.read_text()), AdapterContext()).config_text())
