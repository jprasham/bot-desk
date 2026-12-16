"use client";
import { useState } from "react";
import { activeBots, botLabel, type Live, type Strategy } from "@/lib/live";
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

/** Does this bot (or, for "desk", any bot shown) hold an open position right now? */
const hasOpen = (live: Live, bot: string) => {
  const ids = bot === "desk" ? new Set(activeBots(live).map((s) => s.id)) : new Set([bot]);
  return live.positions.some((p) => ids.has(p.strategy_id) && Number(p.qty) !== 0);
};

/** Today: the engine's latest mark while trades are open; otherwise today's closed trades from the trade log.
 *  (A stopped or cancelled run leaves its last mark behind; it must not count once nothing is open.) */
export function botPnl(live: Live, bot: string): { now: number | null; series: number[] } {
  const pts = live.pnl.filter((p) => p.bot === bot);
  const series = pts.map((p) => Number(p.realized) + Number(p.unrealized));
  if (hasOpen(live, bot) && series.length) return { now: series[series.length - 1], series };
  const day = new Date(Date.now() + 330 * 60_000).toISOString().slice(0, 10);
  const ids = bot === "desk" ? new Set(activeBots(live).map((s) => s.id)) : new Set([bot]);
  const closed = live.trades.filter((t) => t.session_day === day && ids.has(t.strategy_id));
  return { now: closed.reduce((a, t) => a + t.net_pnl, 0), series };
}

/** Since the bot started: every closed trade (net of costs) plus what is open now. */
export function overallPnl(live: Live, bot: string | null): number {
  const keep = bot ? new Set([bot]) : new Set(activeBots(live).map((s) => s.id));
  // earlier days' closed trades + Today exactly as the Today tile shows it (open trades: charges already paid count too)
  const day = new Date(Date.now() + 330 * 60_000).toISOString().slice(0, 10);
  const before = live.trades.filter((t) => keep.has(t.strategy_id) && t.session_day < day).reduce((a, t) => a + t.net_pnl, 0);
  return before + (botPnl(live, bot ?? "desk").now ?? 0);
}

/** Capital of the bots that are on, and the desk daily loss cap (config: sum of those bots' daily limits, or fixed ₹). */
export function deskCapital(live: Live): { capital: number; cap: number | null; fromBots: boolean } {
  // as the engine counts them: bots that are on and already trading (a new bot counts from its first session)
  const today = new Date(Date.now() + 330 * 60_000).toISOString().slice(0, 10);
  const on = activeBots(live).filter((s) => s.enabled && (live.versions[s.id]?.effective_from ?? "") <= today)
    .map((s) => (live.versions[s.id]?.rule ?? {}) as Rule);
  const capital = on.reduce((a, r) => a + Number(r.size?.capital_inr ?? 0), 0);
  const dl = desk.desk_limits as { daily_loss_cap?: string | null; daily_loss_cap_inr?: number | null };
  const fromBots = dl.daily_loss_cap === "sum_of_bot_limits";
  const sum = on.reduce((a, r) => a + Number(r.limits?.daily_loss_inr ?? 0), 0);
  return { capital, cap: fromBots ? sum || null : dl.daily_loss_cap_inr ?? null, fromBots };
}

