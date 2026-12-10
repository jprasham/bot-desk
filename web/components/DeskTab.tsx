"use client";
import { useState } from "react";
import { activeBots, type Live, type Strategy } from "@/lib/live";
import { hhmm, inr, tone } from "@/lib/rule";
import { desk, supabase } from "@/lib/supabase";
import { Spark } from "./Spark";

const REGIMES = Object.keys(desk.regimes);
const LOTS = [1, 2, 3, 5];
const cap1 = (s: string) => s[0].toUpperCase() + s.slice(1);
const istNow = () => {
  const t = new Date(Date.now() + 330 * 60_000).toISOString();
  return { day: t.slice(0, 10), hhmm: t.slice(11, 16) };
};
const dayLabel = (iso: string) => new Date(`${iso}T00:00:00Z`).toLocaleDateString("en-IN", { day: "numeric", month: "short", timeZone: "UTC" });

export function botPnl(live: Live, bot: string): { now: number | null; series: number[] } {
  const pts = live.pnl.filter((p) => p.bot === bot);
  const series = pts.map((p) => Number(p.realized) + Number(p.unrealized));
  return { now: series.length ? series[series.length - 1] : null, series };
}

type Rule = { regimes?: string[]; window?: { entries: [string, string] }; size?: { capital_inr?: number }; limits?: { daily_loss_inr?: number } };

/** What a bot card says, in the order the engine would apply it. */
function botStatus(live: Live, s: Strategy): { text: string; col: string; offToday?: string } {
  const v = live.versions[s.id];
  const r = (v?.rule ?? {}) as Rule;
  const { day, hhmm: now } = istNow();
  const c = live.controls;
  const st = live.states[s.id];
  const fresh = (st?.detail as { session_date?: string } | null)?.session_date === day;
  const open = live.positions.filter((p) => p.strategy_id === s.id);
  if (!s.enabled) return { text: "Suspended", col: "var(--muted)" };
  if (c && !c.trade_today) return { text: open.length ? "Suspended · closing" : "Suspended · desk", col: "var(--warn)" };
  if (v && v.effective_from > day) return { text: `Starts ${dayLabel(v.effective_from)}`, col: "var(--muted)" };
  if (c && r.regimes && !r.regimes.includes(c.regime)) return { text: "Off today", col: "var(--muted)", offToday: `not on the ${cap1(c.regime)} regime roster` };
  if (open.length) {
    const ts = open.map((p) => p.time_stop_at).filter(Boolean).sort()[0];
    const left = ts ? Math.max(0, Math.round((new Date(ts).getTime() - Date.now()) / 1000)) : null;
    return { text: `In trade${open.length > 1 ? ` · ${open.length} open` : ""}${left != null ? ` · time stop ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}` : ""}`, col: "var(--accent)" };
  }
  if (fresh && st?.status === "paused") return { text: `Paused${st.status_reason ? ` · ${st.status_reason}` : ""}`, col: "var(--warn)" };
  if (r.window && !(r.window.entries[0] <= now && now < r.window.entries[1])) return { text: "Window closed", col: "var(--muted)" };
  return { text: "Scanning", col: "var(--up)" };
}

