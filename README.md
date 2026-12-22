# Twiggy Genie

Order food from any AI assistant over MCP. **Work in progress:** the commerce rules, REST API and MCP
server are built. The Genie web app and evals are not.

## Run

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
export DATABASE_URL=postgresql://user:password@host/db
python seed.py dataset
uvicorn --factory app.main:create_app
```

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | required | Postgres |
| `ORDER_SPEED` | `1` | How fast orders move after the first two minutes. `20` delivers in under 5 minutes |
| `ALLOWED_HOSTS` | localhost only | Host names `/mcp` accepts, comma-separated. Set it when deploying |
| `PUBLIC_URL` | `http://localhost:8000` | This server's public address |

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

## Evals

Not built yet.
