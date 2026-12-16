"use client";
import { Fragment, useEffect, useState } from "react";
import { activeBots, botLabel, type Live, ownerOf, type Position } from "@/lib/live";
import { dayTypeLines, entryLines, orbLines, exitSummary, hhmm, inr, instrumentSummary, sizeSummary, tone } from "@/lib/rule";
import { desk, supabase } from "@/lib/supabase";
import { botPnl } from "./DeskTab";
import { Spark } from "./Spark";

interface Fill { ts: string; symbol: string; side: string; qty: number; price: number; costs: { total: number }; exit_reason: string | null }
interface Signal { ts: string; symbol: string; kind: string; approved: boolean; reject_check: string | null; reject_reason: string | null }
interface Trade { session_day: string; symbol: string; side: string; qty: number; entry_ts: string; entry_price: number; stop_price: number | null;
  exit_ts: string | null; exit_price: number | null; exit_reason: string | null; costs: number; net_pnl: number; record: Record<string, number> | null }
interface Stage { from_stage: string | null; to_stage: string; reason: string; changed_at: string; changed_by_email: string | null }
interface VersionRow { version: number; check_status: string; effective_from: string; created_at: string; rule_text: string; created_by_email: string | null; owner_name: string | null }

/** Open positions of one bot, marked to the engine's last traded prices (refreshed every few seconds). */
function OpenPositions({ live, id, stopPct }: { live: Live; id: string; stopPct?: number }) {
  const pos = live.positions.filter((p) => p.strategy_id === id && Number(p.qty) !== 0);
  const [px, setPx] = useState<Record<string, { ltp: number; ts: string }>>({});
  const syms = pos.map((p) => p.symbol).sort().join(",");
  useEffect(() => {
    if (!syms) return;
    let stop = false;
    const load = () => supabase.from("last_prices").select("symbol,ltp,ts").in("symbol", syms.split(",")).then(({ data }) => {
      if (!stop) setPx(Object.fromEntries(((data ?? []) as { symbol: string; ltp: number; ts: string }[]).map((r) => [r.symbol, { ltp: Number(r.ltp), ts: r.ts }])));
    });
    load();
    const t = setInterval(load, 5_000);
    return () => { stop = true; clearInterval(t); };
  }, [syms]);
  const rows = pos.map((p: Position) => {
    const qty = Number(p.qty), avg = Number(p.avg_price), last = px[p.symbol]?.ltp;
    const pnl = last != null ? (last - avg) * qty : null;
    // Day-Type trades carry their own stop (and may have moved it to entry); a pair has only a pair-level stop
    const ev = ((p.detail ?? {}) as { entry_values?: { mode?: string; stop_pct?: number; stop?: number; breakeven?: boolean } }).entry_values ?? {};
    const sp = ev.stop_pct ?? stopPct;
    // ORB keeps an absolute stop (Support); Day-Type a % stop; either may have moved to entry
    const stopPx = ev.mode === "pair" ? null : ev.breakeven ? avg : ev.stop != null ? ev.stop : sp ? avg * (qty > 0 ? 1 - sp / 100 : 1 + sp / 100) : null;
    return { p, qty, avg, last, pnl, pct: pnl != null ? (pnl / Math.abs(avg * qty)) * 100 : null, stopPx, pair: ev.mode === "pair", ts: px[p.symbol]?.ts };
  });
  const total = rows.reduce((a, r) => a + (r.pnl ?? 0), 0);
  return (
    <div className="card">
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h3 style={{ margin: 0 }}>Open positions</h3>
        {rows.length > 0 && <span>Unrealised <b className={tone(total)}>{inr(total)}</b> <span className="muted" style={{ fontSize: 12 }}>· before exit costs</span></span>}
      </div>
      <table><thead><tr><th>Stock</th><th>Side</th><th>Qty</th><th>Entry</th><th>Stop</th><th>Last price</th><th>P&amp;L</th><th>P&amp;L %</th><th>Opened</th></tr></thead>
        <tbody>{rows.length === 0 ? <tr><td colSpan={9} className="muted">No open positions.</td></tr> : rows.map((r) =>
          <tr key={r.p.symbol}><td>{r.p.symbol.replace(/^(NSE|BSE):|-EQ$/g, "")}</td><td>{r.qty > 0 ? "long" : "short"}</td><td>{Math.abs(r.qty)}</td>
            <td>{r.avg.toFixed(2)}</td><td>{r.stopPx != null ? r.stopPx.toFixed(2) : r.pair ? <span className="muted">pair</span> : "—"}</td>
            <td>{r.last != null ? r.last.toFixed(2) : "—"}{r.ts && <span className="muted" style={{ fontSize: 11 }}> · {hhmm(r.ts)}</span>}</td>
            <td className={tone(r.pnl)}>{r.pnl != null ? inr(r.pnl) : "—"}</td>
            <td className={tone(r.pct)}>{r.pct != null ? `${r.pct > 0 ? "+" : ""}${r.pct.toFixed(2)}%` : "—"}</td>
            <td>{hhmm(r.p.opened_at)}</td></tr>)}</tbody></table>
    </div>
  );
}

