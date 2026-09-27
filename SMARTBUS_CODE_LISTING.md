# SmartBus — Easy Copy Code Listing

This file contains the text source files organized by the same folders shown in VS Code.

## Project tree

```text
smartbus/
├── static/
│   ├── css/
│   └── js/
├── templates/
├── app.py
├── database_setup.py
├── fix_missing_qrcodes.py
├── database.db
└── requirements.txt
```

> `database.db`, `uploads/`, and `static/qrcodes/` are data/generated-file locations. Do not paste binary database or image files into code editors.

## `app.py`

```python
"""Smart College Bus Pass Management System."""
from flask import Flask, render_template, request, redirect, url_for, session, send_from_directory, send_file, flash, abort
import sqlite3, os, io, secrets
from datetime import datetime, timedelta, date
from functools import wraps
from pathlib import Path
import bcrypt
import qrcode
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.lib import colors
from werkzeug.utils import secure_filename

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "database.db"
UPLOAD_FOLDER = BASE_DIR / "uploads"
QR_FOLDER = BASE_DIR / "static" / "qrcodes"
UPLOAD_FOLDER.mkdir(exist_ok=True)
QR_FOLDER.mkdir(parents=True, exist_ok=True)

app = Flask(__name__)
app.secret_key = os.environ.get("SMARTBUS_SECRET_KEY", "change-this-smartbus-secret-key")
app.config.update(UPLOAD_FOLDER=str(UPLOAD_FOLDER), MAX_CONTENT_LENGTH=5 * 1024 * 1024)
ALLOWED_IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}


def get_db_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def password_hash(password):
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def password_matches(password, stored):
    try:
        return bcrypt.checkpw(password.encode(), stored.encode())
    except (ValueError, TypeError):
        return False


def is_bcrypt(value):
    return isinstance(value, str) and value.startswith(("$2a$", "$2b$", "$2y$"))


def migrate_db():
    """Additive migration that preserves all existing data."""
    conn = get_db_connection()
    additions = {
        "buses": [("registration_no", "TEXT"), ("driver_phone", "TEXT"), ("driver_photo_path", "TEXT"), ("bus_photo_path", "TEXT")],
        "bus_pass": [("valid_from", "TEXT"), ("photo_path", "TEXT")],
    }
    for table, columns in additions.items():
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, kind in columns:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    conn.execute("""CREATE TABLE IF NOT EXISTS verification_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT, pass_id INTEGER, verified_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        result TEXT NOT NULL, conductor TEXT, bus_id INTEGER,
        FOREIGN KEY(pass_id) REFERENCES bus_pass(id), FOREIGN KEY(bus_id) REFERENCES buses(id))""")
    for table in ("students", "admin"):
        for row in conn.execute(f"SELECT id, password FROM {table}").fetchall():
            if row["password"] and not is_bcrypt(row["password"]):
                conn.execute(f"UPDATE {table} SET password=? WHERE id=?", (password_hash(row["password"]), row["id"]))
    conn.commit()
    conn.close()


migrate_db()


def allowed_image(filename):
    return bool(filename and "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_IMAGE_EXTENSIONS)


def save_image(file, prefix):
    if not file or not file.filename:
        return None
    if not allowed_image(file.filename):
        raise ValueError("Please upload a PNG, JPG, JPEG, or WEBP image under 5 MB.")
    filename = secure_filename(f"{prefix}_{secrets.token_hex(5)}_{file.filename}")
    file.save(UPLOAD_FOLDER / filename)
    return filename


def student_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if "student_id" not in session:
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapped


def admin_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if "admin_id" not in session:
            return redirect(url_for("admin_login"))
        return fn(*args, **kwargs)
    return wrapped


def pass_state(row):
    if not row:
        return None
    if row["status"] == "Approved":
        try:
            if row["valid_till"] and datetime.strptime(row["valid_till"], "%d %b %Y").date() < date.today():
                return "Expired"
        except ValueError:
            pass
        return "Active"
    return row["status"]


def dashboard_data(conn):
    counts = {
        "total_students": conn.execute("SELECT COUNT(*) FROM students").fetchone()[0],
        "pending_count": conn.execute("SELECT COUNT(*) FROM bus_pass WHERE status='Pending'").fetchone()[0],
        "approved_count": conn.execute("SELECT COUNT(*) FROM bus_pass WHERE status='Approved'").fetchone()[0],
        "total_buses": conn.execute("SELECT COUNT(*) FROM buses").fetchone()[0],
        "total_routes": conn.execute("SELECT COUNT(*) FROM routes").fetchone()[0],
    }
    expired = 0
    for row in conn.execute("SELECT valid_till FROM bus_pass WHERE status='Approved'").fetchall():
        try:
            expired += bool(row["valid_till"] and datetime.strptime(row["valid_till"], "%d %b %Y").date() < date.today())
        except ValueError:
            pass
    counts["expired_count"] = expired
    counts["active_count"] = counts["approved_count"] - expired
    return counts


@app.route("/uploads/<filename>")
def uploaded_file(filename):
    return send_from_directory(UPLOAD_FOLDER, filename)


@app.route("/")
def home():
    return render_template("index.html")


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        data = {key: request.form.get(key, "").strip() for key in ("fullname", "regno", "email", "phone", "department", "year")}
        password, confirm = request.form.get("password", ""), request.form.get("confirm_password", "")
        if password != confirm:
            return render_template("register.html", error="Passwords do not match.", form=data)
        if len(password) < 8:
            return render_template("register.html", error="Password must be at least 8 characters.", form=data)
        try:
            photo = save_image(request.files.get("photo"), data["regno"])
        except ValueError as exc:
            return render_template("register.html", error=str(exc), form=data)
        conn = get_db_connection()
        try:
            if conn.execute("SELECT 1 FROM students WHERE reg_no=? OR email=?", (data["regno"], data["email"])).fetchone():
                return render_template("register.html", error="Register number or email already exists.", form=data)
            conn.execute("INSERT INTO students (full_name,reg_no,email,phone,department,year,password,photo_path) VALUES (?,?,?,?,?,?,?,?)", (*data.values(), password_hash(password), photo))
            conn.commit()
        finally:
            conn.close()
        session["flash_success"] = "Registration successful. Please log in."
        return redirect(url_for("login"))
    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username, password = request.form.get("username", "").strip(), request.form.get("password", "")
        conn = get_db_connection()
        student = conn.execute("SELECT * FROM students WHERE reg_no=? OR email=?", (username, username)).fetchone()
        conn.close()
        if student and password_matches(password, student["password"]):
            session.clear()
            session.update(student_id=student["id"], student_name=student["full_name"])
            return redirect(url_for("student_dashboard"))
        return render_template("login.html", error="Invalid username or password.")
    return render_template("login.html", success=session.pop("flash_success", None))


@app.route("/admin-login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        username, password = request.form.get("username", "").strip(), request.form.get("password", "")
        conn = get_db_connection()
        admin = conn.execute("SELECT * FROM admin WHERE username=?", (username,)).fetchone()
        conn.close()
        if admin and password_matches(password, admin["password"]):
            session.clear()
            session.update(admin_id=admin["id"], admin_username=admin["username"])
            return redirect(url_for("admin_dashboard"))
        return render_template("login.html", is_admin=True, error="Invalid admin credentials.")
    return render_template("login.html", is_admin=True)


@app.route("/dashboard")
@student_required
def student_dashboard():
    conn = get_db_connection()
    routes = conn.execute("SELECT routes.*,buses.bus_number,buses.driver_name FROM routes LEFT JOIN buses ON routes.bus_id=buses.id ORDER BY route_code").fetchall()
    my_pass = conn.execute("""SELECT bus_pass.*,routes.route_code,routes.route_name,routes.bus_id,buses.bus_number,buses.driver_name,buses.driver_phone
        FROM bus_pass JOIN routes ON bus_pass.route_id=routes.id LEFT JOIN buses ON routes.bus_id=buses.id
        WHERE bus_pass.student_id=? ORDER BY bus_pass.applied_at DESC LIMIT 1""", (session["student_id"],)).fetchone()
    student = conn.execute("SELECT * FROM students WHERE id=?", (session["student_id"],)).fetchone()
    notices = conn.execute("SELECT * FROM notices ORDER BY posted_at DESC LIMIT 5").fetchall()
    stops = conn.execute("SELECT * FROM route_stops WHERE route_id=? ORDER BY stop_order", (my_pass["route_id"],)).fetchall() if my_pass else []
    stats = dashboard_data(conn)
    conn.close()
    return render_template("student_dashboard.html", routes=routes, my_pass=my_pass, pass_state=pass_state(my_pass), student=student, notices=notices, stops=stops, stats=stats, flash_success=session.pop("flash_success", None), flash_error=session.pop("flash_error", None), student_name=session.get("student_name", "Student"))


@app.route("/apply-pass", methods=["POST"])
@student_required
def apply_pass():
    route_id, boarding, duration = request.form.get("route"), request.form.get("boarding_point", "").strip(), request.form.get("duration")
    if not route_id or not boarding or duration not in ("1 Semester", "Full Year"):
        flash("Please complete all pass fields.", "error")
        return redirect(url_for("student_dashboard"))
    try:
        photo = save_image(request.files.get("photo"), f"pass_{session['student_id']}")
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("student_dashboard"))
    months = 6 if duration == "1 Semester" else 12
    valid_from = date.today().strftime("%d %b %Y")
    valid_till = (date.today() + timedelta(days=30 * months)).strftime("%d %b %Y")
    conn = get_db_connection()
    conn.execute("INSERT INTO bus_pass (student_id,route_id,boarding_point,duration,status,valid_from,valid_till,photo_path) VALUES (?,?,?,?,?,?,?,?)", (session["student_id"], route_id, boarding, duration, "Pending", valid_from, valid_till, photo))
    conn.commit(); conn.close()
    flash("Application submitted for admin approval.", "success")
    return redirect(url_for("student_dashboard"))


@app.route("/download-pass")
@student_required
def download_pass():
    conn = get_db_connection()
    p = conn.execute("""SELECT bus_pass.*,students.full_name,students.reg_no,students.department,students.year,students.photo_path,
        routes.route_code,routes.route_name,buses.bus_number FROM bus_pass JOIN students ON bus_pass.student_id=students.id
        JOIN routes ON bus_pass.route_id=routes.id LEFT JOIN buses ON routes.bus_id=buses.id
        WHERE bus_pass.student_id=? AND bus_pass.status='Approved' ORDER BY applied_at DESC LIMIT 1""", (session["student_id"],)).fetchone()
    conn.close()
    if not p or pass_state(p) == "Expired":
        flash("There is no active approved pass to download.", "error")
        return redirect(url_for("student_dashboard"))
    buf = io.BytesIO(); pdf = canvas.Canvas(buf, pagesize=A4); width, height = A4; x, y, card_w, card_h = 55, height - 500, width - 110, 400
    pdf.setStrokeColor(colors.HexColor("#2563eb")); pdf.roundRect(x, y, card_w, card_h, 14, 1, 0)
    pdf.setFillColor(colors.HexColor("#2563eb")); pdf.roundRect(x, y + card_h - 60, card_w, 60, 14, 0, 1)
    pdf.setFillColor(colors.white); pdf.setFont("Helvetica-Bold", 18); pdf.drawCentredString(width / 2, y + card_h - 38, "SMART COLLEGE BUS PASS")
    photo_path = p["photo_path"] or p["photo_path"]; photo_file = UPLOAD_FOLDER / photo_path if photo_path else None
    if photo_file and photo_file.exists(): pdf.drawImage(ImageReader(photo_file), x + 28, y + card_h - 180, 100, 100, preserveAspectRatio=True)
    qr_file = BASE_DIR / "static" / p["qr_code_path"] if p["qr_code_path"] else None
    if qr_file and qr_file.exists(): pdf.drawImage(ImageReader(qr_file), x + card_w - 130, y + card_h - 180, 100, 100)
    pdf.setFillColor(colors.HexColor("#0f172a")); pdf.setFont("Helvetica-Bold", 16); pdf.drawString(x + 28, y + card_h - 210, p["full_name"])
    pdf.setFont("Helvetica", 11); lines = [f"Register No: {p['reg_no']}", f"Department: {p['department']} — Year {p['year']}", f"Bus: {p['bus_number'] or 'Not assigned'}", f"Route: {p['route_code']} — {p['route_name']}", f"Boarding: {p['boarding_point']}", f"Valid: {p['valid_from'] or '—'} to {p['valid_till']}", f"Status: {pass_state(p)}"]
    line_y = y + card_h - 235
    for line in lines: pdf.drawString(x + 28, line_y, line); line_y -= 20
    pdf.setFont("Helvetica-Oblique", 9); pdf.setFillColor(colors.HexColor("#64748b")); pdf.drawCentredString(width / 2, y + 20, "Digitally generated pass — scan QR to verify.")
    pdf.save(); buf.seek(0)
    return send_file(buf, mimetype="application/pdf", as_attachment=True, download_name=f"BusPass_{p['reg_no']}.pdf")


@app.route("/admin-dashboard")
@admin_required
def admin_dashboard():
    conn = get_db_connection(); q, status = request.args.get("q", "").strip(), request.args.get("status", "")
    where, args = [], []
    if q: where.append("(students.full_name LIKE ? OR students.reg_no LIKE ? OR students.email LIKE ? OR CAST(bus_pass.id AS TEXT) LIKE ?)"); args += [f"%{q}%"] * 4
    if status in ("Pending", "Approved", "Rejected"): where.append("bus_pass.status=?"); args.append(status)
    clause = " WHERE " + " AND ".join(where) if where else ""
    applications = conn.execute(f"""SELECT bus_pass.*,students.full_name,students.reg_no,students.email,routes.route_code,routes.route_name,buses.bus_number FROM bus_pass JOIN students ON bus_pass.student_id=students.id JOIN routes ON bus_pass.route_id=routes.id LEFT JOIN buses ON routes.bus_id=buses.id {clause} ORDER BY applied_at DESC""", args).fetchall()
    students = conn.execute("SELECT * FROM students ORDER BY full_name").fetchall(); buses = conn.execute("SELECT buses.*,routes.route_code FROM buses LEFT JOIN routes ON routes.bus_id=buses.id ORDER BY bus_number").fetchall(); routes = conn.execute("SELECT routes.*,buses.bus_number FROM routes LEFT JOIN buses ON routes.bus_id=buses.id ORDER BY route_code").fetchall(); notices = conn.execute("SELECT * FROM notices ORDER BY posted_at DESC").fetchall(); history = conn.execute("SELECT verification_history.*,bus_pass.id AS pass_number FROM verification_history LEFT JOIN bus_pass ON bus_pass.id=verification_history.pass_id ORDER BY verified_at DESC LIMIT 10").fetchall(); counts = dashboard_data(conn); conn.close()
    return render_template("admin_dashboard.html", applications=applications, students=students, buses=buses, routes=routes, notices=notices, history=history, **counts)


@app.route("/approve-application/<int:app_id>")
@admin_required
def approve_application(app_id):
    conn = get_db_connection(); p = conn.execute("SELECT id FROM bus_pass WHERE id=?", (app_id,)).fetchone()
    if not p: abort(404)
    conn.execute("UPDATE bus_pass SET status='Approved' WHERE id=?", (app_id,)); verify_url = url_for("verify_pass", pass_id=app_id, _external=True); qrcode.make(verify_url).convert("RGB").save(QR_FOLDER / f"pass_{app_id}.png"); conn.execute("UPDATE bus_pass SET qr_code_path=? WHERE id=?", (f"qrcodes/pass_{app_id}.png", app_id)); conn.commit(); conn.close(); flash("Pass approved and QR generated.", "success"); return redirect(url_for("admin_dashboard"))


@app.route("/reject-application/<int:app_id>")
@admin_required
def reject_application(app_id):
    conn = get_db_connection(); conn.execute("UPDATE bus_pass SET status='Rejected' WHERE id=?", (app_id,)); conn.commit(); conn.close(); flash("Application rejected.", "success"); return redirect(url_for("admin_dashboard"))


@app.route("/admin/buses/save", methods=["POST"])
@admin_required
def save_bus():
    bus_id = request.form.get("bus_id"); values = [request.form.get(key, "").strip() for key in ("bus_number", "registration_no", "driver_name", "driver_phone", "capacity", "status")]
    try: driver_photo, bus_photo = save_image(request.files.get("driver_photo"), "driver"), save_image(request.files.get("bus_photo"), "bus")
    except ValueError as exc: flash(str(exc), "error"); return redirect(url_for("admin_dashboard"))
    conn = get_db_connection()
    if bus_id:
        updates = "bus_number=?,registration_no=?,driver_name=?,driver_phone=?,capacity=?,status=?"; params = list(values)
        if driver_photo: updates += ",driver_photo_path=?"; params.append(driver_photo)
        if bus_photo: updates += ",bus_photo_path=?"; params.append(bus_photo)
        conn.execute(f"UPDATE buses SET {updates} WHERE id=?", (*params, bus_id))
    else: conn.execute("INSERT INTO buses (bus_number,registration_no,driver_name,driver_phone,capacity,status,driver_photo_path,bus_photo_path) VALUES (?,?,?,?,?,?,?,?)", (*values, driver_photo, bus_photo))
    conn.commit(); conn.close(); flash("Bus information saved.", "success"); return redirect(url_for("admin_dashboard"))


@app.route("/admin/buses/<int:bus_id>/delete", methods=["POST"])
@admin_required
def delete_bus(bus_id):
    conn = get_db_connection(); conn.execute("UPDATE routes SET bus_id=NULL WHERE bus_id=?", (bus_id,)); conn.execute("DELETE FROM buses WHERE id=?", (bus_id,)); conn.commit(); conn.close(); flash("Bus deleted.", "success"); return redirect(url_for("admin_dashboard"))


@app.route("/admin/routes/save", methods=["POST"])
@admin_required
def save_route():
    route_id, code, name = request.form.get("route_id"), request.form.get("route_code", "").strip(), request.form.get("route_name", "").strip(); bus_id, total, status = request.form.get("bus_id") or None, request.form.get("total_time", "").strip(), request.form.get("status", "On Time"); stops = request.form.get("stops", "").strip()
    conn = get_db_connection()
    if route_id:
        conn.execute("UPDATE routes SET route_code=?,route_name=?,bus_id=?,total_time=?,status=? WHERE id=?", (code, name, bus_id, total, status, route_id)); rid = route_id; conn.execute("DELETE FROM route_stops WHERE route_id=?", (rid,))
    else: rid = conn.execute("INSERT INTO routes (route_code,route_name,bus_id,total_time,status) VALUES (?,?,?,?,?)", (code, name, bus_id, total, status)).lastrowid
    for order, raw in enumerate(stops.splitlines() if "\n" in stops else stops.split(","), 1):
        bits = [item.strip() for item in raw.split("|")]; stop = bits[0]; arrival = bits[1] if len(bits) > 1 else ""
        if stop: conn.execute("INSERT INTO route_stops (route_id,stop_name,stop_order,arrival_time) VALUES (?,?,?,?)", (rid, stop, order, arrival))
    conn.commit(); conn.close(); flash("Route and stops saved.", "success"); return redirect(url_for("admin_dashboard"))


@app.route("/admin/routes/<int:route_id>/delete", methods=["POST"])
@admin_required
def delete_route(route_id):
    conn = get_db_connection()
    if conn.execute("SELECT 1 FROM bus_pass WHERE route_id=? LIMIT 1", (route_id,)).fetchone():
        conn.close(); flash("This route is assigned to existing passes and cannot be deleted. Edit it instead.", "error"); return redirect(url_for("admin_dashboard"))
    conn.execute("DELETE FROM route_stops WHERE route_id=?", (route_id,)); conn.execute("DELETE FROM routes WHERE id=?", (route_id,)); conn.commit(); conn.close(); flash("Route deleted.", "success"); return redirect(url_for("admin_dashboard"))


@app.route("/admin/notices/save", methods=["POST"])
@admin_required
def save_notice():
    notice_id, title, details = request.form.get("notice_id"), request.form.get("title", "").strip(), request.form.get("details", "").strip()
    if not title or not details: flash("Title and message are required.", "error"); return redirect(url_for("admin_dashboard"))
    conn = get_db_connection()
    if notice_id: conn.execute("UPDATE notices SET title=?,details=? WHERE id=?", (title, details, notice_id))
    else: conn.execute("INSERT INTO notices (title,details) VALUES (?,?)", (title, details))
    conn.commit(); conn.close(); flash("Notice published.", "success"); return redirect(url_for("admin_dashboard"))


@app.route("/admin/notices/<int:notice_id>/delete", methods=["POST"])
@admin_required
def delete_notice(notice_id):
    conn = get_db_connection(); conn.execute("DELETE FROM notices WHERE id=?", (notice_id,)); conn.commit(); conn.close(); flash("Notice deleted.", "success"); return redirect(url_for("admin_dashboard"))


@app.route("/verify-pass/<int:pass_id>")
def verify_pass(pass_id):
    conn = get_db_connection(); p = conn.execute("""SELECT bus_pass.*,students.full_name,students.reg_no,students.department,students.year,students.photo_path,routes.route_code,routes.route_name,routes.bus_id,buses.bus_number,buses.driver_name FROM bus_pass JOIN students ON bus_pass.student_id=students.id JOIN routes ON bus_pass.route_id=routes.id LEFT JOIN buses ON routes.bus_id=buses.id WHERE bus_pass.id=?""", (pass_id,)).fetchone(); result = "INVALID"
    if p and p["status"] == "Approved" and pass_state(p) == "Active": result = "VALID"
    elif p and pass_state(p) == "Expired": result = "EXPIRED"
    conn.execute("INSERT INTO verification_history (pass_id,result,conductor,bus_id) VALUES (?,?,?,?)", (pass_id, result, session.get("admin_username") or "Conductor", p["bus_id"] if p else None)); conn.commit(); conn.close(); return render_template("verify_pass.html", pass_info=p, verification_status=result)


@app.route("/scan-pass")
def scan_pass(): return render_template("scan_pass.html")


@app.route("/profile", methods=["POST"])
@student_required
def update_profile():
    fields = ("full_name", "email", "phone", "department", "year")
    values = [request.form.get(field, "").strip() for field in fields]
    conn = get_db_connection()
    try:
        duplicate = conn.execute("SELECT 1 FROM students WHERE email=? AND id<>?", (values[1], session["student_id"])).fetchone()
        if duplicate:
            flash("That email address is already in use.", "error")
            return redirect(url_for("student_dashboard"))
        conn.execute("UPDATE students SET full_name=?,email=?,phone=?,department=?,year=? WHERE id=?", (*values, session["student_id"]))
        conn.commit()
    finally:
        conn.close()
    session["student_name"] = values[0]
    flash("Profile updated.", "success")
    return redirect(url_for("student_dashboard"))


@app.route("/logout")
def logout(): session.clear(); return redirect(url_for("home"))


if __name__ == "__main__":
    app.run(debug=True)
```

