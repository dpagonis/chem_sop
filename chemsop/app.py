from datetime import timedelta, date, datetime, timezone
from flask import Flask, render_template, request, redirect, url_for, session, send_file, abort, after_this_request, jsonify, flash
import bcrypt 
import tempfile
import sqlite3
import os
import re
import json
import uuid

from chemical_safety import chemical

if __package__:
    from .database import db
    from .sop_utils import (
        migrate_procedure_chemsopv1,
        is_truthy,
        is_unreviewed,
        STANDARD_SOP_SECTIONS_v1,
    )
else:
    from database import db
    from sop_utils import (
        migrate_procedure_chemsopv1,
        is_truthy,
        is_unreviewed,
        STANDARD_SOP_SECTIONS_v1,
    )


from chemsop import __version__ as CHEMSOP_VERSION

app = Flask(__name__)
app.secret_key = "replace-this-with-a-random-secret-string"
app.permanent_session_lifetime = timedelta(hours=4)

ALLOWED_ROLES = ("faculty", "faculty_reviewer", "admin")

def natural_key(text):
    return [
        int(part) if part.isdigit() else part.lower()
        for part in re.split(r"(\d+)", text or "")
    ]



@app.route("/")
def home():
    cursor = db.cursor()
    cursor.execute("SELECT sop_id, course, title FROM sops")
    rows = cursor.fetchall()

    rows.sort(key=lambda r: (natural_key(r[1] or "Uncategorized"), natural_key(r[2])))

    courses = {}
    for sop_id, course, title in rows:
        course_name = course or "Uncategorized"
        courses.setdefault(course_name, []).append((sop_id, title))

    return render_template("main.html", courses=courses, version=CHEMSOP_VERSION)

# -------------------------------------------------------------------

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        password = request.form["password"]

        cursor = db.cursor()
        cursor.execute("SELECT name, pin_hash, role, id FROM users")
        users = cursor.fetchall()

        for name, pin_hash, role, id in users:
            if pin_hash and bcrypt.checkpw(password.encode("utf-8"), pin_hash.encode("utf-8")):
                session.permanent = True
                session["username"] = name
                session["role"] = role
                session["user_id"] = id
                return redirect(url_for("home"))

        return render_template("login.html", error="Invalid PIN")

    return render_template("login.html")

# -------------------------------------------------------------------

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("home"))

# -------------------------------------------------------------------

@app.route("/sop/<sop_id>")
def view_sop(sop_id):

    cursor = db.cursor()
    cursor.row_factory = sqlite3.Row
    cursor.execute("""
        SELECT sop_id, title, course, owner_name, owner_id, procedure, status,
               updated_at, version_major, version_minor, approved_procedure,
               submitted_at, approved_at, faculty_approved, last_reviewed_at,
               last_reviewed_by_name, approved_by_name, is_major_change
        FROM sops
        WHERE sop_id = ?
    """, (sop_id,))
    sop = cursor.fetchone()

    if sop is None:
        return "SOP not found", 404


    # figure out current approval status
    status = ""
    sop_status_value = sop["status"] or ""
    is_major_change = sop["is_major_change"] or ""
    last_reviewed_at = sop["last_reviewed_at"] or ""
    
    if sop_status_value == "approved":
        status = "Approved"
    elif sop_status_value == "draft":
        status = "Draft"
    elif sop_status_value == "submitted":
        if is_truthy(is_major_change) and is_unreviewed(last_reviewed_at):
            status = "Departmental review"
        elif (is_truthy(is_major_change) and not is_unreviewed(last_reviewed_at)) or not is_truthy(is_major_change):
            status = "Stockroom review"

    # get procedure, migrate off v0
    proc = sop["procedure"] or ""
    appr_proc = sop["approved_procedure"] or ""

    if len(appr_proc) == 0:
        procedure = migrate_procedure_chemsopv1(proc)
    else:
        procedure = migrate_procedure_chemsopv1(appr_proc)

    print(f"Loaded SOP {sop['sop_id']}: {sop['title']}")

    serialized = json.dumps(procedure)
    if serialized != proc:
        cursor = db.cursor()
        cursor.execute(
            "UPDATE sops SET procedure = ?, approved_procedure = '' WHERE sop_id = ?",
            (serialized, sop["sop_id"]),
        )
        db.commit()

        sop = dict(sop)
        sop["procedure"] = serialized
        sop["approved_procedure"] = ""

        print(f"converted {sop['sop_id']}")


    # parse reagent list, identify PHS
    popped_reagents = procedure.pop("Reagent list", {})
    reagents_dict = popped_reagents if isinstance(popped_reagents, dict) else {}

    chemical_dict = {}
    hasPHS = False
    for k,cid in reagents_dict.items():
        c = chemical(None,cid=cid)
        chemical_dict[k] = c
        if c.WSU_particularly_hazardous:
            hasPHS = True

    cursor.execute("""
        SELECT id, sop_id, user_id, user_name, user_role, comment, timestamp, resolved
        FROM sop_comments
        WHERE sop_id = ?
        ORDER BY timestamp ASC, id ASC
    """, (sop["sop_id"],))
    comments = [dict(row) for row in cursor.fetchall()]

    return render_template(
        "view_sop.html",
        sop=sop,
        procedure=procedure,
        chemical_dict=chemical_dict,
        hasPHS=hasPHS,
        status=status,
        comments=comments,
    )


