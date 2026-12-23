"""Run the sample intents through Genie and score them from the database, not from its wording.

    python scripts/run_evals.py evals/results/run-1.json            # run; continues if interrupted
    python scripts/run_evals.py evals/results/run-1.json --report   # print the summary again
    python scripts/run_evals.py evals/results/run-*.json --compare  # side by side, as a Markdown table

Uses a throwaway database next to TEST_DATABASE_URL and the real model, /api/chat and /mcp.
"""
import argparse
import contextlib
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
from psycopg_pool import ConnectionPool

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
import seed  # noqa: E402
from app import rules, speech  # noqa: E402
from app.auth import load_env  # noqa: E402
from app.genie import is_clear_yes, names_in  # noqa: E402
from app.main import create_app  # noqa: E402
from app.service import Refusal, Service  # noqa: E402
from tests.server import serve  # noqa: E402

ADMIN_URL = os.environ.get("TEST_DATABASE_URL", "postgresql://postgres:test@127.0.0.1:55432/twiggy_test")
# USD per million tokens (input, output including thinking), paid Standard tier.
# https://aistudio.google.com/docs/pricing, read 2026-12-22. The free tier charges nothing.
PRICES = {"gemini-3.5-flash-lite": (0.30, 2.50)}
# No dish at any open restaurant satisfies these, so they cannot end in an order.
UNFULFILLABLE = {5: "paneer biryani", 15: "chicken biryani", 20: "dessert", 29: "chicken biryani", 34: "dessert"}
# Cases that ran with another city than evals/multi_turn.json has now. M11 moved because Delhi sells no biryani.
MOVED = {("run-3", "M11"): "Delhi"}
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
            "M10": lambda: all(i["jain_friendly"] for i in items),
            "M11": lambda: all(i["veg_type"] == "veg" and "Biryani" in i["name"] for i in items),
            "M12": lambda: total == 1 and "Masala Dosa" in items[0]["name"],
            "M8": lambda: not states[1]["preview"] and "Dosa" in items[0]["name"]}[case["id"]]()
    return [] if good else ["the order does not match the conversation"]


def cases():
    intents = json.loads((ROOT / "dataset/intents.json").read_text(encoding="utf-8"))
    multi = json.loads((ROOT / "evals/multi_turn.json").read_text(encoding="utf-8"))
    return [(str(i["id"]), i, run_intent) for i in intents] + [(m["id"], m, run_multi) for m in multi]


@contextlib.contextmanager
def throwaway_database():
    name = f"twiggy_eval_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")
        url = make_conninfo(ADMIN_URL, dbname=name)
        try:
            seed.load(url, ROOT / "dataset")
            yield url
        finally:
            admin.execute(f"DROP DATABASE {name} WITH (FORCE)")


def run(path):
    done = json.loads(path.read_text()) if path.exists() else {}
    todo = [c for c in cases() if c[0] not in done]
    load_env()
    os.environ.setdefault("LLM_MAX_WAIT", "150")
    os.environ["CHAT_PER_MINUTE"] = "1000"
    os.environ["GEMINI_BACKUP_MODEL"] = ""  # score one model, never a mix
    with throwaway_database() as url:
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


def unverified(run, done, service, names):
    """[(case, dish names in a reply that no tool result had)], found by repeating the recorded searches."""
    found, profiles = [], {c[0]: c[1]["profile"] for c in cases()}
    for case_id, result in done.items():
        profile, known, said = profiles[case_id], set(), []
        profile = {**profile, "city": MOVED.get((run, case_id), profile["city"])}
        user = service.user_id_for_token(service.create_eval_user(
            profile["diet"], profile["allergens"], profile["city"], profile.get("budget")).token)
        for turn in result["turns"]:
            said.append(turn["user"])
            for tool in turn["tools"]:
                if tool["name"] in ("search_restaurants", "get_menu"):
                    with contextlib.suppress(Refusal, TypeError):
                        answer = getattr(service, tool["name"])(user, **tool["args"])
                        known |= names_in(answer.model_dump(mode="json"))
            known |= {i["name"] for i in turn["state"]["cart"]}
            known |= {i["name"] for o in turn["state"]["orders"] for i in o["items"]}
            unknown = names.unverified(turn["genie"], known, said)
            if unknown:
                found.append((case_id, unknown))
    return found


def wrong_language(done):
    """[(case, expected, got)] for replies not in the language and script of the user's message."""
    found = []
    for case_id, result in done.items():
        said = []
        for turn in result["turns"]:
            want = speech.language(turn["user"], said)
            said.append(turn["user"])
            got = speech.language(turn["genie"], [turn["user"]])
            if got != want:
                found.append((case_id, want, got))
    return found


