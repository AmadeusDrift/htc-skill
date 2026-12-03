"""Load helpers from exactly the skills bundled with this server."""
import importlib.util
from pathlib import Path


def copy_version(payload, batch_id):
    script = Path(__file__).resolve().parents[1] / "skills/htc-pod-production/scripts/listing_copy_handoff.py"
    spec = importlib.util.spec_from_file_location("htc_bundled_listing_copy", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.validate(payload, batch_id)