# --------------------------------------------------------------------


@app.route("/download_db")
def download_db():
    if session.get("role") != "admin":
        abort(403)

    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db")
    tmp.close()

    backup_conn = sqlite3.connect(tmp.name)
    db.backup(backup_conn)
    backup_conn.close()

    @after_this_request
    def cleanup(response):
        try:
            os.remove(tmp.name)
        except OSError:
            pass
        return response

    filename = f"sop_backup_{date.today().isoformat()}.db"
    return send_file(tmp.name, as_attachment=True, download_name=filename)


# -------------------------------------------------------------

@app.route("/my_sops")
def my_sops():
    if "username" not in session:
        return redirect(url_for("login"))

    cursor = db.cursor()
    cursor.execute(
        "SELECT sop_id, course, title, status, is_major_change, submitted_at, last_reviewed_at FROM sops WHERE owner_name = ? ORDER BY course ASC, title ASC",
        (session["username"],)
    )
    rows = cursor.fetchall()

    rows.sort(key=lambda r: (natural_key(r[1] or "Uncategorized"), natural_key(r[2])))

    courses = {}
    status = ""
    for sop_id, course, title, sop_status_value, is_major_change, submitted_at, last_reviewed_at in rows:
        if sop_status_value == "approved":
            status = "Approved"
        elif sop_status_value == "draft":
            status = "Draft"
        elif sop_status_value == "submitted":
            if is_truthy(is_major_change) and is_unreviewed(last_reviewed_at):
                status = "Departmental review"
            elif (is_truthy(is_major_change) and not is_unreviewed(last_reviewed_at)) or not is_truthy(is_major_change):
                status = "Stockroom review"

        course_name = course or "Uncategorized"
        courses.setdefault(course_name, []).append((sop_id, title, status, submitted_at))

    return render_template("my_sops.html", courses=courses, version=CHEMSOP_VERSION)

# --------------------------------------------------------------------------------



@app.route("/faculty_review_sops")
def faculty_review_sops():
    if "username" not in session:
        return redirect(url_for("login"))

    cursor = db.cursor()
    cursor.execute(
        "SELECT sop_id, course, title, owner_name, is_major_change, submitted_at, last_reviewed_at FROM sops WHERE status = 'submitted' ORDER BY course ASC, title ASC"
    )
    rows = cursor.fetchall()

    rows.sort(key=lambda r: (natural_key(r[1] or "Uncategorized"), natural_key(r[2])))

    courses = {}
    for sop_id, course, title, owner_name, is_major_change, submitted_at, last_reviewed_at in rows:
        if is_truthy(is_major_change) and is_unreviewed(last_reviewed_at):
            course_name = course or "Uncategorized"
            courses.setdefault(course_name, []).append((sop_id, title, owner_name, submitted_at))

    return render_template("faculty_review_sops.html", courses=courses, version=CHEMSOP_VERSION)


