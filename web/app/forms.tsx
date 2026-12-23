"use client";
import { type FormEvent, useState } from "react";
import { api, session } from "../lib/api.ts";
import type { Profile } from "../lib/types.ts";

function useSubmit(action: (form: FormData) => Promise<void>) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError("");
    try { await action(form); } catch (e) { setError((e as Error).message); setBusy(false); }
  };
  return { busy, error, submit };
}

export function SignIn({ onDone }: { onDone: () => void }) {
  const [creating, setCreating] = useState(false);
  const { busy, error, submit } = useSubmit(async (form) => {
    const reply = await api<{ session: string }>("POST", creating ? "/api/auth/signup" : "/api/auth/login",
      Object.fromEntries(form));
    session.set(reply.session);
    onDone();
  });
  return (
    <main className="center">
      <form className="sheet" onSubmit={submit}>
        <h2>{creating ? "Create your account" : "Log in"}</h2>
        <p className="quiet">Tell Genie what you feel like eating. It checks your diet and allergies, shows you the bill, and orders only when you say yes.</p>
        {creating && <label>Name<input name="name" autoComplete="name" required maxLength={100} /></label>}
        <label>Email<input name="email" type="email" autoComplete="email" required maxLength={254} /></label>
        <label>Password<input name="password" type="password" required minLength={creating ? 8 : 1} maxLength={128}
          autoComplete={creating ? "new-password" : "current-password"} />
          {creating && <small>At least 8 characters.</small>}</label>
        {error && <p className="error" role="alert">{error}</p>}
        <button className="main" disabled={busy}>{busy ? "One moment…" : creating ? "Create account" : "Log in"}</button>
        <button type="button" className="link" onClick={() => setCreating(!creating)}>
          {creating ? "I already have an account" : "Create an account"}</button>
      </form>
    </main>
  );
}

const DIETS = [["veg", "Veg"], ["jain", "Jain"], ["eggetarian", "Veg and egg"], ["nonveg", "Everything"]];
const ALLERGENS = [["dairy", "Dairy"], ["gluten", "Gluten"], ["soy", "Soy"], ["peanut", "Peanut"],
  ["tree_nut", "Tree nuts"], ["egg", "Egg"], ["shellfish", "Shellfish"]];
const CITIES = ["Bengaluru", "Chennai", "Delhi", "Hyderabad", "Mumbai", "Pune"];

export function ProfileForm({ profile, onDone, onCancel }:
  { profile: Profile | null; onDone: () => void; onCancel?: () => void }) {
  const known = ALLERGENS.map(([value]) => value);
  const { busy, error, submit } = useSubmit(async (form) => {
    const other = String(form.get("other")).split(",").map((a) => a.trim()).filter(Boolean);
    await api("PUT", "/api/profile", {
      diet: form.get("diet"), city: form.get("city"), address: form.get("address"),
      allergens: [...form.getAll("allergens"), ...other],
      default_budget: form.get("budget") ? Number(form.get("budget")) : null,
    });
    onDone();
  });
  return (
    <main className="center">
      <form className="sheet" onSubmit={submit}>
        <h2>{profile ? "Your profile" : "Before you order"}</h2>
        <p className="quiet">Genie never adds a dish that breaks your diet or lists one of your allergens.</p>
        <fieldset><legend>I eat</legend><div className="chips">
          {DIETS.map(([value, label]) => <label key={value}><input type="radio" name="diet" value={value} required
            defaultChecked={profile?.diet === value} /><span>{label}</span></label>)}
        </div></fieldset>
        <fieldset><legend>I am allergic to</legend><div className="chips">
          {ALLERGENS.map(([value, label]) => <label key={value}><input type="checkbox" name="allergens" value={value}
            defaultChecked={profile?.allergens.includes(value)} /><span>{label}</span></label>)}
        </div></fieldset>
        <label>Other allergies<input name="other" placeholder="fish, sesame"
          defaultValue={profile?.allergens.filter((a) => !known.includes(a)).join(", ")} />
          <small>Restaurants do not list these, so Genie warns you before each order.</small></label>
        <label>City<select name="city" required defaultValue={profile?.city ?? ""}>
          <option value="" disabled>Choose a city</option>{CITIES.map((c) => <option key={c}>{c}</option>)}</select></label>
        <label>Delivery address<textarea name="address" rows={2} required autoComplete="street-address"
          defaultValue={profile?.address} /></label>
        <label>Usual budget per order, in ₹ (optional)<input name="budget" type="number" inputMode="numeric" min={1}
          defaultValue={profile?.default_budget ?? ""} /></label>
        {error && <p className="error" role="alert">{error}</p>}
        <button className="main" disabled={busy}>{busy ? "Saving…" : "Save"}</button>
        {onCancel && <button type="button" className="link" onClick={onCancel}>Back to chat</button>}
      </form>
    </main>
  );
}