interface PriorRun { as_of: string; stocks: number; computed_at: string;
  summary: { factor_rank: { index: string; avg_3m_6m_pct: number }[]; sector_rank: { index: string; excess_3m_pct: number }[];
    factor_top: string[]; factor_bottom: string[]; sector_top: string[]; sector_bottom: string[]; nifty_3m_pct: number | null;
    factor_missing: string[]; sector_missing: string[]; no_history: string[]; no_sector: string[]; history_errors: string[];
    index_sessions?: Record<string, number> } }
interface PriorRow { symbol: string; prior: number; detail: { factor_member: number; factor_rank: number; sector_rank: number; near_high: number;
  in_indices: string[]; sector: string | null; off_high_pct: number | null } | null }

const idx = (s: string | null | undefined) => (s ?? "—").replace(/^(NSE|BSE):|-INDEX$/g, "");
const pt = (n: number) => (n > 0 ? `+${n}` : n < 0 ? `−${-n}` : "0");

/** BOT 3: the Prior score it trades on (latest evening run) — rankings, every stock's four checks, data gaps. */
function PriorPanel() {
  const [run, setRun] = useState<PriorRun | null | undefined>(undefined);
  const [rows, setRows] = useState<PriorRow[]>([]);
  useEffect(() => {
    supabase.from("prior_runs").select("*").order("as_of", { ascending: false }).limit(1).then(async ({ data }) => {
      const r = (data?.[0] ?? null) as PriorRun | null;
      setRun(r);
      if (r) {
        const { data: sc } = await supabase.from("prior_scores").select("symbol,prior,detail").eq("as_of", r.as_of).order("prior", { ascending: false }).order("symbol").limit(1000);
        setRows((sc ?? []) as PriorRow[]);
      }
    });
  }, []);
  if (run === undefined) return null;
  if (run === null) return <div className="card"><h3>Prior score</h3><p className="down">Not computed yet — the evening job (16:40 IST) or the next morning run makes it.</p></div>;
  const s = run.summary;
  const dist = rows.reduce<Record<number, number>>((a, r) => ({ ...a, [r.prior]: (a[r.prior] ?? 0) + 1 }), {});
  const why = (x: string) => (s.index_sessions?.[x] != null ? `only ${s.index_sessions[x]} sessions of Fyers history — not ranked` : "no returns — not ranked");
  const gaps = [...(s.factor_missing ?? []).map((x) => `${idx(x)} (${why(x)})`), ...(s.sector_missing ?? []).map((x) => `${idx(x)} (${why(x)})`)];
  return (
    <div className="card">
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h3 style={{ margin: 0 }}>Prior score · as of {run.as_of}</h3>
        <span className="muted" style={{ fontSize: 12 }}>{run.stocks} stocks · computed {new Date(run.computed_at).toLocaleString("en-IN", { timeZone: "Asia/Kolkata", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: false })}</span>
      </div>
      <p className="muted" style={{ fontSize: 12, margin: "6px 0" }}>{Object.entries(dist).sort((a, b) => Number(b[0]) - Number(a[0])).map(([k, n]) => `${pt(Number(k))}: ${n}`).join(" · ")}</p>
      <dl className="dl">
        <dt>Factor indices</dt><dd>{s.factor_rank.map((f) => `${idx(f.index)} ${f.avg_3m_6m_pct > 0 ? "+" : ""}${f.avg_3m_6m_pct}%`).join(" › ")} <span className="muted">(avg of 3m and 6m; top 2 +1, bottom 2 −1)</span></dd>
        <dt>Sectors</dt><dd>top {s.sector_top.map(idx).join(", ")} · bottom {s.sector_bottom.map(idx).join(", ")} <span className="muted">(3m vs Nifty {s.nifty_3m_pct != null ? `${s.nifty_3m_pct > 0 ? "+" : ""}${s.nifty_3m_pct}%` : "—"})</span></dd>
        {(gaps.length > 0 || s.no_history?.length > 0 || s.no_sector?.length > 0) && <><dt>Data gaps</dt><dd className="muted" style={{ fontSize: 12 }}>
          {[...gaps, s.no_history?.length ? `no 52-week history: ${s.no_history.join(", ")}` : "", s.no_sector?.length ? `no sector: ${s.no_sector.join(", ")}` : ""].filter(Boolean).join(" · ")} (scored 0 on that check)</dd></>}
      </dl>
      <div style={{ maxHeight: 320, overflowY: "auto", marginTop: 8 }}>
        <table><thead><tr><th>Stock</th><th>Prior</th><th>In index</th><th>Index rank</th><th>Sector</th><th>Sector rank</th><th>Off 52w high</th></tr></thead>
          <tbody>{rows.map((r) => <tr key={r.symbol}><td>{r.symbol}</td><td className={tone(r.prior)}><b>{pt(r.prior)}</b></td>
            <td>{pt(r.detail?.factor_member ?? 0)}{r.detail?.in_indices?.length ? <span className="muted" style={{ fontSize: 11 }}> {r.detail.in_indices.map(idx).join(", ")}</span> : ""}</td>
            <td>{pt(r.detail?.factor_rank ?? 0)}</td><td>{idx(r.detail?.sector)}</td><td>{pt(r.detail?.sector_rank ?? 0)}</td>
            <td>{r.detail?.off_high_pct != null ? `${r.detail.off_high_pct.toFixed(1)}% (${pt(r.detail.near_high)})` : "—"}</td></tr>)}</tbody></table>
      </div>
    </div>
  );
}

