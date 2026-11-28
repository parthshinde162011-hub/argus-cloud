#!/usr/bin/env python3
"""PROJECT ARGUS simulation website — Python standard library only."""
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import hashlib
import hmac
import json
import os
import secrets
import threading

ROOT = Path(__file__).resolve().parent
DATA_FILE = ROOT / "data.json"
FEEDBACK_FILE = ROOT / "feedback.json"
ADMIN_PASSWORD_SHA256 = hashlib.sha256(b"Road1234").hexdigest()
ADMIN_SESSIONS = set()
FEEDBACK_LOCK = threading.Lock()

DEFAULT_DATA = {
    "heroTitle": "A clearer view of the road ahead.",
    "heroDesc": "PROJECT ARGUS imagines a more connected highway: faster awareness, clearer location context, and thoughtful response. Every feature shown here is a simulation, not a live system.",
    "argusDesc": "An intelligent-highway safety concept exploring incident awareness, location context, and thoughtful response.",
    "roadwatchDesc": "A pothole-mapping concept that imagines combining vibration readings with GPS location to help people understand and discuss road hazards. No live mapping or hazard reports are active.",
    "atlDesc": "A concept for smoother toll journeys. No toll payment, vehicle tracking, or roadway integration is connected.",
    "creatorName": "Parth Shinde",
    "creatorBio": "A student concept exploring how technology might support safer, more informed journeys. Simulation only; no live deployment."
}


def read_json(path, fallback):
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError):
        return fallback


def write_json(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(value, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    temporary.replace(path)


class ArgusHandler(BaseHTTPRequestHandler):
    server_version = "ArgusSimulation/2.0"

    def send_json(self, status, value):
        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def read_body(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 1 or length > 100_000:
                return None
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
            return None

    def is_admin(self):
        authorization = self.headers.get("Authorization", "")
        token = authorization.removeprefix("Bearer ")
        return bool(token) and token in ADMIN_SESSIONS

    def do_GET(self):
        route = urlparse(self.path).path
        if route == "/api/health":
            return self.send_json(200, {"status": "ok", "mode": "SIMULATION ONLY"})
        if route == "/api/data":
            data = DEFAULT_DATA.copy()
            stored = read_json(DATA_FILE, {})
            if isinstance(stored, dict):
                data.update(stored)
            return self.send_json(200, data)
        if route == "/api/feedback":
            with FEEDBACK_LOCK:
                feedback = read_json(FEEDBACK_FILE, [])
            return self.send_json(200, feedback if isinstance(feedback, list) else [])
        files = {"/": "index.html", "/index.html": "index.html", "/admin.html": "admin.html", "/styles.css": "styles.css"}
        filename = files.get(route)
        if not filename:
            return self.send_json(404, {"error": "Not found"})
        try:
            body = (ROOT / filename).read_bytes()
        except OSError:
            return self.send_json(404, {"error": "Website file not found"})
        content_type = "text/css; charset=utf-8" if filename.endswith(".css") else "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        route = urlparse(self.path).path
        payload = self.read_body()
        if payload is None or not isinstance(payload, dict):
            return self.send_json(400, {"error": "A valid JSON object is required."})
        if route == "/api/feedback":
            email = str(payload.get("email", "")).strip().lower()
            name = str(payload.get("name", "")).strip()
            message = str(payload.get("message", "")).strip()
            try:
                rating = int(payload.get("rating", 0))
            except (TypeError, ValueError):
                rating = 0
            if not name or not email or "@" not in email or "." not in email.rsplit("@", 1)[-1] or not message or not 1 <= rating <= 5:
                return self.send_json(400, {"error": "Name, valid email, a 1–5 star rating, and feedback message are required."})
            entry = {
                "name": name[:120],
                "email": email[:254],
                "rating": rating,
                "message": message[:2000],
                "coupon": str(payload.get("coupon", ""))[:32],
                "createdAt": datetime.now(timezone.utc).isoformat()
            }
            with FEEDBACK_LOCK:
                feedback = read_json(FEEDBACK_FILE, [])
                if not isinstance(feedback, list):
                    feedback = []
                if any(str(item.get("email", "")).strip().lower() == email for item in feedback if isinstance(item, dict)):
                    return self.send_json(400, {"error": "This email has already reviewed the simulation."})
                feedback.append(entry)
                write_json(FEEDBACK_FILE, feedback)
            return self.send_json(201, {"ok": True, "feedback": entry})
        if route == "/api/admin/login":
            password = str(payload.get("password", "")).encode("utf-8")
            if not hmac.compare_digest(hashlib.sha256(password).hexdigest(), ADMIN_PASSWORD_SHA256):
                return self.send_json(401, {"error": "Incorrect admin password."})
            token = secrets.token_urlsafe(32)
            ADMIN_SESSIONS.add(token)
            return self.send_json(200, {"ok": True, "token": token})
        if route == "/api/admin/save":
            if not self.is_admin():
                return self.send_json(401, {"error": "Admin login required."})
            allowed = ("heroTitle", "heroDesc", "argusDesc", "roadwatchDesc", "atlDesc", "creatorName", "creatorBio")
            current = DEFAULT_DATA.copy()
            stored = read_json(DATA_FILE, {})
            if isinstance(stored, dict):
                current.update(stored)
            for key in allowed:
                if key in payload and isinstance(payload[key], str):
                    current[key] = payload[key][:5000]
            write_json(DATA_FILE, current)
            return self.send_json(200, {"ok": True, "data": current})
        return self.send_json(404, {"error": "Not found"})

    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args))


if __name__ == "__main__":
    if not DATA_FILE.exists():
        write_json(DATA_FILE, DEFAULT_DATA)
    if not FEEDBACK_FILE.exists():
        write_json(FEEDBACK_FILE, [])
    port = int(os.environ.get("PORT", "8000"))
    print(f"PROJECT ARGUS SIMULATION ONLY listening on 0.0.0.0:{port}")
    ThreadingHTTPServer(("0.0.0.0", port), ArgusHandler).serve_forever()
