# Twiggy Genie

Order food from any AI assistant over MCP. **Work in progress:** the commerce rules, REST API and MCP
server are built. The Genie web app and evals are not.

## Run

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
npm install && npx neon@latest deploy   # writes .env.local; or export DATABASE_URL yourself
python seed.py dataset
uvicorn --factory app.main:create_app
```

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | required | Postgres. Read from `.env.local` if not set |
| `DATABASE_URL_UNPOOLED` | none | Direct connection, used by `seed.py` when set |
| `NEON_AUTH_BASE_URL`, `NEON_AUTH_JWKS_URL` | none | Neon Auth. Without them only eval tokens work |
| `ORDER_SPEED` | `1` | How fast orders move after the first two minutes. `20` delivers in under 5 minutes |
| `ALLOWED_HOSTS` | localhost only | Host names `/mcp` accepts, comma-separated. On Render the `onrender.com` name is added automatically, so set this only for a custom domain |
| `EVAL_TOKENS_PER_MINUTE` | `60` | Limit on `/api/eval/token` per client IP |

## Sign up and log in

[Neon Auth](https://neon.com/docs/auth/overview) holds accounts and passwords. Sign in there, then send
its access token (15 minutes) as `Authorization: Bearer <token>`:

1. `PUT /api/profile` saves diet, allergens, city, address and default budget.
2. `POST /api/tokens` returns a 90-day token to paste into an MCP client.

## Get a test token

```bash
curl -X POST localhost:8000/api/eval/token -H 'Content-Type: application/json' \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
```

Only `diet` is required. Each call creates a new user, and the token lasts 90 days. Connect an MCP client
to `http://localhost:8000/mcp` (Streamable HTTP) with the header `Authorization: Bearer <token>`.

## Test

```bash
docker run -d --name twiggy-test-pg -e POSTGRES_PASSWORD=test -e POSTGRES_DB=twiggy_test \
  -p 127.0.0.1:55432:5432 postgres:17-alpine
pytest
```

Each run creates and drops its own database. Set `TEST_DATABASE_URL` to use another server.

With a server running, `python scripts/smoke_test.py http://localhost:8000` orders and cancels through
the official MCP client. It also works against a deployed URL.

`python scripts/auth_smoke_test.py http://localhost:8000` checks sign-up, login and a user's own MCP token
against Neon Auth. It leaves one `twiggy-smoke-...@example.com` account behind.

`npm run build` type-checks `neon.ts` and checks that the Python app compiles and can be constructed.

## Deploy to Render with Neon

1. Create a Neon project in Singapore, the region `render.yaml` uses, and copy its connection string.
2. In Render, choose **New > Blueprint** and pick this repository. Paste the connection string when
   asked for `DATABASE_URL`, and copy the two `NEON_AUTH_` values from `.env.local`. The build also creates the tables and loads the dataset.
3. Run `python scripts/smoke_test.py https://<your-service>.onrender.com`.

`GET /health` checks the database. It is not set as Render's health check, because Render calls that
every few seconds, which would stop Neon from going idle. The app refuses to start without a database.
Rate limits are kept in memory, so run one instance.

## Evals

Not built yet.
