"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api, chat } from "../lib/api.ts";
import { type Turn, apply, describe, fromHistory, newTurn, outcome } from "../lib/turn.ts";
import type { Cart, Order, Preview, Profile } from "../lib/types.ts";
import { Bill, OrderStatus, isActive, rupees, stage } from "./panel.tsx";

type History = { messages: { role: string; text: string }[]; preview: Preview | null; notice: string };
const IDEAS = ["Something spicy under ₹300", "One masala dosa", "Ek paneer biryani mangwa do"];

export function Chat({ profile, onSignedOut }: { profile: Profile; onSignedOut: () => void }) {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [cart, setCart] = useState<Cart | null>(null);
  const [order, setOrder] = useState<Order | null>(null);
  const [notice, setNotice] = useState("");
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [draft, setDraft] = useState("");
  const [panelOpen, setPanelOpen] = useState(false);
  const [problem, setProblem] = useState("");
  const end = useRef<HTMLDivElement>(null);

  const failed = useCallback((error: unknown) => {
    if ((error as ApiError).status === 401) onSignedOut();
    else setProblem((error as Error).message);
  }, [onSignedOut]);

  const load = useCallback(async () => {
    try {
      const [history, saved, latest] = await Promise.all([
        api<History>("GET", "/api/chat"), api<Cart>("GET", "/api/cart"),
        api<Order>("GET", "/api/orders/latest").catch((e: ApiError) => { if (e.status === 404) return null; throw e; }),
      ]);
      setTurns(fromHistory(history.messages, history.preview));
      setNotice(history.notice);
      setCart(saved.items.length ? saved : null);
      setOrder(latest && isActive(latest) ? latest : null);
      setProblem("");
    } catch (error) { failed(error); }
    setLoaded(true);
  }, [failed]);

  useEffect(() => { void load(); }, [load]);
  useEffect(() => { end.current?.scrollIntoView({ block: "end" }); }, [turns]);

  const send = async (text: string) => {
    text = text.trim();
    if (!text || busy) return;
    setBusy(true);
    setDraft("");
    setProblem("");
    setPanelOpen(false);
    setTurns((all) => [...all, newTurn(text)]);
    const change = (update: (turn: Turn) => Turn) => setTurns((all) => [...all.slice(0, -1), update(all[all.length - 1])]);
    let finished = false;
    try {
      for await (const event of chat(text)) {
        if (event.type === "cart") setCart(event.cart?.items.length ? event.cart : null);
        if (event.type === "preview") setCart(event.preview.cart);
        if (event.type === "order") setOrder(event.order);
        finished = event.type === "done";
        change((turn) => apply(turn, event));
      }
      if (!finished) throw new Error("The connection dropped, but Genie may have finished. Reload the page before you try again.");
    } catch (error) {
      if ((error as ApiError).status === 401) return onSignedOut();
      change((turn) => ({ ...turn, error: (error as Error).message, done: true }));
    } finally { setBusy(false); }
  };

  const startOver = async () => {
    try { await api("DELETE", "/api/chat"); setTurns([]); } catch (error) { failed(error); }
  };

  const count = cart?.items.reduce((sum, i) => sum + i.quantity, 0) ?? 0;
  return (
    <main className="talk">
      <section className="chat" aria-label="Chat with Genie">
        <div className="log" role="log" aria-live="polite">
          {loaded && !turns.length && <div className="empty">
            <h2>What are you hungry for?</h2>
            <p className="quiet">Name a dish, a budget or a mood, in English, हिंदी or Hinglish.</p>
            <div className="ideas">{IDEAS.map((idea) => <button key={idea} onClick={() => send(idea)}>{idea}</button>)}</div>
          </div>}
          {turns.map((turn, i) => <TurnView key={i} turn={turn} last={i === turns.length - 1} busy={busy} onConfirm={() => send("yes")} />)}
          <div ref={end} />
        </div>
        {problem && <p className="error" role="alert">{problem} <button className="link" onClick={load}>Try again</button></p>}
        <button className="cartbar" onClick={() => setPanelOpen(!panelOpen)} aria-expanded={panelOpen}>
          <span>{order && isActive(order) ? `Order: ${stage(order).toLowerCase()}` : count ? `Cart, ${count} ${count === 1 ? "item" : "items"}` : "Cart is empty"}</span>
          <b>{count ? rupees(cart!.total) : ""} {panelOpen ? "Hide" : "Show"}</b>
        </button>
        <form className="composer" onSubmit={(e) => { e.preventDefault(); void send(draft); }}>
          <input value={draft} onChange={(e) => setDraft(e.target.value)} maxLength={1000} aria-label="Message to Genie"
            placeholder="Two veg biryanis under ₹600" autoComplete="off" enterKeyHint="send" />
          <button className="main" disabled={busy || !draft.trim()}>Send</button>
        </form>
        <p className="notice">{notice} {turns.length > 0 && <button className="link" onClick={startOver} disabled={busy}>Clear chat</button>}</p>
      </section>
      <aside className={panelOpen ? "panel open" : "panel"} aria-label="Cart and order">
        {order && <OrderStatus order={order} onChange={setOrder} />}
        <section>
          <h2>Your cart</h2>
          {cart ? <Bill cart={cart} /> : <p className="quiet">Nothing here yet. Dishes appear as Genie adds them.</p>}
          {cart?.problems.map((p) => <p key={p.code + p.message} className="error">{p.message}</p>)}
          {cart?.max_total ? <p className="quiet">Your limit for this order is {rupees(cart.max_total)}.</p> : null}
        </section>
        <p className="quiet">Delivering in {profile.city}. {profile.allergens.length
          ? `Avoiding ${profile.allergens.join(", ").replaceAll("_", " ")}.` : "No allergies saved."}</p>
      </aside>
    </main>
  );
}

function TurnView({ turn, last, busy, onConfirm }: { turn: Turn; last: boolean; busy: boolean; onConfirm: () => void }) {
  return (
    <article className="turn">
      {turn.user && <p className="mine">{turn.user}</p>}
      {turn.steps.length > 0 && <ol className="steps" aria-label="What Genie did">
        {turn.steps.map((step, i) => <li key={i} className={step.ok === false ? "bad" : step.ok ? "good" : "now"}>
          {describe(step)}{step.summary && <span>{outcome(step.summary)}</span>}</li>)}
      </ol>}
      {turn.text.length > 0 && <p className="genie">{turn.text.join("\n")}</p>}
      {!turn.done && <p className="quiet thinking"><i className="dot" />{turn.steps.length ? "Working on it" : "Genie is reading your message"}</p>}
      {turn.preview && <div className={last ? "ticket" : "ticket old"}>
        <Bill cart={turn.preview.cart} />
        <p className="to">To {turn.preview.delivery_address}</p>
        {turn.preview.note && <p className="warn">Please note: {turn.preview.note}.</p>}
        {last && <button className="main" onClick={onConfirm} disabled={busy}>
          {turn.preview.asked_twice ? "Yes, order anyway" : `Confirm, ${rupees(turn.preview.cart.total)}`}</button>}
        {last && <p className="quiet">Or tell Genie what to change.</p>}
      </div>}
      {turn.error && <p className="error" role="alert">{turn.error}</p>}
    </article>
  );
}
