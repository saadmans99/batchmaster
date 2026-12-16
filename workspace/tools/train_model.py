"""Trains a small forecasting model on data/sales.csv (linear regression by gradient descent, pure Python) and saves it
to output/model.json. In Batchmaster it asks for the "gpu" resource: a device only one job may use at a time.

    python tools/train_model.py --epochs 40
"""
import argparse
import csv
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(HERE, "tools"))
import make_data  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--epochs", type=int, default=40)
    ap.add_argument("--rows", type=int, default=40_000)
    a = ap.parse_args()
    make_data.ensure()
    t0 = time.time()
    xs, ys = [], []
    with open(os.path.join(HERE, "data", "sales.csv"), encoding="utf-8", newline="") as f:
        for i, r in enumerate(csv.DictReader(f)):
            if i >= a.rows:
                break
            month = int(r["date"][5:7])
            xs.append((1.0, month / 12, float(r["unit_price"]) / 1000))     # bias, season, price
            ys.append(float(r["units"]))
    w, lr, n = [0.0, 0.0, 0.0], 0.5, len(xs)
    print(f"[train] {n:,} samples, {a.epochs} epochs", flush=True)
    for epoch in range(1, a.epochs + 1):
        grad, loss = [0.0, 0.0, 0.0], 0.0
        for x, y in zip(xs, ys):
            err = sum(wi * xi for wi, xi in zip(w, x)) - y
            loss += err * err
            for k in range(3):
                grad[k] += err * x[k]
        w = [wi - lr * g / n for wi, g in zip(w, grad)]
        if epoch % max(1, a.epochs // 10) == 0 or epoch == 1:
            print(f"[train] epoch {epoch:3d}  loss {loss / n:8.4f}", flush=True)
    out = os.path.join(HERE, "output")
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "model.json"), "w", encoding="utf-8") as f:
        json.dump({"weights": {"bias": w[0], "season": w[1], "price": w[2]}, "loss": loss / n}, f, indent=2)
    print(f"[train] saved output/model.json in {time.time() - t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
