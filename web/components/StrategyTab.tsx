"use client";
import { FunctionsHttpError } from "@supabase/supabase-js";
import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import type { Live } from "@/lib/live";
import { entryLines, exitSummary, instrumentSummary, sizeSummary } from "@/lib/rule";
import { desk, supabase } from "@/lib/supabase";

type IType = "equity" | "future" | "option";
interface Leg { right: "CE" | "PE"; action: "buy" | "sell"; expiry: string; strike: { mode: string; value: number }; ratio: number }
interface Finding { level: "red" | "amber"; code: string; path: string; message: string }
interface ParseResult { id: string; rule: Record<string, unknown> & { name: string; defaults_applied?: string[] }; check: { status: "red" | "amber" | "pass"; findings: Finding[] } }

const EXAMPLES: Record<IType, string> = {
  future: "If a stock lags its sector index by more than 0.8% over 15 min, go long 1 lot. Target 0.6%, stop 0.4%, close after 20 min.",
  equity: "Buy 25 shares when price crosses above VWAP after 09:45 and the stock is up more than 0.5% on the day. Stop 0.7%, target 1.4%, square off 15:10.",
  option: "When India VIX is below 13 at 09:30, sell the ATM straddle on NIFTY current week, 1 lot. Stop at 30% of premium, close after 90 min.",
};

async function invoke<T>(fn: string, body: Record<string, unknown>): Promise<{ data?: T; error?: string; status?: number; payload?: Record<string, unknown> }> {
  const { data, error } = await supabase.functions.invoke(fn, { body });
  if (!error) return { data: data as T };
  if (error instanceof FunctionsHttpError) {
    const payload = await error.context.json().catch(() => ({}));
    return { error: payload.error ?? error.message, status: error.context.status, payload };
  }
  return { error: error.message };
}

function UnderlyingPicker({ type, exchange, value, onChange }: { type: IType; exchange: string; value: string[]; onChange: (v: string[]) => void }) {
  const [q, setQ] = useState("");
  const [opts, setOpts] = useState<string[]>([]);
  const [loaded, setLoaded] = useState<boolean | null>(null);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const term = q.trim().toUpperCase();
    if (!term) { setOpts([]); return; }
    const t = setTimeout(async () => {
      const { data } = await supabase.from("instruments").select("underlying").eq("type", type).eq("exchange", exchange)
        .ilike("underlying", `${term}%`).order("underlying").limit(400);
      const u = [...new Set((data ?? []).map((r: { underlying: string }) => r.underlying))].slice(0, 15);
      setOpts(u);
      if (loaded === null) {
        const { count } = await supabase.from("instruments").select("symbol", { count: "exact", head: true });
        setLoaded((count ?? 0) > 0);
      }
    }, 200);
    return () => clearTimeout(t);
  }, [q, type, exchange, loaded]);
  const add = (u: string) => { const v = u.trim().toUpperCase(); if (v && !value.includes(v) && /^[A-Z0-9&_-]{1,30}$/.test(v)) onChange([...value, v]); setQ(""); };
  return (
    <div style={{ position: "relative" }} ref={box}>
      <div className="row" style={{ gap: 4 }}>
        {value.map((u) => <span key={u} className="chip">{u}<button onClick={() => onChange(value.filter((x) => x !== u))}>×</button></span>)}
        <input type="text" value={q} placeholder={type === "option" || type === "future" ? "NIFTY, HDFCBANK…" : "RELIANCE…"}
               onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => e.key === "Enter" && add(q)} style={{ minWidth: 180 }} />
      </div>
      {opts.length > 0 && <div className="suggest">{opts.map((o) => <div key={o} onClick={() => add(o)}>{o}</div>)}</div>}
      {loaded === false && <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>Today’s instrument list isn’t loaded yet (the morning run loads it) — names are checked when you parse.</div>}
    </div>
  );
}