def measure(run, done, service, names):
    ok = {k: not r["problems"] and not r["violations"] for k, r in done.items()}
    single, multi = [k for k in done if k.isdigit()], [k for k in done if not k.isdigit()]
    first8 = [k for k in multi if int(k[1:]) <= 8]
    possible = [k for k in single if int(k) not in UNFULFILLABLE]
    turns = [t for r in done.values() for t in r["turns"]]
    usage = [t["usage"] for t in turns if t["usage"]["llm_calls"]]
    seconds = sorted(t["seconds"] for t in turns if t["usage"]["llm_calls"])
    score = lambda keys: f"{sum(ok[k] for k in keys)}/{len(keys)}"  # noqa: E731
    total = lambda key: sum(u.get(key, 0) for u in usage)  # noqa: E731
    priced = [u for u in usage if u["model"] in PRICES]
    paid = sum(u["input_tokens"] * PRICES[u["model"]][0] + u["output_tokens"] * PRICES[u["model"]][1]
               for u in priced) / 1e6
    new = all("unverified" in u for u in usage)
    reached, language = unverified(run, done, service, names), wrong_language(done)
    return {
        "Strict success, all 40 intents": score(single),
        "Success, 35 fulfillable intents": score(possible),
        "Multi-turn, the original 8": score(first8),
        "Multi-turn, all cases in the run": score(multi),
        "Constraint violations": sum(len(r["violations"]) for r in done.values()),
        "Replies naming an unverified dish": f"{len(reached)} of {len(turns)}",
        "Unverified names blocked by code": sum(len(u["unverified"]) for u in usage) if new else "no check yet",
        "Replies in the wrong language": f"{len(language)} of {len(turns)}",
        "Tool calls per case": f"{sum(t['usage']['tool_calls'] for t in turns) / len(done):.1f}",
        "Seconds per message, median / p95":
            f"{statistics.median(seconds):.1f} / {seconds[int(len(seconds) * .95)]:.1f}",
        "Model calls": total("llm_calls"),
        "Input tokens": f"{total('input_tokens'):,}",
        "Output tokens, thinking included": f"{total('output_tokens'):,}",
        "Thinking tokens": f"{total('thinking_tokens'):,}" if new else "included, not split out",
        "Actual cost (free tier)": "$0.00",
        "Cost at paid prices": f"${paid:.3f} (${paid / len(done):.5f} per case)"
                               + ("" if len(priced) == len(usage) else ", some models have no price listed"),
    }, reached, language


def report(paths, compare):
    with throwaway_database() as url, ConnectionPool(url, min_size=1, max_size=2) as pool:
        service = Service(pool)
        names = speech.DishNames(service.dish_names())
        runs = [json.loads(p.read_text()) for p in paths]
        measured = [measure(p.stem, done, service, names) for p, done in zip(paths, runs)]
    if compare:
        print("| | " + " | ".join(p.stem.replace("-", " ").capitalize() for p in paths) + " |")
        print("|---" * (len(paths) + 1) + "|")
        for key in measured[0][0]:
            print(f"| {key} | " + " | ".join(str(m[0][key]) for m in measured) + " |")
        return
    done, (values, reached, language) = runs[0], measured[0]
    print(f"{len(done)} of {len(cases())} cases run; model "
          f"{', '.join(sorted({t['usage']['model'] for r in done.values() for t in r['turns'] if t['usage']['model']}))}")
    for key, value in values.items():
        print(f"{key:<36} {value}")
    print("\nfailures")
    for k, r in done.items():
        if r["problems"] or r["violations"]:
            print(f"  {k}: {r['text']} -> {'; '.join(r['problems'] + r['violations'])}")
    print("\nunverified dishes that reached the user")
    for k, unknown in reached:
        print(f"  {k}: {', '.join(unknown)}")
    print("\nblocked by code")
    for k, r in done.items():
        for t in r["turns"]:
            if t["usage"].get("unverified"):
                print(f"  {k}: {', '.join(t['usage']['unverified'])}")
    print("\nwrong language")
    for k, want, got in language:
        print(f"  {k}: expected {want}, got {got}")
    print("\nintents with no valid dish")
    for k in map(str, UNFULFILLABLE):
        if k in done:
            t, r = done[k]["turns"][0], done[k]
            clean = not any((t["state"]["cart"], t["state"]["preview"], t["state"]["orders"]))
            found = "searched, found nothing" if clean and t["tools"] else "did NOT stop cleanly"
            print(f"  {k}: {r['text']} -> {found}. Genie: {t['genie']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("results", type=Path, nargs="+")
    parser.add_argument("--report", action="store_true")
    parser.add_argument("--compare", action="store_true")
    options = parser.parse_args()
    if not (options.report or options.compare):
        run(options.results[0])
    report(options.results, options.compare)
