"""Fyers data websocket -> (symbol, ts, fields) on a queue. Field names come from config feed_fields."""
from __future__ import annotations

import queue
import tempfile
import time


def map_fields(msg: dict, field_map: dict) -> dict:
    out = {}
    for key, cands in field_map.items():
        for c in cands:
            if c in msg and msg[c] is not None:
                out[key] = msg[c]
                break
    return out


class FyersFeed:
    def __init__(self, client_id: str, access_token: str, field_map: dict, log=print):
        self.q: queue.Queue = queue.Queue()
        self.field_map, self.log = field_map, log
        self.symbols: set[str] = set()
        self.errors: list[str] = []
        from fyers_apiv3.FyersWebsocket import data_ws
        self.sock = data_ws.FyersDataSocket(
            access_token=f"{client_id}:{access_token}", log_path=tempfile.mkdtemp(), litemode=False,
            write_to_file=False, reconnect=True, reconnect_retry=50,
            on_connect=self._on_connect, on_message=self._on_message, on_error=self._on_error, on_close=self._on_close)
        self.connected = False

    def start(self):
        self.sock.connect()

    def _on_connect(self):
        self.connected = True
        self.log("feed connected")
        if self.symbols:
            self.sock.subscribe(symbols=sorted(self.symbols), data_type="SymbolUpdate")

    def _on_message(self, msg):
        if not isinstance(msg, dict) or "symbol" not in msg:
            return
        f = map_fields(msg, self.field_map)
        ts = f.get("ts")
        self.q.put((msg["symbol"], int(ts) if ts else int(time.time()), f))

    def _on_error(self, m):
        self.errors.append(str(m)[:200])
        self.log(f"feed error: {str(m)[:200]}")

    def _on_close(self, m):
        self.connected = False
        self.log(f"feed closed: {str(m)[:200]}")

    def subscribe(self, symbols: list[str]):
        new = set(symbols)
        add, drop = new - self.symbols, self.symbols - new
        self.symbols = new
        if not self.connected:
            return
        if drop:
            self.sock.unsubscribe(symbols=sorted(drop), data_type="SymbolUpdate")
        if add:
            self.sock.subscribe(symbols=sorted(add), data_type="SymbolUpdate")

    def close(self):
        try:
            self.sock.close_connection()
        except Exception:
            pass
