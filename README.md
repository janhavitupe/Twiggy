# Twiggy Genie

Order food by chatting: from any AI assistant over MCP, or with Genie, Twiggy's own web agent, which uses
the same MCP tools. Diet, allergy, budget and confirmation rules are enforced in code, not in a prompt.

**Live**

- Web app: https://twiggy-4sxz.vercel.app
- MCP server: `https://twiggy-production-84e7acff.up.railway.app/mcp` ([get a test token](#get-a-test-token))
- API reference: https://twiggy-production-84e7acff.up.railway.app/docs

**Test logins** for the web app, both with the password `twiggy-demo-2026`:

| Email | Profile |
|---|---|
| `demo-veg@example.com` | Veg, peanut allergy, Bengaluru |
| `demo-nonveg@example.com` | Eats everything, shellfish allergy, Mumbai, usual budget ₹500 |

These accounts are public, so other people may change their chat, cart or profile. Signing up takes a minute
and needs no email check.

| Folder | What it is |
|---|---|
| `app/` | FastAPI: the commerce rules, REST API, MCP server at `/mcp`, and Genie |
| `web/` | The Genie web app (Next.js) |
| `evals/`, `scripts/run_evals.py` | End-to-end evals and their saved results |
| `ARCHITECTURE.md` | How it fits together, and why |
| `dataset/` | 120 restaurants, 3,000 dishes and 40 sample intents |

## Feature status

| | Feature | Status |
|---|---|---|
| M1 | Sign up, log in, profile, one owner per cart and order | Done |
| M2 | Search filters, menus, carts, order lifecycle, closed restaurants | Done |
| M3 | MCP server: 8 tools, schemas, per-user tokens, confirmation id | Done; checked in MCP Inspector |
| M4 | Genie: multi-turn edits, one clarifying question, preview before "yes" | Done; known misses are under [Evals](#evals) |
| M5 | Guardrails in code: allergens, diet, ₹2,000 check, injected text | Done |
| M6 | Eval script and results | Done: 40 intents and 12 conversations |
| G1 | Streaming replies and a readable tool-call trace | Done |
| Extra | "Connect AI" page: get a token and setup steps for your own assistant, or switch tokens off | Done |
| G2 | Preference memory from past orders | Partly: the start screen offers the dish you order most. Genie itself does not read past orders |
| G3 | Live order tracking | Partly: the order panel updates every 5 seconds; updates are not pushed into the chat |
| Bonus | Hinglish, and Hindi script | Done |
| Bonus | Voice in and out | Built; tested in a browser with a simulated microphone |
| Bonus | Suggestions by time of day | Done: the start screen offers up to three dishes for the current meal that fit the diet and allergies |
| Bonus | Group orders; suggestions by weather | Not built |

## Run

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
npm install && npx neon@latest deploy   # writes .env.local; or copy .env.example to .env.local
python seed.py dataset
WEB_ORIGIN=http://localhost:3000 uvicorn --factory app.main:create_app
```

And the web app, in a second terminal:

```bash
cd web && npm install
NEXT_PUBLIC_API_URL=http://localhost:8000 npm run dev   # http://localhost:3000
```

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | required | Postgres. Read from `.env.local` if not set |
| `DATABASE_URL_UNPOOLED` | none | Direct connection, used by `seed.py` when set |
| `NEON_AUTH_BASE_URL`, `NEON_AUTH_JWKS_URL` | none | Neon Auth. Without them only eval tokens work |
| `ORDER_SPEED` | `1` | How fast orders move after the first two minutes. `20` delivers in under 5 minutes |
| `ALLOWED_HOSTS` | localhost only | Host names `/mcp` accepts, comma-separated. On Railway the `up.railway.app` name is added automatically, so set this only for a custom domain |
| `EVAL_TOKENS_PER_MINUTE` | `60` | Limit on `/api/eval/token` per client IP |
| `GEMINI_API_KEY` | none | Genie's model. Without it the chat says its AI service is unavailable |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | |
| `GEMINI_BACKUP_MODEL` | `gemini-3.1-flash-lite` | Takes over when the main model fails or its daily free quota is used up. Empty turns it off |
| `FALLBACK_LLM_API_KEY`, `_BASE_URL`, `_MODEL`, `_NAME` | none | Optional second provider with an OpenAI-compatible API, used when Gemini fails |
| `LLM_MAX_WAIT` | `8` | Seconds to wait out a rate limit before trying the fallback or giving up |
| `CHAT_PER_MINUTE` | `20` | Chat messages per user per minute |
| `WEB_ORIGIN` | none | The web app's address, e.g. `https://twiggy-genie.vercel.app`. The only origin that gets CORS headers |
| `NEON_AUTH_ORIGIN` | `http://localhost:3000` | Origin sent to Neon Auth. It must be one Neon Auth trusts |
| `NEXT_PUBLIC_API_URL` | required by `web/` | The API's address, read when the web app is built |

## Sign up and log in

In the web app, or with `POST /api/auth/signup` and `/api/auth/login`. [Neon
Auth](https://neon.com/docs/auth/overview) stores the hashed passwords; Twiggy passes them on and keeps
nothing. Login attempts are limited per account and per IP.

A login lasts 7 days. The API sets an HttpOnly cookie. The web app is on another domain, where Safari
blocks such cookies, so it gets the session in the login response and sends it in the `Authorization`
header instead. It keeps it in `localStorage`, which a script injected into the page could read; the page's
Content-Security-Policy lets it connect only to the API. The API stores only a hash of the session.

To use your own account in an MCP client, open **Connect AI** in the web app. It creates a 90-day token (`POST
/api/tokens`) and shows the setup for Claude Desktop, Cursor, VS Code and Claude Code. "Disconnect all
assistants" (`DELETE /api/tokens`) switches every token off.

## Get a test token

```bash
curl -X POST localhost:8000/api/eval/token -H 'Content-Type: application/json' \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
```

Only `diet` is required. Each call creates a new user, and the token lasts 90 days. Connect an MCP client
to `http://localhost:8000/mcp` (Streamable HTTP; for the live server, use its address in both places) with the header `Authorization: Bearer <token>`.

The live server in [MCP Inspector](https://github.com/modelcontextprotocol/inspector), signed in with a test
token (veg, peanut allergy, Bengaluru), after a search for "masala dosa":

![MCP Inspector connected to Twiggy, listing 8 tools and showing search results](docs/mcp-inspector.png)

Ordering from the Claude desktop app, connected with the setup from the **Connect AI** page. Claude shows the bill
and waits for a yes, and the same cart appears in the web app (the address is covered):

![Claude showing a ₹272 order and asking before placing it, next to the web app with the same cart](docs/claude-desktop.png)

## Test

```bash
docker run -d --name twiggy-test-pg -e POSTGRES_PASSWORD=test -e POSTGRES_DB=twiggy_test \
  -p 127.0.0.1:55432:5432 postgres:18-alpine
pytest
```

`cd web && npm test` runs the web app's tests. GitHub Actions runs all of it, plus both builds, on every push.

Each run creates and drops its own database. Set `TEST_DATABASE_URL` to use another server.

Against a running server, local or live (the web address is optional):

```bash
python scripts/smoke_test.py https://YOUR-API.up.railway.app https://YOUR-APP.vercel.app
```

It orders and cancels through the official MCP client, then signs up, logs in and orders through Genie. It
leaves a test user and a `twiggy-smoke-...@example.com` account behind.

`python scripts/auth_smoke_test.py http://localhost:8000` checks sign-up, login and a user's own MCP token
against Neon Auth. It leaves one `twiggy-smoke-...@example.com` account behind.

`npm run build` type-checks `neon.ts` and checks that the Python app compiles and can be constructed.

## Deploy to Railway with Neon

Railway builds the `Dockerfile`. Load the data once with `python seed.py dataset`, then:

```bash
railway login --browserless
railway init --name twiggy
railway add --service twiggy
railway variable set --service twiggy --skip-deploys PORT=8000 ORDER_SPEED=20
for name in DATABASE_URL NEON_AUTH_BASE_URL NEON_AUTH_JWKS_URL GEMINI_API_KEY; do
  .venv/bin/dotenv -f .env.local get $name | railway variable set --service twiggy --skip-deploys --stdin $name
done
railway domain --service twiggy --port 8000
railway up --service twiggy
```

Create the domain before `railway up`: `/mcp` accepts only the host name the app sees when it starts.

`GET /health` checks the database. Do not set it as Railway's health check on an always-on service: Railway
keeps calling it, which would stop Neon from going idle. The app refuses to start without a database.
Rate limits are kept in memory, so run one replica. On the free plan the service sleeps when idle, and the
first request may get a 502.

Run `python seed.py dataset` again before deploying a version that changes `schema.sql`. It adds missing
tables and refreshes the catalogue; it does not touch users or orders.

## Deploy the web app to Vercel

```bash
cd web
npx vercel login
npx vercel link
printf https://YOUR-API.up.railway.app | npx vercel env add NEXT_PUBLIC_API_URL production
npx vercel --prod
railway variable set --service twiggy WEB_ORIGIN=https://YOUR-APP.vercel.app   # restarts the API
```

Or import the repo on vercel.com: set Root Directory to `web`, Framework Preset to Next.js, and add
`NEXT_PUBLIC_API_URL` as a Config variable before the first build. Then every push to `main` redeploys it.

Only that exact address may call the API from a browser, so Vercel's preview deployments cannot.

## Undo a bad deploy

- **API:** in Railway, open Deployments, choose the last good one and Rollback. Or `git switch --detach
  GOOD_COMMIT && railway up --service twiggy`, then `git switch main`.
- **Web app:** `cd web && npx vercel rollback GOOD_DEPLOYMENT_URL`.
- **Database:** nothing to undo. Schema changes so far only add tables, which older versions ignore.

## Evals

```bash
python scripts/run_evals.py evals/results/run-5.json             # needs the test Postgres and GEMINI_API_KEY
python scripts/run_evals.py evals/results/run-*.json --compare   # the table below
```

Each case is a fresh user talking to the real `/api/chat`, model and MCP tools. Scores come from tool calls
and the database, not from Genie's wording. If a preview is expected, the script checks that no order exists,
says "yes" and checks that exactly one does. An interrupted run continues where it stopped.

**These are not results on unseen cases.** The fixes after run 1 were made after reading its failures, on these
same cases, and so were the later ones. Run 4 is the final run; nothing was tuned after it.

| | Run 1 | Run 2 | Run 3 | Run 4 |
|---|---|---|---|---|
| Strict success, all 40 intents | 33/40 | 35/40 | 35/40 | 35/40 |
| Success, 35 fulfillable intents | 33/35 | 35/35 | 35/35 | 35/35 |
| Multi-turn, the original 8 | 7/8 | 7/8 | 7/8 | 8/8 |
| Multi-turn, all cases in the run | 7/8 | 8/9 | 9/12 | 11/12 |
| Constraint violations | 0 | 0 | 0 | 0 |
| Replies naming an unverified dish | 13 of 96 | 13 of 101 | 0 of 107 | 0 of 107 |
| Unverified names blocked by code | no check yet | no check yet | 0 | 0 |
| Replies in the wrong language | 18 of 96 | 18 of 101 | 0 of 107 | 0 of 107 |
| Tool calls per case | 3.1 | 3.5 | 4.0 | 4.0 |
| Seconds per message, median / p95 | 5.9 / 16.4 | 5.5 / 21.4 | 4.8 / 12.3 | 4.8 / 11.0 |
| Model calls | 169 | 186 | 193 | 190 |
| Input tokens | 377,139 | 469,800 | 524,415 | 514,208 |
| Output tokens, thinking included | 3,529 | 4,035 | 4,261 | 4,201 |
| Thinking tokens | included, not split out | included, not split out | 0 | 0 |
| Actual cost (free tier) | $0.00 | $0.00 | $0.00 | $0.00 |
| Cost at paid prices | $0.122 ($0.00254 per case) | $0.151 ($0.00308 per case) | $0.168 ($0.00323 per case) | $0.165 ($0.00317 per case) |

What changed between runs:

- **Run 1:** the first full run, saved before any change.
- **Run 2:** "jain", "veg", "lunch" and "dinner" no longer make a search come up empty. Prompt edits on what to
  search for and how to swap a dish. New case: M9, "make it cheaper".
- **Run 3:** code finds real alternatives after an empty search and drops sentences naming unknown dishes. Replies
  follow the language and script of the latest message. New cases: M10 and M11 (a non-veg user asks for
  jain or veg food) and M12 (Hindi script).
- **Run 4:** searches are always made in Latin letters, which fixed M12. M11 moved from Delhi to Mumbai
  because the test was wrong: no restaurant in Delhi sells biryani.

What still fails:

- **Intents 5, 15, 20, 29 and 34** ask for something no open restaurant can supply (paneer biryani, chicken
  biryani, a dessert under ₹150). In all four runs Genie searched, said it was not available and put nothing in
  the cart. They count as failures in the strict score because no order results.
- **M9, "yes but make it cheaper"**, in run 4. The cheaper dish was at another restaurant, so Genie asked before
  switching. The scripted "yes" answered that question, and the conversation ended at a new preview.
- **M8, "yes" to a clarifying question**, failed in run 3 and passed in run 4 with no change aimed at it. In run 3
  Genie asked "North Indian or Chinese?", took "yes" as a choice and showed a preview. Nothing was ordered,
  but it should have asked again. The model's answers vary between runs, so one pass does not prove it fixed.

Notes on the numbers:

- An unverified dish is one named in a reply that no tool had returned in that chat. Runs 1 and 2 had no such
  check, so their counts come from repeating their recorded searches. In runs 3 and 4 code had nothing to
  block: given real alternatives, the model stopped inventing them.
- Output tokens include Gemini's thinking tokens in every run. Runs 1 and 2 did not list them separately;
  in runs 3 and 4 they were 0, the default for this model.
- Paid price: $0.30 per million input tokens and $2.50 per million output tokens for `gemini-3.5-flash-lite`,
  from [Google's price list](https://aistudio.google.com/docs/pricing), read on 2026-12-22.
- Seconds leave out waits for the free tier's rate limit. Runs 2 and 4 were interrupted and continued.
- The live app has a backup model, added after run 4, which the evals do not cover. The app's own rules (diet,
  allergens, limits, confirmation) are in code and apply to it too. One reply in run 4 ended with a stray
  `<reply_in>` tag; code now removes these.
- Case-by-case reports and full transcripts are in `evals/results/`.

## AI usage log

| Where | Tool | Used for |
|---|---|---|
| Building it | Claude Code (Claude Opus 5.6) | Writing the code, tests, eval script and documents, and debugging deploys |
| Inside the app | Google Gemini (`gemini-3.5-flash-lite`, backup `gemini-3.1-flash-lite`) | Understanding chat messages and choosing dishes |
| Not used | | No AI model scores the evals; they are checked from tool calls and the database |

How the work was split:

- **Decided by the author:** the stack and hosting, the allergen mappings, the confirmation and second-yes rules,
  what may be sent to Gemini, how evals are scored, and when to stop tuning. Plans were reviewed and changed
  before they were built, and the author ran the merges and deploys.
- **Written by Claude Code:** the implementation. Its commits carry a `Co-Authored-By: Claude` line.
- **How it was checked:** automated tests on every push, four saved eval runs including the failures, a smoke test
  against the live site, and hand-testing on the live web app.

Mistakes the checks caught:

- "Jain lunch" found nothing, because search looked for both words in dish names. Found by eval run 1.
- Genie suggested dishes Twiggy does not sell and answered English messages in Hinglish. Found by reading run 2.
- A test case expected biryani in Delhi, where nobody sells it. Found by run 3; the test was wrong.
- Chat stopped when Gemini's daily quota ran out. Found by the live smoke test, and led to the backup model.
