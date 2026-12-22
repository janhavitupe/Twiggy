"""Create the tables and load the dataset. Safe to re-run.

    pip install -r requirements.txt
    neon deploy            # writes .env.local; or export DATABASE_URL=postgresql://...
    python seed.py path/to/dataset_folder
"""
import json
import os
import sys
from pathlib import Path

import psycopg

from app.auth import load_env

R_COLS = ["id", "name", "city", "cuisine", "description", "lat", "lng",
          "rating", "open_hours", "is_open", "price_band"]
D_COLS = ["id", "restaurant_id", "name", "veg_type", "jain_friendly",
          "spice_level", "allergens", "price", "prep_minutes", "rating"]


def upsert(cur, table, cols, rows):
    sets = ", ".join(f"{c} = EXCLUDED.{c}" for c in cols if c != "id")
    cur.executemany(
        f"INSERT INTO {table} ({', '.join(cols)}) "
        f"VALUES ({', '.join(['%s'] * len(cols))}) "
        f"ON CONFLICT (id) DO UPDATE SET {sets}",
        [[row[c] for c in cols] for row in rows],
    )


def load(database_url, data):
    data = Path(data)
    restaurants = json.loads((data / "restaurants.json").read_text(encoding="utf-8"))
    dishes = json.loads((data / "dishes.json").read_text(encoding="utf-8"))
    schema = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")

    with psycopg.connect(database_url, prepare_threshold=None) as conn, conn.cursor() as cur:
        cur.execute(schema)
        upsert(cur, "restaurants", R_COLS, restaurants)
        upsert(cur, "dishes", D_COLS, dishes)
        return {t: cur.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                for t in ("restaurants", "dishes")}


def main():
    if len(sys.argv) != 2:
        sys.exit("usage: python seed.py path/to/dataset_folder")
    load_env()
    # Schema changes go over Neon's direct connection when there is one, not its pooler.
    url = os.environ.get("DATABASE_URL_UNPOOLED") or os.environ["DATABASE_URL"]
    for table, count in load(url, sys.argv[1]).items():
        print(table, count)


if __name__ == "__main__":
    main()
