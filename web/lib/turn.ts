import type { ChatEvent, Preview } from "./types.ts";

export type Step = { name: string; args: Record<string, unknown>; dish?: string; ok?: boolean; summary?: string };
/** One user message and everything Genie did about it. */
export type Turn = { user?: string; steps: Step[]; text: string[]; preview?: Preview; error?: string; done: boolean };

export const newTurn = (user?: string): Turn => ({ user, steps: [], text: [], done: false });

/** Saved messages, as turns. Tool calls are not saved, so old turns have no steps. */
export function fromHistory(messages: { role: string; text: string }[], preview: Preview | null): Turn[] {
  const turns: Turn[] = [];
  for (const m of messages) {
    if (m.role === "user" || !turns.length) turns.push({ ...newTurn(), done: true });
    const last = turns[turns.length - 1];
    if (m.role === "user") last.user = m.text;
    else last.text.push(m.text);
  }
  if (preview && turns.length) turns[turns.length - 1].preview = preview;
  return turns;
}

export function apply(turn: Turn, event: ChatEvent): Turn {
  switch (event.type) {
    case "text":
      return event.card ? turn : { ...turn, text: [...turn.text, event.text] };
    case "tool_call":
      return { ...turn, steps: [...turn.steps, { name: event.name, args: event.args }] };
    case "tool_result": {
      const at = turn.steps.findIndex((s) => s.name === event.name && s.ok === undefined);
      return { ...turn, steps: turn.steps.map((s, i) => (i === at ? { ...s, ok: event.ok, summary: event.summary } : s)) };
    }
    case "cart": // the cart knows the name of the dish that was just added
      return { ...turn, steps: turn.steps.map((s) => (s.name === "add_to_cart" && !s.dish
        ? { ...s, dish: event.cart?.items.find((i) => i.dish_id === s.args.dish_id)?.name } : s)) };
    case "preview":
      return { ...turn, preview: event.preview };
    case "error":
      return { ...turn, error: event.message };
    case "done":
      return { ...turn, done: true };
    default:
      return turn;
  }
}

/** Server-sent events from a response body, however the network split them. */
export async function* readEvents(body: ReadableStream<Uint8Array>): AsyncGenerator<ChatEvent> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) return;
    buffer += decoder.decode(value, { stream: true });
    const parts = buffer.split("\n\n");
    buffer = parts.pop()!;
    for (const part of parts) if (part.startsWith("data: ")) yield JSON.parse(part.slice(6));
  }
}

const rupees = (value: unknown) => `₹${Number(value).toLocaleString("en-IN")}`;

/** A tool call in plain words. */
export function describe({ name, args, dish, ok }: Step): string {
  switch (name) {
    case "search_restaurants": {
      const filters = [
        args.cuisine && args.query && `${args.cuisine}`,
        args.veg_only && "veg only",
        args.max_total && `total up to ${rupees(args.max_total)}`,
        args.max_price && `up to ${rupees(args.max_price)} each`,
        args.min_rating && `rated ${args.min_rating}+`,
        args.min_spice && `spice ${args.min_spice}+`,
        args.max_spice != null && `spice ${args.max_spice} or less`,
        args.max_eta_minutes && `within ${args.max_eta_minutes} min`,
        Array.isArray(args.extra_allergens) && args.extra_allergens.length > 0 && `no ${args.extra_allergens.join(", ")}`,
      ].filter(Boolean);
      return [`Searched ${args.query ?? args.cuisine ?? "all dishes"}`, ...filters].join(", ");
    }
    case "get_menu": return "Read the menu";
    case "add_to_cart":
      if (args.quantity === 0) return "Removed a dish";
      return `Set ${args.quantity ?? 1} × ${dish ?? "a dish"} in the cart`;
    case "view_cart": return "Checked the cart";
    case "preview_order": return "Prepared the preview";
    case "place_order": return ok ? "Placed the order" : "Asked to place the order";
    case "track_order": return "Checked the order";
    case "cancel_order": return ok ? "Cancelled the order" : "Asked to cancel the order";
    default: return name.replaceAll("_", " ");
  }
}

/** "NOTHING_MATCHES" -> "nothing matches"; "OVER_LIMIT: The total..." -> "The total..." */
export function outcome(summary: string): string {
  if (summary.startsWith("ACK_REQUIRED")) return "needs a second yes";
  const [, code, message] = summary.match(/^([A-Z]+(?:_[A-Z]+)*)(?::\s*(.*))?$/s) ?? [];
  return code ? message || code.replaceAll("_", " ").toLowerCase() : summary;
}