@app.route("/stockroom_review_sops")
def stockroom_review_sops():
    if "username" not in session:
        return redirect(url_for("login"))

    cursor = db.cursor()
    cursor.execute(
        "SELECT sop_id, course, title, owner_name, is_major_change, submitted_at, last_reviewed_at FROM sops WHERE status = 'submitted' ORDER BY course ASC, title ASC"
    )
    rows = cursor.fetchall()

    rows.sort(key=lambda r: (natural_key(r[1] or "Uncategorized"), natural_key(r[2])))

    courses = {}
    for sop_id, course, title, owner_name, is_major_change, submitted_at, last_reviewed_at in rows:
        if (is_truthy(is_major_change) and not is_unreviewed(last_reviewed_at)) or not is_truthy(is_major_change):
            course_name = course or "Uncategorized"
            courses.setdefault(course_name, []).append((sop_id, title, owner_name, submitted_at))

    return render_template("faculty_review_sops.html", courses=courses, version=CHEMSOP_VERSION)

# --------------------------------------------------------------------------------

@app.route("/edit_sop/<sop_id>")
def edit_sop(sop_id):
    
    cursor = db.cursor()
    cursor.row_factory = sqlite3.Row
    cursor.execute("SELECT * FROM sops WHERE sop_id = ?", (sop_id,))
    sop = cursor.fetchone()

    sop = dict(sop)
    if sop["status"] == 'approved':
        sop["is_major_change"] = 1

    procedure = json.loads(sop["procedure"]) if sop["procedure"] else {}
    
    popped_reagents = procedure.pop("Reagent list", {})
    reagents_dict = popped_reagents if isinstance(popped_reagents, dict) else {}

    chemicals_dict = {}
    for k, cid in reagents_dict.items():
        if cid:
            c = chemical(None,cid=cid)
            chemicals_dict[k] = (c.full_name, c.IUPAC_name, cid)
        else:
            chemicals_dict[k] = (k, "", None)

    # get users list
    cursor = db.cursor()
    cursor.execute("SELECT name FROM users ORDER BY name COLLATE NOCASE ASC")
    users = [row[0] for row in cursor.fetchall()]

    return render_template("edit_sop.html", sop=sop, procedure=procedure, users=users, chemicals_dict=chemicals_dict)

# --------------------------------------------------------------------------------

RESERVED_FORM_FIELDS = {
    "title",
    "owner_name",
    "course",
    "is_major_change",
    "reagent_name",
    "pubchem_search",
    "reagent_cid",
    "action"
}


