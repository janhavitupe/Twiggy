import assert from "node:assert/strict";
import { test } from "node:test";
import { apply, describe, fromHistory, newTurn, outcome, readEvents } from "./turn.ts";
import type { Cart, ChatEvent, Preview } from "./types.ts";

const cart: Cart = { restaurant_name: "Dosa House", total: 200, eta_minutes: 30, max_total: null, problems: [],
  items: [{ dish_id: "D1", name: "Masala Dosa", quantity: 2, line_total: 200 }] };
const preview: Preview = { cart, delivery_address: "12 MG Road" };

test("events survive any split, also inside a character", async () => {
  const events = [{ type: "text", text: "डोसा ₹200 👍" }, { type: "done" }];
  const bytes = new TextEncoder().encode(events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join(""));
  for (const size of [1, 2, 7, 1000]) {
    const body = new ReadableStream<Uint8Array>({ start(c) {
      for (let i = 0; i < bytes.length; i += size) c.enqueue(bytes.slice(i, i + size));
      c.close();
    } });
    const got: ChatEvent[] = [];
    for await (const e of readEvents(body)) got.push(e);
    assert.deepEqual(got, events);
  }
});

test("a turn collects steps, the cart's dish name and the preview", () => {
  const events: ChatEvent[] = [
    { type: "tool_call", name: "search_restaurants", args: { query: "dosa" } },
    { type: "tool_result", name: "search_restaurants", ok: true, summary: "NOTHING_MATCHES" },
    { type: "tool_call", name: "search_restaurants", args: {} },
    { type: "tool_result", name: "search_restaurants", ok: true, summary: "3 restaurants" },
    { type: "tool_call", name: "add_to_cart", args: { dish_id: "D1", quantity: 2 } },
    { type: "tool_result", name: "add_to_cart", ok: true, summary: "₹200 in cart" },
    { type: "cart", cart }, { type: "preview", preview },
    { type: "text", text: "Here is your order", card: true }, { type: "done" }];
  const turn = events.reduce(apply, newTurn("two dosas"));
  assert.deepEqual(turn.steps.map((s) => s.summary), ["NOTHING_MATCHES", "3 restaurants", "₹200 in cart"]);
  assert.equal(describe(turn.steps[2]), "Set 2 × Masala Dosa in the cart");
  assert.deepEqual([turn.preview, turn.text, turn.done], [preview, [], true]);
});

test("steps read as plain words", () => {
  const step = (name: string, args = {}) => describe({ name, args });
  assert.equal(step("search_restaurants", { cuisine: "Chinese", veg_only: true, max_spice: 0, max_total: 1500 }),
    "Searched Chinese, veg only, total up to ₹1,500, spice 0 or less");
  assert.equal(step("search_restaurants", { max_eta_minutes: 30, extra_allergens: ["soy"] }),
    "Searched all dishes, within 30 min, no soy");
  assert.equal(step("add_to_cart", { quantity: 0 }), "Removed a dish");
  assert.equal(describe({ name: "place_order", args: {}, ok: false }), "Asked to place the order");
  assert.equal(outcome("ACK_REQUIRED"), "needs a second yes");
  assert.equal(outcome("ALLERGEN_CONFLICT"), "allergen conflict");
  assert.equal(outcome("OVER_LIMIT: The total is ₹400."), "The total is ₹400.");
  assert.equal(outcome("PLACED"), "placed");
  assert.equal(outcome("₹409 in cart"), "₹409 in cart");
});

test("saved messages become turns and the open preview goes on the last", () => {
  const turns = fromHistory([{ role: "user", text: "dosa" }, { role: "assistant", text: "Here" },
    { role: "user", text: "two" }], preview);
  assert.deepEqual(turns.map((t) => [t.user, t.text]), [["dosa", ["Here"]], ["two", []]]);
  assert.deepEqual([turns[0].preview, turns[1].preview], [undefined, preview]);
});
