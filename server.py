import json
import os
import secrets
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory, session

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "argus-demo-change-this-secret")
DATA_FILE = Path(__file__).with_name("feedback.json")
DATA_LOCK = threading.RLock()
ADMIN_PASSWORD = os.environ.get("ARGUS_ADMIN_PASSWORD", "admin123")


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def empty_data():
    return {"visitors": [], "logins": [], "reviews": [], "return_reasons": []}


def read_data():
    try:
        with DATA_FILE.open("r", encoding="utf-8") as source:
            data = json.load(source)
        if not isinstance(data, dict):
            return empty_data()
        base = empty_data()
        for key in base:
            if not isinstance(data.get(key), list):
                data[key] = []
        return data
    except (OSError, ValueError, TypeError):
        return empty_data()


def write_data(data):
    temp_name = None
    try:
        DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=DATA_FILE.parent, delete=False) as target:
            json.dump(data, target, ensure_ascii=False, indent=2)
            temp_name = target.name
        os.replace(temp_name, DATA_FILE)
        return True
    except (OSError, TypeError, ValueError):
        if temp_name:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
        app.logger.exception("Unable to write feedback file")
        return False


def text(value, limit=500):
    return str(value or "").strip()[:limit]


def norm(value):
    return text(value, 200).casefold()


def visitor_by_id(data, visitor_id):
    if visitor_id:
        for visitor in data["visitors"]:
            if visitor.get("id") == visitor_id:
                return visitor
    return None


def lookup_visitor(data, visitor_id=None, name=None, contact=None):
    found = visitor_by_id(data, visitor_id)
    if found:
        return found
    name_key, contact_key = norm(name), norm(contact)
    if name_key and contact_key:
        for visitor in data["visitors"]:
            if norm(visitor.get("name")) == name_key and norm(visitor.get("contact")) == contact_key:
                return visitor
    return None


def review_for(data, visitor):
    if not visitor:
        return None
    for review in data["reviews"]:
        if review.get("visitor_id") == visitor.get("id"):
            return review
    return None


@app.get("/")
def home():
    return send_from_directory(".", "index.html")


@app.get("/admin")
def admin_page():
    return send_from_directory(".", "admin.html")


@app.route("/styles.css")
def stylesheet():
    return send_from_directory(".", "styles.css", mimetype="text/css")


@app.get("/api/health")
def health():
    return jsonify({"ok": True, "service": "PROJECT ARGUS"})


@app.post("/api/login")
def login():
    payload = request.get_json(silent=True) or {}
    name = text(payload.get("name"), 100)
    role = text(payload.get("role"), 40)
    city = text(payload.get("city"), 100)
    contact = text(payload.get("contact"), 120)
    visitor_id = text(payload.get("visitor_id"), 80)
    if not name or not role or not city:
        return jsonify({"ok": False, "error": "Name, role, and city are required."}), 400

    with DATA_LOCK:
        data = read_data()
        visitor = lookup_visitor(data, visitor_id, name, contact)
        returning = visitor is not None
        if visitor is None:
            visitor = {"id": str(uuid.uuid4()), "name": name, "role": role, "city": city,
                       "contact": contact, "created_at": timestamp()}
            data["visitors"].append(visitor)
        else:
            visitor.update({"name": name, "role": role, "city": city})
            if contact:
                visitor["contact"] = contact
        visitor["visit_started_at"] = timestamp()
        visitor["last_seen_at"] = timestamp()
        data["logins"].append({"visitor_id": visitor["id"], "name": name, "role": role,
                               "city": city, "created_at": timestamp()})
        if not write_data(data):
            return jsonify({"ok": False, "error": "Could not save visitor information."}), 500
        public_visitor = {k: visitor.get(k, "") for k in ("id", "name", "role", "city", "contact")}
        return jsonify({"ok": True, "returning": returning, "visitor": public_visitor,
                        "review": review_for(data, visitor)})


@app.post("/api/return-reason")
def return_reason():
    payload = request.get_json(silent=True) or {}
    reason = text(payload.get("reason"), 100)
    visitor_id = text(payload.get("visitor_id"), 80)
    other_text = text(payload.get("other_text"), 300)
    if not reason:
        return jsonify({"ok": False, "error": "Choose a reason."}), 400
    with DATA_LOCK:
        data = read_data()
        visitor = visitor_by_id(data, visitor_id)
        if visitor is None:
            return jsonify({"ok": False, "error": "Visitor not found."}), 404
        data["return_reasons"].append({"visitor_id": visitor["id"], "name": visitor["name"],
                                       "role": visitor.get("role", ""), "reason": reason,
                                       "other_text": other_text if reason == "Other" else "",
                                       "created_at": timestamp()})
        if not write_data(data):
            return jsonify({"ok": False, "error": "Could not save your response."}), 500
        review = review_for(data, visitor)
        return jsonify({"ok": True, "review": review, "old_code": review.get("code") if review else None})