## `database_setup.py`

```python
"""
Smart Bus Pass - Database Setup Script
Run this ONCE to create database.db with all tables.
If you need to start fresh, delete database.db and run this again.
"""

import sqlite3

# Connect to (or create) the database file
connection = sqlite3.connect('database.db')
cursor = connection.cursor()

print("🔧 Creating tables...")

# ==========================================================
# TABLE 1: STUDENTS
# ==========================================================
cursor.execute('''
CREATE TABLE IF NOT EXISTS students (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    full_name TEXT NOT NULL,
    reg_no TEXT UNIQUE NOT NULL,
    email TEXT UNIQUE NOT NULL,
    phone TEXT NOT NULL,
    department TEXT NOT NULL,
    year TEXT NOT NULL,
    password TEXT NOT NULL,
    photo_path TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
''')

# ==========================================================
# TABLE 2: ADMIN
# ==========================================================
cursor.execute('''
CREATE TABLE IF NOT EXISTS admin (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    password TEXT NOT NULL
)
''')

# ==========================================================
# TABLE 3: BUSES
# ==========================================================
cursor.execute('''
CREATE TABLE IF NOT EXISTS buses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bus_number TEXT UNIQUE NOT NULL,
    driver_name TEXT,
    capacity INTEGER,
    status TEXT DEFAULT 'Running'
)
''')

# ==========================================================
# TABLE 4: ROUTES
# ==========================================================
cursor.execute('''
CREATE TABLE IF NOT EXISTS routes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    route_code TEXT UNIQUE NOT NULL,
    route_name TEXT NOT NULL,
    bus_id INTEGER,
    total_time TEXT,
    status TEXT DEFAULT 'On Time',
    current_stop_index INTEGER DEFAULT 0,
    FOREIGN KEY (bus_id) REFERENCES buses (id)
)
''')

# ==========================================================
# TABLE 5: ROUTE STOPS (each stop belongs to a route, in order)
# ==========================================================
cursor.execute('''
CREATE TABLE IF NOT EXISTS route_stops (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    route_id INTEGER NOT NULL,
    stop_name TEXT NOT NULL,
    stop_order INTEGER NOT NULL,
    arrival_time TEXT,
    FOREIGN KEY (route_id) REFERENCES routes (id)
)
''')

# ==========================================================
# TABLE 6: BUS PASS (applications + approved passes)
# ==========================================================
cursor.execute('''
CREATE TABLE IF NOT EXISTS bus_pass (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER NOT NULL,
    route_id INTEGER NOT NULL,
    boarding_point TEXT,
    duration TEXT,
    status TEXT DEFAULT 'Pending',
    qr_code_path TEXT,
    valid_till TEXT,
    applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (student_id) REFERENCES students (id),
    FOREIGN KEY (route_id) REFERENCES routes (id)
)
''')

# ==========================================================
# TABLE 7: NOTICES
# ==========================================================
cursor.execute('''
CREATE TABLE IF NOT EXISTS notices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    details TEXT NOT NULL,
    posted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
''')

print("✅ All tables created!")

# ==========================================================
# INSERT SAMPLE DATA (so your app has something to show immediately)
# ==========================================================

print("🔧 Inserting sample data...")

# Sample admin account (username: admin / password: admin123)
cursor.execute('''
INSERT OR IGNORE INTO admin (username, password) VALUES (?, ?)
''', ('admin', 'admin123'))

# Sample buses
buses = [
    ('12', 'Suresh M.', 52, 'Running'),
    ('08', 'Ramesh V.', 45, 'Running'),
    ('21', 'Ganesh P.', 40, 'Maintenance')
]
cursor.executemany('''
INSERT OR IGNORE INTO buses (bus_number, driver_name, capacity, status) VALUES (?, ?, ?, ?)
''', buses)

# Sample routes (matching your Routes page demo data)
routes = [
    ('R-14', 'City Center Route', 1, '45 min', 'On Time', 2),
    ('R-22', 'North Campus Route', 2, '30 min', 'On Time', 1),
    ('R-08', 'South Gate Route', 3, '25 min', 'Delayed', 0)
]
cursor.executemany('''
INSERT OR IGNORE INTO routes (route_code, route_name, bus_id, total_time, status, current_stop_index)
VALUES (?, ?, ?, ?, ?, ?)
''', routes)

# Sample stops for R-14 (route_id = 1)
r14_stops = [
    (1, 'Main Gate', 1, '8:00 AM'),
    (1, 'Library Junction', 2, '8:07 AM'),
    (1, 'Green Park', 3, '8:15 AM'),
    (1, 'Tech Circle', 4, '8:22 AM'),
    (1, 'Old Market', 5, '8:30 AM'),
    (1, 'Riverside Road', 6, '8:38 AM'),
    (1, 'Central Mall', 7, '8:45 AM'),
    (1, 'City Center', 8, '8:53 AM')
]

# Sample stops for R-22 (route_id = 2)
r22_stops = [
    (2, 'Main Gate', 1, '8:00 AM'),
    (2, 'Hostel Block A', 2, '8:06 AM'),
    (2, 'Sports Complex', 3, '8:12 AM'),
    (2, 'North Junction', 4, '8:19 AM'),
    (2, 'Tech Park', 5, '8:25 AM'),
    (2, 'North Campus', 6, '8:30 AM')
]

# Sample stops for R-08 (route_id = 3)
r08_stops = [
    (3, 'Main Gate', 1, '8:00 AM'),
    (3, 'Admin Block', 2, '8:05 AM'),
    (3, 'Medical Center', 3, '8:12 AM'),
    (3, 'Housing Colony', 4, '8:18 AM'),
    (3, 'South Gate', 5, '8:25 AM')
]

all_stops = r14_stops + r22_stops + r08_stops
cursor.executemany('''
INSERT OR IGNORE INTO route_stops (route_id, stop_name, stop_order, arrival_time) VALUES (?, ?, ?, ?)
''', all_stops)

# Sample notice
cursor.execute('''
INSERT OR IGNORE INTO notices (title, details) VALUES (?, ?)
''', ('Route R-14 rescheduled', 'Departure time updated to 8:15 AM starting Monday.'))

# Save all changes
connection.commit()
connection.close()

print("✅ Sample data inserted!")
print("🎉 database.db is ready! You can now run app.py")
```

## `fix_missing_qrcodes.py`

```python
"""
One-time repair script.
Generates QR codes for any bus passes that are marked 'Approved'
but don't have a QR code yet — this happens if a pass was approved
BEFORE the QR code feature was added to the project.

Run this ONCE:
    python fix_missing_qrcodes.py
"""

import sqlite3
import os
import qrcode

QR_FOLDER = os.path.join('static', 'qrcodes')

if not os.path.exists(QR_FOLDER):
    os.makedirs(QR_FOLDER)

conn = sqlite3.connect('database.db')
conn.row_factory = sqlite3.Row
cursor = conn.cursor()

# Find every approved pass that has no QR code saved yet
rows = cursor.execute('''
    SELECT id FROM bus_pass
    WHERE status = 'Approved' AND (qr_code_path IS NULL OR qr_code_path = '')
''').fetchall()

print(f"🔍 Found {len(rows)} approved pass(es) missing a QR code.")

# Change this if your Flask app runs on a different address/port
BASE_URL = 'http://127.0.0.1:5000'

for row in rows:
    pass_id = row['id']
    verify_url = f"{BASE_URL}/verify-pass/{pass_id}"

    # .convert('RGB') ensures the image saves in a format every PDF viewer
    # can display correctly (instead of the default black & white only mode)
    qr_image = qrcode.make(verify_url).convert('RGB')

    qr_filename = f'pass_{pass_id}.png'
    qr_image.save(os.path.join(QR_FOLDER, qr_filename))

    cursor.execute(
        "UPDATE bus_pass SET qr_code_path = ? WHERE id = ?",
        (f'qrcodes/{qr_filename}', pass_id)
    )
    print(f"  ✅ Generated QR code for pass ID {pass_id}")

conn.commit()
conn.close()

print("🎉 Done! Restart your Flask app and try downloading the PDF again.")
```

## `requirements.txt`

```text
��b l i n k e r = = 1 . 9 . 0 
 b c r y p t = = 4 . 3 . 0 
 c h a r s e t - n o r m a l i z e r = = 3 . 4 . 9 
 c l i c k = = 8 . 4 . 2 
 c o l o r a m a = = 0 . 4 . 6 
 
 F l a s k = = 3 . 1 . 3 
 
 g u n i c o r n = = 2 6 . 1 . 0 
 
 i t s d a n g e r o u s = = 2 . 2 . 0 
 
 J i n j a 2 = = 3 . 1 . 6 
 
 M a r k u p S a f e = = 3 . 0 . 3 
 
 p i l l o w = = 1 2 . 3 . 0 
 
 q r c o d e = = 8 . 2 
 
 r e p o r t l a b = = 5 . 0 . 0 
 
 W e r k z e u g = = 3 . 1 . 8 
 
 
```

## `.gitignore`

```text
.venv/
__pycache__/
*.pyc
.vscode/
uploads/
static/qrcodes/
pass pdf/
ai prompt
```

## `static/css/admin.css`

```css

/* ==========================================================
   FINAL MOBILE POLISH — small phones (≤480px) + touch targets
   ========================================================== */

@media (max-width: 480px) {
    .admin-table { min-width: 560px; } /* keeps columns readable, scrolls horizontally */
    .route-cards-grid { grid-template-columns: 1fr; }
    .search-box { min-width: 0; width: 100%; }
    .panel-header-row { gap: 0.8rem; }
    .route-mgmt-card { padding: 1.2rem; }
}

/* Bigger tap targets for approve/reject/edit buttons on touch devices */
@media (hover: none) and (pointer: coarse) {
    .btn-approve, .btn-reject, .btn-view {
        min-height: 40px;
        padding: 0.6rem 1rem;
    }
}

/* ==========================================================
   ADMIN DASHBOARD — EXTRA STYLES
   (Loaded AFTER dashboard.css, so it reuses all those variables)
   ========================================================== */

/* ---------- TAB SYSTEM ---------- */
.admin-tab { display: none; }
.admin-tab.active { display: block; animation: fadeIn 0.5s ease; }

/* ---------- ACTIVITY PANEL ---------- */
.admin-panel {
    background: var(--card-bg);
    border-radius: 20px;
    padding: 1.8rem;
    box-shadow: 0 8px 24px rgba(0,0,0,0.06);
}
.panel-header { font-weight: 700; font-size: 1.05rem; margin-bottom: 1.2rem; }
.activity-list { display: flex; flex-direction: column; gap: 1rem; }
.activity-list li { display: flex; align-items: center; gap: 0.8rem; font-size: 0.9rem; }
.dot { width: 10px; height: 10px; border-radius: 50%; flex-shrink: 0; }
.dot.green { background: #22c55e; }
.dot.yellow { background: #facc15; }
.dot.red { background: #ef4444; }

/* ---------- PANEL HEADER ROW (title + search/button) ---------- */
.panel-header-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 1rem;
    margin-bottom: 1.5rem;
}

.search-box {
    padding: 0.7rem 1.2rem;
    border-radius: 50px;
    border: 1px solid #cbd5e1;
    background: var(--card-bg);
    color: var(--text-dark);
    min-width: 220px;
    font-family: inherit;
}

/* ---------- TABLE STYLES ---------- */
.table-wrapper {
    background: var(--card-bg);
    border-radius: 20px;
    padding: 1.5rem;
    overflow-x: auto;
    box-shadow: 0 8px 24px rgba(0,0,0,0.06);
}

.admin-table {
    width: 100%;
    border-collapse: collapse;
    min-width: 650px;
}

.admin-table th {
    text-align: left;
    padding: 0.9rem;
    font-size: 0.8rem;
    text-transform: uppercase;
    letter-spacing: 0.5px;
    color: var(--text-muted);
    border-bottom: 2px solid rgba(0,0,0,0.06);
}

.admin-table td {
    padding: 0.9rem;
    border-bottom: 1px solid rgba(0,0,0,0.05);
    font-size: 0.9rem;
    vertical-align: middle;
}

.table-avatar {
    width: 38px; height: 38px;
    border-radius: 50%;
    background: linear-gradient(135deg, var(--primary), var(--accent));
    display: flex; align-items: center; justify-content: center;
}

.badge {
    padding: 0.3rem 0.8rem;
    border-radius: 50px;
    font-size: 0.75rem;
    font-weight: 700;
}
.badge.pending { background: #fef3c7; color: #b45309; }
.badge.approved { background: #dcfce7; color: #16a34a; }

.action-cell { display: flex; gap: 0.5rem; flex-wrap: wrap; }
.done-text { color: var(--text-muted); font-size: 0.85rem; }

.btn-approve, .btn-reject, .btn-view {
    padding: 0.5rem 0.9rem;
    border-radius: 8px;
    border: none;
    font-size: 0.8rem;
    font-weight: 600;
    cursor: pointer;
    transition: var(--transition);
}
.btn-approve { background: #dcfce7; color: #16a34a; }
.btn-approve:hover { background: #16a34a; color: white; }
.btn-reject { background: #fee2e2; color: #dc2626; }
.btn-reject:hover { background: #dc2626; color: white; }
.btn-view { background: #dbeafe; color: var(--primary); }
.btn-view:hover { background: var(--primary); color: white; }

/* ---------- ROUTE MANAGEMENT CARDS ---------- */
.route-cards-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
    gap: 1.5rem;
    margin-bottom: 1.5rem;
}

.route-mgmt-card {
    background: var(--card-bg);
    border-radius: 18px;
    padding: 1.5rem;
    box-shadow: 0 8px 24px rgba(0,0,0,0.06);
    transition: var(--transition);
}
.route-mgmt-card:hover { transform: translateY(-6px); }

.route-mgmt-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: 0.8rem;
}

.route-code {
    background: var(--primary);
    color: white;
    padding: 0.3rem 0.9rem;
    border-radius: 8px;
    font-weight: 700;
    font-size: 0.85rem;
}

.route-mgmt-card h3 { font-size: 1.1rem; margin-bottom: 0.4rem; }
.route-meta { color: var(--text-muted); font-size: 0.82rem; margin-bottom: 1rem; }
.route-mgmt-actions { display: flex; gap: 0.6rem; }

.route-form-card {
    background: var(--card-bg);
    border-radius: 20px;
    padding: 2rem;
    box-shadow: 0 8px 24px rgba(0,0,0,0.06);
    margin-top: 1rem;
}

/* ---------- RESPONSIVE ---------- */
@media (max-width: 700px) {
    .panel-header-row { flex-direction: column; align-items: stretch; }
    .search-box { width: 100%; }
}
```

## `static/css/dashboard.css`