@app.route("/sop/<sop_id>/save", methods=["POST"])
def save_sop(sop_id):
    
    row = db.execute("SELECT * FROM sops WHERE sop_id = ?", (sop_id,)).fetchone()
    if row is None:
        abort(404)

    sop = dict(row)

    if session.get("role") != "admin" and session.get("username") != sop.get("owner_name"):
        abort(403)

    # 1. Core metadata
    title = request.form.get("title", "").strip()
    owner_name = request.form.get("owner_name", "").strip()
    owner_id = sop.get("owner_id")

    course = request.form.get("course", "").strip() or None

    if owner_name != sop.get("owner_name"):
        user_row = db.execute(
            "SELECT id FROM users WHERE name = ?", (owner_name,)
        ).fetchone()
        if user_row is None:
            abort(400)  # Invalid owner submitted
        owner_id = user_row["id"]

    is_major_change = 1 if request.form.get("is_major_change") == "1" else 0
    action = request.form.get("action", "draft")

    # Either choice pulls a previously approved SOP out of "approved" status
    new_status = "submitted" if action == "submit" else "draft"

    # 2. Rebuild Reagent list dict ({display_name: cid_or_None}), skipping blank rows
    reagent_names = request.form.getlist("reagent_name")
    reagent_cids = request.form.getlist("reagent_cid")

    reagents_dict = {}
    for name, cid in zip(reagent_names, reagent_cids):
        clean_name = name.strip()
        if not clean_name:
            continue
        clean_cid = cid.strip()
        reagents_dict[clean_name] = int(clean_cid) if clean_cid.isdigit() else None

    # 3. Rebuild procedure JSON while preserving existing section order
    existing_procedure = json.loads(sop["procedure"]) if sop.get("procedure") else {}
    if not isinstance(existing_procedure, dict):
        existing_procedure = {}

    def clean_quill_html(raw_html):
        html = (raw_html or "").strip()
        return "" if html in ("<p></p>", "<p><br></p>") else html

    updated_procedure = {}
    for section in existing_procedure:
        if section == "Reagent list":
            updated_procedure[section] = reagents_dict
        elif section in request.form:
            updated_procedure[section] = clean_quill_html(request.form.get(section))
        else:
            updated_procedure[section] = existing_procedure[section]

    # Ensure Reagent list is saved even if it wasn't a key in existing_procedure
    if "Reagent list" not in updated_procedure:
        updated_procedure["Reagent list"] = reagents_dict

    # Capture any additional section textareas submitted by the form
    for field_name, value in request.form.items():
        if field_name not in RESERVED_FORM_FIELDS and field_name not in updated_procedure:
            updated_procedure[field_name] = clean_quill_html(value)

    # 4. Persist to SQLite
    db.execute(
        """
        UPDATE sops
        SET title = ?,
            owner_name = ?,
            owner_id = ?,
            course = ?,
            is_major_change = ?,
            status = ?,
            procedure = ?,
            updated_at = CURRENT_TIMESTAMP,
            submitted_at = CASE
                WHEN ? = 'submit' THEN CURRENT_TIMESTAMP
                ELSE submitted_at
            END,
            last_reviewed_at = CASE
                WHEN ? = 1 THEN NULL
                ELSE last_reviewed_at
            END
        WHERE sop_id = ?
        """,
        (
            title,
            owner_name,
            owner_id,
            course,
            is_major_change,
            new_status,
            json.dumps(updated_procedure),
            action,
            is_major_change,
            sop_id,
        ),
    )
    db.commit()

    return redirect(url_for("view_sop", sop_id=sop_id))


# ----------------------------------------------------------------------------------

@app.route("/sop/<sop_id>/delete", methods=["POST"])
def delete_sop(sop_id):
    
    row = db.execute("SELECT * FROM sops WHERE sop_id = ?", (sop_id,)).fetchone()
    if row is None:
        abort(404)

    sop = dict(row)

    if session.get("role") != "admin" and session.get("username") != sop.get("owner_name"):
        abort(403)

    db.execute("DELETE FROM sop_comments WHERE sop_id = ?", (sop_id,))
    db.execute("DELETE FROM sops WHERE sop_id = ?", (sop_id,))
    db.commit()

    return redirect(url_for("home"))


# -------------------------------------------------------



@app.route("/lookup_chemical", methods=["POST"])
def lookup_chemical():
    data = request.get_json(silent=True) or {}
    query = (data.get("query") or "").strip()
    if not query:
        return jsonify({"found": False})

    try:
        c = chemical(query)
        if c and c.cid:
            return jsonify({
                "found": True,
                "pubchem_name": c.full_name,
                "iupac_name": getattr(c, "IUPAC_name", "") or c.full_name,
                "cid": c.cid,
            })
    except Exception:
        pass

    return jsonify({"found": False})

# ----------------------------------------------------

