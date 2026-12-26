// The parts of the API's responses that the web app uses. See app/models.py.
export type Item = { dish_id: string; name: string; quantity: number; line_total: number; spice_level?: number | null };
export type Cart = {
  restaurant_name: string | null; items: Item[]; total: number; eta_minutes: number | null;
  max_total: number | null; problems: { code: string; message: string }[];
};
export type Preview = { cart: Cart; delivery_address: string; note?: string | null; asked_twice?: boolean };
export type Status = "PLACED" | "ACCEPTED" | "PREPARING" | "OUT_FOR_DELIVERY" | "DELIVERED" | "CANCELLED";
export type Order = {
  order_id: string; status: Status; restaurant_name: string; items: Item[]; total: number;
  eta_minutes: number; placed_at: string; can_cancel: boolean;
};
export type Pick = {
  dish_id: string; name: string; restaurant_name: string; quantity: number; total: number; times_ordered: number;
};
export type Suggestions = { meal: string; dishes: Pick[] };
export type Profile = {
  diet: string; allergens: string[]; unverified_allergens: string[]; city: string; address: string;
  default_budget: number | null;
};
export type ChatEvent =
  | { type: "text"; text: string; card?: boolean }
  | { type: "tool_call"; name: string; args: Record<string, unknown> }
  | { type: "tool_result"; name: string; ok: boolean; summary: string }
  | { type: "cart"; cart: Cart | null }
  | { type: "preview"; preview: Preview }
  | { type: "order"; order: Order }
  | { type: "error"; message: string }
  | { type: "done" };