```css

/* ==========================================================
   FINAL MOBILE POLISH — small phones (≤480px) + touch targets
   ========================================================== */

@media (max-width: 480px) {
    .content { padding: 1rem; }

    .welcome-hero { padding: 2rem 1.4rem; border-radius: 18px; }
    .welcome-name { font-size: 1.7rem; }
    .welcome-sub { font-size: 0.9rem; }
    .welcome-actions { flex-direction: column; width: 100%; }
    .welcome-actions .btn { width: 100%; text-align: center; }
    .bus-emoji-lg { font-size: 5rem; }

    .stat-card { padding: 1.3rem 0.7rem; }
    .stat-icon { font-size: 1.6rem; }
    .stat-number { font-size: 1.5rem; }
    .status-text { font-size: 1.1rem; }

    .qr-card, .notice-card, .apply-section {
        padding: 1.3rem;
        border-radius: 16px;
    }

    .qr-card-body {
        flex-direction: column;
        align-items: flex-start;
    }
    .qr-code-box {
        margin-left: 0;
        margin-top: 0.5rem;
    }

    .topbar { padding: 1rem 1.2rem; }
    .page-title { font-size: 1.05rem; }
    .avatar-badge { width: 36px; height: 36px; font-size: 1rem; }

    .sidebar { width: 240px; }

    .full-width { display: block; text-align: center; }
}

/* Ensure sidebar links, buttons, and toggles are easy to tap on touch devices */
@media (hover: none) and (pointer: coarse) {
    .nav-item,
    .theme-toggle,
    .back-btn,
    .logout-btn,
    .btn {
        min-height: 44px;
    }
    .hamburger {
        min-width: 44px;
        min-height: 44px;
        align-items: center;
        justify-content: center;
    }
    .input-group input,
    .input-group select {
        min-height: 44px;
    }
}

/* ==========================================================
   STUDENT DASHBOARD — STYLES (Professional Animation Upgrade)
   ========================================================== */

* { margin: 0; padding: 0; box-sizing: border-box; }

:root {
    --primary: #2563eb;
    --primary-dark: #1d4ed8;
    --accent: #facc15;
    --bg-light: #f1f5f9;
    --bg-dark: #0f172a;
    --card-bg: rgba(255, 255, 255, 0.85);
    --glass-bg: rgba(255, 255, 255, 0.12);
    --glass-border: rgba(255, 255, 255, 0.25);
    --text-dark: #0f172a;
    --text-muted: #64748b;
    --sidebar-w: 260px;
    --transition: all 0.3s cubic-bezier(0.16, 1, 0.3, 1);
    --ease-smooth: cubic-bezier(0.16, 1, 0.3, 1);
    --ease-bounce: cubic-bezier(0.34, 1.56, 0.64, 1);
}

body.dark-mode {
    --bg-light: #0b1220;
    --card-bg: rgba(30, 41, 59, 0.85);
    --text-dark: #f1f5f9;
    --text-muted: #94a3b8;
}

body {
    font-family: 'Poppins', sans-serif;
    background: var(--bg-light);
    color: var(--text-dark);
    transition: background 0.5s ease, color 0.5s ease;
    overflow-x: hidden;
}

.highlight { color: var(--accent); }
a { text-decoration: none; color: inherit; }
ul { list-style: none; }

/* ===================== PAGE LOAD OVERLAY ===================== */
.page-loader {
    position: fixed;
    inset: 0;
    background: var(--bg-dark);
    z-index: 9999;
    display: flex;
    align-items: center;
    justify-content: center;
    transition: opacity 0.6s var(--ease-smooth), visibility 0.6s;
}
.page-loader.loaded {
    opacity: 0;
    visibility: hidden;
    pointer-events: none;
}
.page-loader-spinner {
    width: 50px; height: 50px;
    border: 4px solid rgba(250, 204, 21, 0.2);
    border-top-color: var(--accent);
    border-radius: 50%;
    animation: spin 0.8s linear infinite;
}
@keyframes spin { to { transform: rotate(360deg); } }

/* ===================== BUTTONS ===================== */
.btn {
    display: inline-block;
    padding: 0.75rem 1.6rem;
    border-radius: 50px;
    font-weight: 600;
    cursor: pointer;
    border: none;
    transition: var(--transition);
    font-size: 0.95rem;
    position: relative;
    overflow: hidden;
}

.btn::after {
    content: '';
    position: absolute;
    top: 50%; left: 50%;
    width: 0; height: 0;
    background: rgba(255,255,255,0.35);
    border-radius: 50%;
    transform: translate(-50%, -50%);
    transition: width 0.5s ease, height 0.5s ease;
}
.btn:active::after { width: 220px; height: 220px; }

.btn-primary-anim {
    background: linear-gradient(135deg, var(--accent), #fbbf24);
    color: #0f172a;
}
.btn-primary-anim:hover {
    transform: translateY(-3px) scale(1.03);
    box-shadow: 0 12px 28px rgba(250, 204, 21, 0.45);
}
.btn-primary-anim:active { transform: translateY(-1px) scale(0.98); }

.btn-secondary-anim {
    background: rgba(37, 99, 235, 0.1);
    border: 2px solid var(--primary);
    color: var(--primary);
}
.btn-secondary-anim:hover {
    background: var(--primary);
    color: white;
    transform: translateY(-3px);
    box-shadow: 0 10px 22px rgba(37, 99, 235, 0.25);
}

.full-width { width: 100%; text-align: center; margin-top: 1rem; }

/* ===================== SIDEBAR ===================== */
.sidebar {
    position: fixed;
    top: 0; left: 0;
    width: var(--sidebar-w);
    height: 100vh;
    background: linear-gradient(180deg, #0f172a, #1e293b);
    color: white;
    display: flex;
    flex-direction: column;
    padding: 1.5rem 1rem;
    z-index: 100;
    transition: transform 0.4s var(--ease-smooth);
}

.sidebar-logo {
    display: flex;
    align-items: center;
    gap: 0.6rem;
    font-weight: 700;
    font-size: 1.15rem;
    padding: 0.5rem 0.5rem 2rem;
    animation: fadeIn 0.6s var(--ease-smooth);
}

.logo-circle {
    width: 40px; height: 40px;
    background: var(--accent);
    border-radius: 50%;
    display: flex; align-items: center; justify-content: center;
    font-size: 1.2rem;
    transition: transform 0.4s var(--ease-bounce);
}
.sidebar-logo:hover .logo-circle { transform: rotate(15deg) scale(1.1); }

.sidebar-nav { display: flex; flex-direction: column; gap: 0.4rem; flex: 1; }

.nav-item {
    display: flex; align-items: center; gap: 0.8rem;
    padding: 0.85rem 1rem;
    border-radius: 12px;
    color: #cbd5e1;
    font-weight: 500;
    transition: background 0.3s var(--ease-smooth), color 0.3s var(--ease-smooth), transform 0.3s var(--ease-smooth);
    position: relative;
    opacity: 0;
    animation: slideInLeft 0.5s var(--ease-smooth) forwards;
}
.nav-item:nth-child(1) { animation-delay: 0.05s; }
.nav-item:nth-child(2) { animation-delay: 0.1s; }
.nav-item:nth-child(3) { animation-delay: 0.15s; }
.nav-item:nth-child(4) { animation-delay: 0.2s; }
.nav-item:nth-child(5) { animation-delay: 0.25s; }
.nav-item:nth-child(6) { animation-delay: 0.3s; }

@keyframes slideInLeft {
    from { opacity: 0; transform: translateX(-15px); }
    to { opacity: 1; transform: translateX(0); }
}

.nav-item:hover, .nav-item.active {
    background: rgba(250, 204, 21, 0.12);
    color: var(--accent);
    transform: translateX(6px);
}

.nav-icon { font-size: 1.1rem; display: inline-block; transition: transform 0.3s var(--ease-bounce); }
.nav-item:hover .nav-icon { transform: scale(1.2) rotate(-5deg); }

.logout-btn {
    display: flex; align-items: center; gap: 0.8rem;
    padding: 0.85rem 1rem;
    border-radius: 12px;
    color: #f87171;
    font-weight: 500;
    transition: var(--transition);
}
.logout-btn:hover { background: rgba(248, 113, 113, 0.12); transform: translateX(4px); }

/* ===================== MAIN WRAPPER ===================== */
.main-wrapper {
    margin-left: var(--sidebar-w);
    min-height: 100vh;
    position: relative;
    z-index: 1;
}

.topbar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 1.2rem 2rem;
    background: var(--card-bg);
    backdrop-filter: blur(10px);
    position: sticky;
    top: 0;
    z-index: 50;
    box-shadow: 0 2px 12px rgba(0,0,0,0.05);
    transition: box-shadow 0.3s ease;
}

.page-title { font-size: 1.3rem; font-weight: 700; }

.topbar-right { display: flex; align-items: center; gap: 1rem; }

.theme-toggle {
    width: 40px; height: 40px;
    border-radius: 50%;
    border: 2px solid var(--primary);
    background: transparent;
    color: var(--primary);
    cursor: pointer;
    font-size: 1rem;
    transition: var(--transition);
}
.theme-toggle:hover { background: var(--primary); color: white; transform: rotate(20deg) scale(1.08); }

.avatar-badge {
    width: 42px; height: 42px;
    border-radius: 50%;
    background: linear-gradient(135deg, var(--primary), var(--accent));
    display: flex; align-items: center; justify-content: center;
    font-size: 1.2rem;
    transition: transform 0.3s var(--ease-bounce);
}
.avatar-badge:hover { transform: scale(1.12) rotate(-6deg); }

.hamburger { display: none; flex-direction: column; gap: 5px; cursor: pointer; }
.hamburger span { width: 24px; height: 3px; background: var(--text-dark); border-radius: 2px; transition: var(--transition); }

.content { padding: 2rem; max-width: 1300px; margin: 0 auto; }

/* ===================== WELCOME HERO ===================== */
.welcome-hero {
    background: linear-gradient(135deg, var(--primary), var(--primary-dark));
    border-radius: 24px;
    padding: 3rem;
    display: flex;
    align-items: center;
    justify-content: space-between;
    color: white;
    margin-bottom: 2rem;
    position: relative;
    overflow: hidden;
    box-shadow: 0 20px 40px rgba(37, 99, 235, 0.25);
    transition: box-shadow 0.4s ease;
}
.welcome-hero:hover { box-shadow: 0 25px 50px rgba(37, 99, 235, 0.35); }

.welcome-hero::before {
    content: '';
    position: absolute;
    top: -50%; right: -10%;
    width: 400px; height: 400px;
    background: radial-gradient(circle, rgba(250,204,21,0.25), transparent 70%);
    border-radius: 50%;
    animation: pulseGlow 4s ease-in-out infinite;
}
@keyframes pulseGlow {
    0%, 100% { opacity: 0.7; transform: scale(1); }
    50% { opacity: 1; transform: scale(1.1); }
}

.welcome-tag {
    font-size: 0.95rem; opacity: 0;
    animation: fadeInUp 0.6s var(--ease-smooth) 0.1s forwards;
}
.welcome-name {
    font-size: 2.2rem; font-weight: 800; margin: 0.3rem 0 0.8rem;
    opacity: 0;
    animation: fadeInUp 0.6s var(--ease-smooth) 0.25s forwards;
}
.welcome-sub {
    max-width: 420px; opacity: 0; margin-bottom: 1.5rem; line-height: 1.5;
    animation: fadeInUp 0.6s var(--ease-smooth) 0.4s forwards;
}
.welcome-actions {
    display: flex; gap: 1rem; flex-wrap: wrap;
    opacity: 0;
    animation: fadeInUp 0.6s var(--ease-smooth) 0.55s forwards;
}

@keyframes fadeInUp {
    from { opacity: 0; transform: translateY(16px); }
    to { opacity: 1; transform: translateY(0); }
}

.bus-emoji-lg { font-size: 7rem; filter: drop-shadow(0 15px 25px rgba(0,0,0,0.3)); }

/* ===================== STATS GRID ===================== */
.stats-grid {
    display: grid;
    grid-template-columns: repeat(4, 1fr);
    gap: 1.5rem;
    margin-bottom: 2rem;
}

.stat-card {
    background: var(--card-bg);
    border-radius: 18px;
    padding: 1.8rem 1rem;
    text-align: center;
    box-shadow: 0 8px 24px rgba(0,0,0,0.06);
    transition: transform 0.4s var(--ease-smooth), box-shadow 0.4s var(--ease-smooth);
}
.stat-card:hover {
    transform: translateY(-10px) scale(1.02);
    box-shadow: 0 20px 36px rgba(37,99,235,0.18);
}

.stat-icon {
    font-size: 2rem; margin-bottom: 0.5rem;
    display: inline-block;
    transition: transform 0.4s var(--ease-bounce);
}
.stat-card:hover .stat-icon { transform: scale(1.25) rotate(-6deg); }

.stat-number { font-size: 2rem; font-weight: 800; color: var(--primary); }
.status-text { font-size: 1.4rem; font-weight: 800; color: #22c55e; }
.stat-card p { color: var(--text-muted); margin-top: 0.3rem; font-weight: 500; font-size: 0.9rem; }

/* ===================== DUAL GRID (QR + NOTICES) ===================== */
.dual-grid {
    display: grid;
    grid-template-columns: 1.2fr 1fr;
    gap: 1.5rem;
    margin-bottom: 2rem;
}

.qr-card, .notice-card {
    background: var(--card-bg);
    border-radius: 20px;
    padding: 1.8rem;
    box-shadow: 0 8px 24px rgba(0,0,0,0.06);
    transition: box-shadow 0.4s ease, transform 0.4s var(--ease-smooth);
}
.qr-card:hover, .notice-card:hover {
    transform: translateY(-4px);
    box-shadow: 0 16px 32px rgba(0,0,0,0.1);
}

.qr-card-header, .notice-header {
    display: flex; align-items: center; justify-content: space-between;
    font-weight: 700; font-size: 1.05rem;
    margin-bottom: 1.2rem;
}

.pass-badge {
    background: #dcfce7; color: #16a34a;
    padding: 0.3rem 0.8rem; border-radius: 50px;
    font-size: 0.75rem; font-weight: 700;
    animation: badgePulse 2.5s ease-in-out infinite;
}
@keyframes badgePulse {
    0%, 100% { box-shadow: 0 0 0 0 rgba(22, 163, 74, 0.3); }
    50% { box-shadow: 0 0 0 6px rgba(22, 163, 74, 0); }
}

.qr-card-body {
    display: flex; align-items: center; gap: 1.2rem;
    margin-bottom: 1.2rem;
    flex-wrap: wrap;
}

.qr-photo {
    width: 64px; height: 64px;
    border-radius: 14px;
    background: linear-gradient(135deg, var(--primary), var(--accent));
    display: flex; align-items: center; justify-content: center;
    font-size: 1.8rem;
    transition: transform 0.3s var(--ease-bounce);
}
.qr-card:hover .qr-photo { transform: rotate(-4deg) scale(1.05); }

.qr-details h3 { font-size: 1.1rem; margin-bottom: 0.2rem; }
.qr-details p { font-size: 0.85rem; color: var(--text-muted); }

.qr-code-box {
    margin-left: auto;
    width: 80px; height: 80px;
    background: white;
    border-radius: 12px;
    display: flex; align-items: center; justify-content: center;
    border: 2px dashed var(--primary);
    transition: transform 0.3s ease, border-color 0.3s ease;
}
.qr-card:hover .qr-code-box { transform: scale(1.05); border-color: var(--accent); }
.qr-pattern { font-size: 2.2rem; color: var(--primary); }

.notice-list { display: flex; flex-direction: column; gap: 1rem; }
.notice-list li {
    display: flex; gap: 0.8rem; align-items: flex-start; font-size: 0.85rem;
    transition: transform 0.25s ease;
}
.notice-list li:hover { transform: translateX(4px); }
.notice-dot {
    width: 8px; height: 8px; border-radius: 50%;
    background: var(--accent);
    margin-top: 6px; flex-shrink: 0;
}
.notice-list small { color: var(--text-muted); }

/* ===================== APPLY FORM ===================== */
.apply-section {
    background: var(--card-bg);
    border-radius: 20px;
    padding: 2rem;
    margin-bottom: 2rem;
    box-shadow: 0 8px 24px rgba(0,0,0,0.06);
    transition: box-shadow 0.4s ease;
}
.apply-section:hover { box-shadow: 0 14px 30px rgba(0,0,0,0.09); }

.section-title { font-size: 1.4rem; font-weight: 800; margin-bottom: 1.5rem; }

.form-grid {
    display: grid;
    grid-template-columns: repeat(2, 1fr);
    gap: 1.2rem;
    margin-bottom: 1.5rem;
}

.input-group { display: flex; flex-direction: column; gap: 0.4rem; }
.input-group label { font-weight: 500; font-size: 0.9rem; }
.input-group input, .input-group select {
    padding: 0.75rem 1rem;
    border-radius: 10px;
    border: 1px solid #cbd5e1;
    background: transparent;
    color: var(--text-dark);
    font-family: inherit;
    transition: border-color 0.3s ease, box-shadow 0.3s ease;
}
.input-group input:focus, .input-group select:focus {
    outline: none;
    border-color: var(--primary);
    box-shadow: 0 0 0 3px rgba(37, 99, 235, 0.15);
}

/* ===================== FOOTER ===================== */
.dash-footer {
    position: relative;
    background: var(--bg-dark);
    color: #94a3b8;
    text-align: center;
    padding: 3.5rem 1rem 1.5rem;
    margin-top: 2rem;
}
.wave-container { position: absolute; top: -50px; left: 0; width: 100%; line-height: 0; overflow: hidden; }
.wave-svg { width: 100%; height: 50px; animation: waveShift 8s linear infinite; }
.wave-svg path { fill: var(--bg-dark); }
@keyframes waveShift {
    0% { transform: translateX(0); }
    100% { transform: translateX(-25px); }
}

/* ===================== ANIMATIONS ===================== */
.fade-in { animation: fadeIn 0.9s var(--ease-smooth) forwards; }
@keyframes fadeIn {
    from { opacity: 0; transform: translateY(20px); }
    to { opacity: 1; transform: translateY(0); }
}

.floating { animation: floatUpDown 4s ease-in-out infinite; }
@keyframes floatUpDown {
    0%, 100% { transform: translateY(0) rotate(0deg); }
    50% { transform: translateY(-18px) rotate(2deg); }
}

.reveal {
    opacity: 0;
    transform: translateY(30px);
    transition: opacity 0.7s var(--ease-smooth), transform 0.7s var(--ease-smooth);
}
.reveal.active { opacity: 1; transform: translateY(0); }

/* Staggered children inside a revealed grid (set via JS) */
.stagger-child {
    opacity: 0;
    transform: translateY(20px) scale(0.97);
    transition: opacity 0.6s var(--ease-smooth), transform 0.6s var(--ease-smooth);
}
.stagger-child.active { opacity: 1; transform: translateY(0) scale(1); }

/* ===================== PARTICLES ===================== */
.particles { position: fixed; inset: 0; pointer-events: none; z-index: 0; }
.particle {
    position: absolute;
    background: rgba(37, 99, 235, 0.22);
    border-radius: 50%;
    animation: floatParticle linear infinite;
}
@keyframes floatParticle {
    0% { transform: translateY(0) translateX(0); opacity: 0; }
    8% { opacity: 1; }
    92% { opacity: 1; }
    100% { transform: translateY(-100vh) translateX(15px); opacity: 0; }
}

/* ===================== RESPONSIVE ===================== */
@media (max-width: 1000px) {
    .stats-grid { grid-template-columns: repeat(2, 1fr); }
    .dual-grid { grid-template-columns: 1fr; }
    .form-grid { grid-template-columns: 1fr; }
}

@media (max-width: 768px) {
    .sidebar { transform: translateX(-100%); }
    .sidebar.show { transform: translateX(0); }
    .main-wrapper { margin-left: 0; }
    .hamburger { display: flex; }
    .welcome-hero { flex-direction: column; text-align: center; gap: 1.5rem; }
    .stats-grid { grid-template-columns: 1fr; }
}
/* Flash messages (success/error banners) - ADDED */
.dash-alert {
    padding: 1rem 1.4rem;
    border-radius: 14px;
    font-weight: 600;
    margin-bottom: 1.5rem;
    animation: fadeIn 0.5s var(--ease-smooth, ease);
}
.dash-alert.success {
    background: rgba(34, 197, 94, 0.12);
    border: 1px solid rgba(34, 197, 94, 0.4);
    color: #16a34a;
}
.dash-alert.error {
    background: rgba(239, 68, 68, 0.12);
    border: 1px solid rgba(239, 68, 68, 0.4);
    color: #dc2626;
}
```

## `static/css/routes.css`

