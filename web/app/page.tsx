"use client";
import { useCallback, useEffect, useState } from "react";
import { ApiError, api, onWaking, session } from "../lib/api.ts";
import type { Profile } from "../lib/types.ts";
import { Chat } from "./chat.tsx";
import { Connect } from "./connect.tsx";
import { ProfileForm, SignIn } from "./forms.tsx";

type Screen = "loading" | "sign-in" | "profile" | "chat" | "connect" | "failed";

export default function Page() {
  const [screen, setScreen] = useState<Screen>("loading");
  const [profile, setProfile] = useState<Profile | null>(null);
  const [waking, setWaking] = useState(false);
  const [problem, setProblem] = useState("");

  const open = useCallback(async () => {
    if (!session.get()) return setScreen("sign-in");
    setScreen("loading");
    try {
      setProfile(await api<Profile>("GET", "/api/profile"));
      setScreen("chat");
    } catch (error) {
      const e = error as ApiError;
      if (e.status === 401) { session.clear(); setScreen("sign-in"); }
      else if (e.code === "PROFILE_REQUIRED") { setProfile(null); setScreen("profile"); }
      else { setProblem(e.message); setScreen("failed"); }
    }
  }, []);

  useEffect(() => { onWaking(setWaking); void open(); }, [open]);

  const leave = useCallback(() => { session.clear(); setProfile(null); setScreen("sign-in"); }, []);
  const logOut = async () => { await api("POST", "/api/auth/logout").catch(() => {}); leave(); };

  return (
    <div className="shell">
      <header>
        <h1>Twiggy <span>Genie</span></h1>
        {(screen === "chat" || screen === "profile" || screen === "connect") && <nav>
          {screen === "chat" && <button onClick={() => setScreen("connect")}>Connect AI</button>}
          {screen === "chat" && <button onClick={() => setScreen("profile")}>Profile</button>}
          <button onClick={logOut}>Log out</button>
        </nav>}
      </header>
      {waking && <p className="waking" role="status"><i className="dot" />Waking up the server. This can take up to a minute.</p>}
      {screen === "loading" && <main className="center"><p className="quiet">Opening your chat…</p></main>}
      {screen === "failed" && <main className="center"><p>{problem}</p><button className="main" onClick={open}>Try again</button></main>}
      {screen === "sign-in" && <SignIn onDone={open} />}
      {screen === "profile" && <ProfileForm profile={profile} onDone={open} onCancel={profile ? () => setScreen("chat") : undefined} />}
      {screen === "connect" && <Connect onBack={() => setScreen("chat")} />}
      {screen === "chat" && profile && <Chat profile={profile} onSignedOut={leave} />}
    </div>
  );
}
