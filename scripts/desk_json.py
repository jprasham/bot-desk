"""config/desk.yaml -> supabase/functions/_shared/desk.json (bundled into the edge functions).
The YAML stays the only source; the JSON is generated at deploy time and git-ignored."""
import json
from pathlib import Path

import yaml

root = Path(__file__).resolve().parents[1]
cfg = yaml.safe_load((root / "config" / "desk.yaml").read_text(encoding="utf-8"))
out = root / "supabase" / "functions" / "_shared" / "desk.json"
out.write_text(json.dumps(cfg, indent=1), encoding="utf-8")
print(f"wrote {out.relative_to(root)}")