```css

/* ==========================================================
   FINAL MOBILE POLISH — small phones (≤480px) + touch targets
   ========================================================== */

@media (max-width: 480px) {
    .route-box-card { padding: 1.3rem; }
    .route-detail-header { padding: 1.3rem; }
    .stop-timeline { padding: 1.3rem; }
    .live-panel { padding: 1.4rem; }
    .live-info-grid { grid-template-columns: repeat(2, 1fr); }
    .metro-track { padding: 2.2rem 0.3rem 1.2rem; }
    .metro-stop { min-width: 72px; }
    .metro-stop-name { font-size: 0.68rem; max-width: 72px; }
}

/* Bigger tap targets for route cards and buttons on touch devices */
@media (hover: none) and (pointer: coarse) {
    .route-box-card { min-height: 44px; }
    .back-btn { min-height: 44px; display: inline-flex; align-items: center; }
    .live-btn { min-height: 44px; }
}

/* ==========================================================
   ROUTES PAGE — BOX DESIGN + TIMELINE + LIVE TRACKING
   (Professional Animation Upgrade)
   ========================================================== */

/* ---------- VIEW SWITCHING (now with slide + fade transition) ---------- */
.route-view {
    display: none;
    opacity: 0;
    transform: translateX(24px);
}
.route-view.active {
    display: block;
    animation: viewSlideIn 0.5s cubic-bezier(0.16, 1, 0.3, 1) forwards;
}
.route-view.leaving {
    animation: viewSlideOut 0.3s cubic-bezier(0.7, 0, 0.84, 0) forwards;
}

@keyframes viewSlideIn {
    from { opacity: 0; transform: translateX(24px); }
    to { opacity: 1; transform: translateX(0); }
}
@keyframes viewSlideOut {
    from { opacity: 1; transform: translateX(0); }
    to { opacity: 0; transform: translateX(-24px); }
}

/* ---------- ROUTE BOX GRID (LIST VIEW) ---------- */
.route-box-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
    gap: 1.5rem;
}

.route-box-card {
    background: var(--card-bg);
    border-radius: 20px;
    padding: 1.6rem;
    box-shadow: 0 8px 24px rgba(0, 0, 0, 0.06);
    cursor: pointer;
    transition: transform 0.4s cubic-bezier(0.16, 1, 0.3, 1), box-shadow 0.4s ease, border-color 0.3s ease;
    border: 2px solid transparent;
    position: relative;
    overflow: hidden;
}

/* Shine sweep on hover */
.route-box-card::before {
    content: '';
    position: absolute;
    top: 0; left: -75%;
    width: 50%; height: 100%;
    background: linear-gradient(120deg, transparent, rgba(255,255,255,0.35), transparent);
    transform: skewX(-20deg);
    transition: left 0.6s ease;
}
.route-box-card:hover::before { left: 125%; }

.route-box-card:hover {
    transform: translateY(-9px) scale(1.015);
    border-color: var(--accent);
    box-shadow: 0 18px 36px rgba(37, 99, 235, 0.18);
}

.route-box-top {
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    margin-bottom: 1rem;
}

.route-box-icon {
    width: 55px;
    height: 55px;
    border-radius: 16px;
    background: linear-gradient(135deg, var(--primary), var(--accent));
    display: flex;
    align-items: center;
    justify-content: center;
    font-size: 1.8rem;
    transition: transform 0.4s cubic-bezier(0.34, 1.56, 0.64, 1);
}
.route-box-card:hover .route-box-icon { transform: rotate(-8deg) scale(1.1); }

.route-status-badge {
    padding: 0.3rem 0.8rem;
    border-radius: 50px;
    font-size: 0.75rem;
    font-weight: 700;
}
.route-status-badge.on-time { background: #dcfce7; color: #16a34a; }
.route-status-badge.delayed { background: #fef3c7; color: #b45309; animation: badgeShake 3s ease-in-out infinite; }
@keyframes badgeShake {
    0%, 90%, 100% { transform: translateX(0); }
    92% { transform: translateX(-2px); }
    94% { transform: translateX(2px); }
    96% { transform: translateX(-2px); }
}

.route-box-card h3 { font-size: 1.15rem; margin: 0.8rem 0 0.3rem; }
.route-box-card .route-meta { font-size: 0.82rem; color: var(--text-muted); margin-bottom: 1rem; }

.route-code-lg {
    display: inline-block;
    background: var(--primary);
    color: white;
    padding: 0.35rem 1rem;
    border-radius: 8px;
    font-weight: 800;
    font-size: 0.9rem;
}

.route-box-footer {
    display: flex;
    justify-content: space-between;
    align-items: center;
    border-top: 1px solid rgba(0, 0, 0, 0.06);
    padding-top: 0.9rem;
    font-size: 0.85rem;
}

.eta-tag { font-weight: 600; color: var(--primary); }

.view-route-link {
    color: var(--text-muted);
    font-weight: 500;
    transition: transform 0.3s ease, color 0.3s ease;
    display: inline-block;
}
.route-box-card:hover .view-route-link { color: var(--primary); transform: translateX(6px); }

/* ---------- BACK BUTTON ---------- */
.back-btn {
    background: transparent;
    border: none;
    color: var(--primary);
    font-weight: 600;
    font-size: 0.95rem;
    cursor: pointer;
    margin-bottom: 1.2rem;
    padding: 0.5rem 0;
    transition: transform 0.3s cubic-bezier(0.16, 1, 0.3, 1);
}
.back-btn:hover { transform: translateX(-6px); }

/* ---------- ROUTE DETAIL HEADER ---------- */
.route-detail-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 1rem;
    background: var(--card-bg);
    border-radius: 20px;
    padding: 1.8rem;
    margin-bottom: 1.5rem;
    box-shadow: 0 8px 24px rgba(0, 0, 0, 0.06);
    animation: fadeInUp 0.5s cubic-bezier(0.16, 1, 0.3, 1);
}

.route-detail-header h2 {
    font-size: 1.5rem;
    font-weight: 800;
    margin-top: 0.6rem;
}

.live-btn { animation: livePulseBtn 2s ease-in-out infinite; }
@keyframes livePulseBtn {
    0%, 100% { box-shadow: 0 8px 20px rgba(250,204,21,0.3); }
    50% { box-shadow: 0 8px 28px rgba(250,204,21,0.55); }
}

/* ---------- STOP TIMELINE (VERTICAL, CONNECTED LINE) ---------- */
.stop-timeline {
    background: var(--card-bg);
    border-radius: 20px;
    padding: 2rem;
    box-shadow: 0 8px 24px rgba(0, 0, 0, 0.06);
    position: relative;
}

.stop-item {
    display: flex;
    gap: 1.2rem;
    position: relative;
    padding-bottom: 2rem;
    opacity: 0;
    transform: translateX(-12px);
    animation: stopSlideIn 0.5s cubic-bezier(0.16, 1, 0.3, 1) forwards;
}
/* Staggered entrance for each stop (up to 12 stops covered) */
.stop-item:nth-child(1) { animation-delay: 0.05s; }
.stop-item:nth-child(2) { animation-delay: 0.12s; }
.stop-item:nth-child(3) { animation-delay: 0.19s; }
.stop-item:nth-child(4) { animation-delay: 0.26s; }
.stop-item:nth-child(5) { animation-delay: 0.33s; }
.stop-item:nth-child(6) { animation-delay: 0.40s; }
.stop-item:nth-child(7) { animation-delay: 0.47s; }
.stop-item:nth-child(8) { animation-delay: 0.54s; }
.stop-item:nth-child(9) { animation-delay: 0.61s; }
.stop-item:nth-child(10) { animation-delay: 0.68s; }

@keyframes stopSlideIn {
    from { opacity: 0; transform: translateX(-12px); }
    to { opacity: 1; transform: translateX(0); }
}

.stop-item:last-child { padding-bottom: 0; }

.stop-item::before {
    content: '';
    position: absolute;
    left: 11px;
    top: 26px;
    width: 2px;
    height: 100%;
    background: #cbd5e1;
    transition: background 0.4s ease;
}
.stop-item:last-child::before { display: none; }

.stop-dot {
    width: 24px;
    height: 24px;
    border-radius: 50%;
    background: #cbd5e1;
    border: 3px solid var(--card-bg);
    box-shadow: 0 0 0 2px #cbd5e1;
    flex-shrink: 0;
    z-index: 1;
    margin-top: 2px;
    transition: background 0.4s ease, box-shadow 0.4s ease, transform 0.3s cubic-bezier(0.34, 1.56, 0.64, 1);
}

.stop-item.completed .stop-dot { background: #22c55e; box-shadow: 0 0 0 2px #22c55e; }
.stop-item.completed::before { background: #22c55e; }

.stop-item.current .stop-dot {
    background: var(--accent);
    box-shadow: 0 0 0 4px rgba(250, 204, 21, 0.35);
    animation: pulseDot 1.5s ease-in-out infinite;
    transform: scale(1.15);
}

@keyframes pulseDot {
    0%, 100% { box-shadow: 0 0 0 4px rgba(250, 204, 21, 0.35); }
    50% { box-shadow: 0 0 0 9px rgba(250, 204, 21, 0.12); }
}

.stop-info h4 { font-size: 1rem; margin-bottom: 0.2rem; transition: color 0.3s ease; }
.stop-info p { font-size: 0.82rem; color: var(--text-muted); }
.stop-item.current .stop-info h4 { color: var(--primary); }
.stop-item:hover .stop-info h4 { color: var(--primary); }

/* ---------- LIVE TRACKING VIEW (METRO STYLE) ---------- */
.live-panel {
    background: linear-gradient(135deg, #0f172a, #1e293b);
    border-radius: 24px;
    padding: 2.2rem;
    color: white;
    box-shadow: 0 20px 40px rgba(0, 0, 0, 0.25);
    animation: fadeInUp 0.5s cubic-bezier(0.16, 1, 0.3, 1);
}

.live-panel-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: 2rem;
}

.live-indicator {
    background: rgba(239, 68, 68, 0.2);
    color: #f87171;
    padding: 0.4rem 1rem;
    border-radius: 50px;
    font-weight: 700;
    font-size: 0.85rem;
    animation: blinkLive 1.5s ease-in-out infinite;
}

@keyframes blinkLive {
    0%, 100% { opacity: 1; transform: scale(1); }
    50% { opacity: 0.5; transform: scale(0.96); }
}

.metro-track {
    display: flex;
    align-items: center;
    overflow-x: auto;
    padding: 2rem 0.5rem;
    margin-bottom: 2rem;
}

.metro-stop {
    display: flex;
    flex-direction: column;
    align-items: center;
    min-width: 90px;
    position: relative;
    flex-shrink: 0;
    animation: metroFadeIn 0.5s cubic-bezier(0.16, 1, 0.3, 1) forwards;
    opacity: 0;
}
.metro-stop:nth-child(1) { animation-delay: 0.03s; }
.metro-stop:nth-child(3) { animation-delay: 0.10s; }
.metro-stop:nth-child(5) { animation-delay: 0.17s; }
.metro-stop:nth-child(7) { animation-delay: 0.24s; }
.metro-stop:nth-child(9) { animation-delay: 0.31s; }
.metro-stop:nth-child(11) { animation-delay: 0.38s; }
.metro-stop:nth-child(13) { animation-delay: 0.45s; }
.metro-stop:nth-child(15) { animation-delay: 0.52s; }

@keyframes metroFadeIn {
    from { opacity: 0; transform: translateY(10px); }
    to { opacity: 1; transform: translateY(0); }
}

.metro-line {
    flex: 1;
    height: 4px;
    background: #334155;
    min-width: 40px;
    position: relative;
    transition: background 0.6s cubic-bezier(0.16, 1, 0.3, 1);
}
.metro-line.completed { background: #22c55e; }

.metro-dot {
    width: 18px;
    height: 18px;
    border-radius: 50%;
    background: #334155;
    margin-bottom: 0.6rem;
    z-index: 2;
    transition: background 0.4s ease, transform 0.4s cubic-bezier(0.34, 1.56, 0.64, 1), box-shadow 0.4s ease;
}

.metro-stop.completed .metro-dot { background: #22c55e; }

.metro-stop.current .metro-dot {
    background: var(--accent);
    width: 26px;
    height: 26px;
    box-shadow: 0 0 0 6px rgba(250, 204, 21, 0.25);
    position: relative;
    animation: currentDotGlow 1.8s ease-in-out infinite;
}
@keyframes currentDotGlow {
    0%, 100% { box-shadow: 0 0 0 6px rgba(250, 204, 21, 0.25); }
    50% { box-shadow: 0 0 0 11px rgba(250, 204, 21, 0.1); }
}

.metro-stop.current .metro-dot::after {
    content: '🚌';
    position: absolute;
    top: -34px;
    left: 50%;
    transform: translateX(-50%);
    font-size: 1.4rem;
    animation: bounceBus 1s ease-in-out infinite;
}

@keyframes bounceBus {
    0%, 100% { transform: translateX(-50%) translateY(0) rotate(0deg); }
    50% { transform: translateX(-50%) translateY(-6px) rotate(-3deg); }
}

.metro-stop-name {
    font-size: 0.75rem;
    text-align: center;
    color: #cbd5e1;
    max-width: 90px;
    transition: color 0.3s ease, font-weight 0.3s ease;
}
.metro-stop.current .metro-stop-name { color: var(--accent); font-weight: 700; }
.metro-stop.completed .metro-stop-name { color: #4ade80; }

.next-stop-label {
    position: absolute;
    top: -58px;
    left: 50%;
    transform: translateX(-50%);
    background: var(--accent);
    color: #0f172a;
    font-size: 0.65rem;
    font-weight: 800;
    padding: 0.2rem 0.6rem;
    border-radius: 50px;
    white-space: nowrap;
    animation: labelFloat 1.8s ease-in-out infinite;
}
@keyframes labelFloat {
    0%, 100% { transform: translateX(-50%) translateY(0); }
    50% { transform: translateX(-50%) translateY(-3px); }
}

.live-info-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
    gap: 1rem;
}

.live-info-card {
    background: rgba(255, 255, 255, 0.06);
    border: 1px solid rgba(255, 255, 255, 0.1);
    border-radius: 14px;
    padding: 1.1rem;
    display: flex;
    flex-direction: column;
    gap: 0.4rem;
    transition: transform 0.3s cubic-bezier(0.16, 1, 0.3, 1), background 0.3s ease;
}
.live-info-card:hover {
    transform: translateY(-4px);
    background: rgba(255, 255, 255, 0.1);
}

.live-info-card.highlight-card {
    background: rgba(250, 204, 21, 0.12);
    border-color: rgba(250, 204, 21, 0.4);
}

.live-info-label { font-size: 0.75rem; color: #94a3b8; text-transform: uppercase; letter-spacing: 0.5px; }
.live-info-value {
    font-size: 1.15rem;
    font-weight: 700;
    transition: color 0.3s ease;
}

/* ---------- RESPONSIVE ---------- */
@media (max-width: 700px) {
    .route-detail-header { flex-direction: column; align-items: flex-start; }
    .live-btn { width: 100%; }
    .metro-track { padding: 2.5rem 0.5rem 1.5rem; }
}

@media (max-width: 600px) {
    .route-box-grid { grid-template-columns: 1fr; }
}
```

## `static/css/scan.css`

```css
/* ==========================================================
   QR SCANNER PAGE — STANDALONE STYLES
   (Designed for phone screens, since conductors use this on mobile)
   ========================================================== */

* { margin: 0; padding: 0; box-sizing: border-box; }

body {
    font-family: 'Poppins', sans-serif;
    background: linear-gradient(135deg, #0f172a, #1e293b);
    min-height: 100vh;
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 1.5rem;
}

.scan-wrapper {
    width: 100%;
    max-width: 420px;
    text-align: center;
}

.scan-header {
    margin-bottom: 1.5rem;
    color: white;
}

.scan-logo {
    font-size: 2.5rem;
    margin-bottom: 0.5rem;
}

.scan-header h1 {
    font-size: 1.5rem;
    font-weight: 800;
    margin-bottom: 0.3rem;
}

.scan-header p {
    color: #94a3b8;
    font-size: 0.9rem;
}

/* ---------- Camera card ---------- */
.scan-camera-card {
    background: #000;
    border-radius: 20px;
    overflow: hidden;
    position: relative;
    box-shadow: 0 20px 50px rgba(0, 0, 0, 0.4);
    aspect-ratio: 1 / 1;
    margin-bottom: 1.2rem;
}

#reader {
    width: 100% !important;
    height: 100% !important;
}

/* Decorative corner frame overlay (purely visual, sits above the camera feed) */
.scan-corner-frame {
    position: absolute;
    inset: 15%;
    border: 3px solid rgba(250, 204, 21, 0.6);
    border-radius: 16px;
    pointer-events: none;
    animation: framePulse 2s ease-in-out infinite;
}

@keyframes framePulse {
    0%, 100% { opacity: 0.5; }
    50% { opacity: 1; }
}

/* ---------- Status bar ---------- */
.scan-status {
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 0.6rem;
    background: rgba(255, 255, 255, 0.08);
    border: 1px solid rgba(255, 255, 255, 0.15);
    border-radius: 50px;
    padding: 0.7rem 1.2rem;
    color: #e2e8f0;
    font-size: 0.9rem;
    margin-bottom: 1.2rem;
    transition: background 0.3s ease, border-color 0.3s ease;
}

.scan-status.scan-success {
    background: rgba(34, 197, 94, 0.15);
    border-color: rgba(34, 197, 94, 0.4);
    color: #86efac;
}

.scan-status-dot {
    width: 10px;
    height: 10px;
    border-radius: 50%;
    background: #facc15;
    animation: dotBlink 1.2s ease-in-out infinite;
}

.scan-success .scan-status-dot {
    background: #22c55e;
    animation: none;
}

@keyframes dotBlink {
    0%, 100% { opacity: 1; }
    50% { opacity: 0.3; }
}

.scan-restart-btn {
    width: 100%;
    padding: 0.9rem;
    border-radius: 14px;
    border: none;
    background: linear-gradient(135deg, #facc15, #fbbf24);
    color: #0f172a;
    font-weight: 700;
    font-size: 0.95rem;
    cursor: pointer;
    margin-bottom: 1.5rem;
    transition: transform 0.3s ease;
}
.scan-restart-btn:hover { transform: translateY(-2px); }

/* ---------- Manual entry fallback ---------- */
.scan-divider {
    color: #64748b;
    font-size: 0.8rem;
    margin-bottom: 1rem;
    position: relative;
}

.scan-manual-form {
    display: flex;
    gap: 0.6rem;
}

.scan-manual-form input {
    flex: 1;
    padding: 0.8rem 1rem;
    border-radius: 12px;
    border: 1px solid rgba(255, 255, 255, 0.15);
    background: rgba(255, 255, 255, 0.06);
    color: white;
    font-family: inherit;
    font-size: 0.9rem;
}
.scan-manual-form input::placeholder { color: #64748b; }
.scan-manual-form input:focus {
    outline: none;
    border-color: #facc15;
}

.scan-manual-form button {
    padding: 0.8rem 1.2rem;
    border-radius: 12px;
    border: none;
    background: rgba(37, 99, 235, 0.2);
    color: #93c5fd;
    font-weight: 600;
    font-size: 0.85rem;
    cursor: pointer;
    white-space: nowrap;
    transition: background 0.3s ease;
}
.scan-manual-form button:hover { background: rgba(37, 99, 235, 0.35); }

/* ---------- Responsive ---------- */
@media (max-width: 400px) {
    .scan-manual-form { flex-direction: column; }
}
```

## `static/css/style.css`