interface OrbDay {
  session_date?: string; error?: string; as_of?: string; checked?: boolean; killed?: boolean; realized_net?: number; pending?: string[];
  watch?: Record<string, { days: number; res: number; sup: number; atr: number }>;
  armed?: Record<string, { c1h: number; c1l: number; open: number; trigger: number; entered?: boolean }>;
  dropped?: Record<string, string>; excluded?: Record<string, string>;
}

/** BOT 4: today's consolidation setups and where each one stands (from the engine's bot state). */
function OrbPanel({ live, botId }: { live: Live; botId: string }) {
  const det = (live.states[botId]?.detail ?? {}) as { session_date?: string; day?: OrbDay };
  const today = new Date(Date.now() + 330 * 60_000).toISOString().slice(0, 10);
  const d = det.session_date === today ? det.day ?? {} : {};
  const f2 = (n: number) => n.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  if (d.error) return <div className="card"><h3>Today's setups</h3><p className="down"><b>No entries today</b> — {d.error}.</p></div>;
  if (!d.watch) return <div className="card"><h3>Today's setups</h3><p className="muted">Loaded when the morning session starts (8:40).</p></div>;
  const rows = Object.entries(d.watch).map(([u, w]) => {
    const a = d.armed?.[u], dr = d.dropped?.[u];
    const status = a?.entered ? <span className="accent">entered</span> : a ? <span className="up">armed · buy above {f2(a.trigger)}</span>
      : dr ? <span className="muted">dropped · {dr}</span> : d.pending?.includes(u) ? <span className="muted">fetching 9:15–9:35 candles</span>
      : <span className="muted">{d.checked ? "—" : "waiting for 9:35"}</span>;
    return { u, w, a, status, order: a?.entered ? 0 : a ? 1 : dr ? 3 : 2 };
  }).sort((x, y) => x.order - y.order || y.w.days - x.w.days || x.u.localeCompare(y.u));
  const ex = Object.entries(d.excluded ?? {});
  return (
    <div className="card">
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h3 style={{ margin: 0 }}>Today's setups · from {d.as_of}</h3>
        <span className="muted" style={{ fontSize: 12 }}>{rows.length} watched · {Object.keys(d.armed ?? {}).length} armed · realized ₹{Math.round(d.realized_net ?? 0).toLocaleString("en-IN")}
          {d.killed ? <b className="down"> · kill switch on</b> : null}</span>
      </div>
      {ex.length > 0 && <p className="muted" style={{ fontSize: 12, margin: "6px 0" }}>Excluded: {ex.map(([u, w]) => `${u} (${w})`).join(" · ")}</p>}
      <div style={{ maxHeight: 360, overflowY: "auto", marginTop: 8 }}>
        <table><thead><tr><th>Stock</th><th>Window</th><th>Resistance</th><th>Support</th><th>ATR</th><th>Candle 1</th><th>Status</th></tr></thead>
          <tbody>{rows.map(({ u, w, a, status }) => <tr key={u}><td>{u}</td><td>{w.days}d</td><td>{f2(w.res)}</td><td>{f2(w.sup)}</td><td>{f2(w.atr)}</td>
            <td>{a ? `${f2(a.c1l)}–${f2(a.c1h)}` : "—"}</td><td>{status}</td></tr>)}</tbody></table>
      </div>
    </div>
  );
}

