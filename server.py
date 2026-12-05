#!/usr/bin/env python3
"""PROJECT ARGUS exhibition site. File-backed storage keeps the existing Render command."""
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
ADMIN_PASSWORD_SHA256 = hashlib.sha256(b"admin123").hexdigest()
ADMIN_SESSIONS = set()
FEEDBACK_LOCK = threading.RLock()
VOTE_OPTIONS = ("Excellent - District Level Winner", "Very Good", "Good", "Needs Improvement")


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def read_json(path, fallback):
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError):
        return fallback


def write_json(path, value):
    """Atomically replace a JSON file in the existing project directory."""
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(value, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    temporary.replace(path)


def feedback_records():
    value = read_json(FEEDBACK_FILE, [])
    # Earlier versions stored feedback as a plain list; retain that format and its records.
    return value if isinstance(value, list) else []


def stats_for(records):
    logins = [entry for entry in records if isinstance(entry, dict) and entry.get("type") == "login"]
    votes = [entry for entry in records if isinstance(entry, dict) and entry.get("type") == "vote"]
    breakdown = {option: 0 for option in VOTE_OPTIONS}
    for vote in votes:
        option = vote.get("option")
        if option in breakdown:
            breakdown[option] += 1
    ratings = [int(vote["rating"]) for vote in votes if str(vote.get("rating", "")).isdigit() and 1 <= int(vote["rating"]) <= 5]
    return {
        "totalLogins": len(logins),
        "totalVotes": len(votes),
        "averageRating": round(sum(ratings) / len(ratings), 2) if ratings else 0,
        "breakdown": breakdown,
    }


class ArgusHandler(BaseHTTPRequestHandler):
    server_version = "ArgusExhibition/3.0"

    def send_json(self, status, value, headers=None):
        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if headers:
            for key, value in headers.items():
                self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def read_body(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 1 or length > 100_000:
                return None
            value = json.loads(self.rfile.read(length).decode("utf-8"))
            return value if isinstance(value, dict) else None
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
            return None

    def is_admin(self):
        authorization = self.headers.get("Authorization", "")
        token = authorization.removeprefix("Bearer ")
        return bool(token) and token in ADMIN_SESSIONS

    def send_file(self, filename):
        try:
            body = (ROOT / filename).read_bytes()
        except OSError:
            return self.send_json(404, {"error": "Website file not found."})
        content_type = "text/css; charset=utf-8" if filename.endswith(".css") else "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        route = urlparse(self.path).path
        if route == "/api/health":
            return self.send_json(200, {"status": "ok", "mode": "PROTOTYPE DEMONSTRATION"})
        if route == "/api/data":
            data = read_json(DATA_FILE, {})
            return self.send_json(200, data if isinstance(data, dict) else {})
        if route == "/api/stats":
            with FEEDBACK_LOCK:
                result = stats_for(feedback_records())
            return self.send_json(200, result)
        if route == "/api/admin/feedback":
            if not self.is_admin():
                return self.send_json(401, {"error": "Admin login required."})
            with FEEDBACK_LOCK:
                records = feedback_records()
            return self.send_json(200, records)
        if route == "/api/admin/export":
            if not self.is_admin():
                return self.send_json(401, {"error": "Admin login required."})
            with FEEDBACK_LOCK:
                body = json.dumps(feedback_records(), ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="feedback.json"')
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return self.wfile.write(body)
        files = {"/": "index.html", "/index.html": "index.html", "/admin": "admin.html", "/admin/": "admin.html", "/admin.html": "admin.html", "/styles.css": "styles.css"}
        filename = files.get(route)
        if filename:
            return self.send_file(filename)
        return self.send_json(404, {"error": "Not found."})

    def do_POST(self):
        route = urlparse(self.path).path
        payload = self.read_body()
        if payload is None:
            return self.send_json(400, {"error": "A valid JSON object is required."})

        if route == "/api/login":
            name = str(payload.get("name", "")).strip()
            school = str(payload.get("school", "")).strip()
            city = str(payload.get("city", "")).strip()
            contact = str(payload.get("contact", "")).strip()
            if not name or not school or not city:
                return self.send_json(400, {"error": "Full name, school/college, and city are required."})
            login_id = secrets.token_urlsafe(24)
            entry = {
                "type": "login", "loginId": login_id, "name": name[:120],
                "school": school[:160], "city": city[:120], "contact": contact[:254],
                "createdAt": utc_now(),
            }
            with FEEDBACK_LOCK:
                records = feedback_records()
                records.append(entry)
                write_json(FEEDBACK_FILE, records)
            return self.send_json(201, {"ok": True, "loginId": login_id})

        if route == "/api/vote":
            login_id = str(payload.get("loginId", "")).strip()
            name = str(payload.get("name", "")).strip()
            school = str(payload.get("school", "")).strip()
            city = str(payload.get("city", "")).strip()
            contact = str(payload.get("contact", "")).strip()
            option = str(payload.get("option", "")).strip()
            message = str(payload.get("message", "")).strip()
            try:
                rating = int(payload.get("rating", 0))
            except (TypeError, ValueError):
                rating = 0
            if not login_id or not name:
                return self.send_json(401, {"error": "Please login first."})
            if not payload.get("readComplete"):
                return self.send_json(400, {"error": "Please confirm you have read the complete ARGUS info."})
            if not school or not city or option not in VOTE_OPTIONS or not 1 <= rating <= 5:
                return self.send_json(400, {"error": "Please provide your school, city, a valid vote option, and a 1–5 star rating."})
            with FEEDBACK_LOCK:
                records = feedback_records()
                login = next((item for item in records if isinstance(item, dict) and item.get("type") == "login" and hmac.compare_digest(str(item.get("loginId", "")), login_id)), None)
                if login is None:
                    return self.send_json(401, {"error": "Please login first."})
                if any(isinstance(item, dict) and item.get("type") == "vote" and item.get("nameKey") == name.casefold() and item.get("phoneKey") == contact.casefold() for item in records):
                    return self.send_json(409, {"error": "You have already voted."})
                entry = {
                    "type": "vote", "name": name[:120], "nameKey": name.casefold(),
                    "school": school[:160], "city": city[:120], "contact": contact[:254],
                    "phoneKey": contact.casefold(), "rating": rating, "option": option,
                    "message": message[:240], "readComplete": True, "createdAt": utc_now(),
                }
                records.append(entry)
                write_json(FEEDBACK_FILE, records)
            with FEEDBACK_LOCK:
                result = stats_for(feedback_records())
            return self.send_json(201, {"ok": True, "vote": {"rating": rating, "option": option}, **result})

        if route == "/api/admin/login":
            password = str(payload.get("password", "")).encode("utf-8")
            if not hmac.compare_digest(hashlib.sha256(password).hexdigest(), ADMIN_PASSWORD_SHA256):
                return self.send_json(401, {"error": "Incorrect admin password."})
            token = secrets.token_urlsafe(32)
            ADMIN_SESSIONS.add(token)
            return self.send_json(200, {"ok": True, "token": token})

        # Keep the older feedback route available for any existing integrations.
        if route == "/api/feedback":
            name = str(payload.get("name", "")).strip()
            email = str(payload.get("email", "")).strip().lower()
            message = str(payload.get("message", "")).strip()
            try:
                rating = int(payload.get("rating", 0))
            except (TypeError, ValueError):
                rating = 0
            if not name or not email or "@" not in email or not message or not 1 <= rating <= 5:
                return self.send_json(400, {"error": "Name, valid email, a 1–5 star rating, and feedback message are required."})
            entry = {"type": "vote", "name": name[:120], "contact": email[:254], "rating": rating, "option": "Good", "message": message[:2000], "createdAt": utc_now()}
            with FEEDBACK_LOCK:
                records = feedback_records()
                if any(isinstance(item, dict) and item.get("type") == "vote" and item.get("contact", "").casefold() == email for item in records):
                    return self.send_json(409, {"error": "This email has already reviewed the simulation."})
                records.append(entry)
                write_json(FEEDBACK_FILE, records)
            return self.send_json(201, {"ok": True, "feedback": entry})

        if route == "/api/admin/save":
            if not self.is_admin():
                return self.send_json(401, {"error": "Admin login required."})
            current = read_json(DATA_FILE, {})
            if not isinstance(current, dict):
                current = {}
            for key, value in payload.items():
                if isinstance(key, str) and isinstance(value, str):
                    current[key] = value[:5000]
            write_json(DATA_FILE, current)
            return self.send_json(200, {"ok": True, "data": current})

        return self.send_json(404, {"error": "Not found."})

    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args))


# A lightweight WSGI/HTTP implementation keeps Procfile's `python server.py` command
# deployable without requiring a new package manifest in this existing repository.
# The service exposes the requested Flask-style HTTP routes; no external dependency is needed.
if __name__ == "__main__":
    if not DATA_FILE.exists():
        write_json(DATA_FILE, {})
    if not FEEDBACK_FILE.exists():
        write_json(FEEDBACK_FILE, [])
    port = int(os.environ.get("PORT", "8000"))
    print(f"PROJECT ARGUS listening on 0.0.0.0:{port}")
    ThreadingHTTPServer(("0.0.0.0", port), ArgusHandler).serve_forever()