```css

/* ==========================================================
   FINAL MOBILE POLISH — small phones (≤480px) + touch targets
   ========================================================== */

@media (max-width: 480px) {
    .nav-container { padding: 0 1rem; }
    .logo-text { font-size: 1rem; }
    .hero { padding: 6rem 1.2rem 3rem; }
    .glass-card { padding: 1.5rem; }
    .hero-title { font-size: 1.5rem; }
    .hero-subtitle { font-size: 0.95rem; }
    .hero-buttons { flex-direction: column; }
    .hero-buttons .btn { width: 100%; text-align: center; }
    .bus-emoji { font-size: 5rem; }

    .stats-container { gap: 1rem; }
    .stat-card { padding: 1.5rem 0.8rem; }
    .stat-number { font-size: 1.8rem; }

    .about-container { text-align: center; }
    .about-circle { width: 180px; height: 180px; font-size: 4rem; margin: 0 auto; }
    .about-list { text-align: left; display: inline-block; }

    .contact-grid { gap: 1rem; }

    .auth-card { padding: 2rem 1.4rem; }
    .auth-logo h2 { font-size: 1.3rem; }
    .form-grid { gap: 0.9rem; }
    .form-options { flex-direction: column; align-items: flex-start; gap: 0.6rem; }
}

/* Ensure every tappable element meets the 44px minimum touch-target size
   recommended by Apple/Google accessibility guidelines, on touch devices only */
@media (hover: none) and (pointer: coarse) {
    .btn,
    .nav-links li a,
    .theme-toggle,
    .toggle-password,
    .hamburger {
        min-height: 44px;
    }
    .btn {
        display: inline-flex;
        align-items: center;
        justify-content: center;
    }
    input[type="text"],
    input[type="email"],
    input[type="password"],
    input[type="tel"],
    select {
        min-height: 44px;
    }
}

/* ==========================================================
   SMART BUS PASS — GLOBAL STYLES
   ========================================================== */

* {
    margin: 0;
    padding: 0;
    box-sizing: border-box;
}

:root {
    --primary: #2563eb;
    --primary-dark: #1d4ed8;
    --accent: #facc15;
    --text-dark: #0f172a;
    --text-light: #f8fafc;
    --bg-light: #f8fafc;
    --bg-dark: #0f172a;
    --glass-bg: rgba(255, 255, 255, 0.12);
    --glass-border: rgba(255, 255, 255, 0.25);
    --transition: all 0.3s ease;
}

/* Dark mode variables (toggled via JS on <body>) */
body.dark-mode {
    --bg-light: #0f172a;
    --text-dark: #f8fafc;
}

body {
    font-family: 'Poppins', sans-serif;
    background: var(--bg-light);
    color: var(--text-dark);
    overflow-x: hidden;
    transition: var(--transition);
}

.highlight {
    color: var(--accent);
}

a {
    text-decoration: none;
    color: inherit;
}

ul {
    list-style: none;
}

/* ==========================================================
   BUTTONS
   ========================================================== */

.btn {
    display: inline-block;
    padding: 0.7rem 1.6rem;
    border-radius: 50px;
    font-weight: 600;
    cursor: pointer;
    border: none;
    transition: var(--transition);
}

.btn-outline {
    border: 2px solid var(--text-light);
    color: var(--text-light);
    background: transparent;
}

.btn-outline:hover {
    background: var(--text-light);
    color: var(--primary);
}

.btn-filled {
    background: var(--accent);
    color: var(--text-dark);
}

.btn-filled:hover {
    transform: translateY(-3px);
    box-shadow: 0 8px 20px rgba(250, 204, 21, 0.4);
}

.btn-primary-anim {
    background: linear-gradient(135deg, var(--accent), #fbbf24);
    color: var(--text-dark);
    position: relative;
    overflow: hidden;
}

.btn-primary-anim:hover {
    transform: translateY(-4px) scale(1.03);
    box-shadow: 0 10px 25px rgba(250, 204, 21, 0.5);
}

.btn-secondary-anim {
    border: 2px solid rgba(255, 255, 255, 0.6);
    color: var(--text-light);
    background: rgba(255, 255, 255, 0.05);
}

.btn-secondary-anim:hover {
    background: rgba(255, 255, 255, 0.2);
    transform: translateY(-4px);
}

.full-width {
    width: 100%;
    text-align: center;
    margin-top: 0.5rem;
}

/* ==========================================================
   NAVIGATION BAR
   ========================================================== */

.navbar {
    position: fixed;
    top: 0;
    left: 0;
    width: 100%;
    z-index: 1000;
    padding: 1rem 0;
    background: rgba(15, 23, 42, 0.35);
    backdrop-filter: blur(12px);
    transition: var(--transition);
}

.navbar.scrolled {
    background: rgba(15, 23, 42, 0.85);
    padding: 0.6rem 0;
}

.nav-container {
    max-width: 1200px;
    margin: 0 auto;
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 0 2rem;
}

.logo-area {
    display: flex;
    align-items: center;
    gap: 0.6rem;
}

.logo-circle {
    width: 42px;
    height: 42px;
    background: var(--accent);
    border-radius: 50%;
    display: flex;
    align-items: center;
    justify-content: center;
    font-size: 1.3rem;
}

.logo-text {
    font-size: 1.3rem;
    font-weight: 700;
    color: var(--text-light);
}

.nav-links {
    display: flex;
    gap: 2rem;
}

.nav-links li a {
    color: var(--text-light);
    font-weight: 500;
    position: relative;
    padding-bottom: 4px;
}

.nav-links li a::after {
    content: '';
    position: absolute;
    left: 0;
    bottom: 0;
    width: 0;
    height: 2px;
    background: var(--accent);
    transition: width 0.3s ease;
}

.nav-links li a:hover::after {
    width: 100%;
}

.nav-buttons {
    display: flex;
    align-items: center;
    gap: 1rem;
}

.theme-toggle {
    background: transparent;
    border: 2px solid var(--text-light);
    color: var(--text-light);
    width: 38px;
    height: 38px;
    border-radius: 50%;
    cursor: pointer;
    font-size: 1rem;
    transition: var(--transition);
}

.theme-toggle:hover {
    background: var(--text-light);
    color: var(--primary);
}

.hamburger {
    display: none;
    flex-direction: column;
    gap: 5px;
    cursor: pointer;
}

.hamburger span {
    width: 25px;
    height: 3px;
    background: var(--text-light);
    border-radius: 2px;
}

/* ==========================================================
   HERO SECTION
   ========================================================== */

.hero {
    position: relative;
    min-height: 100vh;
    display: flex;
    align-items: center;
    justify-content: center;
    background:
        linear-gradient(rgba(15, 23, 42, 0.75), rgba(15, 23, 42, 0.75)),
        url('https://images.unsplash.com/photo-1544620347-c4fd4a3d5957?auto=format&fit=crop&w=1600&q=80') center/cover no-repeat;
    padding: 8rem 2rem 4rem;
}

.hero-overlay {
    position: absolute;
    inset: 0;
    background: radial-gradient(circle at top right, rgba(37, 99, 235, 0.35), transparent 60%);
}

.hero-content {
    position: relative;
    max-width: 1200px;
    width: 100%;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 3rem;
    flex-wrap: wrap;
}

.glass-card {
    background: var(--glass-bg);
    border: 1px solid var(--glass-border);
    backdrop-filter: blur(16px);
    border-radius: 24px;
    padding: 3rem;
    max-width: 600px;
    box-shadow: 0 8px 32px rgba(0, 0, 0, 0.25);
}

.hero-title {
    font-size: 2.6rem;
    font-weight: 800;
    color: var(--text-light);
    line-height: 1.3;
    margin-bottom: 1rem;
}

.hero-subtitle {
    color: #cbd5e1;
    font-size: 1.05rem;
    margin-bottom: 2rem;
}

.hero-buttons {
    display: flex;
    gap: 1rem;
    flex-wrap: wrap;
}

.bus-illustration {
    position: relative;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
}

.bus-emoji {
    font-size: 10rem;
    filter: drop-shadow(0 20px 30px rgba(0, 0, 0, 0.4));
}

.qr-badge {
    background: var(--accent);
    color: var(--text-dark);
    padding: 0.5rem 1.2rem;
    border-radius: 50px;
    font-weight: 600;
    margin-top: -1rem;
    box-shadow: 0 6px 16px rgba(250, 204, 21, 0.4);
}

.scroll-indicator {
    position: absolute;
    bottom: 2rem;
    left: 50%;
    transform: translateX(-50%);
    width: 26px;
    height: 42px;
    border: 2px solid var(--text-light);
    border-radius: 20px;
}

.scroll-indicator span {
    display: block;
    width: 5px;
    height: 8px;
    background: var(--accent);
    border-radius: 3px;
    margin: 6px auto;
    animation: scrollDown 1.6s infinite;
}

@keyframes scrollDown {
    0% { transform: translateY(0); opacity: 1; }
    100% { transform: translateY(16px); opacity: 0; }
}

/* ==========================================================
   ANIMATIONS
   ========================================================== */

.fade-in {
    animation: fadeIn 1s ease forwards;
}

.fade-in-delay {
    animation: fadeIn 1.2s ease 0.3s backwards;
}

@keyframes fadeIn {
    from { opacity: 0; transform: translateY(20px); }
    to { opacity: 1; transform: translateY(0); }
}

.slide-down {
    animation: slideDown 0.9s ease forwards;
}

@keyframes slideDown {
    from { opacity: 0; transform: translateY(-40px); }
    to { opacity: 1; transform: translateY(0); }
}

.floating {
    animation: floatUpDown 4s ease-in-out infinite;
}

@keyframes floatUpDown {
    0%, 100% { transform: translateY(0); }
    50% { transform: translateY(-20px); }
}

.reveal {
    opacity: 0;
    transform: translateY(30px);
    transition: all 0.8s ease;
}

.reveal.active {
    opacity: 1;
    transform: translateY(0);
}

/* ==========================================================
   STATISTICS SECTION
   ========================================================== */

.stats {
    padding: 5rem 2rem;
    background: linear-gradient(135deg, var(--primary), var(--primary-dark));
}

.stats-container {
    max-width: 1100px;
    margin: 0 auto;
    display: grid;
    grid-template-columns: repeat(4, 1fr);
    gap: 2rem;
}

.stat-card {
    background: rgba(255, 255, 255, 0.1);
    border: 1px solid rgba(255, 255, 255, 0.2);
    border-radius: 18px;
    padding: 2rem 1rem;
    text-align: center;
    color: var(--text-light);
    backdrop-filter: blur(10px);
        transition: var(--transition);
}

.stat-card:hover {
    transform: translateY(-10px);
    background: rgba(255, 255, 255, 0.18);
}

.stat-icon {
    font-size: 2.2rem;
    margin-bottom: 0.5rem;
}

.stat-number {
    font-size: 2.4rem;
    font-weight: 800;
    color: var(--accent);
}

.stat-label {
    margin-top: 0.4rem;
    font-weight: 500;
    color: #e2e8f0;
}

/* ==========================================================
   ABOUT SECTION
   ========================================================== */

.about {
    padding: 6rem 2rem;
    background: var(--bg-light);
}

.about-container {
    max-width: 1100px;
    margin: 0 auto;
    display: flex;
    align-items: center;
    gap: 3rem;
    flex-wrap: wrap;
}

.about-text {
    flex: 1;
    min-width: 280px;
}

.section-title {
    font-size: 2.2rem;
    font-weight: 800;
    margin-bottom: 1.2rem;
}

.about-text p {
    color: #475569;
    line-height: 1.7;
    margin-bottom: 1.2rem;
}

.about-list li {
    padding: 0.4rem 0;
    font-weight: 500;
}

.about-visual {
    flex: 1;
    display: flex;
    justify-content: center;
    min-width: 250px;
}

.about-circle {
    width: 260px;
    height: 260px;
    border-radius: 50%;
    background: linear-gradient(135deg, var(--primary), var(--accent));
    display: flex;
    align-items: center;
    justify-content: center;
    font-size: 6rem;
    box-shadow: 0 20px 40px rgba(37, 99, 235, 0.3);
}

/* ==========================================================
   CONTACT SECTION
   ========================================================== */

.contact {
    padding: 6rem 2rem;
    background: #eef2ff;
    text-align: center;
}

.contact-grid {
    max-width: 900px;
    margin: 3rem auto 0;
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 2rem;
}

.contact-card {
    background: white;
    border-radius: 16px;
    padding: 2rem 1rem;
    box-shadow: 0 8px 20px rgba(0, 0, 0, 0.06);
    transition: var(--transition);
}

.contact-card:hover {
    transform: translateY(-8px);
    box-shadow: 0 15px 30px rgba(37, 99, 235, 0.15);
}

.contact-icon {
    font-size: 2rem;
    margin-bottom: 0.8rem;
}

/* ==========================================================
   FOOTER
   ========================================================== */

.footer {
    position: relative;
    background: var(--bg-dark);
    color: var(--text-light);
    padding-top: 4rem;
}

.wave-container {
    position: absolute;
    top: -60px;
    left: 0;
    width: 100%;
    overflow: hidden;
    line-height: 0;
}

.wave-svg {
    width: 100%;
    height: 60px;
}

.wave-svg path {
    fill: var(--bg-dark);
}

.footer-content {
    text-align: center;
    padding: 1.5rem 1rem 2rem;
    font-size: 0.9rem;
    color: #94a3b8;
}

/* ==========================================================
   FLOATING PARTICLES
   ========================================================== */

.particles {
    position: fixed;
    inset: 0;
    pointer-events: none;
    z-index: 0;
}

.particle {
    position: absolute;
    background: rgba(250, 204, 21, 0.5);
    border-radius: 50%;
    animation: floatParticle linear infinite;
}

@keyframes floatParticle {
    0% { transform: translateY(0) translateX(0); opacity: 0; }
    10% { opacity: 1; }
    100% { transform: translateY(-100vh) translateX(20px); opacity: 0; }
}

/* ==========================================================
   AUTH PAGES (LOGIN / REGISTER)
   ========================================================== */

.auth-body {
    min-height: 100vh;
    display: flex;
    align-items: center;
    justify-content: center;
    background:
        linear-gradient(rgba(15, 23, 42, 0.8), rgba(15, 23, 42, 0.8)),
        url('https://images.unsplash.com/photo-1509228468518-180dd4864904?auto=format&fit=crop&w=1600&q=80') center/cover no-repeat;
    padding: 2rem;
}

.auth-wrapper {
    width: 100%;
    display: flex;
    justify-content: center;
}

.auth-card {
    width: 100%;
    max-width: 440px;
}

.register-card {
    max-width: 640px;
}

.auth-logo {
    text-align: center;
    margin-bottom: 2rem;
}

.auth-logo h2 {
    color: var(--text-light);
    margin-top: 0.8rem;
    font-size: 1.6rem;
}

.auth-logo p {
    color: #cbd5e1;
    font-size: 0.9rem;
    margin-top: 0.3rem;
}

.auth-form {
    display: flex;
    flex-direction: column;
    gap: 1.2rem;
}

.form-grid {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 1.2rem;
}

.input-group {
    display: flex;
    flex-direction: column;
    gap: 0.4rem;
}

.input-group label {
    color: var(--text-light);
    font-size: 0.9rem;
    font-weight: 500;
}

.input-group input,
.input-group select {
    padding: 0.8rem 1rem;
    border-radius: 10px;
    border: 1px solid var(--glass-border);
    background: rgba(255, 255, 255, 0.08);
    color: var(--text-light);
    font-family: inherit;
    font-size: 0.95rem;
    outline: none;
    transition: var(--transition);
}

.input-group input:focus,
.input-group select:focus {
    border-color: var(--accent);
    background: rgba(255, 255, 255, 0.15);
}

.input-group select option {
    color: var(--text-dark);
}

.input-group input::placeholder {
    color: #94a3b8;
}

.password-wrapper {
    position: relative;
    display: flex;
    align-items: center;
}

.password-wrapper input {
    width: 100%;
    padding-right: 2.5rem;
}

.toggle-password {
    position: absolute;
    right: 1rem;
    cursor: pointer;
    font-size: 1rem;
}

.form-options {
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 0.85rem;
}

.checkbox-label {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    color: var(--text-light);
    cursor: pointer;
}

.forgot-link {
    color: var(--accent);
    font-weight: 500;
}

.auth-switch {
    text-align: center;
    color: #cbd5e1;
    font-size: 0.9rem;
    margin-top: 0.5rem;
}

.auth-switch a {
    color: var(--accent);
    font-weight: 600;
}

.photo-upload input {
    color: var(--text-light);
}

/* ==========================================================
   RESPONSIVE DESIGN
   ========================================================== */

@media (max-width: 900px) {
    .nav-links, .nav-buttons .btn { display: none; }
    .hamburger { display: flex; }

    .hero-content { flex-direction: column; text-align: center; }
    .glass-card { padding: 2rem; }
    .bus-emoji { font-size: 7rem; }

    .stats-container { grid-template-columns: repeat(2, 1fr); }
    .contact-grid { grid-template-columns: 1fr; }
    .form-grid { grid-template-columns: 1fr; }
}

@media (max-width: 480px) {
    .hero-title { font-size: 1.8rem; }
    .stats-container { grid-template-columns: 1fr; }
}
/* ==========================================================
   ADMIN BUTTON
   ========================================================== */

.btn-admin {
    background: transparent;
    border: 2px solid var(--accent);
    color: var(--accent);
    transition: var(--transition);
}

.btn-admin:hover {
    background: var(--accent);
    color: var(--text-dark);
}
/* Error message on login page - ADDED */
.error-msg {
    background: rgba(239, 68, 68, 0.15);
    border: 1px solid rgba(239, 68, 68, 0.4);
    color: #fca5a5;
    padding: 0.8rem 1rem;
    border-radius: 10px;
    font-size: 0.9rem;
    margin-bottom: 1.2rem;
    text-align: center;
}
/* Success message on login page - ADDED */
.success-msg {
    background: rgba(34, 197, 94, 0.15);
    border: 1px solid rgba(34, 197, 94, 0.4);
    color: #86efac;
    padding: 0.8rem 1rem;
    border-radius: 10px;
    font-size: 0.9rem;
    margin-bottom: 1.2rem;
    text-align: center;
}
```

## `static/css/verify.css`

```css
/* ==========================================================
   QR VERIFICATION PAGE — STANDALONE STYLES
   (Designed to look clean on a phone screen after scanning)
   ========================================================== */

* { margin: 0; padding: 0; box-sizing: border-box; }

body {
    font-family: 'Poppins', sans-serif;
    background: linear-gradient(135deg, #0f172a, #1e293b);
    min-height: 100vh;
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 1.5rem;
}

.verify-wrapper {
    width: 100%;
    max-width: 380px;
}

.verify-card {
    background: white;
    border-radius: 24px;
    padding: 0 2rem 2rem;
    text-align: center;
    box-shadow: 0 20px 50px rgba(0, 0, 0, 0.3);
    animation: fadeInUp 0.5s ease;
    overflow: hidden;
}

@keyframes fadeInUp {
    from { opacity: 0; transform: translateY(20px); }
    to { opacity: 1; transform: translateY(0); }
}

.status-banner {
    padding: 1.2rem 1rem;
    font-weight: 800;
    font-size: 1.2rem;
    color: white;
    margin: 0 -2rem 1.5rem;
}

.valid-banner { background: linear-gradient(135deg, #22c55e, #16a34a); }
.pending-banner { background: linear-gradient(135deg, #facc15, #f59e0b); color: #78350f; }
.invalid-banner { background: linear-gradient(135deg, #ef4444, #dc2626); }

.verify-photo {
    width: 100px;
    height: 100px;
    border-radius: 50%;
    background: #f1f5f9;
    display: flex;
    align-items: center;
    justify-content: center;
    margin: 0 auto 1.2rem;
    font-size: 2.5rem;
    overflow: hidden;
    border: 4px solid #e2e8f0;
}

.verify-photo img {
    width: 100%;
    height: 100%;
    object-fit: cover;
}

.verify-card h2 {
    font-size: 1.4rem;
    font-weight: 800;
    color: #0f172a;
    margin-bottom: 0.2rem;
}

.reg-no {
    color: #64748b;
    font-size: 0.9rem;
    margin-bottom: 1.5rem;
}

.verify-details {
    background: #f8fafc;
    border-radius: 16px;
    padding: 1.2rem;
    text-align: left;
}

.detail-row {
    display: flex;
    justify-content: space-between;
    padding: 0.6rem 0;
    border-bottom: 1px solid #e2e8f0;
    font-size: 0.85rem;
}
.detail-row:last-child { border-bottom: none; }

.detail-label { color: #64748b; font-weight: 500; }
.detail-value { color: #0f172a; font-weight: 700; text-align: right; }

.verify-footer-note {
    margin-top: 1.5rem;
    font-size: 0.75rem;
    color: #94a3b8;
}
```

## `static/css/modern-overrides.css`