const todayStart = () => new Date(`${new Date(Date.now() + 330 * 60_000).toISOString().slice(0, 10)}T00:00:00+05:30`).toISOString();

function Drill({ id, live, isPm, close }: { id: string; live: Live; isPm: boolean; close: () => void }) {
  const s = live.strategies.find((x) => x.id === id)!;
  const v = live.versions[id];
  const [fills, setFills] = useState<Fill[]>([]);
  const [sigs, setSigs] = useState<Signal[]>([]);
  const [stages, setStages] = useState<Stage[]>([]);
  const [versions, setVersions] = useState<VersionRow[]>([]);
  const [trades, setTrades] = useState<Trade[]>([]);
  const [stage, setStage] = useState(s.stage);
  const [reason, setReason] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [showRule, setShowRule] = useState(false);

  useEffect(() => {
    const since = todayStart();
    Promise.all([
      supabase.from("fills").select("ts,symbol,side,qty,price,costs,exit_reason").eq("strategy_id", id).gte("ts", since).order("ts"),
      supabase.from("signals").select("ts,symbol,kind,approved,reject_check,reject_reason").eq("strategy_id", id).gte("ts", since).order("ts", { ascending: false }).limit(100),
      supabase.from("stage_changes").select("from_stage,to_stage,reason,changed_at,changed_by_email").eq("strategy_id", id).order("changed_at", { ascending: false }),
      supabase.from("strategy_versions").select("version,check_status,effective_from,created_at,rule_text,created_by_email,owner_name").eq("strategy_id", id).order("version", { ascending: false }),
      supabase.from("trades").select("*").eq("strategy_id", id).order("entry_ts", { ascending: false }).limit(500),
    ]).then(([f, g, st, vs, tr]) => {
      setTrades((tr.data ?? []) as Trade[]);
      setFills((f.data ?? []) as Fill[]); setSigs((g.data ?? []) as Signal[]);
      setStages((st.data ?? []) as Stage[]); setVersions((vs.data ?? []) as VersionRow[]);
    });
  }, [id, live.events.length]);

  const exitsByReason = fills.filter((f) => f.exit_reason).reduce<Record<string, number>>((a, f) => ({ ...a, [f.exit_reason!]: (a[f.exit_reason!] ?? 0) + 1 }), {});
  const p = botPnl(live, id);
  const r = v?.rule as Record<string, any> | undefined; // eslint-disable-line @typescript-eslint/no-explicit-any

  const changeStage = async () => {
    if (!reason.trim() || stage === s.stage) return;
    const a = await supabase.from("strategies").update({ stage }).eq("id", id);
    const b = a.error ? a : await supabase.from("stage_changes").insert({ strategy_id: id, from_stage: s.stage, to_stage: stage, reason: reason.trim() });
    if (b.error) setErr(b.error.message); else { setReason(""); setErr(null); live.reload(); }
  };

  return (
    <div className="grid" style={{ gap: 12 }}>
      <div className="row"><button className="btn ghost" onClick={close}>← all bots</button><h3 style={{ margin: 0 }}>{botLabel(live, s)}</h3>
        <span className="muted">v{v?.version} · from {v?.effective_from} · {s.stage} · owner {ownerOf(s)}</span>
        <button className="btn ghost" style={{ marginLeft: "auto" }} onClick={() => setShowRule(!showRule)}>{showRule ? "Hide rule ▴" : "Show rule ▾"}</button></div>
      {showRule && (
        <div className="card">
          <h3>Rule</h3>
          <p style={{ marginTop: 0, whiteSpace: "pre-wrap", maxHeight: 320, overflowY: "auto" }}>{v?.rule_text}</p>
          {r && <dl className="dl">
            <dt>Instrument</dt><dd>{instrumentSummary(r.instrument)}</dd>
            {r.mode === "day_type" ? <>
              {dayTypeLines(r.day_type, r.size).map(([k, x]) => <Fragment key={k}><dt>{k}</dt><dd>{x}</dd></Fragment>)}
              <dt>Exit</dt><dd>{exitSummary(r.exit)}</dd>
            </> : r.mode === "orb" ? <>
              {orbLines(r).map(([k, x]) => <Fragment key={k}><dt>{k}</dt><dd>{x}</dd></Fragment>)}
            </> : <>
              {entryLines(r.entry, r.side).map(([k, x]) => <Fragment key={k}><dt>{k}</dt><dd><span className="code">{x}</span></dd></Fragment>)}
              <dt>Exit</dt><dd>{exitSummary(r.exit)}</dd>
              <dt>Size</dt><dd>{sizeSummary(r.size, r.exit.stop_pct)}</dd>
            </>}
            <dt>Capital</dt><dd>{r.size.capital_inr ? `₹${Number(r.size.capital_inr).toLocaleString("en-IN")}` : "not set"}</dd>
            <dt>Window · regimes</dt><dd>{r.window.entries.join("–")} · {r.regimes.join(", ")}</dd>
          </dl>}
        </div>)}
      <div className="grid g2">
        <OpenPositions live={live} id={id} stopPct={r?.exit?.stop_pct} />
        <div className="card">
          <h3>Today</h3>
          <div className="row" style={{ justifyContent: "space-between" }}>
            <span className={`kpi`}><span className={`v ${tone(p.now)}`}>{inr(p.now)}</span></span>
            <Spark values={p.series} w={260} h={60} />
          </div>
          <p className="muted" style={{ fontSize: 12 }}>Exit mix: {Object.entries(exitsByReason).map(([k, n]) => `${k.replace("_", " ")} ${n}`).join(" · ") || "no exits yet"}</p>
          {isPm && <div className="row" style={{ marginTop: 8 }}>
            <select value={stage} onChange={(e) => setStage(e.target.value)}>{["draft", "replay", "paper", "live", "retired"].map((x) => <option key={x} disabled={x === "live"}>{x}</option>)}</select>
            <input type="text" placeholder="reason (required)" value={reason} onChange={(e) => setReason(e.target.value)} />
            <button className="btn ghost" disabled={stage === s.stage || !reason.trim()} onClick={changeStage}>Move stage</button>
            {err && <span className="err">{err}</span>}
          </div>}
        </div>
      </div>
      {r?.mode === "day_type" && <PriorPanel />}
      {r?.mode === "orb" && <OrbPanel live={live} botId={id} />}
      <div className="card">
        <h3>Trades today</h3>
        <table><thead><tr><th>Time</th><th>Symbol</th><th>Side</th><th>Qty</th><th>Price</th><th>Costs</th><th>Exit reason</th></tr></thead>
          <tbody>{fills.length === 0 ? <tr><td colSpan={7} className="muted">No fills today.</td></tr> : fills.map((f, i) =>
            <tr key={i}><td>{hhmm(f.ts)}</td><td>{f.symbol}</td><td>{f.side}</td><td>{f.qty}</td><td>{Number(f.price).toFixed(2)}</td>
              <td>₹{Number(f.costs.total).toFixed(2)}</td><td>{f.exit_reason ?? "entry"}</td></tr>)}</tbody></table>
      </div>
      <div className="card">
        <div className="row" style={{ justifyContent: "space-between" }}><h3 style={{ margin: 0 }}>Trade log</h3>
          <button className="btn ghost" disabled={!trades.length} onClick={() => downloadCsv(s.name, trades)}>Download CSV</button></div>
        <table><thead><tr><th>Date</th><th>Stock</th><th>Side</th><th>Entry</th><th>Stop</th><th>Qty</th><th>Exit</th><th>Reason</th><th>P&amp;L after costs</th><th>Moves at entry</th></tr></thead>
          <tbody>{trades.length === 0 ? <tr><td colSpan={10} className="muted">No closed trades yet.</td></tr> : trades.slice(0, 100).map((t, i) =>
            <tr key={i}><td>{t.session_day}</td><td>{t.symbol.replace(/^NSE:|-EQ$/g, "")}</td><td>{t.side}</td>
              <td>{hhmm(t.entry_ts)} @ {Number(t.entry_price).toFixed(2)}</td><td>{t.stop_price != null ? Number(t.stop_price).toFixed(2) : "—"}</td><td>{t.qty}</td>
              <td>{t.exit_ts ? `${hhmm(t.exit_ts)} @ ${Number(t.exit_price).toFixed(2)}` : "—"}</td><td>{t.exit_reason?.replace("_", " ")}</td>
              <td className={tone(Number(t.net_pnl))}>{inr(Number(t.net_pnl))}</td>
              <td className="muted" style={{ fontSize: 12 }}>{Object.entries(t.record ?? {}).map(([k, v]) => `${k.replace(/_/g, " ")} ${typeof v === "number" && !Number.isInteger(v) ? v.toFixed(2) : v}`).join(" · ")}</td></tr>)}</tbody></table>
      </div>
      <div className="grid g2">
        <div className="card">
          <h3>Signals &amp; risk decisions</h3>
          <table><tbody>{sigs.length === 0 ? <tr><td className="muted">None today.</td></tr> : sigs.map((g, i) =>
            <tr key={i}><td>{hhmm(g.ts)}</td><td>{g.kind}</td><td>{g.symbol}</td>
              <td className={g.approved ? "up" : "down"}>{g.approved ? "approved" : `${g.reject_check}: ${g.reject_reason}`}</td></tr>)}</tbody></table>
        </div>
        <div className="card">
          <h3>Versions &amp; stages</h3>
          <table><tbody>
            {versions.map((x) => <tr key={x.version}><td>v{x.version}</td><td><span className={`badge ${x.check_status}`}>{x.check_status}</span></td><td>from {x.effective_from}<div className="muted" style={{ fontSize: 12 }}>{x.owner_name ?? x.created_by_email ?? ""}</div></td><td className="muted">{x.rule_text.slice(0, 60)}{x.rule_text.length > 60 ? "…" : ""}</td></tr>)}
            {stages.map((x, i) => <tr key={`s${i}`}><td colSpan={2}>{x.from_stage ?? "—"} → {x.to_stage}</td><td>{x.changed_at.slice(0, 10)}</td><td className="muted">{x.reason}{x.changed_by_email ? ` — ${x.changed_by_email}` : ""}</td></tr>)}
          </tbody></table>
        </div>
      </div>
    </div>
  );
}