@app.post("/api/review")
def submit_review():
    payload = request.get_json(silent=True) or {}
    visitor_id = text(payload.get("visitor_id"), 80)
    try:
        stars = int(payload.get("stars"))
    except (ValueError, TypeError):
        stars = 0
    prize = text(payload.get("prize"), 50)
    feedback = text(payload.get("feedback"), 2000)
    if not visitor_id:
        return jsonify({"ok": False, "error": "Enter your visitor details first."}), 400
    if payload.get("has_read") is not True:
        return jsonify({"ok": False, "error": "Confirm that you have read the project information."}), 400
    if stars not in range(1, 6):
        return jsonify({"ok": False, "error": "Choose a rating from 1 to 5."}), 400
    allowed = {"1st Prize (Gold)", "2nd Prize (Silver)", "3rd Prize (Bronze)",
               "Needs Improvement", "Bad", "Awful"}
    if prize not in allowed:
        return jsonify({"ok": False, "error": "Choose a prize vote."}), 400
    with DATA_LOCK:
        data = read_data()
        visitor = visitor_by_id(data, visitor_id)
        if visitor is None:
            return jsonify({"ok": False, "error": "Visitor not found. Please enter again."}), 404
        existing = review_for(data, visitor)
        if existing:
            return jsonify({"ok": False, "error": "You already reviewed.", "review": existing}), 409
        try:
            started = datetime.fromisoformat(visitor.get("visit_started_at", ""))
            elapsed = (datetime.now(timezone.utc) - started).total_seconds()
        except (TypeError, ValueError):
            elapsed = 0
        if elapsed < 30:
            remaining = max(1, int(30 - elapsed))
            return jsonify({"ok": False, "error": f"Review unlocks in {remaining}s.", "remaining": remaining}), 403
        used = {item.get("code") for item in data["reviews"]}
        code = None
        for _ in range(100):
            candidate = "ARGUS-" + secrets.token_hex(3).upper()
            if candidate not in used:
                code = candidate
                break
        if not code:
            return jsonify({"ok": False, "error": "Could not generate a unique gift code."}), 500
        review = {"visitor_id": visitor["id"], "name": visitor["name"], "role": visitor["role"],
                  "city": visitor.get("city", ""), "stars": stars, "prize": prize, "feedback": feedback,
                  "code": code, "status": "Active", "created_at": timestamp(), "redeemed_at": None}
        data["reviews"].append(review)
        if not write_data(data):
            return jsonify({"ok": False, "error": "Could not save your review."}), 500
        return jsonify({"ok": True, "review": review})


@app.post("/api/admin/login")
def admin_login():
    payload = request.get_json(silent=True) or {}
    if text(payload.get("password"), 200) != ADMIN_PASSWORD:
        return jsonify({"ok": False, "error": "Incorrect admin password."}), 401
    session["argus_admin"] = True
    return jsonify({"ok": True})


@app.post("/api/redeem")
def redeem():
    if not session.get("argus_admin"):
        return jsonify({"ok": False, "error": "Admin login required."}), 401
    payload = request.get_json(silent=True) or {}
    code = text(payload.get("code"), 40).upper()
    with DATA_LOCK:
        data = read_data()
        for review in data["reviews"]:
            if review.get("code", "").upper() == code:
                if review.get("status") == "Redeemed":
                    return jsonify({"ok": False, "error": "This code has already been redeemed."}), 409
                review["status"] = "Redeemed"
                review["redeemed_at"] = timestamp()
                if not write_data(data):
                    return jsonify({"ok": False, "error": "Could not save redemption."}), 500
                return jsonify({"ok": True, "review": review})
    return jsonify({"ok": False, "error": "Gift code not found."}), 404


@app.get("/api/verify/<code>")
def verify(code):
    code = text(code, 40).upper()
    data = read_data()
    for review in data["reviews"]:
        if review.get("code", "").upper() == code:
            return jsonify({"ok": True, "code": review["code"], "status": review.get("status", "Active"),
                            "name": review.get("name", "")})
    return jsonify({"ok": False, "error": "Gift code not found."}), 404


@app.get("/api/stats")
def stats():
    if not session.get("argus_admin"):
        return jsonify({"ok": False, "error": "Admin login required."}), 401
    data = read_data()
    reviews = data["reviews"]
    breakdown = {}
    for item in reviews:
        key = item.get("prize", "Unknown")
        breakdown[key] = breakdown.get(key, 0) + 1
    average = round(sum(int(x.get("stars", 0)) for x in reviews) / len(reviews), 2) if reviews else 0
    return jsonify({"ok": True, "total_logins": len(data["logins"]), "total_reviews": len(reviews),
                    "average_stars": average, "prize_breakdown": breakdown, "reviews": reviews,
                    "returning_visitors": data["return_reasons"]})


@app.get("/api/export")
def export_feedback():
    if not session.get("argus_admin"):
        return jsonify({"ok": False, "error": "Admin login required."}), 401
    response = app.response_class(json.dumps(read_data(), ensure_ascii=False, indent=2), mimetype="application/json")
    response.headers["Content-Disposition"] = 'attachment; filename="feedback.json"'
    return response


@app.errorhandler(404)
def not_found(_error):
    return jsonify({"ok": False, "error": "Not found."}), 404


@app.errorhandler(500)
def server_error(_error):
    return jsonify({"ok": False, "error": "Internal server error."}), 500


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")))
