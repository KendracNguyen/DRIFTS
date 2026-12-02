"""The phone app (drifts/app/) served by drifts.live at /app/, with Pi mode and the safety notice."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_privacy import make
from test_viewers import get, serve

APP = Path(__file__).resolve().parents[1] / "drifts" / "app"


def test_app_files_are_served(tmp_path):
    srv, base = serve(make(tmp_path))
    try:
        code, r = get(base + "/app/")
        assert code == 200 and r.headers["Content-Type"].startswith("text/html")
        html = r.read().decode()
        assert 'src="js/pi.js"' in html and 'src="js/safety-notice.js"' in html
        assert "portfolio-wrapper" not in html and 'id="sig-eyes"' in html and 'id="sig-steer"' in html   # Home's signal panels
        for f, ctype in (("js/pi.js", "text/javascript"), ("css/brand.css", "text/css"),
                         ("drifts_mark.png", "image/png"), ("manifest.webmanifest", "application/manifest+json")):
            code, r = get(f"{base}/app/{f}")
            assert code == 200 and r.headers["Content-Type"].startswith(ctype), f
        code, r = get(base + "/app/sw.js")
        assert code == 200 and r.headers["Service-Worker-Allowed"] == "/app/"
        code, r = get(base + "/status.json")                       # the data pi.js reads
        assert code == 200
    finally:
        srv.shutdown()


def test_app_cannot_read_outside_its_folder(tmp_path):
    srv, base = serve(make(tmp_path))
    try:
        for bad in ("/app/../live.py", "/app/%2e%2e/live.py", "/app/..%2Fdashboard.html", "/app/js/../../live.py",
                    "/app/nothing.js", "/app/README"):
            assert get(base + bad)[0] == 404, bad
    finally:
        srv.shutdown()


def test_safety_notice_has_no_prototype_wording():
    text = (APP / "js" / "safety-notice.js").read_text()
    assert "prototype" not in text.lower() and "Before you drive" in text


def test_service_worker_never_caches_live_pi_data():
    sw = (APP / "sw.js").read_text()
    assert "self.registration.scope" in sw and "'js/pi.js'" in sw
