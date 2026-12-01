"use client";
import { useEffect, useState } from "react";
import { FunctionsHttpError, type Session } from "@supabase/supabase-js";
import { BotsTab } from "@/components/BotsTab";
import { DeskTab } from "@/components/DeskTab";
import { RiskTab } from "@/components/RiskTab";
import { StrategyTab } from "@/components/StrategyTab";
import { useLive } from "@/lib/live";
import { hhmm } from "@/lib/rule";
import { desk, supabase } from "@/lib/supabase";

const TABS = ["Desk", "Strategy", "Bots", "Risk"] as const;
type Tab = (typeof TABS)[number];

function EnterEmail() {
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const go = async () => {
    const e = email.trim().toLowerCase();
    if (!e) { setMsg("Enter your email."); return; }
    setBusy(true); setMsg(null);
    const { data, error } = await supabase.functions.invoke("enter", { body: { email: e } });
    if (error) {
      const payload = error instanceof FunctionsHttpError ? await error.context.json().catch(() => ({})) : {};
      setMsg(payload.error ?? error.message); setBusy(false); return;
    }
    const r = await supabase.auth.verifyOtp({ token_hash: data.token_hash, type: "magiclink" });
    if (r.error) setMsg(r.error.message);
    setBusy(false);
  };
  return (
    <div className="center card">
      <h3>Bot Desk</h3>
      <p className="muted" style={{ marginTop: 0, fontSize: 13 }}>{desk.access.signup_hint}</p>
      <div className="grid" style={{ gap: 8 }}>
        <input type="email" placeholder="name@deloreanpartners.com" value={email} autoFocus
               onChange={(ev) => setEmail(ev.target.value)} onKeyDown={(ev) => ev.key === "Enter" && go()} />
        <div className="row"><button className="btn" disabled={busy} onClick={go}>{busy ? "Opening…" : "Continue"}</button></div>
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
  if (!session) return <EnterEmail />;
  if (!role) return (
    <div className="center card">
      <h3>Waiting for access</h3>
      <p className="muted">{session.user.email} isn’t on the access list. Ask the PM to add this user id to <span className="code">app_users</span>:</p>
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
          <button className="btn ghost" onClick={() => supabase.auth.signOut()}>Switch email</button>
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
