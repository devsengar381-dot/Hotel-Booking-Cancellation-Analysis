"""Run the original project DDL, load real exports and verify Oracle query results.
Requires a fresh Oracle schema. No personal passwords are stored in this file.
"""
import csv
import datetime
import json
import os
from pathlib import Path
import oracledb

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "output"
TABLES = ["dim_date", "dim_hotel", "dim_channel", "dim_country",
          "dim_deposit", "dim_lead", "fact_booking"]

def statements(name):
    return [s.strip() for s in (ROOT / "sql" / name).read_text(encoding="utf-8").split(";") if s.strip()]

def convert(key, value):
    if value == "":
        return None
    if key.endswith("_id") or key in ("lead_time", "total_nights", "is_canceled", "duplicate_flag"):
        return int(value) if "." not in value else int(float(value))
    if key in ("arrival_date", "booking_date"):
        return datetime.datetime.fromisoformat(value)
    if key == "adr":
        return float(value)
    return value

def load(cur, table):
    with (OUT / (table + ".csv")).open(newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        cols = reader.fieldnames
        query = "INSERT INTO " + table + " (" + ",".join(cols) + ") VALUES (" + ",".join(":" + str(i+1) for i in range(len(cols))) + ")"
        batch = []
        count = 0
        for row in reader:
            batch.append(tuple(convert(k, row[k]) for k in cols))
            if len(batch) == 1000:
                cur.executemany(query, batch)
                count += len(batch)
                batch.clear()
        if batch:
            cur.executemany(query, batch)
            count += len(batch)
        print(f"Loaded {table}: {count}", flush=True)
        return count

def check_rate(a, b):
    if abs(float(a) - float(b)) > 0.00011:
        raise AssertionError(f"Rate differs: {a} != {b}")

def verify_group(cur, view, filename, key):
    with (OUT / filename).open(newline="", encoding="utf-8-sig") as file:
        expected = {r[key]: r for r in csv.DictReader(file)}
    cur.execute(f"SELECT {key}, bookings, canceled, cancellation_rate_pct FROM {view}")
    actual = {str(r[0]): r[1:] for r in cur}
    assert set(actual) == set(expected), (view, "keys differ")
    for label, (bookings, canceled, rate) in actual.items():
        row = expected[label]
        assert int(bookings) == int(row["bookings"]), (view, label, "bookings")
        assert int(canceled) == int(row["canceled"]), (view, label, "canceled")
        check_rate(rate, row["cancellation_rate_pct"])
    print(f"PASS: {view} ({len(actual)} groups)", flush=True)
    return {"view": view, "groups": len(actual), "status": "PASS"}

def main():
    quality = json.loads((OUT / "quality.json").read_text(encoding="utf-8"))
    assert quality["raw_rows"] == 119390, "Expected full real dataset"
    with oracledb.connect(user=os.environ["ORACLE_USER"], password=os.environ["ORACLE_PASSWORD"], dsn=os.environ["ORACLE_DSN"]) as conn:
        with conn.cursor() as cur:
            for sql in statements("01_ddl.sql"):
                cur.execute(sql)
            counts = {table: load(cur, table) for table in TABLES}
            conn.commit()
            for sql in statements("03_views.sql"):
                cur.execute(sql)
            cur.execute("SELECT COUNT(*), SUM(is_canceled), ROUND(100*SUM(is_canceled)/NULLIF(COUNT(*),0),4) FROM fact_booking")
            bookings, canceled, rate = cur.fetchone()
            assert int(bookings) == quality["retained_rows"]
            assert int(canceled) == quality["canceled"]
            check_rate(rate, quality["cancellation_rate_pct"])
            cur.execute("SELECT COUNT(*) FROM v_booking_detail")
            assert cur.fetchone()[0] == bookings
            checks = [verify_group(cur, "v_monthly_cancellation", "by_month.csv", "arrival_month"),
                      verify_group(cur, "v_channel_cancellation", "by_channel.csv", "distribution_channel"),
                      verify_group(cur, "v_lead_cancellation", "by_lead_time.csv", "lead_band")]
            query_results = []
            for i, sql in enumerate(statements("04_queries.sql"), 1):
                cur.execute(sql)
                columns = [d[0].lower() for d in cur.description]
                rows = cur.fetchall()
                query_results.append({"query": i, "columns": columns, "rows": rows})
            result = {"status": "PASS", "oracle_version": conn.version, "table_counts": counts,
                      "bookings": int(bookings), "canceled": int(canceled), "cancellation_rate_pct": float(rate),
                      "checks": checks, "query_results": query_results}
            dest = ROOT / "oracle_verification.json"
            dest.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
            print(f"PASS: Oracle {conn.version} - {bookings} bookings, {canceled} canceled, {rate}%")
            print("All original SQL queries executed. Saved", dest)

if __name__ == "__main__":
    main()
