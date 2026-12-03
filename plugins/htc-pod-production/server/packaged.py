"""Load helpers from exactly the skills bundled with this server."""
import importlib.util
from functools import lru_cache
from pathlib import Path


def copy_version(payload, batch_id):
    script = Path(__file__).resolve().parents[1] / "skills/htc-pod-production/scripts/listing_copy_handoff.py"
    spec = importlib.util.spec_from_file_location("htc_bundled_listing_copy", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.validate(payload, batch_id)

@lru_cache(maxsize=1)
def filename_rules():
    import sys
    scripts = Path(__file__).resolve().parents[1] / "skills/htc-listing-workflow/scripts"
    sys.path.insert(0, str(scripts))
    try:
        from name_artwork import FilenameRules
        return FilenameRules()
    finally:
        sys.path.remove(str(scripts))


@lru_cache(maxsize=8192)
def check_keyword(keyword):
    hits = filename_rules().inspect(keyword)["blocked"]
    if hits:
        raise ValueError(f"图片命名 {keyword!r} 命中避用词 {', '.join(hits)}，请按图改名并复扫")