@app.route("/sop/<sop_id>/approve_dept", methods=["POST"])
def approve_dept(sop_id):
    if "username" not in session:
        return redirect(url_for("login"))

    #check role/permissions
    if session.get("role") not in ['faculty_reviewer','admin']:
        abort(403) 

    db.execute(
        """
        UPDATE sops
        SET status = 'submitted',
            last_reviewed_at = CURRENT_TIMESTAMP,
            last_reviewed_by_name = ?
        WHERE sop_id = ?
        """,
        (session["username"], sop_id),
    )
    db.commit()

    return redirect(url_for("view_sop", sop_id=sop_id))

# ----------------------------------------------------

@app.route("/sop/<sop_id>/approve_stockroom", methods=["POST"])
def approve_stockroom(sop_id):
    if "username" not in session:
        return redirect(url_for("login"))

    #check role/permissions
    if session.get("role") not in ['lab_manager','admin']:
        abort(403) 

    db.execute(
        """
        UPDATE sops
        SET status = 'approved',
            approved_at = CURRENT_TIMESTAMP,
            approved_by_name = ?,
            is_major_change = 0
        WHERE sop_id = ?
        """,
        (session["username"], sop_id),
    )
    db.commit()

    return redirect(url_for("view_sop", sop_id=sop_id))

# ----------------------------------------------------

@app.route("/sop/<sop_id>/return_stockroom", methods=["POST"])
def return_stockroom(sop_id):
    if "username" not in session:
        return redirect(url_for("login"))

    #check role/permissions
    if session.get("role") not in ['lab_manager','admin']:
        abort(403) 

    db.execute(
        """
        UPDATE sops
        SET status = 'draft',
            is_major_change = 0
        WHERE sop_id = ?
        """,
        (sop_id,),
    )
    db.commit()

    return redirect(url_for("view_sop", sop_id=sop_id))

# ----------------------------------------------------

@app.route("/sop/<sop_id>/return_dept", methods=["POST"])
def return_dept(sop_id):
    if "username" not in session:
        return redirect(url_for("login"))

    #check role/permissions
    if session.get("role") not in ['faculty_reviewer','admin']:
        abort(403) 

    db.execute(
        """
        UPDATE sops
        SET status = 'draft',
            is_major_change = 1,
            "last_reviewed_at" = NULL,
            "last_reviewed_by_name" = ""
        WHERE sop_id = ?
        """,
        (sop_id,),
    )
    db.commit()

    return redirect(url_for("view_sop", sop_id=sop_id))


# ----------------------------------------------------


