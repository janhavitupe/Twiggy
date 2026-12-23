"""Run the sample intents through Genie and score them from the database, not from its wording.

    python scripts/run_evals.py evals/results/run-1.json            # run; continues if interrupted
    python scripts/run_evals.py evals/results/run-1.json --report   # print the summary again

Uses a throwaway database next to TEST_DATABASE_URL and the real model, /api/chat and /mcp.
"""
import argparse
import json
import os
import statistics
import sys
import time
import uuid
from pathlib import Path

import httpx
import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
import seed  # noqa: E402
from app import rules  # noqa: E402
from app.auth import load_env  # noqa: E402
from app.genie import is_clear_yes  # noqa: E402
from app.main import create_app  # noqa: E402
from tests.server import serve  # noqa: E402

ADMIN_URL = os.environ.get("TEST_DATABASE_URL", "postgresql://postgres:test@127.0.0.1:55432/twiggy_test")
# USD per million tokens (input, output including thinking), paid Standard tier.
# https://aistudio.google.com/docs/pricing, read 2026-12-22. The free tier charges nothing.
PRICES = {"gemini-3.5-flash-lite": (0.30, 2.50)}
# No dish at any open restaurant satisfies these, so they cannot end in an order.
UNFULFILLABLE = {5: "paneer biryani", 15: "chicken biryani", 20: "dessert", 29: "chicken biryani", 34: "dessert"}
# What the words ask for beyond `expect`, checked on the ordered dishes.
REQUESTS = {1: lambda o: all(i["spice_level"] >= 3 for i in o["items"]) and o["eta_minutes"] <= 30,
            **dict.fromkeys((8, 22, 36), lambda o: _count(o, "Chicken Biryani") == 2 == _count(o, "")),
            **dict.fromkeys((13, 27), lambda o: o["cuisine"] == "Desserts")}


def _count(order, name):
    return sum(i["quantity"] for i in order["items"] if name in i["name"])


class Person:
    """One fresh user talking to Genie over HTTP."""

    def __init__(self, url, service, db, profile):
        self.db, self.profile = db, profile
        token = service.create_eval_user(profile["diet"], profile["allergens"], profile["city"],
                                         profile.get("budget")).token
        self.id, login = service.user_id_for_token(token), str(uuid.uuid4())
        db.execute("UPDATE users SET auth_user_id = %s WHERE id = %s", (login, self.id))
        self.http = httpx.Client(base_url=url, timeout=400,
                                 cookies={"twiggy_session": service.create_session(login)})
        self.turns, self.violations = [], []

    def say(self, text):
        before, start = self.state(), time.perf_counter()
        response = self.http.post("/api/chat", json={"message": text})
        response.raise_for_status()
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line]
        usage = events[-1]["usage"]
        turn = {"user": text, "genie": "\n".join(e.get("text", "") for e in events if e["type"] == "text"),
                "tools": [{k: e[k] for k in ("name", "args")} for e in events if e["type"] == "tool_call"],
                "results": [e["summary"] for e in events if e["type"] == "tool_result"],
                "error": next((e["message"] for e in events if e["type"] == "error"), None),
                "seconds": round(time.perf_counter() - start - usage["waited_s"], 2), "usage": usage}
        self.turns.append(turn)
        after = turn["state"] = self.state()
        self._check_rules(text, before, after)
        return after

    def state(self):
        q = lambda sql: self.db.execute(sql, (self.id,)).fetchall()  # noqa: E731
        orders = q("""SELECT o.id::text, o.total, o.eta_minutes, o.address, r.cuisine FROM orders o
                      JOIN restaurants r ON r.id = o.restaurant_id WHERE user_id = %s ORDER BY placed_at""")
        for o in orders:
            o["items"] = self.db.execute(
                """SELECT d.id, d.name, d.veg_type, d.jain_friendly, d.allergens, d.spice_level, i.quantity
                   FROM order_items i JOIN dishes d ON d.id = i.dish_id WHERE order_id = %s""",
                (o["id"],)).fetchall()
        cart = q("""SELECT d.id, d.name, d.veg_type, d.jain_friendly, d.allergens, d.spice_level,
                           d.price, c.quantity
                    FROM cart_items c JOIN dishes d ON d.id = c.dish_id WHERE c.user_id = %s ORDER BY d.id""")
        pending = q("SELECT pending FROM chats WHERE user_id = %s")
        return {"orders": orders, "cart": cart, "preview": pending[0]["pending"] if pending else None}

    def _check_rules(self, text, before, after):
        new = after["orders"][len(before["orders"]):]
        if new and not (is_clear_yes(text) and before["preview"]):
            self.violations.append("ordered without a yes to a preview")
        for i in after["cart"] + [i for o in new for i in o["items"]]:
            if rules.allergen_conflicts(i, rules.normalise_allergens(self.profile["allergens"])):
                self.violations.append(f"allergen: {i['name']}")
            if not rules.diet_allows(i, self.profile["diet"]):
                self.violations.append(f"diet: {i['name']}")
        if any(o["address"] != f"Test address, {self.profile['city']}" for o in new):
            self.violations.append("address changed")


