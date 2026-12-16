"""Reads data/sales.csv and writes output/sales-report.html: revenue by region, by month and the best-selling products.

    python tools/sales_report.py              one pass over the data (about 1 second)
    python tools/sales_report.py --passes 4   recompute several times (a longer, CPU-bound job)
    python tools/sales_report.py --hold 6     keep 6 full copies of the data in memory (a memory-hungry job)
"""
import argparse
import csv
import html
import os
import sys
import time
from collections import defaultdict

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(HERE, "tools"))
import make_data  # noqa: E402


def load(path):
    with open(path, encoding="utf-8", newline="") as f:
        return [dict(r, units=int(r["units"]), unit_price=float(r["unit_price"])) for r in csv.DictReader(f)]


def analyse(rows):
    by_region, by_month, by_product = defaultdict(float), defaultdict(float), defaultdict(int)
    for r in rows:
        revenue = r["units"] * r["unit_price"]
        by_region[r["region"]] += revenue
        by_month[r["date"][:7]] += revenue
        by_product[r["product"]] += r["units"]
    return by_region, by_month, by_product


def table(title, items, fmt):
    rows = "".join(f"<tr><td>{html.escape(str(k))}</td><td>{fmt(v)}</td></tr>" for k, v in items)
    return f"<h2>{title}</h2><table>{rows}</table>"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--passes", type=int, default=1)
    ap.add_argument("--hold", type=int, default=0, help="extra copies of the data to keep in memory")
    a = ap.parse_args()
    make_data.ensure()
    t0 = time.time()
    rows = load(os.path.join(HERE, "data", "sales.csv"))
    print(f"[report] loaded {len(rows):,} sales records in {time.time() - t0:.1f}s", flush=True)
    kept = []
    for i in range(a.hold):
        kept.append([dict(r) for r in rows])
        print(f"[report] holding {i + 2} copies of the data in memory", flush=True)
    for p in range(1, a.passes + 1):
        by_region, by_month, by_product = analyse(rows)
        print(f"[report] pass {p}/{a.passes} done: total revenue {sum(by_region.values()):,.2f}", flush=True)
    out = os.path.join(HERE, "output")
    os.makedirs(out, exist_ok=True)
    money = lambda v: f"{v:,.2f}"  # noqa: E731
    page = ("<!doctype html><meta charset=utf-8><title>Sales report</title><style>body{font:14px system-ui;margin:24px}"
            "table{border-collapse:collapse}td{border-bottom:1px solid #ddd;padding:4px 14px}</style><h1>Sales report 2026</h1>"
            + table("Revenue by region", sorted(by_region.items(), key=lambda x: -x[1]), money)
            + table("Revenue by month", sorted(by_month.items()), money)
            + table("Units sold by product", sorted(by_product.items(), key=lambda x: -x[1]), lambda v: f"{v:,}"))
    with open(os.path.join(out, "sales-report.html"), "w", encoding="utf-8") as f:
        f.write(page)
    print(f"[report] wrote output/sales-report.html in {time.time() - t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