function downloadCsv(name: string, trades: Trade[]) {
  const keys = [...new Set(trades.flatMap((t) => Object.keys(t.record ?? {})))];
  const head = ["date", "bot", "stock", "side", "entry_time", "entry_price", "stop_price", "qty", "exit_time", "exit_price", "exit_reason", "costs", "pnl_after_costs", ...keys];
  const ist = (iso: string | null) => (iso ? new Date(iso).toLocaleString("en-IN", { timeZone: "Asia/Kolkata", hour12: false }) : "");
  const rows = trades.map((t) => [t.session_day, name, t.symbol, t.side, ist(t.entry_ts), t.entry_price, t.stop_price ?? "", t.qty, ist(t.exit_ts),
    t.exit_price ?? "", t.exit_reason ?? "", t.costs, t.net_pnl, ...keys.map((k) => t.record?.[k] ?? "")]);
  const csv = [head, ...rows].map((r) => r.map((c) => `"${String(c).replace(/"/g, '""')}"`).join(",")).join("\n");
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([csv], { type: "text/csv" }));
  a.download = `${name.replace(/\W+/g, "_")}_trades.csv`;
  a.click();
  URL.revokeObjectURL(a.href);
}

export function BotsTab({ live, isPm, focus, setFocus }: { live: Live; isPm: boolean; focus: string | null; setFocus: (id: string | null) => void }) {
  const [err, setErr] = useState<string | null>(null);
  if (focus && live.strategies.some((s) => s.id === focus)) return <Drill id={focus} live={live} isPm={isPm} close={() => setFocus(null)} />;
  const toggle = async (id: string, enabled: boolean) => {
    const { error } = await supabase.from("strategies").update({ enabled }).eq("id", id);
    if (error) setErr(error.message); else live.reload();
  };
  return (
    <div className="card">
      <h3>Bot library</h3>
      {err && <div className="err">{err}</div>}
      <table>
        <thead><tr><th>Bot</th><th>Owner</th><th>Instrument</th><th>Capital</th><th>Stage</th><th>Version</th><th>Checks</th><th>Status</th><th>Trades</th><th>P&L today</th><th>On</th></tr></thead>
        <tbody>
          {activeBots(live).length === 0 && <tr><td colSpan={11} className="muted">No bots yet.</td></tr>}
          {activeBots(live).map((s) => {
            const v = live.versions[s.id];
            const st = live.states[s.id];
            const p = botPnl(live, s.id);
            return (
              <tr key={s.id} className="bot" onClick={() => setFocus(s.id)}>
                <td><b>{botLabel(live, s)}</b></td>
                <td className="muted" style={{ fontSize: 12 }}>{ownerOf(s)}</td>
                <td className="muted" style={{ fontSize: 12 }}>{v ? instrumentSummary(v.rule.instrument as Record<string, unknown>) : "—"}</td>
                <td>{v && (v.rule.size as { capital_inr?: number })?.capital_inr ? `₹${Number((v.rule.size as { capital_inr: number }).capital_inr).toLocaleString("en-IN")}` : "—"}</td>
                <td>{s.stage}</td><td>v{v?.version} · {v?.effective_from}</td>
                <td>{v && <span className={`badge ${v.check_status}`}>{v.check_status}</span>}</td>
                <td>{s.enabled ? st?.status ?? "scanning" : "off"}</td><td>{st?.trades_today ?? 0}</td>
                <td className={tone(p.now)}>{inr(p.now)}</td>
                <td onClick={(e) => e.stopPropagation()}>
                  <input type="checkbox" disabled={!isPm} checked={s.enabled} onChange={(e) => toggle(s.id, e.target.checked)} />
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <p className="muted" style={{ fontSize: 12 }}>Switching a bot off closes its open trade at market and blocks new entries. Feed: {desk.plan} plan, up to {desk.ws_limit} symbols.</p>
    </div>
  );
}
