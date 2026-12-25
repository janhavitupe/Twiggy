"use client";
import { useState } from "react";
import { API, api } from "../lib/api.ts";
import { setups } from "../lib/connect.ts";

/** Where a person gets the token that lets Claude, Cursor and others order for them. */
export function Connect({ onBack }: { onBack: () => void }) {
  const [token, setToken] = useState("");
  const [chosen, setChosen] = useState(0);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ text: string; bad?: boolean } | null>(null);

  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    setMessage(null);
    try { await action(); } catch (e) { setMessage({ text: (e as Error).message, bad: true }); }
    setBusy(false);
  };
  const create = () => run(async () => { setToken((await api<{ token: string }>("POST", "/api/tokens")).token); });
  const revoke = () => run(async () => {
    await api("DELETE", "/api/tokens");
    setToken("");
    setMessage({ text: "Done. No assistant can use your account until you create a new token." });
  });
  const copy = (text: string) => navigator.clipboard.writeText(text).then(
    () => setMessage({ text: "Copied." }),
    () => setMessage({ text: "Copying did not work. Select the text and copy it yourself.", bad: true }));

  const all = setups(`${API}/mcp`, token || "YOUR_TOKEN");
  const setup = all[chosen];
  return (
    <main className="center">
      <div className="sheet connect">
        <h2>Order from your own AI assistant</h2>
        <p className="quiet">Claude, Cursor and other MCP assistants can search, fill your cart and order from Twiggy. Your diet, allergies and order checks apply there too.</p>
        <p className="warn">Anyone with your token can order as you, and Twiggy cannot see whether an assistant really asked you first. Only connect assistants you trust.</p>
        {token
          ? <p><b>Your token is in the setup below.</b> It works for 90 days. Copy it now: it is not shown again.</p>
          : <button className="main" onClick={create} disabled={busy}>{busy ? "One moment…" : "Create a token"}</button>}
        <fieldset><legend>Set up</legend><div className="chips">
          {all.map((s, i) => <label key={s.name}><input type="radio" name="client" checked={i === chosen}
            onChange={() => setChosen(i)} /><span>{s.name}</span></label>)}
        </div></fieldset>
        <p>{setup.steps}</p>
        <pre tabIndex={0} aria-label={`Setup for ${setup.name}`}>{setup.code}</pre>
        <button className="main" onClick={() => copy(setup.code)} disabled={!token}>
          {token ? "Copy" : "Create a token first"}</button>
        {message && <p className={message.bad ? "error" : ""} role="status">{message.text}</p>}
        <p>Then ask your assistant: “Find me a masala dosa on Twiggy.”</p>
        <button className="link" onClick={revoke} disabled={busy}>Disconnect all assistants</button>
        <button className="link" onClick={onBack}>Back to chat</button>
      </div>
    </main>
  );
}
