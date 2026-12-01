"use client";
import { useState } from "react";
import type { Live } from "@/lib/live";
import { hhmm, inr, tone } from "@/lib/rule";
import { desk, supabase } from "@/lib/supabase";
import { Spark } from "./Spark";

const REGIMES = Object.keys(desk.regimes);
const LOTS = [1, 2, 3, 5];

export function botPnl(live: Live, bot: string): { now: number | null; series: number[] } {
  const pts = live.pnl.filter((p) => p.bot === bot);
  const series = pts.map((p) => Number(p.realized) + Number(p.unrealized));
  return { now: series.length ? series[series.length - 1] : null, series };
}

export function DeskTab({ live, isPm, openBot }: { live: Live; isPm: boolean; openBot: (id: string) => void }) {
  const c = live.controls;
  const [pending, setPending] = useState<Record<string, unknown> | null>(null);
  const [reason, setReason] = useState("");
  const [err, setErr] = useState<string | null>(null);

  const apply = async () => {
    if (!pending || !reason.trim()) return;
    const { error } = await supabase.from("desk_controls").update({ ...pending, reason: reason.trim() }).eq("id", 1);
    if (error) setErr(error.message);
    else { setPending(null); setReason(""); setErr(null); live.reload(); }
  };
  const ask = (patch: Record<string, unknown>) => { if (isPm) { setPending(patch); setErr(null); } };

  const deskPnl = botPnl(live, "desk");
  const paper = live.strategies.filter((s) => s.stage === "paper" || s.stage === "live");
  const today = new Date(Date.now() + 330 * 60_000).toISOString().slice(0, 10);
  const statesToday = Object.values(live.states).filter((s) => (s.detail as { session_date?: string } | null)?.session_date === today);
  const trades = statesToday.reduce((a, s) => a + s.trades_today, 0);
  const exits = live.events.filter((e) => e.kind === "exit" && e.pnl_inr != null && e.ts.slice(0, 10) >= today.slice(0, 10));
  const hit = exits.length ? Math.round((100 * exits.filter((e) => (e.pnl_inr ?? 0) > 0).length) / exits.length) : null;
  const exposure = live.positions.reduce((a, p) => a + Math.abs(Number(p.qty) * Number(p.avg_price)), 0);
  const on = paper.filter((s) => s.enabled).length;
  const nifty = live.prices[desk.index_symbols.nifty];
  const cap = desk.desk_limits.daily_loss_cap_inr;
  const deskCapital = paper.filter((s) => s.enabled)
    .reduce((a, s) => a + Number((live.versions[s.id]?.rule.size as { capital_inr?: number } | undefined)?.capital_inr ?? 0), 0);
  const used = deskPnl.now != null && deskPnl.now < 0 ? Math.round((-deskPnl.now / cap) * 100) : 0;

  const pill = (label: string, active: boolean, patch: Record<string, unknown>) =>
    <button key={label} className={`pill ${active ? "on" : ""}`} disabled={!isPm} onClick={() => ask(patch)}>{label}</button>;

  return (
    <div className="grid" style={{ gap: 12 }}>
      <div className="card">
        <h3>PM controls · today {c && <span className="muted" style={{ fontWeight: 400 }}>— last change {hhmm(c.updated_at)}{c.updated_by_email ? ` by ${c.updated_by_email}` : ""}: {c.reason}</span>}</h3>
        {c && (
          <div className="row" style={{ gap: 26 }}>
            <div><div className="lbl">Today</div><div className="pills">
              {pill("Trade", c.trade_today, { trade_today: true })}{pill("Stand down", !c.trade_today, { trade_today: false })}</div></div>
            <div><div className="lbl">Regime → which bots run</div><div className="pills">
              {REGIMES.map((r) => pill(r[0].toUpperCase() + r.slice(1), c.regime === r, { regime: r }))}</div></div>
            <div><div className="lbl">Direction</div><div className="pills">
              {(["long", "both", "short"] as const).map((d) => pill(d[0].toUpperCase() + d.slice(1), c.direction === d, { direction: d }))}</div></div>
            <div><div className="lbl">Size (max lots)</div><div className="pills">
              {LOTS.map((n) => pill(`${n} lot${n > 1 ? "s" : ""}`, c.max_lots === n, { max_lots: n }))}</div></div>
          </div>
        )}
        {pending && (
          <div className="row" style={{ marginTop: 12 }}>
            <span>Change {Object.entries(pending).map(([k, v]) => `${k.replace("_", " ")} → ${v}`).join(", ")} — reason:</span>
            <input type="text" autoFocus value={reason} onChange={(e) => setReason(e.target.value)} onKeyDown={(e) => e.key === "Enter" && apply()}
                   placeholder="required, logged" style={{ minWidth: 260 }} />
            <button className="btn" disabled={!reason.trim()} onClick={apply}>Apply</button>
            <button className="btn ghost" onClick={() => setPending(null)}>Cancel</button>
            {err && <span className="err">{err}</span>}
          </div>
        )}
      </div>

      <div className="grid g6">
        <div className="card kpi"><div className="l">Desk P&L</div><div className={`v ${tone(deskPnl.now)}`}>{inr(deskPnl.now)}</div></div>
        <div className="card kpi"><div className="l">Trades</div><div className="v">{trades}</div></div>
        <div className="card kpi"><div className="l">Hit rate</div><div className="v">{hit == null ? "—" : `${hit}%`}</div></div>
        <div className="card kpi"><div className="l">Open exposure</div><div className="v">{exposure ? `≈ ₹${(exposure / 1e5).toFixed(1)}L` : "₹0"}</div></div>
        <div className="card kpi"><div className="l">Bots on</div><div className="v">{on} of {paper.length}</div></div>
        <div className="card kpi"><div className="l">NIFTY 50</div><div className="v">{nifty ? nifty.toLocaleString("en-IN") : "—"}</div></div>
      </div>

      <div className="grid g3">
        {paper.length === 0 && <div className="card muted">No bots yet — define one in the Strategy tab.</div>}
        {paper.map((s) => {
          const st = live.states[s.id];
          const p = botPnl(live, s.id);
          const pos = live.positions.find((x) => x.strategy_id === s.id);
          const left = pos?.time_stop_at ? Math.max(0, Math.round((new Date(pos.time_stop_at).getTime() - Date.now()) / 1000)) : null;
          const status = !s.enabled ? "off" : pos ? "in_trade" : st?.status ?? "scanning";
          const col = status === "in_trade" ? "var(--accent)" : status === "paused" ? "var(--warn)" : status === "off" ? "var(--muted)" : "var(--up)";
          return (
            <div key={s.id} className="card bot" onClick={() => openBot(s.id)}>
              <div className="name">{s.name}</div>
              <div className="st" style={{ color: col }}>
                {status.replace("_", " ")}{left != null ? ` · time stop ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}` : ""}
                {st?.status_reason && status !== "in_trade" ? ` · ${st.status_reason}` : ""}
              </div>
              <div className="row" style={{ justifyContent: "space-between", marginTop: 10 }}>
                <span className={`pnl ${tone(p.now)}`}>{inr(p.now)}</span>
                <Spark values={p.series} />
              </div>
            </div>
          );
        })}
      </div>

      <div className="grid g2">
        <div className="card">
          <h3>Live tape</h3>
          <div className="tape">
            {live.events.length === 0 && <span className="muted">Nothing yet.</span>}
            {live.events.slice(0, 50).map((e) => (
              <div key={e.id}>
                <span className="t">{hhmm(e.ts)}</span>
                <span className={`m ${e.level === "error" ? "down" : e.level === "warn" ? "warn" : ""}`}>{e.message}</span>
                {e.pnl_inr != null && <span className={tone(e.pnl_inr)}>{inr(e.pnl_inr)}</span>}
              </div>
            ))}
          </div>
        </div>
        <div className="card">
          <h3>Guardrails</h3>
          <dl className="dl">
            <dt>Desk cap</dt><dd>₹{cap.toLocaleString("en-IN")} · {used}% used</dd>
            <dt>Bot daily limit</dt><dd>₹{desk.bot_defaults.limits.daily_loss_inr.toLocaleString("en-IN")} (default)</dd>
            <dt>Per trade</dt><dd>{desk.bot_defaults.size.lots} lot · risk ≤ ₹{desk.bot_defaults.size.max_risk_inr.toLocaleString("en-IN")}</dd>
            <dt>Capital</dt><dd>₹{deskCapital.toLocaleString("en-IN")} across bots that are on</dd>
            <dt>Margin cap</dt><dd>{desk.desk_limits.margin_used_max_pct_of_capital}% of each bot’s capital and of the total</dd>
            <dt>Fyers feed</dt><dd>{desk.plan} plan · {desk.ws_limit} symbols max</dd>
          </dl>
        </div>
      </div>
    </div>
  );
}
