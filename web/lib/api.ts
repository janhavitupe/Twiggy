import { readEvents } from "./turn.ts";
import type { ChatEvent } from "./types.ts";

export const API = process.env.NEXT_PUBLIC_API_URL!.trim().replace(/\/$/, "");
const KEY = "twiggy-session";
const SLOW = 2500; // after this long, say that the server is waking up
const GIVE_UP = 90_000;
const FRESH = 4 * 60_000; // the server sleeps when idle, so check again after a pause

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string) { super(message); }
}

export const session = {
  get: () => localStorage.getItem(KEY),
  set: (token: string) => localStorage.setItem(KEY, token),
  clear: () => localStorage.removeItem(KEY),
};

let waiting = 0;
let lastAnswer = 0;
let tell: (waking: boolean) => void = () => {};
export const onWaking = (listener: typeof tell) => { tell = listener; };

/** Wait for the server, which may be asleep. While it wakes, requests fail or get a 502. */
async function ready() {
  if (Date.now() - lastAnswer < FRESH) return;
  const start = Date.now();
  let shown = false;
  const timer = setTimeout(() => { shown = true; waiting += 1; tell(true); }, SLOW);
  try {
    while (Date.now() - start < GIVE_UP) {
      try {
        const reply = await fetch(`${API}/health`, { cache: "no-store", signal: AbortSignal.timeout(30_000) });
        if (reply.ok) { lastAnswer = Date.now(); return; }
      } catch { /* asleep or offline: try again */ }
      await new Promise((r) => setTimeout(r, 1500));
    }
    throw new ApiError(0, "UNREACHABLE", "Twiggy is not answering. Check your connection and try again.");
  } finally {
    clearTimeout(timer);
    if (shown) { waiting -= 1; if (!waiting) tell(false); }
  }
}

async function request(method: string, path: string, body?: unknown): Promise<Response> {
  await ready();
  const token = session.get();
  let reply: Response;
  try {
    reply = await fetch(API + path, {
      method, cache: "no-store",
      headers: { ...(token && { Authorization: `Bearer ${token}` }), ...(body !== undefined && { "Content-Type": "application/json" }) },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    lastAnswer = 0;
    throw new ApiError(0, "UNREACHABLE", "The connection dropped. Please try again.");
  }
  lastAnswer = Date.now();
  if (reply.ok) return reply;
  const error = await reply.json().catch(() => ({}));
  const message = error.message ?? (typeof error.detail === "string" ? error.detail : "Please check what you entered.");
  throw new ApiError(reply.status, error.code ?? "", reply.status >= 500 && !error.message ? "Something went wrong. Please try again." : message);
}

export async function api<T>(method: string, path: string, body?: unknown): Promise<T> {
  return (await request(method, path, body)).json();
}

export async function* chat(message: string): AsyncGenerator<ChatEvent> {
  yield* readEvents((await request("POST", "/api/chat", { message })).body!);
}
