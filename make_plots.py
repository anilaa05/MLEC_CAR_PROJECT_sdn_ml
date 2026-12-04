import csv
import os
import matplotlib.pyplot as plt
import numpy as np


def read_latencies(csv_path):
    latencies = []
    statuses = []
    with open(csv_path, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            latencies.append(float(row["latency_ms"]))
            statuses.append(row.get("status", ""))
    return np.array(latencies, dtype=float), statuses


def main():
    os.makedirs("plots", exist_ok=True)

    if not os.path.exists("logs/baseline_origin.csv") or not os.path.exists("logs/cache_requests.csv"):
        print("Missing log files in logs/. Run workload.py for both origin and cache first.")
        return

    origin_lat, _ = read_latencies("logs/baseline_origin.csv")
    cache_lat, statuses = read_latencies("logs/cache_requests.csv")

    # 1. Latency comparison chart
    plt.figure(figsize=(6.5, 4.2))
    labels = ["Origin Baseline\n(No Cache)", "Edge Cache\n(With LRU)"]
    means = [float(np.mean(origin_lat)) if len(origin_lat) else 0.0,
             float(np.mean(cache_lat)) if len(cache_lat) else 0.0]
    bars = plt.bar(labels, means, width=0.45)
    plt.ylabel("Average Latency (ms)")
    plt.title("Response Latency: Origin Baseline vs. Edge Cache")
    for bar, val in zip(bars, means):
        plt.text(bar.get_x() + bar.get_width() / 2.0, val + max(means) * 0.02,
                 f"{val:.2f} ms", ha="center", va="bottom", fontsize=9)
    plt.ylim(0, max(means) * 1.18 if max(means) > 0 else 10)
    plt.tight_layout()
    plt.savefig("plots/latency_comparison.png", dpi=150)
    plt.close()

    # 2. Cache hit/miss breakdown chart
    hits = statuses.count("HIT")
    misses = statuses.count("MISS")
    prefetch = statuses.count("PREFETCH")
    total_hm = hits + misses
    hit_ratio = (hits / total_hm * 100.0) if total_hm > 0 else 0.0

    plt.figure(figsize=(6.5, 4.2))
    c_labels = ["Cache HITs", "Cache MISSes", "Prefetches"]
    c_vals = [hits, misses, prefetch]
    c_bars = plt.bar(c_labels, c_vals, width=0.45)
    plt.ylabel("Event Count")
    plt.title(f"Edge Cache Activity (Hit Ratio: {hit_ratio:.1f}%)")
    for bar, val in zip(c_bars, c_vals):
        plt.text(bar.get_x() + bar.get_width() / 2.0, val + max(c_vals + [1]) * 0.02,
                 f"{val}", ha="center", va="bottom", fontsize=9)
    plt.ylim(0, max(c_vals + [1]) * 1.18)
    plt.tight_layout()
    plt.savefig("plots/cache_summary.png", dpi=150)
    plt.close()

    print("[SAVED] plots/latency_comparison.png and plots/cache_summary.png")


if __name__ == "__main__":
    main()