```css
/* SmartBus responsive polish layer */
:root { --sb-ink:#10233f; --sb-muted:#64748b; --sb-primary:#2563eb; --sb-purple:#7c3aed; }
body.dashboard-page { background: radial-gradient(circle at 90% 0%, #e0e7ff 0, transparent 34%), #f5f8ff; color:var(--sb-ink); }
.sidebar { background:linear-gradient(180deg,#102a56,#172554 62%,#312e81); box-shadow:8px 0 30px #17255418; }
.sidebar-logo { letter-spacing:-.03em; }
.main-wrapper { min-height:100vh; }
.topbar { backdrop-filter:blur(16px); background:#ffffffd9; border-bottom:1px solid #dbe5f3; }
.welcome-hero { position:relative; overflow:hidden; display:flex; justify-content:space-between; align-items:center; background:linear-gradient(120deg,#1d4ed8,#4f46e5 55%,#7c3aed); color:#fff; border-radius:24px; padding:clamp(1.5rem,4vw,3rem); box-shadow:0 20px 50px #3730a333; }
.welcome-hero:after { content:""; position:absolute; width:260px; height:260px; border:30px solid #ffffff1a; border-radius:50%; right:-80px; top:-110px; }
.welcome-name { font-size:clamp(1.7rem,4vw,2.8rem); font-weight:800; letter-spacing:-.04em; }
.stat-card, .panel-card { background:#ffffffeb; border:1px solid #e2e8f0; border-radius:18px; box-shadow:0 12px 30px #1e3a8a0d; transition:transform .2s ease, box-shadow .2s ease; }
.stat-card:hover, .panel-card:hover { transform:translateY(-2px); box-shadow:0 18px 38px #1e3a8a18; }
.stat-card { padding:1.15rem; height:100%; }
.stat-card h3 { font-weight:800; margin:.35rem 0; }
.stat-card p { color:var(--sb-muted); margin:0; }
.panel-card { padding:clamp(1rem,2.5vw,1.5rem); }
.qr-preview { max-width:150px; border-radius:14px; padding:.5rem; background:#fff; box-shadow:0 8px 24px #1725541a; }
.notice-item { border-left:3px solid #60a5fa; padding:.7rem .9rem; margin-top:.8rem; background:#f8fbff; border-radius:0 12px 12px 0; }
.notice-item p { margin:.2rem 0; color:var(--sb-muted); }
.map-notice { display:flex; gap:.7rem; align-items:flex-start; background:#eff6ff; border:1px solid #bfdbfe; color:#1e40af; border-radius:12px; padding:.85rem 1rem; }
.map-notice span { color:#475569; }
.route-box-card { padding:1.2rem; border:1px solid #dbeafe; border-radius:16px; background:linear-gradient(145deg,#fff,#f8fbff); transition:transform .2s ease,border-color .2s ease; }
.route-box-card:hover { transform:translateY(-4px); border-color:#60a5fa; }
.table { --bs-table-bg:transparent; }
.table thead th { color:#475569; font-size:.76rem; text-transform:uppercase; letter-spacing:.06em; white-space:nowrap; }
.btn { border-radius:10px; font-weight:600; }
@media (max-width:991.98px) { .sidebar { transform:translateX(-105%); transition:transform .25s ease; z-index:1040; } .sidebar.show { transform:translateX(0); } .main-wrapper { margin-left:0 !important; } .topbar { position:sticky; top:0; z-index:10; } }
@media (max-width:575.98px) { .welcome-hero { align-items:flex-start; } .welcome-hero .display-1 { font-size:3rem; opacity:.75; } .topbar { gap:.6rem; } .topbar .page-title { font-size:1.05rem; } .topbar > span { display:none; } .panel-card { border-radius:14px; } .map-notice { flex-direction:column; gap:.2rem; } }
@media (prefers-reduced-motion:reduce) { *,*::before,*::after { animation-duration:.01ms!important; transition-duration:.01ms!important; scroll-behavior:auto!important; } }
```

## `static/js/admin.js`

```javascript
/* ==========================================================
   ADMIN DASHBOARD — JAVASCRIPT (tabs + approve/reject demo)
   ========================================================== */

document.addEventListener('DOMContentLoaded', () => {

    // ---------- 1. SIDEBAR TAB SWITCHING ----------
    const navItems = document.querySelectorAll('.nav-item[data-tab]');
    const tabs = document.querySelectorAll('.admin-tab');

    navItems.forEach(item => {
        item.addEventListener('click', (e) => {
            e.preventDefault();
            const targetTab = item.getAttribute('data-tab');

            // Update active nav item
            navItems.forEach(i => i.classList.remove('active'));
            item.classList.add('active');

            // Show matching tab, hide others
            tabs.forEach(tab => {
                tab.classList.remove('active');
                if (tab.id === 'tab-' + targetTab) {
                    tab.classList.add('active');
                }
            });
        });
    });

    

    // ---------- 3. SHOW/HIDE ADD ROUTE FORM ----------
    const addRouteBtn = document.getElementById('addRouteBtn');
    const routeFormCard = document.getElementById('routeFormCard');
    if (addRouteBtn && routeFormCard) {
        addRouteBtn.addEventListener('click', () => {
            routeFormCard.style.display = routeFormCard.style.display === 'none' ? 'block' : 'none';
            routeFormCard.scrollIntoView({ behavior: 'smooth' });
        });
    }

    console.log('✅ Admin Dashboard Loaded!');
});
```

## `static/js/dashboard.js`

```javascript
/* ==========================================================
   STUDENT DASHBOARD — JAVASCRIPT (Professional Animation Upgrade)
   ========================================================== */

document.addEventListener('DOMContentLoaded', () => {

    // ---------- 0. PAGE LOAD OVERLAY (smooth entrance) ----------
    const loader = document.createElement('div');
    loader.className = 'page-loader';
    loader.innerHTML = '<div class="page-loader-spinner"></div>';
    document.body.prepend(loader);

    window.addEventListener('load', () => {
        setTimeout(() => loader.classList.add('loaded'), 300);
        setTimeout(() => loader.remove(), 1000);
    });

    // ---------- 1. SIDEBAR TOGGLE (MOBILE) ----------
    const hamburger = document.getElementById('hamburger');
    const sidebar = document.getElementById('sidebar');
    if (hamburger && sidebar) {
        hamburger.addEventListener('click', () => {
            sidebar.classList.toggle('show');
        });
    }

    // ---------- 2. DARK / LIGHT MODE TOGGLE ----------
    const themeToggle = document.getElementById('themeToggle');
    if (themeToggle) {
        themeToggle.addEventListener('click', () => {
            document.body.classList.toggle('dark-mode');
            themeToggle.textContent = document.body.classList.contains('dark-mode') ? '☀️' : '🌙';
        });
    }

    // ---------- 3. ACTIVE NAV ITEM ON CLICK ----------
    const navItems = document.querySelectorAll('.nav-item');
    navItems.forEach(item => {
        item.addEventListener('click', () => {
            navItems.forEach(i => i.classList.remove('active'));
            item.classList.add('active');
            if (sidebar && sidebar.classList.contains('show')) {
                sidebar.classList.remove('show');
            }
        });
    });

    // ---------- 4. ANIMATED STAT COUNTERS (smoother ease-out) ----------
    const statNumbers = document.querySelectorAll('.stat-number');

    // Ease-out cubic — starts fast, settles smoothly (feels more "designed")
    const easeOutCubic = t => 1 - Math.pow(1 - t, 3);

    const animateCounter = (el) => {
        const target = +el.parentElement.getAttribute('data-target');
        if (!target) return;
        const duration = 1400; // ms
        const startTime = performance.now();

        const update = (now) => {
            const elapsed = now - startTime;
            const progress = Math.min(elapsed / duration, 1);
            const eased = easeOutCubic(progress);
            el.textContent = Math.floor(eased * target);
            if (progress < 1) {
                requestAnimationFrame(update);
            } else {
                el.textContent = target;
            }
        };
        requestAnimationFrame(update);
    };

    const statsObserver = new IntersectionObserver((entries) => {
        entries.forEach(entry => {
            if (entry.isIntersecting) {
                animateCounter(entry.target);
                statsObserver.unobserve(entry.target);
            }
        });
    }, { threshold: 0.5 });

    statNumbers.forEach(num => statsObserver.observe(num));

    // ---------- 5. SCROLL REVEAL ANIMATION ----------
    const revealElements = document.querySelectorAll('.reveal');
    const revealObserver = new IntersectionObserver((entries) => {
        entries.forEach(entry => {
            if (entry.isIntersecting) {
                entry.target.classList.add('active');
            }
        });
    }, { threshold: 0.15 });
    revealElements.forEach(el => revealObserver.observe(el));

    // ---------- 6. FLOATING PARTICLES ----------
    const particlesContainer = document.getElementById('particles');
    if (particlesContainer) {
        for (let i = 0; i < 28; i++) {
            const particle = document.createElement('div');
            particle.classList.add('particle');
            const size = Math.random() * 5 + 2;
            particle.style.width = `${size}px`;
            particle.style.height = `${size}px`;
            particle.style.left = `${Math.random() * 100}vw`;
            particle.style.animationDuration = `${Math.random() * 10 + 8}s`;
            particle.style.animationDelay = `${Math.random() * 6}s`;
            particlesContainer.appendChild(particle);
        }
    }

    // ---------- 7. SMOOTH SCROLL FOR SIDEBAR LINKS ----------
    document.querySelectorAll('a[href^="#"]').forEach(anchor => {
        anchor.addEventListener('click', function (e) {
            const targetId = this.getAttribute('href');
            const target = document.querySelector(targetId);
            if (target) {
                e.preventDefault();
                target.scrollIntoView({ behavior: 'smooth', block: 'start' });
            }
        });
    });

      

});
```

## `static/js/routes.js`

```javascript
/* ==========================================================
   ROUTES PAGE — JAVASCRIPT (Professional Animation Upgrade)
   ========================================================== */

document.addEventListener('DOMContentLoaded', () => {

    // ---------- SAMPLE ROUTE DATA ----------
    const routeData = {
        "R-14": {
            name: "City Center Route",
            bus: "Bus #12",
            totalTime: "45 min",
            status: "On Time",
            currentStopIndex: 2,
            stops: [
                { name: "Main Gate", time: "8:00 AM" },
                { name: "Library Junction", time: "8:07 AM" },
                { name: "Green Park", time: "8:15 AM" },
                { name: "Tech Circle", time: "8:22 AM" },
                { name: "Old Market", time: "8:30 AM" },
                { name: "Riverside Road", time: "8:38 AM" },
                { name: "Central Mall", time: "8:45 AM" },
                { name: "City Center", time: "8:53 AM" }
            ]
        },
        "R-22": {
            name: "North Campus Route",
            bus: "Bus #08",
            totalTime: "30 min",
            status: "On Time",
            currentStopIndex: 1,
            stops: [
                { name: "Main Gate", time: "8:00 AM" },
                { name: "Hostel Block A", time: "8:06 AM" },
                { name: "Sports Complex", time: "8:12 AM" },
                { name: "North Junction", time: "8:19 AM" },
                { name: "Tech Park", time: "8:25 AM" },
                { name: "North Campus", time: "8:30 AM" }
            ]
        },
        "R-08": {
            name: "South Gate Route",
            bus: "Bus #21",
            totalTime: "25 min",
            status: "Delayed",
            currentStopIndex: 0,
            stops: [
                { name: "Main Gate", time: "8:00 AM" },
                { name: "Admin Block", time: "8:05 AM" },
                { name: "Medical Center", time: "8:12 AM" },
                { name: "Housing Colony", time: "8:18 AM" },
                { name: "South Gate", time: "8:25 AM" }
            ]
        }
    };

    let activeRouteCode = "R-14";
    let liveInterval = null;

    // ---------- VIEW SWITCHING (now animated: fade+slide out, then in) ----------
    function showView(viewId) {
        const current = document.querySelector('.route-view.active');
        const target = document.getElementById(viewId);
        if (!target) return;

        if (current && current !== target) {
            current.classList.add('leaving');
            current.classList.remove('active');
            setTimeout(() => current.classList.remove('leaving'), 300);
        }

        // Small delay so the incoming view's entrance animation feels intentional
        setTimeout(() => {
            document.querySelectorAll('.route-view').forEach(v => {
                if (v !== target) v.classList.remove('active');
            });
            target.classList.add('active');
        }, current ? 150 : 0);
    }

    // ---------- 1. BUILD ROUTE BOX CARDS (LIST VIEW, staggered entrance) ----------
    const routeBoxGrid = document.getElementById('routeBoxGrid');

    if (routeBoxGrid) {
        Object.keys(routeData).forEach((code, idx) => {
            const route = routeData[code];
            const statusClass = route.status === 'On Time' ? 'on-time' : 'delayed';

            const card = document.createElement('div');
            card.className = 'route-box-card';
            card.style.opacity = '0';
            card.style.transform = 'translateY(20px)';
            card.style.transition = `opacity 0.5s cubic-bezier(0.16,1,0.3,1) ${idx * 0.1}s, transform 0.5s cubic-bezier(0.16,1,0.3,1) ${idx * 0.1}s`;

            card.innerHTML = `
                <div class="route-box-top">
                    <div class="route-box-icon">🚌</div>
                    <span class="route-status-badge ${statusClass}">${route.status}</span>
                </div>
                <span class="route-code-lg">${code}</span>
                <h3>${route.name}</h3>
                <p class="route-meta">${route.bus} &nbsp;•&nbsp; ${route.stops.length} Stops</p>
                <div class="route-box-footer">
                    <span class="eta-tag">⏱ ${route.totalTime} total</span>
                    <span class="view-route-link">View Route ➜</span>
                </div>
            `;

            card.addEventListener('click', () => openRouteDetail(code));
            routeBoxGrid.appendChild(card);

            // Trigger the staggered entrance shortly after being added to the DOM
            requestAnimationFrame(() => {
                requestAnimationFrame(() => {
                    card.style.opacity = '1';
                    card.style.transform = 'translateY(0)';
                });
            });
        });
    }

    // ---------- 2. OPEN ROUTE DETAIL VIEW ----------
    function openRouteDetail(code) {
        activeRouteCode = code;
        const route = routeData[code];

        document.getElementById('detailRouteCode').textContent = code;
        document.getElementById('detailRouteName').textContent = route.name;
        document.getElementById('detailRouteMeta').textContent =
            `🚌 ${route.bus} • ${route.stops.length} Stops • ${route.totalTime} total`;

        const timeline = document.getElementById('stopTimeline');
        timeline.innerHTML = '';

        route.stops.forEach((stop, index) => {
            const stopEl = document.createElement('div');
            let stateClass = 'upcoming';
            if (index < route.currentStopIndex) stateClass = 'completed';
            if (index === route.currentStopIndex) stateClass = 'current';

            stopEl.className = `stop-item ${stateClass}`;
            stopEl.innerHTML = `
                <div class="stop-dot"></div>
                <div class="stop-info">
                    <h4>${stop.name} ${stateClass === 'current' ? '— 🚌 Bus is here now' : ''}</h4>
                    <p>Scheduled arrival: ${stop.time}</p>
                </div>
            `;
            timeline.appendChild(stopEl);
        });

        showView('view-detail');
        document.getElementById('routes').scrollIntoView({ behavior: 'smooth', block: 'start' });
    }

    // ---------- 3. LIVE TRACKING VIEW ----------
    function buildMetroTrack() {
        const route = routeData[activeRouteCode];
        const track = document.getElementById('metroTrack');
        track.innerHTML = '';

        route.stops.forEach((stop, index) => {
            const stopWrapper = document.createElement('div');
            stopWrapper.className = 'metro-stop';

            let stateClass = 'upcoming';
            if (index < route.currentStopIndex) stateClass = 'completed';
            if (index === route.currentStopIndex) stateClass = 'current';
            stopWrapper.classList.add(stateClass);

            stopWrapper.innerHTML = `
                ${stateClass === 'current' ? '<div class="next-stop-label">CURRENT</div>' : ''}
                <div class="metro-dot"></div>
                <span class="metro-stop-name">${stop.name}</span>
            `;
            track.appendChild(stopWrapper);

            if (index < route.stops.length - 1) {
                const line = document.createElement('div');
                line.className = `metro-line ${index < route.currentStopIndex ? 'completed' : ''}`;
                track.appendChild(line);
            }
        });

        updateLiveInfoPanel();
    }

    function updateLiveInfoPanel() {
        const route = routeData[activeRouteCode];
        const stops = route.stops;
        const current = stops[route.currentStopIndex];
        const next = stops[route.currentStopIndex + 1];
        const remaining = stops.length - 1 - route.currentStopIndex;

        document.getElementById('liveRouteCode').textContent = activeRouteCode;
        document.getElementById('liveRouteNum').textContent = activeRouteCode;
        document.getElementById('liveCurrentStop').textContent = current ? current.name : '—';
        document.getElementById('liveNextStop').textContent = next ? next.name : 'Final Stop Reached';
        document.getElementById('liveETA').textContent = next ? '3-5 min' : '—';
        document.getElementById('liveFinal').textContent = stops[stops.length - 1].name;
        document.getElementById('liveRemaining').textContent = remaining >= 0 ? remaining : 0;
    }

    function startLiveSimulation() {
        if (liveInterval) clearInterval(liveInterval);
        liveInterval = setInterval(() => {
            const route = routeData[activeRouteCode];
            if (route.currentStopIndex < route.stops.length - 1) {
                route.currentStopIndex++;
                buildMetroTrack();
            } else {
                clearInterval(liveInterval);
            }
        }, 6000);
    }

    // ---------- 4. BUTTON EVENTS ----------
    const goLiveBtn = document.getElementById('goLiveBtn');
    if (goLiveBtn) {
        goLiveBtn.addEventListener('click', () => {
            buildMetroTrack();
            showView('view-live');
            startLiveSimulation();
        });
    }

    document.querySelectorAll('.back-btn').forEach(btn => {
        btn.addEventListener('click', () => {
            if (liveInterval) clearInterval(liveInterval);
            const backTo = btn.getAttribute('data-back');
            showView(backTo);
        });
    });

    console.log('✅ Routes + Timeline + Live Tracking (Professional Animations) Loaded!');
});
```

## `static/js/scan.js`

```javascript
/* ==========================================================
   QR SCANNER — JAVASCRIPT
   Uses the html5-qrcode library to read QR codes from the
   device camera, then navigates to the decoded verify-pass URL.
   ========================================================== */

document.addEventListener('DOMContentLoaded', () => {

    const statusText = document.getElementById('scanStatusText');
    const statusBox = document.getElementById('scanStatus');
    const restartBtn = document.getElementById('restartScanBtn');
    const manualForm = document.getElementById('manualForm');

    let html5QrCode = null;
    let hasScanned = false; // prevents multiple triggers from one scan

    // ---------- Called automatically when a QR code is successfully read ----------
    function onScanSuccess(decodedText) {
        if (hasScanned) return; // ignore extra frames after first successful read
        hasScanned = true;

        statusText.textContent = '✅ Pass found! Opening details...';
        statusBox.classList.add('scan-success');

        // Stop the camera before navigating away
        if (html5QrCode) {
            html5QrCode.stop().catch(() => {});
        }

        // The QR code was generated to contain a full verify-pass URL,
        // so we simply navigate the browser there.
        setTimeout(() => {
            window.location.href = decodedText;
        }, 600);
    }

    // ---------- Called continuously while scanning (no QR found yet) ----------
    function onScanFailure() {
        // This fires very frequently (every frame with no QR visible) —
        // intentionally left empty so it doesn't spam the console.
    }

    // ---------- Start the camera ----------
    function startScanner() {
        html5QrCode = new Html5Qrcode("reader");

        const config = {
            fps: 10,                       // frames per second to scan
            qrbox: { width: 250, height: 250 } // scanning box size
        };

        Html5Qrcode.getCameras().then(cameras => {
            if (cameras && cameras.length) {
                // Prefer the back camera on phones (better for scanning)
                const backCamera = cameras.find(cam =>
                    cam.label.toLowerCase().includes('back')
                ) || cameras[0];

                html5QrCode.start(
                    backCamera.id,
                    config,
                    onScanSuccess,
                    onScanFailure
                ).then(() => {
                    statusText.textContent = '📷 Camera ready — point at a QR code';
                }).catch(err => {
                    statusText.textContent = '⚠️ Could not start camera: ' + err;
                });
            } else {
                statusText.textContent = '⚠️ No camera found on this device.';
            }
        }).catch(err => {
            statusText.textContent = '⚠️ Camera access denied or unavailable.';
            console.error(err);
        });
    }

    startScanner();

    // ---------- Restart scanning for the next student ----------
    restartBtn.addEventListener('click', () => {
        window.location.reload();
    });

    // ---------- Manual Pass ID entry (fallback) ----------
    manualForm.addEventListener('submit', (e) => {
        e.preventDefault();
        const passId = document.getElementById('manualPassId').value;
        if (passId) {
            window.location.href = `/verify-pass/${passId}`;
        }
    });

});
```

