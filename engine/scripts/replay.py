"""Replay a recorded day through the same engine (spec: one code path, two data sources).

python engine/scripts/replay.py --ticks 2026-12-02/am.csv.gz --day 2026-12-02
Reads strategies / instruments / controls from Supabase (read-only), writes nothing back, and prints
the fills so they can be compared with that day's paper fills.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import io
import os
import sys
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from botdesk import config  # noqa: E402
from botdesk.engine import Engine  # noqa: E402
from botdesk.replay import replay_rows  # noqa: E402
from botdesk.store import MemoryStore, SupabaseStore  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ticks", required=True, help="object path in the 'ticks' bucket, or a local .csv.gz")
    ap.add_argument("--day", required=True)
    args = ap.parse_args()
    cfg = config.load()
    key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    live = SupabaseStore(cfg["supabase"]["url"], key)

    if Path(args.ticks).exists():
        raw = Path(args.ticks).read_bytes()
    else:
        r = requests.get(f"{cfg['supabase']['url']}/storage/v1/object/ticks/{args.ticks}",
                         headers={"Authorization": f"Bearer {key}", "apikey": key}, timeout=120)
        r.raise_for_status()
        raw = r.content
    rows = list(csv.DictReader(io.StringIO(gzip.decompress(raw).decode())))

    strategies = live.load_strategies(args.day)
    names = sorted({u for s in strategies for u in s["rule"]["instrument"]["underlyings"]})
    mem = MemoryStore(controls=live.load_controls(), strategies=strategies, instruments=live.load_instruments(names),
                      sector_map=live.load_sector_map(), ban_list=live.load_ban_list(args.day))
    eng = Engine(cfg, mem, args.day, "replay")
    eng.start(int(rows[0]["ts"]) - 1)
    replay_rows(eng, rows)
    eng.shutdown()
    for f in mem.fills:
        print(f["ts"], f["strategy_id"], f["symbol"], f["side"], f["qty"], f["price"], f.get("exit_reason") or "entry")
    print(f"{len(mem.fills)} fills, desk realized ₹{sum(b.realized for b in eng.bots.values()):,.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
