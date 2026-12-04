import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

with open("config.json", "r", encoding="utf-8") as f:
    CONFIG = json.load(f)

FILE_CATALOG = {item["id"]: b"A" * item["size_bytes"] for item in CONFIG["files"]}


class OriginHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        file_id = self.path.lstrip("/")
        if file_id not in FILE_CATALOG:
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"File not found")
            return

        # Simulate network delay to the origin server
        time.sleep(CONFIG["origin_delay_ms"] / 1000.0)

        payload = FILE_CATALOG[file_id]
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format, *args):
        return


def main():
    server = ThreadingHTTPServer((CONFIG["origin_host"], CONFIG["origin_port"]), OriginHandler)
    print(f"[ORIGIN] Running on http://{CONFIG['origin_host']}:{CONFIG['origin_port']}")
    server.serve_forever()


if __name__ == "__main__":
    main()