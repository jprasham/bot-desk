"use client";
import type { Live } from "@/lib/live";
import { hhmm, inr } from "@/lib/rule";
import { desk } from "@/lib/supabase";
import { botPnl, deskCapital } from "./DeskTab";

const bar = (used: number, limit: number) => {
  const pct = limit ? Math.min(100, Math.round((used / limit) * 100)) : 0;
  const col = pct >= 100 ? "var(--down)" : pct >= 70 ? "var(--warn)" : "var(--up)";
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
      <div style={{ width: 120, height: 6, background: "var(--line)", borderRadius: 3 }}>
        <div style={{ width: `${pct}%`, height: 6, background: col, borderRadius: 3 }} />
      </div>
      <span className="muted" style={{ fontSize: 12 }}>{pct}%</span>
    </div>
  );
};

export function RiskTab({ live }: { live: Live }) {
  const dl = desk.desk_limits;
  const deskNow = botPnl(live, "desk").now ?? 0;
  const deskLoss = Math.max(0, -deskNow);
  const { cap } = deskCapital(live);
  const capTxt = cap ? `₹${Math.round(cap).toLocaleString("en-IN")}` : "—";
  const c = live.controls;
  const missing = [
    desk.session.bad_tick_filter_pct == null && "session.bad_tick_filter_pct",
    desk.instruments.future.roll_days_before_expiry == null && "instruments.future.roll_days_before_expiry",
  ].filter(Boolean);
  const ladder = [
    ["Bot hits its daily loss", "Pause bot for the day", "Auto next session", "per bot"],
    ["Desk hits its daily cap", "Flatten all, all bots off", "PM restarts next day", capTxt],
    ["Desk weekly drawdown", "Max 1 lot everywhere", "PM review", dl.weekly_drawdown_inr ? `₹${Number(dl.weekly_drawdown_inr).toLocaleString("en-IN")}` : "not set"],
    ["Desk monthly drawdown", "Back to replay, review every bot", "Written post-mortem", dl.monthly_drawdown_inr ? `₹${Number(dl.monthly_drawdown_inr).toLocaleString("en-IN")}` : "not set"],
  ];
  const riskEvents = live.events.filter((e) => ["risk", "reject", "feed", "token", "control", "system", "scan", "warn", "engine"].includes(e.kind)).slice(0, 40);

  return (
    <div className="grid" style={{ gap: 12 }}>
      {missing.length > 0 && <div className="find red">The engine won’t start until these are set in <span className="code">config/desk.yaml</span>: {missing.join(", ")}.</div>}
      <div className="grid g2">
        <div className="card">
          <h3>Bot layer</h3>
          <table>
            <thead><tr><th>Bot</th><th>Loss today vs limit</th><th>Trades vs max</th><th>Losses in a row</th><th>Status</th></tr></thead>
            <tbody>
              {live.strategies.filter((s) => s.stage === "paper" || s.stage === "live").map((s) => {
                const lim = (live.versions[s.id]?.rule.limits ?? {}) as Record<string, number | undefined>;
                const st = live.states[s.id];
                return (
                  <tr key={s.id}><td>{s.name}</td>
                    <td>{bar(Number(st?.loss_today_inr ?? 0), lim.daily_loss_inr ?? 0)}<span className="muted" style={{ fontSize: 12 }}>{inr(-(st?.loss_today_inr ?? 0))} / ₹{(lim.daily_loss_inr ?? 0).toLocaleString("en-IN")}</span></td>
                    <td>{st?.trades_today ?? 0} / {lim.max_trades_day ?? "no cap"}</td>
                    <td>{st?.consecutive_losses ?? 0} / {lim.consecutive_losses ?? "no cap"}</td>
                    <td>{s.enabled ? st?.status ?? "scanning" : "off"}{st?.status_reason ? ` — ${st.status_reason}` : ""}</td></tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <div className="card">
          <h3>Desk layer</h3>
          <dl className="dl">
            <dt>Daily cap</dt><dd>{bar(deskLoss, cap ?? 0)}{inr(deskNow)} of −{capTxt}</dd>
            <dt>Margin cap</dt><dd>{dl.margin_used_max_pct_of_capital}% of each bot’s capital and of the desk total</dd>
            <dt>Bad-price filter</dt><dd>{Object.entries(desk.session.bad_tick_filter_pct as Record<string, number>).map(([k, v]) => `${k} ${v}%`).join(" · ")}</dd>
            <dt>Futures roll</dt><dd>next month’s contract {desk.instruments.future.roll_days_before_expiry} trading days before expiry</dd>
            <dt>Per-stock lots</dt><dd>≤ {dl.max_lots_per_symbol_all_bots} lots across bots</dd>
            <dt>Sector cap</dt><dd>{dl.sector_max_pct_of_gross ? `≤ ${dl.sector_max_pct_of_gross}% of gross` : "none"}</dd>
            <dt>PM controls</dt><dd>{c ? `${c.trade_today ? "trading" : "stood down"} · ${c.regime} · ${c.direction} · max ${c.max_lots} lot(s)` : "—"}</dd>
          </dl>
        </div>
      </div>
      <div className="grid g2">
        <div className="card">
          <h3>Drawdown ladder</h3>
          <table><thead><tr><th>Trigger</th><th>Action</th><th>Undo</th><th>Threshold</th></tr></thead>
            <tbody>{ladder.map((r) => <tr key={r[0]}>{r.map((x, i) => <td key={i} className={x === "not set" ? "warn" : ""}>{x}</td>)}</tr>)}</tbody></table>
          <p className="muted" style={{ fontSize: 12 }}>Order of checks on every signal: PM stand-down → regime → direction → bot limits → desk limits → order sanity → paper broker. The first “no” stops it and is logged.</p>
        </div>
        <div className="card">
          <h3>Risk log</h3>
          <div className="tape">
            {riskEvents.length === 0 && <span className="muted">Nothing yet.</span>}
            {riskEvents.map((e) => <div key={e.id}><span className="t">{hhmm(e.ts)}</span><span className={`m ${e.level === "error" ? "down" : e.level === "warn" ? "warn" : ""}`}>{e.message}</span></div>)}
          </div>
        </div>
      </div>
    </div>
  );
}
