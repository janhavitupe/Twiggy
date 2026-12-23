"use client";
import { useEffect, useState } from "react";
import { api } from "../lib/api.ts";
import type { Cart, Order, Status } from "../lib/types.ts";

export const rupees = (value: number) => `₹${value.toLocaleString("en-IN")}`;
export const isActive = (order: Order) => order.status !== "DELIVERED" && order.status !== "CANCELLED";

export function Bill({ cart }: { cart: Pick<Cart, "restaurant_name" | "items" | "total"> & { eta_minutes?: number | null } }) {
  return (
    <div className="bill">
      <h3>{cart.restaurant_name}</h3>
      <ul>{cart.items.map((i) => <li key={i.dish_id}><span>{i.quantity} × {i.name}{i.spice_level != null && <small>Spice {i.spice_level} of 5</small>}</span><b>{rupees(i.line_total)}</b></li>)}</ul>
      <p className="total"><span>Total</span><b>{rupees(cart.total)}</b></p>
      {cart.eta_minutes ? <p className="quiet">Arrives in about {cart.eta_minutes} minutes</p> : null}
    </div>
  );
}

const STAGES: [Status, string][] = [["PLACED", "Placed"], ["ACCEPTED", "Accepted"], ["PREPARING", "Being cooked"],
  ["OUT_FOR_DELIVERY", "On its way"], ["DELIVERED", "Delivered"]];

export const stage = (order: Order) => STAGES.find(([status]) => status === order.status)?.[1] ?? "Cancelled";

/** Asks for the status every 5 seconds, but only while the page is visible and the order is moving. */
export function OrderStatus({ order, onChange }: { order: Order; onChange: (order: Order) => void }) {
  const [error, setError] = useState("");
  const moving = isActive(order);
  useEffect(() => {
    if (!moving) return;
    const check = () => { if (!document.hidden) api<Order>("GET", `/api/orders/${order.order_id}`).then(onChange, () => {}); };
    const timer = setInterval(check, 5000);
    document.addEventListener("visibilitychange", check);
    return () => { clearInterval(timer); document.removeEventListener("visibilitychange", check); };
  }, [order.order_id, moving, onChange]);

  const at = STAGES.findIndex(([status]) => status === order.status);
  const cancel = () => api<Order>("POST", `/api/orders/${order.order_id}/cancel`)
    .then((o) => { onChange(o); setError(""); }, (e: Error) => setError(e.message));
  return (
    <section className="order" aria-live="polite">
      <h2>Your order</h2>
      <p>{order.restaurant_name}, {rupees(order.total)}</p>
      {order.status === "CANCELLED" ? <p className="warn">Cancelled</p> : <ol className="stages">
        {STAGES.map(([status, label], i) => <li key={status} className={i < at ? "past" : i === at ? "here" : ""}
          aria-current={i === at ? "step" : undefined}>{label}</li>)}
      </ol>}
      {order.can_cancel && <button className="link" onClick={cancel}>Cancel order</button>}
      {error && <p className="error" role="alert">{error}</p>}
    </section>
  );
}
