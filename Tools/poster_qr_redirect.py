"""Poster QR -> the DRIFTS web app.

The printed poster's "Launch the App" QR code (and its "Full link") is
http://Kendra.local:8090 : this laptop, port 8090, on the DRIFTS hotspot. Run this on
the laptop at the showcase and every scan is forwarded to the web app:

    python Tools/poster_qr_redirect.py
    python Tools/poster_qr_redirect.py --to https://app.driftsdriver.com/ --port 8090

Visitors join the hotspot first (poster step 01), so their phones can reach this
laptop; the hotspot's mobile data then loads the app itself. Python standard library
only. Ctrl+C stops it. It counts the scans and prints each one (time and phone type).
"""

from __future__ import annotations

import argparse
import datetime
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULT_TO = "https://app.driftsdriver.com/"


def make_handler(target: str, counter: dict):
    lock = threading.Lock()

    class Redirect(BaseHTTPRequestHandler):
        def _go(self, body: bool) -> None:
            if self.path.startswith("/health"):
                msg = f"ok {counter['n']} scans -> {target}\n".encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(msg)))
                self.end_headers()
                if body:
                    self.wfile.write(msg)
                return
            with lock:
                counter["n"] += 1
                n = counter["n"]
            ua = self.headers.get("User-Agent", "")
            kind = ("iPhone" if "iPhone" in ua else "iPad" if "iPad" in ua else
                    "Android" if "Android" in ua else "computer")
            print(f"{datetime.datetime.now():%H:%M:%S}  scan #{n}  {kind}  -> {target}", flush=True)
            page = (f'<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
                    f'<meta http-equiv="refresh" content="0;url={target}"><title>DRIFTS</title>'
                    f'<p style="font:18px system-ui;text-align:center;margin-top:30vh">'
                    f'Opening <a href="{target}">DRIFTS</a>…</p>').encode()
            self.send_response(302)
            self.send_header("Location", target)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            if body:
                self.wfile.write(page)

        def do_GET(self):
            self._go(True)

        def do_HEAD(self):
            self._go(False)

        def log_message(self, *args):        # the scan line above is enough
            pass

    return Redirect


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Forward the poster QR (http://Kendra.local:8090) to the DRIFTS web app")
    p.add_argument("--to", default=DEFAULT_TO, help=f"where scans go (default {DEFAULT_TO})")
    p.add_argument("--port", type=int, default=8090, help="the port on the poster (default 8090)")
    a = p.parse_args(argv)
    counter = {"n": 0}
    srv = ThreadingHTTPServer(("0.0.0.0", a.port), make_handler(a.to, counter))
    print(f"Poster QR ready: http://<this laptop>:{a.port}  ->  {a.to}")
    print("Test from a phone on the hotspot: http://Kendra.local:%d   (Ctrl+C to stop)" % a.port)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print(f"\nStopped after {counter['n']} scans.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