@app.route("/new_user", methods=["GET", "POST"])
def new_user():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        pin = request.form.get("pin", "")

        if not name or not pin:
            flash("Please enter both a name and a PIN.", "error")
            return render_template("new_user.html", name=name, version=CHEMSOP_VERSION)

        if len(pin) < 6:
            flash("PIN must be at least 6 characters.", "error")
            return render_template("new_user.html", name=name, version=CHEMSOP_VERSION)

        row = db.execute("SELECT COALESCE(MAX(id), 0) + 1 AS next_id FROM users").fetchone()
        next_id = row["next_id"] if isinstance(row, dict) or hasattr(row, "keys") else row[0]

        pin_hash = bcrypt.hashpw(pin.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")

        db.execute(
            """
            INSERT INTO users (id, name, pin_hash, role, created_at, approved_by)
            VALUES (?, ?, ?, 'faculty', CURRENT_TIMESTAMP, ?)
            """,
            (next_id, name, pin_hash, next_id),
        )
        db.commit()

        flash(f"User '{name}' created.", "success")
        return redirect(url_for("login"))

    return render_template("new_user.html", name="")


# ------------------------------------------------------------

@app.route("/manage_users", methods=["GET", "POST"])
def manage_users():
    if "username" not in session:
        return redirect(url_for("login"))

    if session.get("role") != "admin":
        abort(403)

    if request.method == "POST":
        action = request.form.get("action", "").strip()
        target_id_raw = request.form.get("user_id", "").strip()

        try:
            target_id = int(target_id_raw)
        except ValueError:
            flash("Invalid user selection.", "error")
            return redirect(url_for("manage_users"))

        target = db.execute(
            "SELECT id, name, role, created_at, approved_by FROM users WHERE id = ?",
            (target_id,),
        ).fetchone()

        if target is None:
            flash("User not found.", "error")
            return redirect(url_for("manage_users"))

        current_user_id = session.get("user_id")
        is_self = (
            current_user_id is not None and int(current_user_id) == target["id"]
        ) or (target["name"] == session.get("username"))

        if action == "update_role":
            new_role = request.form.get("role", "").strip()
            if new_role not in ALLOWED_ROLES:
                flash("Invalid role selected.", "error")
                return redirect(url_for("manage_users"))

            if is_self and new_role != "admin":
                flash("You cannot remove your own admin role.", "error")
                return redirect(url_for("manage_users"))

            if target["role"] == "admin" and new_role != "admin":
                admin_count = db.execute(
                    "SELECT COUNT(*) AS cnt FROM users WHERE role = 'admin'"
                ).fetchone()["cnt"]
                if admin_count <= 1:
                    flash("At least one admin account must remain.", "error")
                    return redirect(url_for("manage_users"))

            db.execute(
                "UPDATE users SET role = ? WHERE id = ?",
                (new_role, target_id),
            )
            db.commit()
            flash(f"Updated role for '{target['name']}' to {new_role}.", "success")

        elif action == "reset_password":
            new_pin = request.form.get("new_pin", "")
            if len(new_pin) < 6:
                flash("New PIN/password must be at least 6 characters.", "error")
                return redirect(url_for("manage_users"))

            pin_hash = bcrypt.hashpw(
                new_pin.encode("utf-8"), bcrypt.gensalt()
            ).decode("utf-8")

            db.execute(
                "UPDATE users SET pin_hash = ? WHERE id = ?",
                (pin_hash, target_id),
            )
            db.commit()
            flash(f"Updated password/PIN for '{target['name']}'.", "success")

        elif action == "delete_user":
            if is_self:
                flash("You cannot delete the account you are currently signed in with.", "error")
                return redirect(url_for("manage_users"))

            if target["role"] == "admin":
                admin_count = db.execute(
                    "SELECT COUNT(*) AS cnt FROM users WHERE role = 'admin'"
                ).fetchone()["cnt"]
                if admin_count <= 1:
                    flash("Cannot delete the last admin account.", "error")
                    return redirect(url_for("manage_users"))

            db.execute("DELETE FROM users WHERE id = ?", (target_id,))
            db.commit()
            flash(f"Deleted user '{target['name']}'.", "success")

        else:
            flash("Unknown action.", "error")

        return redirect(url_for("manage_users"))

    users = db.execute(
        """
        SELECT id, name, role, created_at, approved_by
        FROM users
        ORDER BY id ASC
        """
    ).fetchall()

    return render_template(
        "manage_users.html",
        users=users,
        allowed_roles=ALLOWED_ROLES
    )


# ------------------------------------------------------

@app.route("/sop/<sop_id>/comments", methods=["POST"])
def add_sop_comment(sop_id):
    # Replace with your app's auth check (e.g., Flask-Login current_user or session)
    if "username" not in session:
        flash("Please log in to post a comment.", "warning")
        return redirect(url_for("login", next=request.referrer or url_for("view_sop", sop_id=sop_id)))

    comment_text = (request.form.get("comment") or "").strip()
    if not comment_text:
        flash("Comment cannot be empty.", "warning")
        return redirect(url_for("view_sop", sop_id=sop_id) + "#sop-comments-section")

    cursor = db.cursor()
    cursor.row_factory = sqlite3.Row
    cursor.execute("SELECT sop_id FROM sops WHERE sop_id = ?", (sop_id,))
    sop = cursor.fetchone()
    if sop is None:
        return "SOP not found", 404

    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    user_name = session.get('username')
    user_role = session.get('role')

    cursor.execute("""
        INSERT INTO sop_comments (sop_id, user_id, user_name, user_role, comment, timestamp, resolved)
        VALUES (?, ?, ?, ?, ?, ?, 0)
    """, (
        sop["sop_id"],
        session.get("user_id"),
        user_name,
        user_role,
        comment_text,
        timestamp,
    ))
    db.commit()

    return redirect(url_for("view_sop", sop_id=sop["sop_id"]) + "#sop-comments-section")

# ----------------------------------------------------

@app.route("/sop/<sop_id>/comments/<int:comment_id>/toggle-resolved", methods=["POST"])
def toggle_comment_resolved(sop_id, comment_id):
    if "username" not in session:
        flash("Please log in first.", "warning")
        return redirect(url_for("view_sop", sop_id=sop_id) + "#sop-comments-section")

    cursor = db.cursor()
    cursor.row_factory = sqlite3.Row
    cursor.execute("SELECT sop_id, owner_id, owner_name FROM sops WHERE sop_id = ?", (sop_id,))
    sop = cursor.fetchone()
    if sop is None:
        return "SOP not found", 404

    is_admin = session.get("role") == "admin"
    is_owner = session.get('username') == str(sop["owner_name"])

    if not (is_admin or is_owner):
        flash("Only the SOP owner or an admin can resolve or reopen comments.", "error")
        return redirect(url_for("view_sop", sop_id=sop["sop_id"]) + "#sop-comments-section")

    cursor.execute("""
        SELECT id, resolved
        FROM sop_comments
        WHERE id = ? AND sop_id = ?
    """, (comment_id, sop["sop_id"]))
    comment_row = cursor.fetchone()
    if comment_row is None:
        return "Comment not found", 404

    new_resolved = 0 if comment_row["resolved"] else 1
    cursor.execute("""
        UPDATE sop_comments
        SET resolved = ?
        WHERE id = ? AND sop_id = ?
    """, (new_resolved, comment_id, sop["sop_id"]))
    db.commit()

    return redirect(url_for("view_sop", sop_id=sop["sop_id"]) + "#sop-comments-section")


# ------------------------------------------

def generate_sop_id():
    """Generate a unique SOP ID"""
    return f"SOP-{uuid.uuid4().hex[:8].upper()}"


@app.route("/sop/new", methods=["POST"])
def new_sop():
    if "username" not in session:
        flash("Please log in to create an SOP.", "warning")
        return redirect(url_for("login"))

    sop_id = generate_sop_id()
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    empty_dict = {}
    for k in STANDARD_SOP_SECTIONS_v1:
        empty_dict[k] = ""
    initial_procedure = json.dumps(empty_dict)

    owner_id = session.get("user_id")
    owner_name = session.get("username")

    cursor = db.cursor()
    cursor.execute(
        """
        INSERT INTO sops (
            sop_id, title, course, owner_name, owner_id,
            created_by_id, created_by_name,
            procedure, status, updated_at,
            version_major, version_minor, approved_procedure,
            submitted_at, approved_at, faculty_approved,
            last_reviewed_at, last_reviewed_by_name,
            approved_by_name, is_major_change
        )
        VALUES (
            ?, ?, ?, ?, ?,
            ?, ?,
            ?, ?, ?,
            ?, ?, ?,
            ?, ?, ?,
            ?, ?,
            ?, ?
        )
        """,
        (
            sop_id,
            "Untitled SOP",
            "",
            owner_name,
            owner_id,
            owner_id, #created_by_id
            owner_name,
            initial_procedure,
            "draft",
            now,
            None,          # version_major
            None,          # version_minor
            "",         # approved_procedure
            None,       # submitted_at
            None,       # approved_at
            0,          # faculty_approved
            None,       # last_reviewed_at
            "",         # last_reviewed_by_name
            "",         # approved_by_name
            1,          # is_major_change
        ),
    )
    db.commit()

    return redirect(url_for("edit_sop", sop_id=sop_id))


# -------------------------------------

def main():
    """Main entry point for the application"""
    app.run(debug=True, host='localhost', port=3000)

if __name__ == '__main__':
    main()