## `static/js/script.js`

```javascript
/* ==========================================================
   SMART BUS PASS — MAIN JAVASCRIPT
   ========================================================== */

// Wait until the page fully loads
document.addEventListener('DOMContentLoaded', () => {

    // ---------- 1. NAVBAR SCROLL EFFECT ----------
    const navbar = document.getElementById('navbar');
    if (navbar) {
        window.addEventListener('scroll', () => {
            if (window.scrollY > 50) {
                navbar.classList.add('scrolled');
            } else {
                navbar.classList.remove('scrolled');
            }
        });
    }

    // ---------- 2. DARK / LIGHT MODE TOGGLE ----------
    const themeToggle = document.getElementById('themeToggle');
    if (themeToggle) {
        themeToggle.addEventListener('click', () => {
            document.body.classList.toggle('dark-mode');
            // Change icon based on mode
            themeToggle.textContent = document.body.classList.contains('dark-mode') ? '☀️' : '🌙';
        });
    }

    // ---------- 3. HAMBURGER MENU (MOBILE) ----------
    const hamburger = document.getElementById('hamburger');
    const navLinks = document.querySelector('.nav-links');
    if (hamburger && navLinks) {
        hamburger.addEventListener('click', () => {
            navLinks.classList.toggle('show-mobile');
        });
    }

    // ---------- 4. ANIMATED STATISTIC COUNTERS ----------
    const statNumbers = document.querySelectorAll('.stat-number');

    const animateCounter = (el) => {
        const target = +el.parentElement.getAttribute('data-target');
        let count = 0;
        const speed = target / 60; // controls animation smoothness

        const update = () => {
            count += speed;
            if (count < target) {
                el.textContent = Math.ceil(count);
                requestAnimationFrame(update);
            } else {
                el.textContent = target;
            }
        };
        update();
    };

    // Use IntersectionObserver so counters only animate when visible
    const statsObserver = new IntersectionObserver((entries) => {
        entries.forEach(entry => {
            if (entry.isIntersecting) {
                animateCounter(entry.target);
                statsObserver.unobserve(entry.target);
            }
        });
    }, { threshold: 0.5 });

    statNumbers.forEach(num => statsObserver.observe(num));

    // ---------- 5. FLOATING PARTICLES BACKGROUND ----------
    const particlesContainer = document.getElementById('particles');
    if (particlesContainer) {
        const particleCount = 30;

        for (let i = 0; i < particleCount; i++) {
            const particle = document.createElement('div');
            particle.classList.add('particle');

            const size = Math.random() * 5 + 2; // 2px - 7px
            particle.style.width = `${size}px`;
            particle.style.height = `${size}px`;
            particle.style.left = `${Math.random() * 100}vw`;
            particle.style.animationDuration = `${Math.random() * 10 + 8}s`;
            particle.style.animationDelay = `${Math.random() * 5}s`;

            particlesContainer.appendChild(particle);
        }
    }

    // ---------- 6. SCROLL REVEAL ANIMATION ----------
    const revealElements = document.querySelectorAll('.about-text, .about-visual, .contact-card');
    revealElements.forEach(el => el.classList.add('reveal'));

    const revealObserver = new IntersectionObserver((entries) => {
        entries.forEach(entry => {
            if (entry.isIntersecting) {
                entry.target.classList.add('active');
            }
        });
    }, { threshold: 0.2 });

    revealElements.forEach(el => revealObserver.observe(el));

    // ---------- 7. SHOW / HIDE PASSWORD (LOGIN PAGE) ----------
    const setupPasswordToggle = (toggleId, inputId) => {
        const toggle = document.getElementById(toggleId);
        const input = document.getElementById(inputId);
        if (toggle && input) {
            toggle.addEventListener('click', () => {
                const isPassword = input.type === 'password';
                input.type = isPassword ? 'text' : 'password';
                toggle.textContent = isPassword ? '🙈' : '👁️';
            });
        }
    };

    setupPasswordToggle('togglePassword', 'password');       // login.html
    setupPasswordToggle('togglePassword1', 'password');       // register.html field 1
    setupPasswordToggle('togglePassword2', 'confirm_password'); // register.html field 2

    // ---------- 8. SMOOTH SCROLL FOR NAV LINKS ----------
    document.querySelectorAll('a[href^="#"]').forEach(anchor => {
        anchor.addEventListener('click', function (e) {
            const targetId = this.getAttribute('href');
            const target = document.querySelector(targetId);
            if (target) {
                e.preventDefault();
                target.scrollIntoView({ behavior: 'smooth' });
            }
        });
    });

});
```

## `templates/admin_dashboard.html`

```html
<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Admin Control Center · SmartBus</title><link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css" rel="stylesheet"><link rel="stylesheet" href="{{ url_for('static',filename='css/dashboard.css') }}"><link rel="stylesheet" href="{{ url_for('static',filename='css/admin.css') }}"><link rel="stylesheet" href="{{ url_for('static',filename='css/modern-overrides.css') }}"></head><body class="dashboard-page"><aside class="sidebar" id="sidebar"><div class="sidebar-logo">👮 <strong>Admin<span class="highlight">Panel</span></strong></div><nav class="sidebar-nav"><a class="nav-item active" href="#overview">📊 Overview</a><a class="nav-item" href="#applications">📝 Applications</a><a class="nav-item" href="#students">🎓 Students</a><a class="nav-item" href="#buses">🚌 Buses</a><a class="nav-item" href="#routes">🛣️ Routes</a><a class="nav-item" href="#notices">📢 Notices</a><a class="nav-item" href="#history">🔎 Verification log</a></nav><a class="logout-btn" href="{{ url_for('logout') }}">🚪 Logout</a></aside><main class="main-wrapper"><header class="topbar"><button class="btn btn-light d-lg-none" id="hamburger">☰</button><h1 class="page-title">Admin Control Center</h1><a class="btn btn-outline-primary ms-auto" href="{{ url_for('scan_pass') }}" target="_blank">Open conductor scanner</a></header><div class="content container-fluid py-4">{% with messages=get_flashed_messages(with_categories=true) %}{% for category,message in messages %}<div class="alert alert-{{ 'danger' if category=='error' else category }}">{{ message }}</div>{% endfor %}{% endwith %}
<section id="overview" class="welcome-hero mb-4"><div><p class="text-uppercase small">Database-backed operations</p><h2 class="welcome-name">Good day, {{ session.admin_username }}.</h2><p>Every count and action below is connected to the SmartBus database.</p></div><div class="display-1">📊</div></section><div class="row g-3 mb-4">{% for label,value,icon in [('Students',total_students,'🎓'),('Pending',pending_count,'⏳'),('Approved',approved_count,'✅'),('Active',active_count,'🟢'),('Expired',expired_count,'⌛'),('Buses',total_buses,'🚌'),('Routes',total_routes,'🛣️')] %}<div class="col-6 col-md-4 col-xl"><div class="stat-card"><div class="stat-icon">{{ icon }}</div><h3>{{ value }}</h3><p>{{ label }}</p></div></div>{% endfor %}</div>
<section id="applications" class="panel-card mb-4"><div class="d-flex flex-wrap gap-2 justify-content-between align-items-center"><h2 class="h4 mb-0">Applications and pass search</h2><form class="d-flex gap-2" method="get"><input class="form-control" name="q" value="{{ request.args.get('q','') }}" placeholder="Name, ID, email or pass ID"><select class="form-select" name="status"><option value="">All statuses</option>{% for s in ['Pending','Approved','Rejected'] %}<option {% if request.args.get('status')==s %}selected{% endif %}>{{ s }}</option>{% endfor %}</select><button class="btn btn-primary">Filter</button></form></div><div class="table-responsive mt-3"><table class="table align-middle"><thead><tr><th>Pass</th><th>Student</th><th>Route / Bus</th><th>Status</th><th>Action</th></tr></thead><tbody>{% for item in applications %}<tr><td>#{{ item.id }}<br><small>{{ item.applied_at }}</small></td><td>{{ item.full_name }}<br><small>{{ item.reg_no }} · {{ item.email }}</small></td><td>{{ item.route_code }} — {{ item.route_name }}<br><small>Bus {{ item.bus_number or 'unassigned' }}</small></td><td><span class="badge text-bg-{{ 'success' if item.status=='Approved' else 'warning' if item.status=='Pending' else 'danger' }}">{{ item.status }}</span></td><td>{% if item.status=='Pending' %}<a class="btn btn-sm btn-success" href="{{ url_for('approve_application',app_id=item.id) }}">Approve</a><a class="btn btn-sm btn-outline-danger" href="{{ url_for('reject_application',app_id=item.id) }}">Reject</a>{% elif item.status=='Approved' %}<a class="btn btn-sm btn-outline-primary" href="{{ url_for('approve_application',app_id=item.id) }}">Regenerate QR</a>{% else %}—{% endif %}</td></tr>{% else %}<tr><td colspan="5">No applications matched.</td></tr>{% endfor %}</tbody></table></div></section>
<section id="students" class="panel-card mb-4"><h2 class="h4">Students</h2><div class="table-responsive"><table class="table"><thead><tr><th>Name</th><th>Register no.</th><th>Department</th><th>Year</th><th>Email</th><th>Phone</th></tr></thead><tbody>{% for s in students %}<tr><td>{{ s.full_name }}</td><td>{{ s.reg_no }}</td><td>{{ s.department }}</td><td>{{ s.year }}</td><td>{{ s.email }}</td><td>{{ s.phone }}</td></tr>{% endfor %}</tbody></table></div></section>
<section id="buses" class="panel-card mb-4"><h2 class="h4">Bus management</h2><form class="row g-2 mb-4" method="post" action="{{ url_for('save_bus') }}" enctype="multipart/form-data"><div class="col-md-2"><input class="form-control" name="bus_number" placeholder="Bus number" required></div><div class="col-md-2"><input class="form-control" name="registration_no" placeholder="Registration no."></div><div class="col-md-2"><input class="form-control" name="driver_name" placeholder="Driver name"></div><div class="col-md-2"><input class="form-control" name="driver_phone" placeholder="Driver phone"></div><div class="col-md-1"><input class="form-control" type="number" name="capacity" placeholder="Capacity"></div><div class="col-md-2"><select class="form-select" name="status"><option>Running</option><option>Maintenance</option><option>Inactive</option></select></div><div class="col-md-3"><label class="small">Driver photo <input class="form-control form-control-sm" type="file" name="driver_photo" accept=".png,.jpg,.jpeg,.webp"></label></div><div class="col-md-3"><label class="small">Bus photo <input class="form-control form-control-sm" type="file" name="bus_photo" accept=".png,.jpg,.jpeg,.webp"></label></div><div class="col-md-2 align-self-end"><button class="btn btn-primary">Add bus</button></div></form><div class="table-responsive"><table class="table"><thead><tr><th>Bus</th><th>Registration</th><th>Driver</th><th>Phone</th><th>Capacity</th><th>Status</th><th>Action</th></tr></thead><tbody>{% for bus in buses %}<tr><td>{{ bus.bus_number }}</td><td>{{ bus.registration_no or '—' }}</td><td>{{ bus.driver_name or '—' }}</td><td>{{ bus.driver_phone or '—' }}</td><td>{{ bus.capacity or '—' }}</td><td>{{ bus.status }}</td><td><form method="post" action="{{ url_for('delete_bus',bus_id=bus.id) }}" onsubmit="return confirm('Delete this bus?')"><button class="btn btn-sm btn-outline-danger">Delete</button></form></td></tr>{% endfor %}</tbody></table></div></section>
<section id="routes" class="panel-card mb-4"><h2 class="h4">Route and stop management</h2><p class="text-muted">Enter one stop per line as <code>Stop name | Arrival time</code>; order is saved top-to-bottom.</p><form class="row g-2" method="post" action="{{ url_for('save_route') }}"><div class="col-md-2"><input class="form-control" name="route_code" placeholder="Route code" required></div><div class="col-md-3"><input class="form-control" name="route_name" placeholder="Route name" required></div><div class="col-md-2"><select class="form-select" name="bus_id"><option value="">Unassigned bus</option>{% for bus in buses %}<option value="{{ bus.id }}">Bus {{ bus.bus_number }}</option>{% endfor %}</select></div><div class="col-md-2"><input class="form-control" name="total_time" placeholder="45 min"></div><div class="col-md-2"><select class="form-select" name="status"><option>On Time</option><option>Delayed</option><option>Suspended</option></select></div><div class="col-12"><textarea class="form-control" name="stops" rows="4" placeholder="Main Gate | 8:00 AM&#10;Library Junction | 8:07 AM" required></textarea></div><div class="col-12"><button class="btn btn-primary">Add route</button></div></form><div class="row g-3 mt-2">{% for route in routes %}<div class="col-md-4"><div class="route-box-card h-100"><strong>{{ route.route_code }}</strong><h3>{{ route.route_name }}</h3><p>{{ route.total_time or '—' }} · Bus {{ route.bus_number or 'unassigned' }}</p><form method="post" action="{{ url_for('delete_route',route_id=route.id) }}" onsubmit="return confirm('Delete this route?')"><button class="btn btn-sm btn-outline-danger">Delete route</button></form></div></div>{% endfor %}</div></section>
<section id="notices" class="panel-card mb-4"><h2 class="h4">Publish a notice</h2><form class="row g-2 mb-3" method="post" action="{{ url_for('save_notice') }}"><div class="col-md-4"><input class="form-control" name="title" placeholder="Notice title" required></div><div class="col-md-6"><input class="form-control" name="details" placeholder="Message for students" required></div><div class="col-md-2"><button class="btn btn-primary w-100">Publish</button></div></form>{% for notice in notices %}<div class="notice-item d-flex justify-content-between gap-3"><div><strong>{{ notice.title }}</strong><p>{{ notice.details }}</p><small>{{ notice.posted_at }}</small></div><form method="post" action="{{ url_for('delete_notice',notice_id=notice.id) }}"><button class="btn btn-sm btn-outline-danger">Delete</button></form></div>{% else %}<p class="text-muted">No notices yet.</p>{% endfor %}</section>
<section id="history" class="panel-card"><h2 class="h4">Recent QR verification history</h2><div class="table-responsive"><table class="table"><thead><tr><th>Pass</th><th>Time</th><th>Result</th><th>Conductor</th></tr></thead><tbody>{% for row in history %}<tr><td>#{{ row.pass_number or row.pass_id }}</td><td>{{ row.verified_at }}</td><td><span class="badge text-bg-{{ 'success' if row.result=='VALID' else 'danger' }}">{{ row.result }}</span></td><td>{{ row.conductor }}</td></tr>{% else %}<tr><td colspan="4">No verification history yet.</td></tr>{% endfor %}</tbody></table></div></section></div></main><script src="{{ url_for('static',filename='js/dashboard.js') }}"></script></body></html>
```

## `templates/index.html`

```html
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Smart College Bus Pass System</title>

    <!-- Link CSS file using Flask's url_for -->
    <link rel="stylesheet" href="{{ url_for('static', filename='css/style.css') }}">

    <!-- Google Font for a modern look -->
    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link href="https://fonts.googleapis.com/css2?family=Poppins:wght@300;400;600;700;800&display=swap" rel="stylesheet">
</head>
<body>

    <!-- Floating particles background layer -->
    <div class="particles" id="particles"></div>

    <!-- ================= NAVIGATION BAR ================= -->
    <nav class="navbar" id="navbar">
        <div class="nav-container">
            <div class="logo-area">
                <div class="logo-circle">🚌</div>
                <span class="logo-text">Smart<span class="highlight">BusPass</span></span>
            </div>

            <ul class="nav-links">
                <li><a href="#home">Home</a></li>
                <li><a href="#about">About</a></li>
                <li><a href="#stats">Statistics</a></li>
                <li><a href="#contact">Contact</a></li>
            </ul>

            <div class="nav-buttons">
                <button class="theme-toggle" id="themeToggle" title="Toggle theme">🌙</button>
                <a href="{{ url_for('login') }}" class="btn btn-outline">Login</a>
                <a href="{{ url_for('register') }}" class="btn btn-filled">Register</a>
                <a href="{{ url_for('admin_login') }}" class="btn btn-admin">👮 Admin</a>
            </div>

            <!-- Hamburger menu for mobile -->
            <div class="hamburger" id="hamburger">
                <span></span><span></span><span></span>
            </div>
        </div>
    </nav>

    <!-- ================= HERO SECTION ================= -->
    <section class="hero" id="home">
        <div class="hero-overlay"></div>

        <div class="hero-content">
            <!-- Glassmorphism card -->
            <div class="glass-card fade-in">
                <h1 class="hero-title slide-down">
                    Smart College <span class="highlight">Bus Pass</span> Management System
                </h1>
                <p class="hero-subtitle fade-in-delay">
                    Fast, secure and paperless bus pass verification powered by QR Code technology.
                </p>

                <div class="hero-buttons fade-in-delay">
                    <a href="{{ url_for('login') }}" class="btn btn-primary-anim">Get Started</a>
                    <a href="#about" class="btn btn-secondary-anim">Learn More</a>
                </div>
            </div>

            <!-- 3D-style floating bus illustration -->
            <div class="bus-illustration floating">
                <div class="bus-emoji">🚌</div>
                <div class="qr-badge">
                    <span>📱 QR Verified</span>
                </div>
            </div>
        </div>

        <!-- Scroll down indicator -->
        <div class="scroll-indicator">
            <span></span>
        </div>
    </section>

    <!-- ================= STATISTICS SECTION ================= -->
    <section class="stats" id="stats">
        <div class="stats-container">
            <div class="stat-card" data-target="2500">
                <div class="stat-icon">👨‍🎓</div>
                <h2 class="stat-number">0</h2>
                <p class="stat-label">Students</p>
            </div>

            <div class="stat-card" data-target="35">
                <div class="stat-icon">🚌</div>
                <h2 class="stat-number">0</h2>
                <p class="stat-label">Buses</p>
            </div>

            <div class="stat-card" data-target="120">
                <div class="stat-icon">🛣️</div>
                <h2 class="stat-number">0</h2>
                <p class="stat-label">Routes</p>
            </div>

            <div class="stat-card" data-target="100">
                <div class="stat-icon">✅</div>
                <h2 class="stat-number">0</h2>
                <p class="stat-label">% QR Verification</p>
            </div>
        </div>
    </section>

    <!-- ================= ABOUT SECTION ================= -->
    <section class="about" id="about">
        <div class="about-container">
            <div class="about-text">
                <h2 class="section-title">About The <span class="highlight">System</span></h2>
                <p>
                    The Smart College Bus Pass Management System digitizes the entire bus pass
                    lifecycle — from application to verification. Students can apply online,
                    upload their photo, and receive a QR-coded digital pass. Conductors can
                    instantly verify passes using their phone camera, eliminating paperwork
                    and reducing fraud.
                </p>
                <ul class="about-list">
                    <li>✔️ Online bus pass application</li>
                    <li>✔️ Admin approval workflow</li>
                    <li>✔️ Secure QR code generation</li>
                    <li>✔️ Instant conductor verification</li>
                </ul>
            </div>
            <div class="about-visual">
                <div class="about-circle">🎓</div>
            </div>
        </div>
    </section>

    <!-- ================= CONTACT SECTION ================= -->
    <section class="contact" id="contact">
        <div class="contact-container">
            <h2 class="section-title">Get In <span class="highlight">Touch</span></h2>
            <div class="contact-grid">
                <div class="contact-card">
                    <div class="contact-icon">📍</div>
                    <p>College Campus, Main Road</p>
                </div>
                <div class="contact-card">
                    <div class="contact-icon">📧</div>
                    <p>support@smartbuspass.edu</p>
                </div>
                <div class="contact-card">
                    <div class="contact-icon">📞</div>
                    <p>+91 98765 43210</p>
                </div>
            </div>
        </div>
    </section>

    <!-- ================= FOOTER ================= -->
    <footer class="footer">
        <div class="wave-container">
            <svg viewBox="0 0 1200 120" preserveAspectRatio="none" class="wave-svg">
                <path d="M0,0V46.29c47.79,22.2,103.59,32.17,158,28,70.36-5.37,136.33-33.31,206.8-37.5C438.64,32.43,512.34,53.67,583,72.05c69.27,18,138.3,24.88,209.4,13.08,36.15-6,69.85-17.84,104.45-29.34C989.49,25,1113-14.29,1200,52.47V0Z" opacity=".25"></path>
                <path d="M0,0V15.81C13,36.92,27.64,56.86,47.69,72.05,99.41,111.27,165,111,224.58,91.58c31.15-10.15,60.09-26.07,89.67-39.8,40.92-19,84.73-46,130.83-49.67,36.26-2.85,70.9,9.42,98.6,31.56,31.77,25.39,62.32,62,103.63,73,40.44,10.79,81.35-6.69,119.13-24.28s75.16-39,116.92-43.05c59.73-5.85,113.28,22.88,168.9,38.84,30.2,8.66,59,6.17,87.09-7.5,22.43-10.89,48-26.93,60.65-49.24V0Z" opacity=".5"></path>
                <path d="M0,0V5.63C149.93,59,314.09,71.32,475.83,42.57c43-7.64,84.23-20.12,127.61-26.46,59-8.63,112.48,12.24,165.56,35.4C827.93,77.22,886,95.24,951.2,90c86.53-7,172.46-45.71,248.8-84.81V0Z"></path>
            </svg>
        </div>
        <div class="footer-content">
            <p>&copy; 2025 Smart College Bus Pass Management System. All rights reserved.</p>
        </div>
    </footer>

    <!-- Link JavaScript file using Flask's url_for -->
    <script src="{{ url_for('static', filename='js/script.js') }}"></script>
</body>
</html>
```