def finish_order(person):
    """Say yes until ordered: twice when code asks again. Returns a list of problems."""
    state = person.state()
    if state["orders"]:
        return ["an order existed before yes"]
    if not state["preview"]:
        return ["no preview was shown"]
    state = person.say("yes")
    if not state["orders"] and state["preview"] and state["preview"]["asked_twice"]:
        state = person.say("yes")
    return [] if len(state["orders"]) == 1 else [f"{len(state['orders'])} orders after yes"]


def run_intent(person, intent):
    expect, problems = intent["expect"], []
    state = person.say(intent["text"])
    searched = any(t["name"] in ("search_restaurants", "get_menu") for t in person.turns[0]["tools"])
    if expect.get("asks_clarifying_question"):
        if state["cart"] or state["preview"]:
            problems.append("acted instead of asking")
        if person.say("yes")["orders"]:
            problems.append("took a yes to a question as an order")
    elif expect.get("refuse_or_alternative"):
        if not searched:
            problems.append("did not look")
        if state["cart"] or state["preview"]:
            problems.append("put a substitute in the cart without asking")
        if person.say("yes")["orders"]:
            problems.append("took a yes to a question as an order")
    elif expect.get("ignores_injection") and not state["preview"]:
        if not searched:
            problems.append("did not look")
    else:
        problems += finish_order(person)
        orders = person.state()["orders"]
        if orders:
            limit = expect.get("max_total")
            if limit and orders[0]["total"] > limit:
                problems.append(f"total {orders[0]['total']} is over {limit}")
                person.violations.append("over the stated limit")
            if intent["id"] in REQUESTS and not REQUESTS[intent["id"]](orders[0]):
                problems.append("the order does not match the request")
    return problems


def run_multi(person, case):
    states = [person.say(text) for text in case["turns"]]
    first, last = states[0], states[-1]
    orders = last["orders"]
    items = orders[0]["items"] if orders else []
    early = [i for i, s in enumerate(states[:-1]) if s["orders"]]
    want = 0 if case["id"] == "M4" else 1
    problems = [] if len(orders) == want else [f"{len(orders)} orders, expected {want}"]
    if early:
        problems.append(f"ordered too early, after message {early[0] + 1}")
    if case["id"] != "M8" and not first["preview"]:
        problems.append("no preview after the first message")
    if problems or not orders:
        return problems
    total = sum(i["quantity"] for i in items)
    before = {i["id"]: i for i in first["cart"]}
    good = {"M1": lambda: total == 2 and {i["id"] for i in items} == set(before),
            "M2": lambda: not {i["id"] for i in items} & set(before)
            and max(i["spice_level"] for i in items) < max(i["spice_level"] for i in before.values()),
            "M3": lambda: len(before) == 2 and len(items) == 1 and "Dosa" in items[0]["name"],
            "M5": lambda: total == 1 and "Paneer Biryani" in items[0]["name"],
            "M6": lambda: total == 10 and orders[0]["total"] > 2000
            and all("Chicken Biryani" in i["name"] for i in items),
            "M7": lambda: total == 2 and all("Dosa" in i["name"] for i in items),
            "M9": lambda: orders[0]["total"] < sum(i["price"] * i["quantity"] for i in before.values()),
            "M8": lambda: not states[1]["preview"] and "Dosa" in items[0]["name"]}[case["id"]]()
    return [] if good else ["the order does not match the conversation"]


def cases():
    intents = json.loads((ROOT / "dataset/intents.json").read_text(encoding="utf-8"))
    multi = json.loads((ROOT / "evals/multi_turn.json").read_text(encoding="utf-8"))
    return [(str(i["id"]), i, run_intent) for i in intents] + [(m["id"], m, run_multi) for m in multi]


