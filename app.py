"""SmartBus professional multi-page Flask application."""
from flask import Flask, render_template, request, redirect, url_for, session, send_from_directory, send_file, flash, abort, jsonify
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


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def hash_password(password):
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def check_password(password, stored):
    try:
        return bcrypt.checkpw(password.encode(), stored.encode())
    except (ValueError, TypeError, AttributeError):
        return False


def migrate():
    conn = db()
    additions = {
        "buses": [("registration_no", "TEXT"), ("driver_phone", "TEXT"), ("driver_photo_path", "TEXT"), ("bus_photo_path", "TEXT")],
        "bus_pass": [("valid_from", "TEXT"), ("photo_path", "TEXT")],
    }
    for table, fields in additions.items():
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, kind in fields:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS verification_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT, pass_id INTEGER, verified_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            result TEXT NOT NULL, conductor TEXT, bus_id INTEGER,
            FOREIGN KEY(pass_id) REFERENCES bus_pass(id), FOREIGN KEY(bus_id) REFERENCES buses(id)
        );
        CREATE TABLE IF NOT EXISTS bus_locations (
            id INTEGER PRIMARY KEY AUTOINCREMENT, bus_id INTEGER NOT NULL, latitude REAL NOT NULL, longitude REAL NOT NULL,
            speed REAL DEFAULT 0, heading REAL DEFAULT 0, accuracy REAL, current_stop_id INTEGER, next_stop_id INTEGER,
            tracking_mode TEXT NOT NULL DEFAULT 'database', updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(bus_id) REFERENCES buses(id), FOREIGN KEY(current_stop_id) REFERENCES route_stops(id), FOREIGN KEY(next_stop_id) REFERENCES route_stops(id)
        );
        CREATE INDEX IF NOT EXISTS idx_bus_locations_bus_time ON bus_locations(bus_id, updated_at DESC);
        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_type TEXT NOT NULL, user_id INTEGER, kind TEXT NOT NULL,
            title TEXT NOT NULL, message TEXT NOT NULL, is_read INTEGER DEFAULT 0, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
    """)
    for table in ("students", "admin"):
        for row in conn.execute(f"SELECT id,password FROM {table}").fetchall():
            if row["password"] and not row["password"].startswith(("$2a$", "$2b$", "$2y$")):
                conn.execute(f"UPDATE {table} SET password=? WHERE id=?", (hash_password(row["password"]), row["id"]))
    conn.commit(); conn.close()


migrate()


def save_image(file, prefix):
    if not file or not file.filename:
        return None
    ext = file.filename.rsplit(".", 1)[-1].lower() if "." in file.filename else ""
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        raise ValueError("Use PNG, JPG, JPEG, or WEBP images only.")
    name = secure_filename(f"{prefix}_{secrets.token_hex(5)}_{file.filename}")
    file.save(UPLOAD_FOLDER / name)
    return name


def role_required(role):
    def decorator(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            key = "student_id" if role == "student" else "admin_id"
            if key not in session:
                return redirect(url_for("login" if role == "student" else "admin_login"))
            return fn(*args, **kwargs)
        return wrapped
    return decorator


def pass_state(row):
    if not row: return None
    if row["status"] != "Approved": return row["status"]
    try:
        if row["valid_till"] and datetime.strptime(row["valid_till"], "%d %b %Y").date() < date.today(): return "Expired"
    except (ValueError, TypeError): pass
    return "Active"


def stats(conn):
    total = conn.execute("SELECT COUNT(*) FROM students").fetchone()[0]
    pending = conn.execute("SELECT COUNT(*) FROM bus_pass WHERE status='Pending'").fetchone()[0]
    approved = conn.execute("SELECT COUNT(*) FROM bus_pass WHERE status='Approved'").fetchone()[0]
    expired = 0
    for row in conn.execute("SELECT valid_till FROM bus_pass WHERE status='Approved'"):
        try: expired += bool(row["valid_till"] and datetime.strptime(row["valid_till"], "%d %b %Y").date() < date.today())
        except (ValueError, TypeError): pass
    return {"students": total, "pending": pending, "approved": approved, "active": approved - expired, "expired": expired, "buses": conn.execute("SELECT COUNT(*) FROM buses").fetchone()[0], "routes": conn.execute("SELECT COUNT(*) FROM routes").fetchone()[0]}


def notify(kind, title, message, user_id=None, user_type="student"):
    conn = db(); conn.execute("INSERT INTO notifications(user_type,user_id,kind,title,message) VALUES (?,?,?,?,?)", (user_type, user_id, kind, title, message)); conn.commit(); conn.close()


@app.context_processor
def shared_context():
    return {"current_year": date.today().year, "logged_student": session.get("student_name"), "logged_admin": session.get("admin_username")}


@app.route("/uploads/<filename>")
def uploaded_file(filename): return send_from_directory(UPLOAD_FOLDER, filename)


@app.route("/")
def home(): return render_template("index.html")


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        fields = {key: request.form.get(key, "").strip() for key in ("fullname", "regno", "email", "phone", "department", "year")}
        password, confirm = request.form.get("password", ""), request.form.get("confirm_password", "")
        if password != confirm: return render_template("register.html", error="Passwords do not match.", form=fields)
        if len(password) < 8: return render_template("register.html", error="Use at least 8 characters for your password.", form=fields)
        try: photo = save_image(request.files.get("photo"), fields["regno"])
        except ValueError as exc: return render_template("register.html", error=str(exc), form=fields)
        conn = db()
        try:
            if conn.execute("SELECT 1 FROM students WHERE reg_no=? OR email=?", (fields["regno"], fields["email"])).fetchone():
                return render_template("register.html", error="Register number or email already exists.", form=fields)
            conn.execute("INSERT INTO students(full_name,reg_no,email,phone,department,year,password,photo_path) VALUES(?,?,?,?,?,?,?,?)", (*fields.values(), hash_password(password), photo)); conn.commit()
        finally: conn.close()
        session["toast"] = {"kind":"success", "title":"Account created", "message":"Your student account is ready. Sign in to continue."}
        return redirect(url_for("login"))
    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username, password = request.form.get("username", "").strip(), request.form.get("password", "")
        conn = db(); student = conn.execute("SELECT * FROM students WHERE reg_no=? OR email=?", (username, username)).fetchone(); conn.close()
        if student and check_password(password, student["password"]):
            session.clear(); session.update(student_id=student["id"], student_name=student["full_name"]); notify("login", "Welcome back", f"Signed in successfully at {datetime.now():%H:%M}.", student["id"]); return redirect(url_for("student_dashboard"))
        return render_template("login.html", error="The credentials did not match our records.")
    return render_template("login.html", toast=session.pop("toast", None))


@app.route("/admin-login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        username, password = request.form.get("username", "").strip(), request.form.get("password", "")
        conn = db(); admin = conn.execute("SELECT * FROM admin WHERE username=?", (username,)).fetchone(); conn.close()
        if admin and check_password(password, admin["password"]):
            session.clear(); session.update(admin_id=admin["id"], admin_username=admin["username"]); return redirect(url_for("admin_dashboard"))
        return render_template("login.html", is_admin=True, error="The administrator credentials did not match.")
    return render_template("login.html", is_admin=True)


@app.route("/dashboard")
@role_required("student")
def dashboard_redirect(): return redirect(url_for("student_dashboard"))


@app.route("/student/dashboard")
@role_required("student")
def student_dashboard():
    conn = db(); student = conn.execute("SELECT * FROM students WHERE id=?", (session["student_id"],)).fetchone(); p = conn.execute("""SELECT bus_pass.*,routes.route_code,routes.route_name,routes.bus_id,buses.bus_number,buses.driver_name,buses.driver_phone FROM bus_pass JOIN routes ON bus_pass.route_id=routes.id LEFT JOIN buses ON routes.bus_id=buses.id WHERE student_id=? ORDER BY applied_at DESC LIMIT 1""", (session["student_id"],)).fetchone(); notices = conn.execute("SELECT * FROM notices ORDER BY posted_at DESC LIMIT 4").fetchall(); unread = conn.execute("SELECT COUNT(*) FROM notifications WHERE user_type='student' AND (user_id=? OR user_id IS NULL) AND is_read=0", (session["student_id"],)).fetchone()[0]; s = stats(conn); conn.close(); return render_template("student/dashboard.html", student=student, my_pass=p, pass_state=pass_state(p), notices=notices, stats=s, unread=unread)


@app.route("/student/pass")
@role_required("student")
def student_pass():
    conn = db(); p = conn.execute("""SELECT bus_pass.*,routes.route_code,routes.route_name,buses.bus_number,buses.driver_name FROM bus_pass JOIN routes ON bus_pass.route_id=routes.id LEFT JOIN buses ON routes.bus_id=buses.id WHERE student_id=? ORDER BY applied_at DESC LIMIT 1""", (session["student_id"],)).fetchone(); student = conn.execute("SELECT * FROM students WHERE id=?", (session["student_id"],)).fetchone(); conn.close(); return render_template("student/pass.html", student=student, my_pass=p, pass_state=pass_state(p))


@app.route("/student/routes")
@role_required("student")
def student_routes():
    conn = db(); routes = conn.execute("SELECT routes.*,buses.bus_number,buses.driver_name FROM routes LEFT JOIN buses ON routes.bus_id=buses.id ORDER BY route_code").fetchall(); route_id = request.args.get("route_id", type=int); selected = None; stops=[]; location=None
    if route_id:
        selected = conn.execute("SELECT routes.*,buses.bus_number,buses.driver_name FROM routes LEFT JOIN buses ON routes.bus_id=buses.id WHERE routes.id=?", (route_id,)).fetchone(); stops = conn.execute("SELECT * FROM route_stops WHERE route_id=? ORDER BY stop_order", (route_id,)).fetchall()
        if selected and selected["bus_id"]: location = conn.execute("SELECT * FROM bus_locations WHERE bus_id=? ORDER BY updated_at DESC LIMIT 1", (selected["bus_id"],)).fetchone()
    conn.close(); return render_template("student/routes.html", routes=routes, selected=selected, stops=stops, location=location)


@app.route("/student/apply", methods=["GET", "POST"])
@role_required("student")
def student_apply():
    conn = db()
    if request.method == "POST":
        route_id, boarding, duration = request.form.get("route"), request.form.get("boarding_point", "").strip(), request.form.get("duration")
        available_routes = conn.execute("SELECT routes.*,buses.bus_number FROM routes LEFT JOIN buses ON routes.bus_id=buses.id ORDER BY route_code").fetchall()
        if not route_id or not boarding or duration not in ("1 Semester", "Full Year"): conn.close(); return render_template("student/apply.html", routes=available_routes, error="Complete every required field.")
        try: photo = save_image(request.files.get("photo"), f"pass_{session['student_id']}")
        except ValueError as exc: conn.close(); return render_template("student/apply.html", routes=available_routes, error=str(exc))
        months = 6 if duration == "1 Semester" else 12; valid_from=date.today().strftime("%d %b %Y"); valid_till=(date.today()+timedelta(days=30*months)).strftime("%d %b %Y")
        conn.execute("INSERT INTO bus_pass(student_id,route_id,boarding_point,duration,status,valid_from,valid_till,photo_path) VALUES(?,?,?,?,?,?,?,?)", (session["student_id"],route_id,boarding,duration,"Pending",valid_from,valid_till,photo)); conn.commit(); conn.close(); notify("pass", "Application submitted", "Your pass is waiting for admin review.", session["student_id"]); return redirect(url_for("student_pass"))
    routes=conn.execute("SELECT routes.*,buses.bus_number FROM routes LEFT JOIN buses ON routes.bus_id=buses.id ORDER BY route_code").fetchall(); conn.close(); return render_template("student/apply.html", routes=routes)


@app.route("/student/notices")
@role_required("student")
def student_notices():
    conn=db(); notices=conn.execute("SELECT * FROM notices ORDER BY posted_at DESC").fetchall(); notifications=conn.execute("SELECT * FROM notifications WHERE user_type='student' AND (user_id=? OR user_id IS NULL) ORDER BY created_at DESC LIMIT 20", (session["student_id"],)).fetchall(); conn.execute("UPDATE notifications SET is_read=1 WHERE user_type='student' AND (user_id=? OR user_id IS NULL)", (session["student_id"],)); conn.commit(); conn.close(); return render_template("student/notices.html", notices=notices, notifications=notifications)


@app.route("/student/profile", methods=["GET", "POST"])
@role_required("student")
def student_profile():
    conn=db(); student=conn.execute("SELECT * FROM students WHERE id=?", (session["student_id"],)).fetchone()
    if request.method=="POST":
        values=[request.form.get(k," ").strip() for k in ("full_name","email","phone","department","year")]
        if conn.execute("SELECT 1 FROM students WHERE email=? AND id<>?", (values[1],session["student_id"])).fetchone(): conn.close(); return render_template("student/profile.html", student=student, error="That email is already in use.")
        try: photo=save_image(request.files.get("photo"), f"profile_{session['student_id']}")
        except ValueError as exc: conn.close(); return render_template("student/profile.html", student=student, error=str(exc))
        query="UPDATE students SET full_name=?,email=?,phone=?,department=?,year=?"; args=values
        if photo: query+=",photo_path=?"; args.append(photo)
        conn.execute(query+" WHERE id=?", (*args,session["student_id"])); conn.commit(); conn.close(); session["student_name"]=values[0]; notify("profile","Profile updated","Your profile changes were saved.",session["student_id"]); return redirect(url_for("student_profile"))
    conn.close(); return render_template("student/profile.html", student=student)


@app.route("/student/settings")
@role_required("student")
def student_settings(): return render_template("student/settings.html")


@app.route("/download-pass")
@role_required("student")
def download_pass():
    conn=db(); p=conn.execute("""SELECT bus_pass.*,students.full_name,students.reg_no,students.department,students.year,students.photo_path,routes.route_code,routes.route_name,buses.bus_number FROM bus_pass JOIN students ON bus_pass.student_id=students.id JOIN routes ON bus_pass.route_id=routes.id LEFT JOIN buses ON routes.bus_id=buses.id WHERE student_id=? AND status='Approved' ORDER BY applied_at DESC LIMIT 1""", (session["student_id"],)).fetchone(); conn.close()
    if not p or pass_state(p)!="Active": return redirect(url_for("student_pass"))
    buf=io.BytesIO(); pdf=canvas.Canvas(buf,pagesize=A4); w,h=A4; x,y,cw,ch=55,h-500,w-110,400; pdf.setStrokeColor(colors.HexColor('#35d1c5')); pdf.roundRect(x,y,cw,ch,14,1,0); pdf.setFillColor(colors.HexColor('#0f2747')); pdf.roundRect(x,y+ch-60,cw,60,14,0,1); pdf.setFillColor(colors.white); pdf.setFont('Helvetica-Bold',18); pdf.drawCentredString(w/2,y+ch-38,'SMART COLLEGE BUS PASS'); photo=UPLOAD_FOLDER/p['photo_path'] if p['photo_path'] else None; qr=BASE_DIR/'static'/p['qr_code_path'] if p['qr_code_path'] else None
    if photo and photo.exists(): pdf.drawImage(ImageReader(photo),x+28,y+ch-180,100,100,preserveAspectRatio=True)
    if qr and qr.exists(): pdf.drawImage(ImageReader(qr),x+cw-130,y+ch-180,100,100)
    pdf.setFillColor(colors.HexColor('#0f172a')); pdf.setFont('Helvetica-Bold',16); pdf.drawString(x+28,y+ch-210,p['full_name']); pdf.setFont('Helvetica',11); ly=y+ch-235
    for line in [f"Register No: {p['reg_no']}",f"Department: {p['department']} — Year {p['year']}",f"Bus: {p['bus_number'] or 'Not assigned'}",f"Route: {p['route_code']} — {p['route_name']}",f"Boarding: {p['boarding_point']}",f"Valid: {p['valid_from']} to {p['valid_till']}","Status: Active"]: pdf.drawString(x+28,ly,line); ly-=20
    pdf.save(); buf.seek(0); return send_file(buf,mimetype='application/pdf',as_attachment=True,download_name=f"BusPass_{p['reg_no']}.pdf")


@app.route("/admin-dashboard")
@role_required("admin")
def admin_dashboard(): return redirect(url_for("admin_overview"))


@app.route("/admin")
@role_required("admin")
def admin_overview():
    conn=db(); data=stats(conn); recent=conn.execute("SELECT bus_pass.*,students.full_name,students.reg_no,routes.route_code FROM bus_pass JOIN students ON bus_pass.student_id=students.id JOIN routes ON bus_pass.route_id=routes.id ORDER BY applied_at DESC LIMIT 6").fetchall(); locations=conn.execute("SELECT bus_locations.*,buses.bus_number FROM bus_locations JOIN buses ON bus_locations.bus_id=buses.id WHERE bus_locations.id IN (SELECT MAX(id) FROM bus_locations GROUP BY bus_id)").fetchall(); conn.close(); return render_template("admin/dashboard.html", stats=data, recent=recent, locations=locations)


@app.route("/admin/applications")
@role_required("admin")
def admin_applications():
    q=request.args.get("q","").strip(); status=request.args.get("status",""); conn=db(); clauses=[]; args=[]
    if q: clauses.append("(students.full_name LIKE ? OR students.reg_no LIKE ? OR students.email LIKE ? OR CAST(bus_pass.id AS TEXT) LIKE ?)"); args += [f"%{q}%"]*4
    if status in ("Pending","Approved","Rejected"): clauses.append("bus_pass.status=?"); args.append(status)
    where=" WHERE "+" AND ".join(clauses) if clauses else ""; applications=conn.execute(f"SELECT bus_pass.*,students.full_name,students.reg_no,students.email,routes.route_code,routes.route_name,buses.bus_number FROM bus_pass JOIN students ON bus_pass.student_id=students.id JOIN routes ON bus_pass.route_id=routes.id LEFT JOIN buses ON routes.bus_id=buses.id{where} ORDER BY applied_at DESC",args).fetchall(); conn.close(); return render_template("admin/applications.html", applications=applications, status=status, q=q)


@app.get("/approve-application/<int:app_id>")
@role_required("admin")
def approve_application(app_id):
    conn = db(); row = conn.execute("SELECT id FROM bus_pass WHERE id=?", (app_id,)).fetchone()
    if not row: conn.close(); abort(404)
    conn.execute("UPDATE bus_pass SET status='Approved' WHERE id=?", (app_id,))
    verify_url = url_for("verify_pass", pass_id=app_id, _external=True)
    qrcode.make(verify_url).convert("RGB").save(QR_FOLDER / f"pass_{app_id}.png")
    conn.execute("UPDATE bus_pass SET qr_code_path=? WHERE id=?", (f"qrcodes/pass_{app_id}.png", app_id)); conn.commit()
    student = conn.execute("SELECT student_id FROM bus_pass WHERE id=?", (app_id,)).fetchone(); conn.close()
    if student: notify("pass", "Pass approved", f"Pass #{app_id} is now ready to verify.", student["student_id"])
    return redirect(url_for("admin_applications"))


@app.get("/reject-application/<int:app_id>")
@role_required("admin")
def reject_application(app_id):
    conn=db(); row=conn.execute("SELECT student_id FROM bus_pass WHERE id=?",(app_id,)).fetchone(); conn.execute("UPDATE bus_pass SET status='Rejected' WHERE id=?",(app_id,)); conn.commit(); conn.close()
    if row: notify("pass", "Pass application updated", f"Pass #{app_id} was not approved.", row["student_id"])
    return redirect(url_for("admin_applications"))


@app.route("/admin/students")
@role_required("admin")
def admin_students():
    q=request.args.get("q","").strip(); conn=db(); students=conn.execute("SELECT * FROM students WHERE full_name LIKE ? OR reg_no LIKE ? OR email LIKE ? ORDER BY full_name", (f"%{q}%",f"%{q}%",f"%{q}%")).fetchall(); conn.close(); return render_template("admin/students.html",students=students,q=q)


@app.route("/admin/buses", methods=["GET","POST"])
@role_required("admin")
def admin_buses():
    conn=db()
    if request.method=="POST":
        bus_id=request.form.get("bus_id"); values=[request.form.get(k,"").strip() for k in ("bus_number","registration_no","driver_name","driver_phone","capacity","status")]
        try: driver,bus=save_image(request.files.get("driver_photo"),'driver'),save_image(request.files.get("bus_photo"),'bus')
        except ValueError as exc: conn.close(); return render_template("admin/buses.html",buses=[],error=str(exc))
        if bus_id:
            fields="bus_number=?,registration_no=?,driver_name=?,driver_phone=?,capacity=?,status=?"; args=list(values)
            if driver: fields+=",driver_photo_path=?"; args.append(driver)
            if bus: fields+=",bus_photo_path=?"; args.append(bus)
            conn.execute(f"UPDATE buses SET {fields} WHERE id=?",(*args,bus_id))
        else: conn.execute("INSERT INTO buses(bus_number,registration_no,driver_name,driver_phone,capacity,status,driver_photo_path,bus_photo_path) VALUES(?,?,?,?,?,?,?,?)",(*values,driver,bus))
        conn.commit(); conn.close(); notify("admin","Bus saved","Bus information was updated.",None,"admin"); return redirect(url_for("admin_buses"))
    buses=conn.execute("SELECT buses.*,routes.route_code FROM buses LEFT JOIN routes ON routes.bus_id=buses.id ORDER BY bus_number").fetchall(); conn.close(); return render_template("admin/buses.html",buses=buses)


@app.post("/admin/buses/<int:bus_id>/delete")
@role_required("admin")
def delete_bus(bus_id):
    conn=db(); conn.execute("UPDATE routes SET bus_id=NULL WHERE bus_id=?",(bus_id,)); conn.execute("DELETE FROM buses WHERE id=?",(bus_id,)); conn.commit(); conn.close(); return redirect(url_for("admin_buses"))


@app.route("/admin/routes", methods=["GET","POST"])
@role_required("admin")
def admin_routes():
    conn=db()
    if request.method=="POST":
        route_id=request.form.get("route_id"); values=[request.form.get(k,"").strip() for k in ("route_code","route_name","bus_id","total_time","status")]; stops=request.form.get("stops","")
        if route_id: conn.execute("UPDATE routes SET route_code=?,route_name=?,bus_id=?,total_time=?,status=? WHERE id=?",(*values,route_id)); rid=route_id; conn.execute("DELETE FROM route_stops WHERE route_id=?",(rid,))
        else: rid=conn.execute("INSERT INTO routes(route_code,route_name,bus_id,total_time,status) VALUES(?,?,?,?,?)",(*values,)).lastrowid
        for order,line in enumerate(stops.splitlines(),1):
            parts=[x.strip() for x in line.split('|')];
            if parts[0]: conn.execute("INSERT INTO route_stops(route_id,stop_name,stop_order,arrival_time) VALUES(?,?,?,?)",(rid,parts[0],order,parts[1] if len(parts)>1 else ""))
        conn.commit(); conn.close(); return redirect(url_for("admin_routes"))
    routes=conn.execute("SELECT routes.*,buses.bus_number FROM routes LEFT JOIN buses ON routes.bus_id=buses.id ORDER BY route_code").fetchall(); buses=conn.execute("SELECT * FROM buses ORDER BY bus_number").fetchall(); conn.close(); return render_template("admin/routes.html",routes=routes,buses=buses)


@app.post("/admin/routes/<int:route_id>/delete")
@role_required("admin")
def delete_route(route_id):
    conn=db()
    if conn.execute("SELECT 1 FROM bus_pass WHERE route_id=?",(route_id,)).fetchone(): conn.close(); flash("This route is used by a pass and cannot be deleted.","error"); return redirect(url_for("admin_routes"))
    conn.execute("DELETE FROM route_stops WHERE route_id=?",(route_id,)); conn.execute("DELETE FROM routes WHERE id=?",(route_id,)); conn.commit(); conn.close(); return redirect(url_for("admin_routes"))


@app.route("/admin/notices", methods=["GET","POST"])
@role_required("admin")
def admin_notices():
    conn=db()
    if request.method=="POST":
        nid=request.form.get("notice_id"); title=request.form.get("title","").strip(); message=request.form.get("details","").strip()
        if not title or not message: conn.close(); return render_template("admin/notices.html", notices=[], error="Title and message are required.")
        if nid: conn.execute("UPDATE notices SET title=?,details=? WHERE id=?",(title,message,nid))
        else: conn.execute("INSERT INTO notices(title,details) VALUES(?,?)",(title,message))
        conn.commit(); conn.close(); notify("notice","New campus notice",title,None,"student"); return redirect(url_for("admin_notices"))
    notices=conn.execute("SELECT * FROM notices ORDER BY posted_at DESC").fetchall(); conn.close(); return render_template("admin/notices.html",notices=notices)


@app.post("/admin/notices/<int:notice_id>/delete")
@role_required("admin")
def delete_notice(notice_id):
    conn=db(); conn.execute("DELETE FROM notices WHERE id=?",(notice_id,)); conn.commit(); conn.close(); return redirect(url_for("admin_notices"))


@app.route("/admin/verification-history")
@role_required("admin")
def verification_history():
    conn=db(); history=conn.execute("SELECT verification_history.*,bus_pass.id AS pass_number FROM verification_history LEFT JOIN bus_pass ON bus_pass.id=verification_history.pass_id ORDER BY verified_at DESC").fetchall(); conn.close(); return render_template("admin/history.html",history=history)


@app.route("/admin/tracking")
@role_required("admin")
def admin_tracking():
    conn=db(); buses=conn.execute("SELECT * FROM buses ORDER BY bus_number").fetchall(); locations=conn.execute("SELECT bus_locations.*,buses.bus_number FROM bus_locations JOIN buses ON bus_locations.bus_id=buses.id WHERE bus_locations.id IN (SELECT MAX(id) FROM bus_locations GROUP BY bus_id)").fetchall(); conn.close(); return render_template("admin/tracking.html",buses=buses,locations=locations)


@app.route("/driver/tracking")
def driver_tracking(): return render_template("driver_tracking.html", buses=db().execute("SELECT * FROM buses ORDER BY bus_number").fetchall())


@app.post("/api/buses/<int:bus_id>/location")
def update_location(bus_id):
    authorized = "admin_id" in session or request.headers.get("X-Driver-Token") == os.environ.get("SMARTBUS_DRIVER_TOKEN")
    if not authorized: return jsonify(error="Driver token or admin session required"), 401
    payload=request.get_json(silent=True) or request.form
    try: lat=float(payload.get("latitude")); lng=float(payload.get("longitude")); speed=float(payload.get("speed",0)); heading=float(payload.get("heading",0)); accuracy=float(payload.get("accuracy",0)); current_stop=payload.get("current_stop_id") or None; next_stop=payload.get("next_stop_id") or None
    except (TypeError,ValueError): return jsonify(error="latitude and longitude are required"), 400
    mode=payload.get("tracking_mode","gps")
    conn=db(); conn.execute("INSERT INTO bus_locations(bus_id,latitude,longitude,speed,heading,accuracy,current_stop_id,next_stop_id,tracking_mode) VALUES(?,?,?,?,?,?,?,?,?)",(bus_id,lat,lng,speed,heading,accuracy,current_stop,next_stop,mode)); conn.commit(); conn.close(); return jsonify(ok=True,updated_at=datetime.now().isoformat(timespec="seconds"))


@app.get("/api/buses/<int:bus_id>/location")
def get_location(bus_id):
    conn=db(); row=conn.execute("SELECT bus_locations.*,buses.bus_number FROM bus_locations JOIN buses ON bus_locations.bus_id=buses.id WHERE bus_id=? ORDER BY updated_at DESC LIMIT 1",(bus_id,)).fetchone(); conn.close(); return jsonify(dict(row) if row else {"available":False})


@app.route("/verify-pass/<int:pass_id>")
def verify_pass(pass_id):
    conn=db(); p=conn.execute("SELECT bus_pass.*,students.full_name,students.reg_no,students.department,students.year,students.photo_path,routes.route_code,routes.route_name,routes.bus_id,buses.bus_number,buses.driver_name FROM bus_pass JOIN students ON bus_pass.student_id=students.id JOIN routes ON bus_pass.route_id=routes.id LEFT JOIN buses ON routes.bus_id=buses.id WHERE bus_pass.id=?",(pass_id,)).fetchone(); result="INVALID"
    if p and p["status"]=="Approved" and pass_state(p)=="Active": result="VALID"
    elif p and pass_state(p)=="Expired": result="EXPIRED"
    conn.execute("INSERT INTO verification_history(pass_id,result,conductor,bus_id) VALUES(?,?,?,?)",(pass_id,result,session.get("admin_username") or "Conductor",p["bus_id"] if p else None)); conn.commit(); conn.close(); return render_template("verify_pass.html",pass_info=p,verification_status=result)


@app.route("/scan-pass")
def scan_pass(): return render_template("scan_pass.html")


@app.route("/logout")
def logout(): session.clear(); return redirect(url_for("home"))
if __name__ == "__main__": app.run(debug=True, host="0.0.0.0", port=5000)
