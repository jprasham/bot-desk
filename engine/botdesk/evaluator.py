"""Evaluates the shared condition tree (rule.schema.json $defs/cond) against live indicators."""
from __future__ import annotations

from botdesk.indicators import Indicators

CMP = {"<": lambda a, b: a < b, "<=": lambda a, b: a <= b, ">": lambda a, b: a > b, ">=": lambda a, b: a >= b}


class Evaluator:
    def __init__(self, ind: Indicators, index_symbols: dict[str, str]):
        self.ind, self.index_symbols = ind, index_symbols

    def _symbol(self, ref: str, binding: dict) -> str | None:
        if ref in binding:
            return binding[ref]
        if ref in self.index_symbols:
            return self.index_symbols[ref]
        return ref if ":" in ref else None

    def _arg(self, a: dict, binding: dict, shift: int, missing: list):
        if "ref" in a:
            s = self._symbol(a["ref"], binding)
            if s is None:
                missing.append(f"unknown symbol {a['ref']}")
            return s
        if "tf" in a:
            return a["tf"]
        if "int" in a:
            return a["int"]
        return self.value(a, binding, shift, missing)

    def value(self, v: dict, binding: dict, shift: int, missing: list):
        if "num" in v:
            return float(v["num"])
        if "fn" in v:
            args = [self._arg(a, binding, shift, missing) for a in v["args"]]
            if any(x is None for x in args):
                return None
            out = self.ind.call(v["fn"], args, shift)
            if out is None:
                missing.append(f"{v['fn']}({', '.join(map(str, args))})")
            return out
        left, right = self.value(v["left"], binding, shift, missing), self.value(v["right"], binding, shift, missing)
        if left is None or right is None:
            return None
        if v["op"] == "/" and right == 0:
            missing.append("division by zero")
            return None
        return {"+": left + right, "-": left - right, "*": left * right, "/": left / right if right else None}[v["op"]]

    def cond(self, c: dict, binding: dict, shift: int = 0, missing: list | None = None) -> bool:
        """False when data is missing; `missing` collects what was unavailable (for the signal log)."""
        missing = missing if missing is not None else []
        op = c["op"]
        if op == "and":
            return all(self.cond(x, binding, shift, missing) for x in c["args"])
        if op == "or":
            return any(self.cond(x, binding, shift, missing) for x in c["args"])
        if op == "not":
            inner_missing: list = []
            r = self.cond(c["arg"], binding, shift, inner_missing)
            missing.extend(inner_missing)
            return False if inner_missing else not r
        left, right = self.value(c["left"], binding, shift, missing), self.value(c["right"], binding, shift, missing)
        if left is None or right is None:
            return False
        if op in CMP:
            return CMP[op](left, right)
        pl, pr = self.value(c["left"], binding, shift + 1, missing), self.value(c["right"], binding, shift + 1, missing)
        if pl is None or pr is None:
            return False
        return (pl <= pr and left > right) if op == "crosses_above" else (pl >= pr and left < right)