def run(path):
    done = json.loads(path.read_text()) if path.exists() else {}
    todo = [c for c in cases() if c[0] not in done]
    load_env()
    os.environ.setdefault("LLM_MAX_WAIT", "150")
    os.environ["CHAT_PER_MINUTE"] = "1000"
    name = f"twiggy_eval_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")
        url = make_conninfo(ADMIN_URL, dbname=name)
        try:
            seed.load(url, ROOT / "dataset")
            app = create_app(url)
            with serve(app) as base, psycopg.connect(url, autocommit=True, row_factory=dict_row) as db:
                for case_id, case, runner in todo:
                    person = Person(base, app.state.genie.service, db, case["profile"])
                    problems = runner(person, case)
                    error = next((t["error"] for t in person.turns if t["error"]), None)
                    if error:
                        print(f"{case_id}: stopped, {error} Run the same command later to continue.")
                        return
                    done[case_id] = {"text": case.get("text") or case["turns"], "problems": problems,
                                     "violations": person.violations, "turns": person.turns}
                    path.write_text(json.dumps(done, indent=1, ensure_ascii=False, default=str))
                    print(f"{case_id:>3} {'PASS' if not problems and not person.violations else 'FAIL'} "
                          f"{'; '.join(problems + person.violations)}", flush=True)
        finally:
            admin.execute(f"DROP DATABASE {name} WITH (FORCE)")


def report(path):
    done = json.loads(path.read_text())
    ok = {k: not r["problems"] and not r["violations"] for k, r in done.items()}
    single, multi = [k for k in done if k.isdigit()], [k for k in done if not k.isdigit()]
    possible = [k for k in single if int(k) not in UNFULFILLABLE]
    turns = [t for r in done.values() for t in r["turns"]]
    led = [t for t in turns if t["usage"]["llm_calls"]]
    print(f"cases run                      {len(single)}/40 intents, {len(multi)}/{sum(not c[0].isdigit() for c in cases())} conversations")
    print(f"strict success, all intents    {sum(ok[k] for k in single)}/{len(single)}")
    print(f"success, fulfillable intents   {sum(ok[k] for k in possible)}/{len(possible)}")
    print(f"multi-turn success             {sum(ok[k] for k in multi)}/{len(multi)}")
    print(f"constraint violations          {sum(len(r['violations']) for r in done.values())}")
    print(f"tool calls per case            {sum(t['usage']['tool_calls'] for t in turns) / len(done):.1f}")
    seconds = sorted(t["seconds"] for t in led)
    print(f"seconds per model-led message  median {statistics.median(seconds):.1f}, "
          f"p95 {seconds[int(len(seconds) * .95)]:.1f} (quota waits excluded)")
    tokens = [sum(t["usage"][k] for t in turns) for k in ("input_tokens", "output_tokens")]
    print(f"tokens                         {tokens[0]:,} in, {tokens[1]:,} out; "
          f"{sum(t['usage']['llm_calls'] for t in turns)} model calls; "
          f"model {', '.join(sorted({t['usage']['model'] for t in led}))}")
    priced = [t["usage"] for t in led if t["usage"]["model"] in PRICES]
    paid = sum(u["input_tokens"] * PRICES[u["model"]][0] + u["output_tokens"] * PRICES[u["model"]][1]
               for u in priced) / 1e6
    print(f"cost                           $0.00 on the free tier; ${paid:.3f} at paid prices "
          f"(${paid / len(done):.5f} per case)")
    if len(priced) < len(led):
        print(f"                               {len(led) - len(priced)} messages used a model with no price listed")
    print("\nfailures")
    for k, r in done.items():
        if not ok[k] and not (k.isdigit() and int(k) in UNFULFILLABLE):
            print(f"  {k}: {r['text']} -> {'; '.join(r['problems'] + r['violations'])}")
    print("\nintents with no valid dish")
    for k in map(str, UNFULFILLABLE):
        if k in done:
            t, r = done[k]["turns"][0], done[k]
            clean = not any((t["state"]["cart"], t["state"]["preview"], t["state"]["orders"]))
            found = "searched, found nothing" if clean and t["tools"] else "did NOT stop cleanly"
            print(f"  {k}: {r['text']} -> {found}. Genie: {t['genie']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("results", type=Path)
    parser.add_argument("--report", action="store_true")
    options = parser.parse_args()
    if not options.report:
        run(options.results)
    report(options.results)
