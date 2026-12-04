import csv
import json
import os
import threading
import time
import urllib.request
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

with open("config.json", "r", encoding="utf-8") as f:
    CONFIG = json.load(f)

os.makedirs(os.path.dirname(CONFIG["log_file"]), exist_ok=True)
if not os.path.exists(CONFIG["log_file"]):
    with open(CONFIG["log_file"], "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["timestamp", "file_id", "size_bytes", "status", "latency_ms"])

CACHE_LOCK = threading.Lock()
LOG_LOCK = threading.Lock()
LRU_CACHE = OrderedDict()
CURRENT_BYTES = 0


def log_event(file_id, size_bytes, status, latency_ms):
    with LOG_LOCK:
        with open(CONFIG["log_file"], "a", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow([f"{time.time():.3f}", file_id, size_bytes, status, f"{latency_ms:.2f}"])


def put_in_cache(file_id, data):
    global CURRENT_BYTES
    size = len(data)
    max_bytes = CONFIG["cache_max_bytes"]

    if size > max_bytes:
        return

    with CACHE_LOCK:
        if file_id in LRU_CACHE:
            CURRENT_BYTES -= len(LRU_CACHE[file_id])
            LRU_CACHE.move_to_end(file_id)
            LRU_CACHE[file_id] = data
            CURRENT_BYTES += size
            return

        while CURRENT_BYTES + size > max_bytes and LRU_CACHE:
            _, evicted_data = LRU_CACHE.popitem(last=False)
            CURRENT_BYTES -= len(evicted_data)

        LRU_CACHE[file_id] = data
        CURRENT_BYTES += size


def fetch_from_origin(file_id):
    url = f"http://{CONFIG['origin_host']}:{CONFIG['origin_port']}/{file_id}"
    with urllib.request.urlopen(url, timeout=10) as resp:
        return resp.read()


class EdgeCacheHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/stats":
            with CACHE_LOCK:
                body = json.dumps({
                    "cached_files": list(LRU_CACHE.keys()),
                    "used_bytes": CURRENT_BYTES,
                    "max_bytes": CONFIG["cache_max_bytes"]
                }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return

        file_id = self.path.lstrip("/")
        start = time.perf_counter()

        with CACHE_LOCK:
            if file_id in LRU_CACHE:
                LRU_CACHE.move_to_end(file_id)
                payload = LRU_CACHE[file_id]
                status = "HIT"
            else:
                payload = None
                status = "MISS"

        if payload is None:
            try:
                payload = fetch_from_origin(file_id)
            except Exception as exc:
                self.send_response(502)
                self.end_headers()
                self.wfile.write(f"Origin error: {exc}".encode("utf-8"))
                return
            put_in_cache(file_id, payload)

        latency_ms = (time.perf_counter() - start) * 1000.0
        log_event(file_id, len(payload), status, latency_ms)

        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("X-Cache-Status", status)
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self):
        if self.path != "/prefetch":
            self.send_response(404)
            self.end_headers()
            return

        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        file_id = data.get("file_id")

        try:
            payload = fetch_from_origin(file_id)
            put_in_cache(file_id, payload)
            log_event(file_id, len(payload), "PREFETCH", 0.0)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"prefetched": file_id}).encode("utf-8"))
        except Exception as exc:
            self.send_response(500)
            self.end_headers()
            self.wfile.write(str(exc).encode("utf-8"))

    def log_message(self, format, *args):
        return


def main():
    server = ThreadingHTTPServer((CONFIG["cache_host"], CONFIG["cache_port"]), EdgeCacheHandler)
    print(f"[EDGE CACHE] Running on http://{CONFIG['cache_host']}:{CONFIG['cache_port']}")
    server.serve_forever()


if __name__ == "__main__":
    main()