const lakh = (n: number) => `₹${n.toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;

type DayTypeSize = { up: { risk_tiers: { risk_inr: number }[] }; neutral: { risk_inr: number }; down: { notional_per_side_inr: number } };
type Rule = { regimes?: string[]; window?: { entries: [string, string] };
  size?: { capital_inr?: number; risk_per_trade_inr?: number; max_position_inr?: number; max_risk_inr?: number; lots?: number; qty?: number };
  limits?: { daily_loss_inr?: number; max_open_positions?: number } };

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
  // a strategy module that can't trade today because its inputs are missing (ORB: results calendar, corporate actions, setups)
  const dayErr = fresh ? ((st?.detail as { day?: { error?: string } } | null)?.day?.error) : undefined;
  if (dayErr) return { text: `No entries today · ${dayErr}`, col: "var(--down)" };
  if (r.window && !(r.window.entries[0] <= now && now < r.window.entries[1])) return { text: "Window closed", col: "var(--muted)" };
  // Day-Type (BOT 3): the day type it fixed at 9:45, and any stop for the day ("UP day · Nifty +0.42% at 09:45")
  if (["day_type", "orb"].includes((r as { mode?: string }).mode ?? "") && fresh && st?.status_reason) return { text: `Scanning · ${st.status_reason}`, col: "var(--up)" };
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
  const deskOverall = overallPnl(live, null);
  const { capital, cap, fromBots } = deskCapital(live);
  const keep = new Set(bots.map((s) => s.id));
  const allTrades = live.trades.filter((t) => keep.has(t.strategy_id));
  const winRate = allTrades.length ? Math.round((100 * allTrades.filter((t) => t.net_pnl > 0).length) / allTrades.length) : null;
  const statesToday = Object.values(live.states).filter((s) => (s.detail as { session_date?: string } | null)?.session_date === day);
  const trades = statesToday.reduce((a, s) => a + s.trades_today, 0);
  const exposure = live.positions.reduce((a, p) => a + Math.abs(Number(p.qty) * Number(p.avg_price)), 0);
  const on = bots.filter((s) => s.enabled).length;
  const nSym = desk.index_symbols.nifty;
  const nifty = live.prices[nSym], niftyPrev = live.prevClose[nSym];
  const niftyChg = nifty && niftyPrev ? (nifty / niftyPrev - 1) * 100 : null;
  const used = cap && deskPnl.now != null && deskPnl.now < 0 ? Math.round((-deskPnl.now / cap) * 100) : 0;
  const onBots = bots.filter((s) => s.enabled).map((s) => ({ s, r: (live.versions[s.id]?.rule ?? {}) as Rule }));
  const same = <T,>(xs: T[]) => xs.length > 0 && xs.every((x) => x === xs[0]);
  const lossLimits = onBots.map((b) => b.r.limits?.daily_loss_inr ?? 0);
  const perTrade = onBots.map((b) => {
    const orb = (b.r as { mode?: string; orb?: { risk_pct: number; max_position_pct: number; loss_budget_pct: number } }).orb;
    if ((b.r as { mode?: string }).mode === "orb" && orb) {
      const c = Number(b.r.size?.capital_inr ?? 0);
      return `risk ${orb.risk_pct}% (${lakh((c * orb.risk_pct) / 100)}) · max ${orb.max_position_pct}% (${lakh((c * orb.max_position_pct) / 100)}) per stock · ` +
        `day budget ${orb.loss_budget_pct}% incl. open risk`;
    }
    const dt = (b.r as { mode?: string; day_type?: DayTypeSize }).mode === "day_type" ? (b.r as { day_type: DayTypeSize }).day_type : null;
    if (!dt) return null;
    const risks = [...dt.up.risk_tiers.map((t) => t.risk_inr), dt.neutral.risk_inr];
    return `risk ${lakh(Math.min(...risks))}–${lakh(Math.max(...risks))} by Total, pairs ${lakh(dt.down.notional_per_side_inr)} a side · ` +
      `max ${lakh(b.r.size?.max_position_inr ?? 0)} per stock`;
  }).map((x, i) => x ?? (onBots[i].r.size?.risk_per_trade_inr
    ? `risk ${lakh(onBots[i].r.size!.risk_per_trade_inr!)}${onBots[i].r.size?.max_position_inr ? ` · max ${lakh(onBots[i].r.size!.max_position_inr!)} per stock` : ""}`
    : `${onBots[i].r.size?.lots ? `${onBots[i].r.size?.lots} lot` : `${onBots[i].r.size?.qty ?? "?"} shares`} · risk ≤ ${lakh(onBots[i].r.size?.max_risk_inr ?? 0)}`));
  const marginPct = desk.desk_limits.margin_used_max_pct_of_capital;
  const statuses = Object.fromEntries(bots.map((s) => [s.id, botStatus(live, s)]));
  const offToday = bots.filter((s) => statuses[s.id].offToday);
  const shown = new Set(bots.map((b) => b.id));                          // archived bots' history stays off the desk
  const dayStart = new Date(`${day}T00:00:00+05:30`).toISOString();
  const tape = live.events.filter((e) => e.ts >= dayStart && (!e.strategy_id || shown.has(e.strategy_id)) &&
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
        <div className="card kpi"><div className="l">P&L today</div><div className={`v ${tone(deskPnl.now ?? 0)}`}>{inr(deskPnl.now ?? 0)}</div></div>
        <div className="card kpi"><div className="l">P&L overall</div><div className={`v ${tone(deskOverall)}`}>{inr(deskOverall)}</div></div>
        <div className="card kpi"><div className="l">Trades</div><div className="v">{trades}<span className="sub"> today · {allTrades.length} total</span></div></div>
        <div className="card kpi"><div className="l">Hit rate</div><div className="v">{winRate == null ? "—" : `${winRate}%`}<span className="sub"> overall</span></div></div>
        <div className="card kpi"><div className="l">Open exposure</div><div className="v">{exposure ? `≈ ₹${(exposure / 1e5).toFixed(1)}L` : "₹0"}</div></div>
        <div className="card kpi"><div className="l">Nifty 50</div>
          <div className={`v ${tone(niftyChg)}`}>{niftyChg != null ? `${niftyChg > 0 ? "+" : ""}${niftyChg.toFixed(2)}%` : nifty ? nifty.toLocaleString("en-IN") : "—"}</div></div>
      </div>

      <div className="grid g3">
        {bots.length === 0 && <div className="card muted">No bots yet — define one in the Strategy tab.</div>}
        {bots.map((s) => {
          const p = botPnl(live, s.id);
          const stt = statuses[s.id];
          const all = overallPnl(live, s.id);
          const start = live.startDay[s.id];
          return (
            <div key={s.id} className="card bot" onClick={() => openBot(s.id)}>
              <div className="row" style={{ justifyContent: "space-between", flexWrap: "nowrap" }}>
                <div className="name">{botLabel(live, s)}</div>
                {isPm && <button className={`mini ${s.enabled ? "" : "go"}`} onClick={(e) => { e.stopPropagation(); setBot(s, !s.enabled); }}>
                  {s.enabled ? "Suspend" : "Resume"}</button>}
              </div>
              <div className="st" style={{ color: stt.col }}>{stt.text}</div>
              <div className="row" style={{ justifyContent: "space-between", marginTop: 12, flexWrap: "nowrap" }}>
                <div><div className="lbl">Today</div><span className={`pnl ${tone(p.now ?? 0)}`}>{inr(p.now ?? 0)}</span></div>
                <div><div className="lbl">Overall</div><span className={`pnl ${tone(all)}`}>{inr(all)}</span></div>
                <Spark values={p.series} w={90} h={32} />
              </div>
              <div className="owner">{s.owner_name ?? s.created_by_email ?? ""}{start ? ` · since ${dayLabel(start)}` : ""}</div>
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
            <div>Desk capital {lakh(capital)} <span className="muted">(bots that are on)</span></div>
            <div>Desk daily loss cap {cap ? lakh(cap) : "—"}{fromBots ? <span className="muted"> (sum of the bots&apos; limits)</span> : null} · {used}% used</div>
            <div>Bot daily loss limit {same(lossLimits) ? `${lakh(lossLimits[0])} each` : onBots.map((b, i) => `${b.s.name} ${lakh(lossLimits[i])}`).join(" · ")}</div>
            <div>Per trade {same(perTrade) ? perTrade[0] : onBots.map((b, i) => `${b.s.name}: ${perTrade[i]}`).join(" · ")}</div>
            <div>Margin ≤ {marginPct}% of capital ({lakh((capital * marginPct) / 100)})</div>
          </div>
        </div>
      </div>
    </div>
  );
}
