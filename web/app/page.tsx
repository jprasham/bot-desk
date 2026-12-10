"use client";
import { useEffect, useState } from "react";
import type { Session } from "@supabase/supabase-js";
import { BotsTab } from "@/components/BotsTab";
import { DeskTab } from "@/components/DeskTab";
import { RiskTab } from "@/components/RiskTab";
import { StrategyTab } from "@/components/StrategyTab";
import { activeBots, useLive } from "@/lib/live";
import { hhmm } from "@/lib/rule";
import { supabase } from "@/lib/supabase";

const TABS = ["Desk", "Strategy", "Bots", "Risk"] as const;
type Tab = (typeof TABS)[number];

const nowIst = () => new Date().toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Kolkata" });

export default function Page() {
  const [session, setSession] = useState<Session | null>(null);
  const [role, setRole] = useState<"pm" | "viewer" | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("Desk");
  const [focusBot, setFocusBot] = useState<string | null>(null);
  const [clock, setClock] = useState(nowIst());

  // No sign-in step: each browser gets its own anonymous session (kept in local storage) with desk access.
  useEffect(() => {
    supabase.auth.getSession().then(async ({ data }) => {
      if (data.session) { setSession(data.session); return; }
      const r = await supabase.auth.signInAnonymously();
      if (r.error) setErr(r.error.message); else setSession(r.data.session);
    });
    const { data } = supabase.auth.onAuthStateChange((_e, s) => { if (s) setSession(s); });
    const t = setInterval(() => setClock(nowIst()), 15_000);
    return () => { data.subscription.unsubscribe(); clearInterval(t); };
  }, []);
  useEffect(() => {
    if (!session) return;
    supabase.from("app_users").select("role").eq("user_id", session.user.id).maybeSingle()
      .then(({ data, error }) => { if (error) setErr(error.message); setRole((data?.role as "pm" | "viewer") ?? null); });
  }, [session]);

  const live = useLive(!!session && !!role);
  if (err) return <div className="center card"><h3>Bot Desk</h3><div className="err">Couldn’t open the desk: {err}</div></div>;
  if (!session || !role) return <div className="center card muted">Opening the desk…</div>;

  const e = live.engine;
  const beatAge = e?.heartbeat_at ? (Date.now() - new Date(e.heartbeat_at).getTime()) / 1000 : null;
  const engineUp = beatAge != null && beatAge < 30;
  const feed = engineUp ? (e?.feed_ok ? "NSE feed live" : "NSE feed stale") : `engine idle${e?.heartbeat_at ? ` · last run ${hhmm(e.heartbeat_at)}` : ""}`;

  return (
    <div className="wrap">
      <div className="card head">
        <b>Bot Desk · {activeBots(live).length} bots</b>
        <span className="muted">
          <span className="dot" style={{ background: engineUp ? (e?.feed_ok ? "var(--up)" : "var(--warn)") : "var(--muted)", marginRight: 6 }} />
          PAPER · {feed} · {clock} IST
        </span>
      </div>
      {live.error && <div className="err" style={{ margin: "8px 0" }}>Data error: {live.error}</div>}
      <div className="tabs">
        {TABS.map((t) => <button key={t} className={tab === t ? "on" : ""} onClick={() => setTab(t)}>{t}</button>)}
      </div>
      {tab === "Desk" && <DeskTab live={live} isPm={role === "pm"} openBot={(id) => { setFocusBot(id); setTab("Bots"); }} />}
      {tab === "Strategy" && <StrategyTab live={live} isPm={role === "pm"} onSaved={(id) => { setFocusBot(id); setTab("Bots"); }} />}
      {tab === "Bots" && <BotsTab live={live} isPm={role === "pm"} focus={focusBot} setFocus={setFocusBot} />}
      {tab === "Risk" && <RiskTab live={live} />}
    </div>
  );
}
