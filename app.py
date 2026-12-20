import io
import csv
import time
import uuid
import socket
import sqlite3
import base64
from datetime import datetime, timedelta
from flask import Flask, render_template, request, jsonify, Response
import qrcode

app = Flask(__name__)
DB_NAME = "attendance.db"

session_data = {
    "active": False,
    "subject": "",
    "session_id": "",
    "current_token": "",
    "token_created_at": 0
}

TOKEN_VALIDITY_SECONDS = 100

def init_db():
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS attendance (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT,
            subject TEXT,
            roll_no TEXT,
            student_name TEXT,
            ip_address TEXT,
            photo TEXT,
            location TEXT,
            timestamp TEXT
        )
    """)
    conn.commit()
    conn.close()

init_db()

def get_local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"

def generate_qr_base64(url):
    qr = qrcode.QRCode(version=1, box_size=8, border=2)
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#1e293b", back_color="white")
    buffer = io.BytesIO()
    img.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("utf-8")

@app.route("/")
def dashboard():
    return render_template("dashboard.html")

@app.route("/start_session", methods=["POST"])
def start_session():
    data = request.json
    subject = data.get("subject", "General Lecture").strip() or "General Lecture"
    session_data["active"] = True
    session_data["subject"] = subject
    session_data["session_id"] = str(uuid.uuid4())[:8]
    session_data["current_token"] = str(uuid.uuid4())
    session_data["token_created_at"] = time.time()
    return jsonify({"status": "started", "subject": subject, "session_id": session_data["session_id"]})

@app.route("/stop_session", methods=["POST"])
def stop_session():
    session_data["active"] = False
    session_data["current_token"] = ""
    return jsonify({"status": "stopped"})

@app.route("/get_qr")
def get_qr():
    if not session_data["active"]:
        return jsonify({"active": False})

    now = time.time()
    elapsed = now - session_data["token_created_at"]

    if elapsed >= TOKEN_VALIDITY_SECONDS:
        session_data["current_token"] = str(uuid.uuid4())
        session_data["token_created_at"] = now
        elapsed = 0

    remaining = max(1, int(TOKEN_VALIDITY_SECONDS - elapsed))

    host_url = request.host_url.rstrip("/")
    if "localhost" in host_url or "127.0.0.1" in host_url:
        host_url = f"http://{get_local_ip()}:5000"

    scan_url = f"{host_url}/attend?token={session_data['current_token']}"
    qr_b64 = generate_qr_base64(scan_url)

    return jsonify({
        "active": True,
        "subject": session_data["subject"],
        "session_id": session_data["session_id"],
        "qr_image": qr_b64,
        "scan_url": scan_url,
        "remaining": remaining
    })

@app.route("/attend", methods=["GET", "POST"])
def attend():
    if request.method == "GET":
        token = request.args.get("token", "")
        if not session_data["active"] or token != session_data["current_token"]:
            return render_template("scan.html", error="QR Code Expired or Invalid! Please scan the live screen again.")
        if (time.time() - session_data["token_created_at"]) > TOKEN_VALIDITY_SECONDS:
            return render_template("scan.html", error="QR Code Timed Out (100s limit)! Scan the new QR code.")
        return render_template(
            "scan.html",
            token=token,
            subject=session_data["subject"],
            session_id=session_data["session_id"],
            error=None
        )

    token = request.form.get("token", "")
    roll_no = request.form.get("roll_no", "").strip().upper()
    student_name = request.form.get("student_name", "").strip()
    photo_data = request.form.get("photo_data", "")
    location = request.form.get("location", "").strip() or "Not Available"
    client_ip = request.headers.get("X-Forwarded-For", request.remote_addr)

    if not session_data["active"] or token != session_data["current_token"]:
        return render_template("scan.html", error="Token expired while submitting! Scan the latest QR code.")

    if not roll_no or not student_name:
        return render_template("scan.html", token=token, subject=session_data["subject"], session_id=session_data["session_id"], error="Please enter both Roll Number and Name.")

    if not photo_data.startswith("data:image"):
        return render_template("scan.html", token=token, subject=session_data["subject"], session_id=session_data["session_id"], error="Live Selfie Photo is required to mark attendance!")

    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()

    cursor.execute(
        "SELECT id FROM attendance WHERE session_id = ? AND (roll_no = ? OR ip_address = ?)",
        (session_data["session_id"], roll_no, client_ip)
    )
    if cursor.fetchone():
        conn.close()
        return render_template("scan.html", error="Proxy Alert: Attendance already marked for this Roll Number or Device!")

    timestamp = (datetime.utcnow() + timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d %H:%M:%S")
    cursor.execute(
        "INSERT INTO attendance (session_id, subject, roll_no, student_name, ip_address, photo, location, timestamp) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (session_data["session_id"], session_data["subject"], roll_no, student_name, client_ip, photo_data, location, timestamp)
    )
    conn.commit()
    conn.close()

    return render_template(
        "scan.html",
        success=f"Attendance Recorded for {student_name} ({roll_no})!",
        lock_session=session_data["session_id"]
    )

@app.route("/get_records")
def get_records():
    selected_session = request.args.get("session_id", "")
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()

    target_session = selected_session if selected_session else session_data["session_id"]

    if target_session and target_session != "ALL":
        cursor.execute(
            "SELECT id, roll_no, student_name, ip_address, timestamp, subject, photo, location FROM attendance WHERE session_id = ? ORDER BY id DESC",
            (target_session,)
        )
    else:
        cursor.execute("SELECT id, roll_no, student_name, ip_address, timestamp, subject, photo, location FROM attendance ORDER BY id DESC LIMIT 100")

    rows = cursor.fetchall()

    cursor.execute("SELECT DISTINCT session_id, subject FROM attendance ORDER BY id DESC")
    sessions = cursor.fetchall()
    conn.close()

    return jsonify({"records": rows, "sessions": sessions})

@app.route("/delete_record/<int:rec_id>", methods=["DELETE"])
def delete_record(rec_id):
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM attendance WHERE id = ?", (rec_id,))
    conn.commit()
    conn.close()
    return jsonify({"status": "deleted"})

@app.route("/export_csv")
def export_csv():
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute("SELECT session_id, subject, roll_no, student_name, ip_address, location, timestamp FROM attendance ORDER BY id DESC")
    rows = cursor.fetchall()
    conn.close()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Session ID", "Subject", "Roll Number", "Student Name", "Device IP", "Location", "Timestamp"])
    writer.writerows(rows)

    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment;filename=attendance_report.csv"}
    )

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)