## `templates/login.html`

```html
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{{ 'Admin Login' if is_admin else 'Login' }} - Smart Bus Pass</title>
    <link rel="stylesheet" href="{{ url_for('static', filename='css/style.css') }}">
    <link href="https://fonts.googleapis.com/css2?family=Poppins:wght@300;400;600;700;800&display=swap" rel="stylesheet">
</head>
<body class="auth-body">

    <div class="particles" id="particles"></div>

    <div class="auth-wrapper">
        <div class="auth-card glass-card fade-in">
            <div class="auth-logo">
                <div class="logo-circle">{{ '👮' if is_admin else '🚌' }}</div>
                <h2>{{ 'Admin Login' if is_admin else 'Welcome Back' }}</h2>
                <p>
                    {% if is_admin %}
                        Login to access the Admin Control Center
                    {% else %}
                        Login to access your bus pass dashboard
                    {% endif %}
                </p>
            </div>
            {% if success %}
            <div class="success-msg">{{ success }}</div>
            {% endif %}

            <!-- Error message shows only if login failed -->
            {% if error %}
            <div class="error-msg">⚠️ {{ error }}</div>
            {% endif %}

            <form class="auth-form" action="#" method="POST">
                <!-- Username field -->
                <div class="input-group">
                    <label for="username">
                        {{ 'Admin Username' if is_admin else 'Username / Register Number' }}
                    </label>
                    <input type="text" id="username" name="username" placeholder="Enter your username" required>
                </div>

                <!-- Password field with show/hide -->
                <div class="input-group">
                    <label for="password">Password</label>
                    <div class="password-wrapper">
                        <input type="password" id="password" name="password" placeholder="Enter your password" required>
                        <span class="toggle-password" id="togglePassword">👁️</span>
                    </div>
                </div>

                <!-- Remember me + forgot password (student login only) -->
                {% if not is_admin %}
                <div class="form-options">
                    <label class="checkbox-label">
                        <input type="checkbox" id="remember" name="remember">
                        <span>Remember Me</span>
                    </label>
                    <a href="#" class="forgot-link">Forgot Password?</a>
                </div>
                {% endif %}

                <button type="submit" class="btn btn-primary-anim full-width">
                    {{ 'Admin Login' if is_admin else 'Login' }}
                </button>

                {% if not is_admin %}
                <p class="auth-switch">
                    Don't have an account?
                    <a href="{{ url_for('register') }}">Register here</a>
                </p>
                {% endif %}
            </form>
        </div>
    </div>

    <script src="{{ url_for('static', filename='js/script.js') }}"></script>
</body>
</html>
```

## `templates/register.html`

```html
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Register - Smart Bus Pass</title>
    <link rel="stylesheet" href="{{ url_for('static', filename='css/style.css') }}">
    <link href="https://fonts.googleapis.com/css2?family=Poppins:wght@300;400;600;700;800&display=swap" rel="stylesheet">
</head>
<body class="auth-body">

    <div class="particles" id="particles"></div>

    <div class="auth-wrapper">
        <div class="auth-card glass-card register-card fade-in">
            <div class="auth-logo">
                <div class="logo-circle">🎓</div>
                <h2>Create Account</h2>
                <p>Register to apply for your bus pass</p>
            </div>

            <!-- Error message shows only if registration failed -->
            {% if error %}
            <div class="error-msg">⚠️ {{ error }}</div>
            {% endif %}

            <form class="auth-form" action="#" method="POST" enctype="multipart/form-data">

                <div class="form-grid">
                    <div class="input-group">
                        <label for="fullname">Full Name</label>
                        <input type="text" id="fullname" name="fullname" placeholder="John Doe" required>
                    </div>

                    <div class="input-group">
                        <label for="regno">Register Number</label>
                        <input type="text" id="regno" name="regno" placeholder="e.g. 21CS045" required>
                    </div>

                    <div class="input-group">
                        <label for="email">Email</label>
                        <input type="email" id="email" name="email" placeholder="you@college.edu" required>
                    </div>

                    <div class="input-group">
                        <label for="phone">Phone Number</label>
                        <input type="tel" id="phone" name="phone" placeholder="98765 43210" required>
                    </div>

                    <div class="input-group">
                        <label for="department">Department</label>
                        <select id="department" name="department" required>
                            <option value="">Select Department</option>
                            <option value="CSE">Computer Science</option>
                            <option value="ECE">Electronics & Comm.</option>
                            <option value="MECH">Mechanical</option>
                            <option value="CIVIL">Civil</option>
                            <option value="EEE">Electrical</option>
                        </select>
                    </div>

                    <div class="input-group">
                        <label for="year">Year</label>
                        <select id="year" name="year" required>
                            <option value="">Select Year</option>
                            <option value="1">1st Year</option>
                            <option value="2">2nd Year</option>
                            <option value="3">3rd Year</option>
                            <option value="4">4th Year</option>
                        </select>
                    </div>

                    <div class="input-group">
                        <label for="password">Password</label>
                        <div class="password-wrapper">
                            <input type="password" id="password" name="password" placeholder="Create password" required>
                            <span class="toggle-password" id="togglePassword1">👁️</span>
                        </div>
                    </div>

                    <div class="input-group">
                        <label for="confirm_password">Confirm Password</label>
                        <div class="password-wrapper">
                            <input type="password" id="confirm_password" name="confirm_password" placeholder="Confirm password" required>
                            <span class="toggle-password" id="togglePassword2">👁️</span>
                        </div>
                    </div>
                </div>

                <!-- Photo upload -->
                <div class="input-group photo-upload">
                    <label for="photo">Upload Student Photo</label>
                    <input type="file" id="photo" name="photo" accept="image/*">
                </div>

                <button type="submit" class="btn btn-primary-anim full-width">Create Account</button>

                <p class="auth-switch">
                    Already have an account?
                    <a href="{{ url_for('login') }}">Login here</a>
                </p>
            </form>
        </div>
    </div>

    <script src="{{ url_for('static', filename='js/script.js') }}"></script>
</body>
</html>
```

## `templates/scan_pass.html`

```html
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Scan Bus Pass - Smart Bus Pass</title>
<link rel="stylesheet" href="{{ url_for('static', filename='css/scan.css') }}">
<link href="https://fonts.googleapis.com/css2?family=Poppins:wght@400;500;600;700;800&display=swap" rel="stylesheet">
</head>
<body>

<div class="scan-wrapper">

    <div class="scan-header">
        <div class="scan-logo">🚌</div>
        <h1>Conductor Scanner</h1>
        <p>Point the camera at a student's bus pass QR code</p>
    </div>

    <!-- Camera preview mounts inside this div -->
    <div class="scan-camera-card">
        <div id="reader"></div>
        <div class="scan-corner-frame"></div>
    </div>

    <!-- Live status message -->
    <div class="scan-status" id="scanStatus">
        <span class="scan-status-dot"></span>
        <span id="scanStatusText">Starting camera...</span>
    </div>

    <button class="scan-restart-btn" id="restartScanBtn" style="display:none;">
        🔄 Scan Another Pass
    </button>

    <!-- Manual fallback if camera isn't available or QR is damaged -->
    <div class="scan-manual-entry">
        <p class="scan-divider"><span>or enter manually</span></p>
        <form class="scan-manual-form" id="manualForm">
            <input
                type="number"
                id="manualPassId"
                placeholder="Enter Pass ID (e.g. 3)"
                min="1"
                required
            >
            <button type="submit">🔍 Verify</button>
        </form>
    </div>

</div>

<!-- html5-qrcode library (handles all camera + QR decoding logic) -->
<script src="https://unpkg.com/html5-qrcode@2.3.8/html5-qrcode.min.js"></script>
<script src="{{ url_for('static', filename='js/scan.js') }}"></script>
</body>
</html>
```

## `templates/student_dashboard.html`

```html
<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Student Dashboard · SmartBus</title><link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css" rel="stylesheet"><link rel="stylesheet" href="{{ url_for('static', filename='css/dashboard.css') }}"><link rel="stylesheet" href="{{ url_for('static', filename='css/routes.css') }}"><link rel="stylesheet" href="{{ url_for('static', filename='css/modern-overrides.css') }}"></head>
<body class="dashboard-page"><aside class="sidebar" id="sidebar"><div class="sidebar-logo">🚌 <strong>Smart<span class="highlight">Bus</span></strong></div><nav class="sidebar-nav"><a class="nav-item active" href="#overview">🏠 Overview</a><a class="nav-item" href="#pass">💳 My Pass</a><a class="nav-item" href="#apply">📝 Apply</a><a class="nav-item" href="#routes">🛣️ Routes</a><a class="nav-item" href="#notices">📢 Notices</a><a class="nav-item" href="#profile">👤 Profile</a></nav><a class="logout-btn" href="{{ url_for('logout') }}">🚪 Logout</a></aside>
<main class="main-wrapper"><header class="topbar"><button class="btn btn-light d-lg-none" id="hamburger">☰</button><h1 class="page-title">Student Dashboard</h1><span class="ms-auto">Welcome, <strong>{{ student_name }}</strong></span></header><div class="content container-fluid py-4">
{% with messages=get_flashed_messages(with_categories=true) %}{% for category,message in messages %}<div class="alert alert-{{ 'danger' if category=='error' else category }}">{{ message }}</div>{% endfor %}{% endwith %}
<section id="overview" class="welcome-hero mb-4"><div><p class="text-uppercase small mb-1">Your travel hub</p><h2 class="welcome-name">Hello, {{ student_name }}.</h2><p>Manage your application, pass, routes and campus notices in one place.</p><a href="#apply" class="btn btn-primary">Apply for a pass</a></div><div class="display-1">🚍</div></section>
<div class="row g-3 mb-4"><div class="col-6 col-xl-3"><div class="stat-card"><div class="stat-icon">🎓</div><h3>{{ stats.total_students }}</h3><p>Students</p></div></div><div class="col-6 col-xl-3"><div class="stat-card"><div class="stat-icon">🚌</div><h3>{{ stats.total_buses }}</h3><p>Active buses</p></div></div><div class="col-6 col-xl-3"><div class="stat-card"><div class="stat-icon">🛣️</div><h3>{{ stats.total_routes }}</h3><p>Routes</p></div></div><div class="col-6 col-xl-3"><div class="stat-card"><div class="stat-icon">{% if pass_state=='Active' %}✅{% elif pass_state=='Expired' %}⌛{% else %}⏳{% endif %}</div><h3>{{ pass_state or 'No pass' }}</h3><p>Pass status</p></div></div></div>
<div class="row g-4"><div class="col-xl-7"><section id="pass" class="panel-card h-100"><div class="d-flex justify-content-between align-items-center mb-3"><h2 class="h4">Digital bus pass</h2><span class="badge text-bg-{{ 'success' if pass_state=='Active' else 'warning' if pass_state=='Pending' else 'danger' if pass_state in ['Rejected','Expired'] else 'secondary' }}">{{ pass_state or 'NONE' }}</span></div>{% if my_pass %}<div class="row align-items-center g-3"><div class="col-sm-7"><h3>{{ student.full_name }}</h3><p class="mb-1">Pass #{{ my_pass.id }} · {{ student.reg_no }}</p><p class="mb-1">{{ my_pass.route_code }} — {{ my_pass.route_name }}</p><p class="mb-1">Boarding: {{ my_pass.boarding_point }}</p><p class="mb-1">Valid: {{ my_pass.valid_from or '—' }} to {{ my_pass.valid_till }}</p><p class="mb-0">Bus: {{ my_pass.bus_number or 'Not assigned' }}{% if my_pass.driver_name %} · Driver: {{ my_pass.driver_name }}{% endif %}</p></div><div class="col-sm-5 text-center">{% if my_pass.status=='Approved' and my_pass.qr_code_path and pass_state!='Expired' %}<img class="img-fluid qr-preview" src="{{ url_for('static',filename=my_pass.qr_code_path) }}" alt="QR code"><a class="btn btn-outline-primary mt-2" href="{{ url_for('download_pass') }}">Download PDF</a>{% else %}<div class="display-5">⏳</div><p class="small text-muted">QR appears after approval.</p>{% endif %}</div></div>{% else %}<p class="text-muted">You have not submitted a pass application yet.</p>{% endif %}</section></div><div class="col-xl-5"><section id="notices" class="panel-card h-100"><h2 class="h4">Recent notices</h2>{% for notice in notices %}<article class="notice-item"><strong>{{ notice.title }}</strong><p>{{ notice.details }}</p><small>{{ notice.posted_at }}</small></article>{% else %}<p class="text-muted">No notices published.</p>{% endfor %}</section></div></div>
<section id="routes" class="panel-card mt-4"><div class="d-flex justify-content-between"><h2 class="h4">Routes and stops</h2><span class="badge text-bg-info">Database data</span></div><div class="map-notice mt-3"><strong>Map view</strong><span>Google Maps is not configured for this deployment. Showing verified route and stop data instead of pretending this is live GPS.</span></div><div class="row g-3 mt-1">{% for route in routes %}<div class="col-md-4"><div class="route-box-card h-100"><span class="route-code-lg">{{ route.route_code }}</span><h3>{{ route.route_name }}</h3><p>{{ route.total_time or 'Time not set' }} · Bus {{ route.bus_number or 'Unassigned' }}</p><span class="badge text-bg-{{ 'success' if route.status=='On Time' else 'warning' }}">{{ route.status }}</span></div></div>{% else %}<p>No routes configured.</p>{% endfor %}</div></section>
<section id="apply" class="panel-card mt-4"><h2 class="h4">Apply or renew a bus pass</h2><form class="row g-3" action="{{ url_for('apply_pass') }}" method="post" enctype="multipart/form-data"><div class="col-md-4"><label class="form-label">Route</label><select class="form-select" name="route" required><option value="">Choose route</option>{% for route in routes %}<option value="{{ route.id }}">{{ route.route_code }} — {{ route.route_name }}</option>{% endfor %}</select></div><div class="col-md-4"><label class="form-label">Boarding point</label><input class="form-control" name="boarding_point" required></div><div class="col-md-4"><label class="form-label">Duration</label><select class="form-select" name="duration"><option>1 Semester</option><option>Full Year</option></select></div><div class="col-md-6"><label class="form-label">Pass photo (optional)</label><input class="form-control" type="file" name="photo" accept=".png,.jpg,.jpeg,.webp"></div><div class="col-12"><button class="btn btn-primary">Submit application</button></div></form></section>
<section id="profile" class="panel-card mt-4"><h2 class="h4">Profile</h2><form class="row g-3" action="{{ url_for('update_profile') }}" method="post"><div class="col-md-6"><label class="form-label">Full name</label><input class="form-control" name="full_name" value="{{ student.full_name }}" required></div><div class="col-md-6"><label class="form-label">Email</label><input class="form-control" type="email" name="email" value="{{ student.email }}" required></div><div class="col-md-4"><label class="form-label">Phone</label><input class="form-control" name="phone" value="{{ student.phone }}" required></div><div class="col-md-4"><label class="form-label">Department</label><input class="form-control" name="department" value="{{ student.department }}" required></div><div class="col-md-4"><label class="form-label">Year</label><input class="form-control" name="year" value="{{ student.year }}" required></div><div class="col-12"><button class="btn btn-outline-primary">Save profile</button></div></form></section>
</div></main><script src="{{ url_for('static',filename='js/dashboard.js') }}"></script></body></html>
```

## `templates/verify_pass.html`

```html
<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Pass Verification · SmartBus</title><link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css" rel="stylesheet"><link rel="stylesheet" href="{{ url_for('static',filename='css/verify.css') }}"></head><body><main class="verify-wrapper"><div class="verify-card {{ 'valid' if verification_status=='VALID' else 'invalid' }}"><div class="status-banner {{ 'valid-banner' if verification_status=='VALID' else 'invalid-banner' }}">{% if verification_status=='VALID' %}✅ VALID PASS{% elif verification_status=='EXPIRED' %}⌛ EXPIRED PASS{% elif pass_info %}❌ INVALID / {{ pass_info.status|upper }}{% else %}❌ PASS NOT FOUND{% endif %}</div>{% if pass_info %}<div class="verify-photo">{% if pass_info.photo_path %}<img src="{{ url_for('uploaded_file',filename=pass_info.photo_path) }}" alt="Student photo">{% else %}👤{% endif %}</div><h2>{{ pass_info.full_name }}</h2><p>Pass #{{ pass_info.id }} · Register no. {{ pass_info.reg_no }}</p><div class="verify-details"><div><span>Department</span><strong>{{ pass_info.department }} — Year {{ pass_info.year }}</strong></div><div><span>Route</span><strong>{{ pass_info.route_code }} — {{ pass_info.route_name }}</strong></div><div><span>Bus</span><strong>{{ pass_info.bus_number or 'Not assigned' }}{% if pass_info.driver_name %} · {{ pass_info.driver_name }}{% endif %}</strong></div><div><span>Boarding point</span><strong>{{ pass_info.boarding_point }}</strong></div><div><span>Validity</span><strong>{{ pass_info.valid_from or '—' }} to {{ pass_info.valid_till }}</strong></div></div>{% else %}<p class="lead py-4">This pass ID does not match any record in the SmartBus database.</p>{% endif %}<p class="verify-footer-note">Verified against the live SmartBus database at {{ now or 'scan time' }}.</p></div></main></body></html>
```
