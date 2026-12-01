"use client";
import { useEffect, useState } from "react";
import type { Session } from "@supabase/supabase-js";
import { BotsTab } from "@/components/BotsTab";
import { DeskTab } from "@/components/DeskTab";
import { RiskTab } from "@/components/RiskTab";
import { StrategyTab } from "@/components/StrategyTab";
import { useLive } from "@/lib/live";
import { hhmm } from "@/lib/rule";
import { desk, supabase } from "@/lib/supabase";

const TABS = ["Desk", "Strategy", "Bots", "Risk"] as const;
type Tab = (typeof TABS)[number];

function SignIn() {
  const [email, setEmail] = useState("");
  const [pw, setPw] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const go = async (mode: "in" | "up") => {
    setMsg(null);
    const r = mode === "in" ? await supabase.auth.signInWithPassword({ email, password: pw })
                            : await supabase.auth.signUp({ email, password: pw, options: { emailRedirectTo: window.location.origin } });
    if (r.error) setMsg(r.error.message);
    else if (mode === "up" && !r.data.session) setMsg("Check your email to confirm, then sign in.");
  };
  return (
    <div className="center card">
      <h3>Bot Desk — sign in</h3>
      <p className="muted" style={{ marginTop: 0, fontSize: 13 }}>{desk.access.signup_hint}</p>
      <div className="grid" style={{ gap: 8 }}>
        <input type="email" placeholder="email" value={email} onChange={(e) => setEmail(e.target.value)} />
        <input type="password" placeholder="password" value={pw} onChange={(e) => setPw(e.target.value)}
               onKeyDown={(e) => e.key === "Enter" && go("in")} />
        <div className="row">
          <button className="btn" onClick={() => go("in")}>Sign in</button>
          <button className="btn ghost" onClick={() => go("up")}>Create account</button>
        </div>
        {msg && <div className="err">{msg}</div>}
      </div>
    </div>
  );
}

export default function Page() {
  const [session, setSession] = useState<Session | null>(null);
  const [ready, setReady] = useState(false);
  const [role, setRole] = useState<"pm" | "viewer" | null>(null);
  const [tab, setTab] = useState<Tab>("Desk");
  const [focusBot, setFocusBot] = useState<string | null>(null);

  useEffect(() => {
    supabase.auth.getSession().then(({ data }) => { setSession(data.session); setReady(true); });
    const { data } = supabase.auth.onAuthStateChange((_e, s) => setSession(s));
    return () => data.subscription.unsubscribe();
  }, []);
  useEffect(() => {
    if (!session) { setRole(null); return; }
    supabase.from("app_users").select("role").eq("user_id", session.user.id).maybeSingle()
      .then(({ data }) => setRole((data?.role as "pm" | "viewer") ?? null));
  }, [session]);

  const live = useLive(!!session && !!role);
  if (!ready) return null;
  if (!session) return <SignIn />;
  if (!role) return (
    <div className="center card">
      <h3>Waiting for access</h3>
      <p className="muted">Signed in as {session.user.email}. This address doesn’t get access automatically — ask the PM to add this user id to <span className="code">app_users</span>:</p>
      <p className="code" style={{ wordBreak: "break-all" }}>{session.user.id}</p>
      <button className="btn ghost" onClick={() => supabase.auth.signOut()}>Sign out</button>
    </div>
  );

  const e = live.engine;
  const beatAge = e?.heartbeat_at ? (Date.now() - new Date(e.heartbeat_at).getTime()) / 1000 : null;
  const engineUp = beatAge != null && beatAge < 30;
  const isPm = role === "pm";

  return (
    <div className="wrap">
      <div className="top">
        <h1>Bot Desk · {live.strategies.filter((s) => s.stage === "paper").length} bots</h1>
        <span className="badge pass">PAPER</span>
        <div className="meta">
          <span><span className="dot" style={{ background: engineUp ? (e?.feed_ok ? "var(--up)" : "var(--warn)") : "var(--muted)" }} />{" "}
            {engineUp ? `${e?.run_name} run · ${e?.feed_ok ? "feed live" : "feed stale"} · ${e?.ws_symbols}/${e?.ws_limit} symbols` : `engine idle${e?.message ? ` — ${e.message}` : ""}`}
          </span>
          {e?.heartbeat_at && <span>last beat {hhmm(e.heartbeat_at)} IST</span>}
          <span>{session.user.email} ({role})</span>
          <button className="btn ghost" onClick={() => supabase.auth.signOut()}>Sign out</button>
        </div>
      </div>
      {live.error && <div className="err" style={{ marginBottom: 10 }}>Data error: {live.error}</div>}
      <div className="tabs">
        {TABS.map((t) => <button key={t} className={tab === t ? "on" : ""} onClick={() => setTab(t)}>{t}</button>)}
      </div>
      {tab === "Desk" && <DeskTab live={live} isPm={isPm} openBot={(id) => { setFocusBot(id); setTab("Bots"); }} />}
      {tab === "Strategy" && <StrategyTab live={live} isPm={isPm} onSaved={(id) => { setFocusBot(id); setTab("Bots"); }} />}
      {tab === "Bots" && <BotsTab live={live} isPm={isPm} focus={focusBot} setFocus={setFocusBot} />}
      {tab === "Risk" && <RiskTab live={live} />}
    </div>
  );
}
