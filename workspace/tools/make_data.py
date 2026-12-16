"""Creates the sample data the preset jobs work on (the same files every time: fixed random seed).

    data/sales.csv          150 000 sales records (date, region, store, product, units, unit price)
    data/logs/web-0N.log    four web-server access logs
"""
import os
import random

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(HERE, "data")
REGIONS = ["North", "South", "East", "West", "Central"]
PRODUCTS = {"laptop": 820.0, "monitor": 210.0, "keyboard": 35.0, "mouse": 18.0, "headset": 60.0, "webcam": 45.0,
            "printer": 150.0, "router": 90.0, "ssd": 95.0, "tablet": 330.0}


def make_sales(path, rows=150_000):
    rnd = random.Random(42)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write("date,region,store,product,units,unit_price\n")
        for _ in range(rows):
            month, day = rnd.randint(1, 12), rnd.randint(1, 28)
            region = rnd.choice(REGIONS)
            product = rnd.choice(list(PRODUCTS))
            price = round(PRODUCTS[product] * rnd.uniform(0.85, 1.15), 2)
            units = max(1, int(rnd.gauss(4 + month / 3, 2)))
            f.write(f"2026-{month:02d}-{day:02d},{region},{region[:2].upper()}-{rnd.randint(1, 12):02d},{product},{units},{price}\n")


def make_logs(folder, files=4, lines=30_000):
    rnd = random.Random(7)
    pages = ["/", "/login", "/cart", "/checkout", "/search?q=ssd", "/product/laptop", "/product/mouse", "/api/orders", "/static/app.js"]
    agents = ["Mozilla/5.0 (Windows NT 10.0)", "Mozilla/5.0 (Macintosh)", "curl/8.4", "Mozilla/5.0 (Linux; Android 14)"]
    os.makedirs(folder, exist_ok=True)
    for n in range(1, files + 1):
        with open(os.path.join(folder, f"web-0{n}.log"), "w", encoding="utf-8", newline="\n") as f:
            for i in range(lines):
                ip = f"10.{rnd.randint(0, 255)}.{rnd.randint(0, 255)}.{rnd.randint(1, 254)}"
                status = rnd.choices([200, 200, 200, 304, 404, 500], k=1)[0]
                f.write(f'{ip} - - [16/Dec/2026:{(i // 3600) % 24:02d}:{(i // 60) % 60:02d}:{i % 60:02d} +0600] '
                        f'"GET {rnd.choice(pages)} HTTP/1.1" {status} {rnd.randint(200, 90000)} "-" "{rnd.choice(agents)}"\n')


def ensure():
    """Create whatever is missing (the preset jobs call this, so a fresh copy of the project just works)."""
    os.makedirs(DATA, exist_ok=True)
    if not os.path.exists(os.path.join(DATA, "sales.csv")):
        print("creating data/sales.csv ...", flush=True)
        make_sales(os.path.join(DATA, "sales.csv"))
    if not os.path.exists(os.path.join(DATA, "logs", "web-04.log")):
        print("creating data/logs ...", flush=True)
        make_logs(os.path.join(DATA, "logs"))


if __name__ == "__main__":
    ensure()
    for root, _, names in os.walk(DATA):
        for n in names:
            p = os.path.join(root, n)
            print(f"{os.path.relpath(p, HERE):24} {os.path.getsize(p) / 2**20:6.1f} MB")