export function StrategyTab({ live, isPm, onSaved }: { live: Live; isPm: boolean; onSaved: (id: string) => void }) {
  const [editId, setEditId] = useState<string>("");
  const [type, setType] = useState<IType>("future");
  const [exchange, setExchange] = useState<"NSE" | "BSE">("NSE");
  const [unds, setUnds] = useState<string[]>([]);
  const [allFno, setAllFno] = useState(false);
  const [product, setProduct] = useState<"intraday" | "delivery">("intraday");
  const [fexp, setFexp] = useState("near");
  const [legs, setLegs] = useState<Leg[]>([]);
  const [capital, setCapital] = useState<string>("");
  const [text, setText] = useState("");
  const [busy, setBusy] = useState<"parse" | "save" | null>(null);
  const [res, setRes] = useState<ParseResult | null>(null);
  const [name, setName] = useState("");
  const [owner, setOwner] = useState(() => { try { return localStorage.getItem("botdesk.owner") ?? ""; } catch { return ""; } });
  const [confirm, setConfirm] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);

  const loadExisting = (id: string) => {
    setEditId(id); setRes(null); setSaved(null); setErr(null);
    const v = live.versions[id];
    if (!v) return;
    const i = v.rule.instrument as { type: IType; exchange: "NSE" | "BSE"; underlyings?: string[]; universe?: string; product?: "intraday" | "delivery"; future_expiry?: string; legs?: Leg[] };
    setType(i.type); setExchange(i.exchange); setUnds(i.underlyings ?? []); setAllFno(i.universe === "fno_stocks"); setProduct(i.product ?? "intraday");
    setFexp(i.future_expiry ?? "near"); setLegs(i.legs ?? []); setText(v.rule_text);
    setCapital(String((v.rule.size as { capital_inr?: number })?.capital_inr ?? ""));
    const st = live.strategies.find((s) => s.id === id);
    setName(st?.name ?? "");
    if (st?.owner_name) setOwner(st.owner_name);
  };

  const universeOk = allFno && type !== "option" && exchange === "NSE";
  const picked = useMemo(() => ({
    type, exchange, underlyings: universeOk ? [] : unds, ...(universeOk ? { universe: "fno_stocks" } : {}),
    ...(type === "equity" ? { product } : {}), ...(type === "future" ? { future_expiry: fexp } : {}),
    ...(type === "option" && legs.length ? { legs } : {}),
    ...(Number(capital) > 0 ? { capital_inr: Number(capital) } : {}),
  }), [type, exchange, unds, universeOk, product, fexp, legs, capital]);

  const parse = async () => {
    setBusy("parse"); setErr(null); setRes(null); setSaved(null); setConfirm(false);
    const r = await invoke<ParseResult>("parse-strategy", { instrument: picked, rule_text: text });
    setBusy(null);
    if (r.error) { setErr(r.error); return; }
    setRes(r.data!);
    if (!editId) setName(r.data!.rule.name);
  };
  const save = async () => {
    if (!res) return;
    setBusy("save"); setErr(null);
    const r = await invoke<{ strategy: { id: string; name: string }; version: { version: number; effective_from: string } }>(
      "save-strategy", { parse_request_id: res.id, name, owner_name: owner.trim(), strategy_id: editId || undefined, confirm_amber: confirm });
    try { localStorage.setItem("botdesk.owner", owner.trim()); } catch { /* storage unavailable */ }
    setBusy(null);
    if (r.error) {
      setErr(r.error);
      const chk = r.payload?.check as ParseResult["check"] | undefined;
      if (chk) setRes({ ...res, check: chk });
      return;
    }
    setSaved(`${r.data!.strategy.name} v${r.data!.version.version} saved — trades from ${r.data!.version.effective_from}.`);
    live.reload();
    setTimeout(() => onSaved(r.data!.strategy.id), 1200);
  };

  const o = desk.instruments.option;
  const legRow = (l: Leg, i: number) => {
    const set = (p: Partial<Leg>) => setLegs(legs.map((x, j) => (j === i ? { ...x, ...p } : x)));
    return (
      <div key={i} className="row" style={{ gap: 6, marginTop: 6 }}>
        <select value={l.action} onChange={(e) => set({ action: e.target.value as Leg["action"] })}><option>buy</option><option>sell</option></select>
        <input type="number" min={1} max={10} value={l.ratio} onChange={(e) => set({ ratio: Number(e.target.value) })} style={{ width: 56 }} />×
        <select value={l.right} onChange={(e) => set({ right: e.target.value as Leg["right"] })}>{o.rights.map((r: string) => <option key={r}>{r}</option>)}</select>
        <select value={l.expiry} onChange={(e) => set({ expiry: e.target.value })}>{o.expiries.map((x: string) => <option key={x} value={x}>{x.replace("_", " ")}</option>)}</select>
        <select value={l.strike.mode} onChange={(e) => set({ strike: { ...l.strike, mode: e.target.value } })}>
          {o.strike_modes.map((m: string) => <option key={m} value={m}>{m.replace("_", " ")}</option>)}</select>
        <input type="number" step="any" value={l.strike.value} onChange={(e) => set({ strike: { ...l.strike, value: Number(e.target.value) } })} style={{ width: 90 }} />
        <button className="btn ghost" onClick={() => setLegs(legs.filter((_, j) => j !== i))}>remove</button>
      </div>
    );
  };

  const reds = res?.check.findings.filter((f) => f.level === "red") ?? [];
  const ambers = res?.check.findings.filter((f) => f.level === "amber") ?? [];
  const r = res?.rule as Record<string, any> | undefined; // eslint-disable-line @typescript-eslint/no-explicit-any

  return (
    <div className="grid g2">
      <div className="grid" style={{ gap: 12, alignContent: "start" }}>
        <div className="card">
          <h3>1 · Instrument</h3>
          <div className="grid" style={{ gap: 12 }}>
            <div className="row">
              <div><div className="lbl">Edit existing</div>
                <select value={editId} onChange={(e) => (e.target.value ? loadExisting(e.target.value) : setEditId(""))}>
                  <option value="">— new strategy —</option>
                  {live.strategies.filter((s) => s.stage !== "retired").map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
                </select></div>
              <div><div className="lbl">Type</div><div className="pills">
                {(["equity", "future", "option"] as IType[]).map((t) =>
                  <button key={t} className={`pill ${type === t ? "on" : ""}`} onClick={() => { setType(t); setRes(null); }}>{t === "future" ? "Futures" : t === "option" ? "Options" : "Equity"}</button>)}
              </div></div>
              <div><div className="lbl">Exchange</div><div className="pills">
                {(["NSE", "BSE"] as const).map((x) => <button key={x} className={`pill ${exchange === x ? "on" : ""}`} onClick={() => setExchange(x)}>{x}</button>)}
              </div></div>
            </div>
            <div><div className="lbl">Strategy owner</div>
              <input type="text" value={owner} maxLength={60} onChange={(e) => setOwner(e.target.value)} placeholder="Your name" style={{ width: 240 }} />
              <span className="muted" style={{ marginLeft: 8, fontSize: 12 }}>Shown on the desk card and in every log.</span></div>
            <div><div className="lbl">Capital for this strategy (₹)</div>
              <input type="number" min={1} step="any" value={capital} onChange={(e) => setCapital(e.target.value)} placeholder="e.g. 500000" style={{ width: 180 }} />
              {Number(capital) > 0 && <span className="muted" style={{ marginLeft: 8, fontSize: 12 }}>₹{Number(capital).toLocaleString("en-IN")} · margin cap {desk.desk_limits.margin_used_max_pct_of_capital}% = ₹{Math.round(Number(capital) * desk.desk_limits.margin_used_max_pct_of_capital / 100).toLocaleString("en-IN")}</span>}
            </div>
            <div><div className="lbl">Underlying(s)</div>
              {type !== "option" && exchange === "NSE" && <label className="row" style={{ gap: 6, marginBottom: 6 }}>
                <input type="checkbox" checked={allFno} onChange={(e) => setAllFno(e.target.checked)} />Scan all F&amp;O stocks (sym = each stock in turn)</label>}
              {!universeOk && <UnderlyingPicker type={type} exchange={exchange} value={unds} onChange={setUnds} />}</div>
            {type === "equity" && <div><div className="lbl">Product</div><div className="pills">
              {(["intraday", "delivery"] as const).map((p) => <button key={p} className={`pill ${product === p ? "on" : ""}`} onClick={() => setProduct(p)}>{p === "delivery" ? "Delivery (swing)" : "Intraday"}</button>)}
            </div></div>}
            {type === "future" && <div><div className="lbl">Contract</div><div className="pills">
              {desk.instruments.future.expiries.map((x: string) => <button key={x} className={`pill ${fexp === x ? "on" : ""}`} onClick={() => setFexp(x)}>{x} month</button>)}
            </div></div>}
            {type === "option" && <div>
              <div className="lbl">Legs (optional — or describe them in the text)</div>
              {legs.map(legRow)}
              {legs.length < o.max_legs && <button className="btn ghost" style={{ marginTop: 6 }}
                onClick={() => setLegs([...legs, { right: "CE", action: "sell", expiry: "current_week", strike: { mode: "atm_offset", value: 0 }, ratio: 1 }])}>+ leg</button>}
            </div>}
          </div>
        </div>
        <div className="card">
          <h3>2 · Strategy in plain English</h3>
          <textarea value={text} onChange={(e) => setText(e.target.value)} placeholder={EXAMPLES[type]} />
          <div className="row" style={{ marginTop: 8, justifyContent: "space-between" }}>
            <span className="muted" style={{ fontSize: 12 }}>State every number yourself — anything the parser would have to guess comes back red.</span>
            <div className="row">
              {!text && <button className="btn ghost" onClick={() => setText(EXAMPLES[type])}>Use example</button>}
              <button className="btn" disabled={!isPm || !(unds.length || universeOk) || !(Number(capital) > 0) || text.trim().length < 5 || busy !== null} onClick={parse}>
                {busy === "parse" ? "Reading…" : "Parse & check"}</button>
            </div>
          </div>
          {!isPm && <div className="muted" style={{ marginTop: 6 }}>Viewers can’t define strategies.</div>}
          {err && <div className="err" style={{ marginTop: 8 }}>{err}</div>}
        </div>
      </div>

      <div className="card" style={{ alignSelf: "start" }}>
        <h3>3 · What the engine will run {res && <span className={`badge ${res.check.status}`}>{res.check.status}</span>}</h3>
        {!res && <p className="muted">Pick an instrument, write the rule and press <b>Parse &amp; check</b>. Claude translates it into a rule;
          deterministic checks then mark anything unclear red (can’t be saved) or amber (desk default used — confirm it).</p>}
        {res && r && (
          <>
            <dl className="dl">
              <dt>Instrument</dt><dd>{instrumentSummary(r.instrument)}</dd>
              <dt>Side · regimes</dt><dd>{r.side} · {(r.regimes ?? []).join(", ")}</dd>
              {r.entry?.condition ? entryLines(r.entry, r.side).map(([k, v]) => <Fragment key={k}><dt>{k}</dt><dd><span className="code">{v}</span></dd></Fragment>)
                : <><dt>Entry</dt><dd><span className="down">none found</span></dd></>}
              <dt>Checked</dt><dd className="muted" style={{ fontSize: 12 }}>{r.entry?.evaluate?.replaceAll("_", " ")} · {r.entry?.timeframe} bars</dd>
              <dt>Exit</dt><dd>{exitSummary(r.exit ?? {})}</dd>
              <dt>Size</dt><dd>{sizeSummary(r.size ?? {}, r.exit?.stop_pct)}{r.slippage_pct != null ? ` · slippage ${r.slippage_pct}%/side` : ""}</dd>
              <dt>Capital</dt><dd>{r.size?.capital_inr ? `₹${Number(r.size.capital_inr).toLocaleString("en-IN")}` : <span className="down">not set</span>}</dd>
              <dt>Entry window</dt><dd>{r.window?.entries?.join(" – ")}</dd>
              <dt>Limits</dt><dd className="muted" style={{ fontSize: 12 }}>{Object.entries(r.limits ?? {}).map(([k, v]) => `${k.replaceAll("_", " ")} ${v}`).join(" · ")}</dd>
            </dl>
            <div style={{ marginTop: 10 }}>
              {reds.map((f, i) => <div key={`r${i}`} className="find red"><b>Red</b> · {f.message}</div>)}
              {ambers.map((f, i) => <div key={`a${i}`} className="find amber"><b>Amber</b> · {f.message}</div>)}
              {res.check.status === "pass" && <div className="find pass">All checks pass.</div>}
            </div>
            {res.check.status !== "red" && (
              <div className="grid" style={{ gap: 8, marginTop: 10 }}>
                <div className="row"><span className="lbl" style={{ margin: 0 }}>Name</span>
                  <input type="text" value={name} onChange={(e) => setName(e.target.value)} style={{ flex: 1 }} /></div>
                {res.check.status === "amber" && <label className="row" style={{ gap: 6 }}>
                  <input type="checkbox" checked={confirm} onChange={(e) => setConfirm(e.target.checked)} />I confirm the amber items</label>}
                <div className="row">
                  <button className="btn" disabled={!isPm || busy !== null || name.trim().length < 3 || owner.trim().length < 2 || (res.check.status === "amber" && !confirm)} onClick={save}>
                    {busy === "save" ? "Saving…" : editId ? "Save as new version" : "Save bot"}</button>
                  <span className="muted" style={{ fontSize: 12 }}>A saved version starts trading from the next session.</span>
                </div>
              </div>
            )}
            {saved && <div className="find pass" style={{ marginTop: 8 }}>{saved}</div>}
          </>
        )}
      </div>
    </div>
  );
}
