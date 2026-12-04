import argparse
import csv
import json
import os
import random
import time
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import requests

with open("config.json", "r", encoding="utf-8") as f:
    CONFIG = json.load(f)


def zipf_weights(num_items, alpha=1.15):
    ranks = np.arange(1, num_items + 1, dtype=float)
    weights = 1.0 / (ranks ** alpha)
    return weights / weights.sum()


def send_single_request(base_url, file_id):
    start = time.perf_counter()
    resp = requests.get(f"{base_url}/{file_id}", timeout=15)
    resp.raise_for_status()
    latency_ms = (time.perf_counter() - start) * 1000.0
    status = resp.headers.get("X-Cache-Status", "ORIGIN_DIRECT")
    return file_id, len(resp.content), status, latency_ms


def run_workload(target="cache", duration_sec=60, seed=42, baseline_log="logs/baseline_origin.csv"):
    rng = random.Random(seed)
    np_rng = np.random.default_rng(seed)

    files = [item["id"] for item in CONFIG["files"]]
    weights = zipf_weights(len(files), alpha=1.15)

    if target == "cache":
        base_url = f"http://{CONFIG['cache_host']}:{CONFIG['cache_port']}"
        log_path = None  # edge_cache.py already logs to CONFIG["log_file"]
    else:
        base_url = f"http://{CONFIG['origin_host']}:{CONFIG['origin_port']}"
        log_path = baseline_log
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        with open(log_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["timestamp", "file_id", "size_bytes", "status", "latency_ms"])

    print(f"[WORKLOAD] Sending traffic to {base_url} for {duration_sec}s (mode={target})...")
    start_time = time.time()
    total_reqs = 0
    hits = 0
    misses = 0

    with ThreadPoolExecutor(max_workers=8) as pool:
        while time.time() - start_time < duration_sec:
            elapsed = time.time() - start_time
            # Create two burst windows (e.g., exam/lecture spikes) during the run
            in_burst = (15 <= elapsed <= 25) or (40 <= elapsed <= 50)
            batch_size = rng.randint(5, 10) if in_burst else rng.randint(1, 3)
            sleep_interval = 0.4 if in_burst else 1.2

            chosen_files = list(np_rng.choice(files, size=batch_size, p=weights))
            futures = [pool.submit(send_single_request, base_url, fid) for fid in chosen_files]

            for fut in futures:
                fid, size_b, status, lat_ms = fut.result()
                total_reqs += 1
                if status == "HIT":
                    hits += 1
                elif status == "MISS":
                    misses += 1

                if log_path:
                    with open(log_path, "a", newline="", encoding="utf-8") as f:
                        writer = csv.writer(f)
                        writer.writerow([f"{time.time():.3f}", fid, size_b, status, f"{lat_ms:.2f}"])

            phase = "BURST" if in_burst else "NORMAL"
            print(f"  [{elapsed:4.1f}s | {phase:6s}] sent={batch_size} | total={total_reqs} | hits={hits} | misses={misses}")
            time.sleep(sleep_interval)

    if total_reqs > 0 and target == "cache":
        hit_ratio = (hits / (hits + misses)) * 100 if (hits + misses) > 0 else 0.0
        print(f"[DONE] Total={total_reqs}, HITs={hits}, MISSes={misses}, Hit Ratio={hit_ratio:.1f}%")
    else:
        print(f"[DONE] Total={total_reqs} direct origin requests logged to {log_path}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", choices=["cache", "origin"], default="cache")
    parser.add_argument("--duration", type=int, default=60)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    run_workload(target=args.target, duration_sec=args.duration, seed=args.seed)


if __name__ == "__main__":
    main()