export function DeskTab({ live, isPm, openBot }: { live: Live; isPm: boolean; openBot: (id: string) => void }) {
  const c = live.controls;
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const setControls = async (patch: Record<string, unknown>, reason: string) => {
    if (!isPm || busy) return;
    setBusy(true);
    const { error } = await supabase.from("desk_controls").update({ ...patch, reason }).eq("id", 1);
    setBusy(false);
    if (error) setErr(error.message); else { setErr(null); live.reload(); }
  };
  const setBot = async (s: Strategy, enabled: boolean) => {
    const { error } = await supabase.from("strategies").update({ enabled }).eq("id", s.id);
    if (error) setErr(error.message); else { setErr(null); live.reload(); }
  };

  const bots = activeBots(live);
  const { day } = istNow();
  const deskPnl = botPnl(live, "desk");
  const statesToday = Object.values(live.states).filter((s) => (s.detail as { session_date?: string } | null)?.session_date === day);
  const trades = statesToday.reduce((a, s) => a + s.trades_today, 0);
  const exitsToday = live.events.filter((e) => e.kind === "exit" && e.pnl_inr != null && e.ts >= new Date(`${day}T00:00:00+05:30`).toISOString());
  const hit = exitsToday.length ? Math.round((100 * exitsToday.filter((e) => (e.pnl_inr ?? 0) > 0).length) / exitsToday.length) : null;
  const exposure = live.positions.reduce((a, p) => a + Math.abs(Number(p.qty) * Number(p.avg_price)), 0);
  const on = bots.filter((s) => s.enabled).length;
  const nSym = desk.index_symbols.nifty;
  const nifty = live.prices[nSym], niftyPrev = live.prevClose[nSym];
  const niftyChg = nifty && niftyPrev ? (nifty / niftyPrev - 1) * 100 : null;
  const cap = desk.desk_limits.daily_loss_cap_inr;
  const used = deskPnl.now != null && deskPnl.now < 0 ? Math.round((-deskPnl.now / cap) * 100) : 0;
  const statuses = Object.fromEntries(bots.map((s) => [s.id, botStatus(live, s)]));
  const offToday = bots.filter((s) => statuses[s.id].offToday);
  const shown = new Set(bots.map((b) => b.id));                          // archived bots' history stays off the desk
  const tape = live.events.filter((e) => (!e.strategy_id || shown.has(e.strategy_id)) &&
    (e.kind === "exit" || (e.kind === "entry" && !e.message.endsWith(" filled")))).slice(0, 12);
  const suspended = c ? !c.trade_today : false;

  const pill = (label: string, active: boolean, patch: Record<string, unknown>, reason: string, danger = false) =>
    <button key={label} className={`pill ${active ? (danger ? "on stop" : "on") : ""}`} disabled={!isPm || busy || active}
            onClick={() => setControls(patch, reason)}>{label}</button>;

  return (
    <div className="grid" style={{ gap: 12 }}>
      <div className="card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <h3 style={{ margin: 0 }}>PM controls · today</h3>
          {c && <span className="muted" style={{ fontSize: 12 }}>last change {hhmm(c.updated_at)} · {c.reason}</span>}
        </div>
        {c && (
          <div className="row controls" style={{ marginTop: 10 }}>
            <div><div className="lbl">Today</div><div className="pills">
              {pill("Trade", !suspended, { trade_today: true }, "trading resumed from the Desk tab")}
              {pill("Suspend all", suspended, { trade_today: false }, "all trading suspended from the Desk tab", true)}</div></div>
            <div><div className="lbl">Regime → which bots run</div><div className="pills">
              {REGIMES.map((r) => pill(cap1(r), c.regime === r, { regime: r }, `regime set to ${r}`))}</div></div>
            <div><div className="lbl">Direction</div><div className="pills">
              {(["long", "both", "short"] as const).map((d) => pill(cap1(d), c.direction === d, { direction: d }, `direction set to ${d}`))}</div></div>
            <div><div className="lbl">Size</div>
              <select className="pill on" value={c.max_lots} disabled={!isPm || busy}
                      onChange={(e) => setControls({ max_lots: Number(e.target.value) }, `max size set to ${e.target.value} lot(s)`)}>
                {LOTS.map((n) => <option key={n} value={n}>{n} lot{n > 1 ? "s" : ""}</option>)}
              </select></div>
          </div>
        )}
        {suspended && <div className="banner">All trading is suspended — open trades were closed and no bot will enter until you press <b>Trade</b>. This stays in force across days.</div>}
        {err && <div className="err" style={{ marginTop: 8 }}>{err}</div>}
      </div>

      <div className="grid g6">
        <div className="card kpi"><div className="l">Desk P&L</div><div className={`v ${tone(deskPnl.now)}`}>{inr(deskPnl.now)}</div></div>
        <div className="card kpi"><div className="l">Trades</div><div className="v">{trades}</div></div>
        <div className="card kpi"><div className="l">Hit rate</div><div className="v">{hit == null ? "—" : `${hit}%`}</div></div>
        <div className="card kpi"><div className="l">Open exposure</div><div className="v">{exposure ? `≈ ₹${(exposure / 1e5).toFixed(0)}L` : "₹0"}</div></div>
        <div className="card kpi"><div className="l">Bots on</div><div className="v">{on} of {bots.length}</div></div>
        <div className="card kpi"><div className="l">Nifty 50</div>
          <div className={`v ${tone(niftyChg)}`}>{niftyChg != null ? `${niftyChg > 0 ? "+" : ""}${niftyChg.toFixed(2)}%` : nifty ? nifty.toLocaleString("en-IN") : "—"}</div></div>
      </div>

      <div className="grid g3">
        {bots.length === 0 && <div className="card muted">No bots yet — define one in the Strategy tab.</div>}
        {bots.map((s) => {
          const p = botPnl(live, s.id);
          const stt = statuses[s.id];
          return (
            <div key={s.id} className="card bot" onClick={() => openBot(s.id)}>
              <div className="row" style={{ justifyContent: "space-between", flexWrap: "nowrap" }}>
                <div className="name">{s.name}</div>
                {isPm && <button className={`mini ${s.enabled ? "" : "go"}`} onClick={(e) => { e.stopPropagation(); setBot(s, !s.enabled); }}>
                  {s.enabled ? "Suspend" : "Resume"}</button>}
              </div>
              <div className="st" style={{ color: stt.col }}>{stt.text}</div>
              <div className="row" style={{ justifyContent: "space-between", marginTop: 14, flexWrap: "nowrap" }}>
                <span className={`pnl ${tone(p.now)}`}>{inr(p.now ?? 0)}</span>
                <Spark values={p.series} w={110} h={32} />
              </div>
              <div className="owner">{s.owner_name ?? s.created_by_email ?? ""}</div>
            </div>
          );
        })}
      </div>
      {offToday.length > 0 && <div className="muted note">{offToday.map((s) => s.name).join(" and ")} {offToday.length > 1 ? "are" : "is"} off today: {statuses[offToday[0].id].offToday}.</div>}

      <div className="grid g2">
        <div className="card">
          <h3>Live tape</h3>
          <div className="tape">
            {tape.length === 0 && <span className="muted">No trades yet today.</span>}
            {tape.map((e) => (
              <div key={e.id}>
                <span className="t">{hhmm(e.ts)}</span>
                <span className="m">{e.message.replace(/ (entry|long|short) signal — /, (_m, w: string) => (w === "entry" ? " entry · " : ` ${w} entry · `)).replace("_", " ")}</span>
                {e.pnl_inr != null && <span className={tone(e.pnl_inr)}>{inr(e.pnl_inr)}</span>}
              </div>
            ))}
          </div>
        </div>
        <div className="card">
          <h3>Guardrails</h3>
          <div className="guard">
            <div>Trading {suspended ? <b className="down">suspended</b> : <b className="up">on</b>} · {on} of {bots.length} bots on</div>
            <div>Desk cap ₹{cap.toLocaleString("en-IN")} · {used}% used</div>
            <div>Bot daily limit ₹{desk.bot_defaults.limits.daily_loss_inr.toLocaleString("en-IN")} default · set per bot</div>
            <div>{desk.bot_defaults.size.lots} lot per trade · risk ≤ ₹{(desk.bot_defaults.size.max_risk_inr / 1000).toFixed(0)}K</div>
          </div>
        </div>
      </div>
    </div>
  );
}
