"""HokieFit - CS4604 Group 12 final project.

Three kinds of users log in:
  * gym_user   (member)     - buys a membership, checks in/out of gyms, joins groups, signs up for classes
  * instructor              - everything a member can do + runs their own groups and classes
  * staff      (admin)      - everything + manages members, gyms, memberships, check-ins and other admins
Every page reads and writes the database through the SQL in this file.
"""
import os
import uuid
from functools import wraps

import psycopg
from flask import Flask, flash, g, jsonify, redirect, render_template, request, session, url_for
from psycopg import sql
from psycopg.rows import dict_row
from werkzeug.security import check_password_hash, generate_password_hash

from db import get_conn
from reports import REPORTS

app = Flask(__name__)
# The secret key signs the login cookie. It lives in .env so it is not on GitHub.
app.secret_key = os.getenv("SECRET_KEY") or "dev-only-change-me"
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"  # other sites can't submit our forms as a logged-in user

GYM_TZ = "America/New_York"
MIN_PASSWORD_LENGTH = 8
ROLE_NAMES = {"gym_user": "Member", "instructor": "Instructor", "staff": "Staff (admin)"}
DAY_NAMES = {"mon": "Monday", "tue": "Tuesday", "wed": "Wednesday", "thu": "Thursday",
             "fri": "Friday", "sat": "Saturday", "sun": "Sunday"}
DAYS = list(DAY_NAMES)

# Membership plans members can buy: price and how long they last
PLANS = {
    "daily":   {"label": "Day pass",      "price": 5.00,  "length": "0 days",   "about": "Today only"},
    "monthly": {"label": "Monthly",       "price": 25.00, "length": "1 month - 1 day", "about": "30 days of access"},
    "student": {"label": "Student",       "price": 0.00,  "length": "4 months - 1 day", "about": "Free for VT students, one semester"},
}


# ---------------------------------------------------------------------
# Small database helpers
# ---------------------------------------------------------------------
def query(text, params=None):
    """Run a SELECT and return a list of dicts."""
    with get_conn() as conn:
        cur = conn.cursor(row_factory=dict_row)
        cur.execute(text, params)
        return cur.fetchall()


def query_one(text, params=None):
    rows = query(text, params)
    return rows[0] if rows else None


def db_error(action, e):
    """Turns a database error into a message a normal user can read."""
    if isinstance(e, psycopg.errors.ForeignKeyViolation):
        flash(f"{action} failed: other records still use this one.", "error")
    elif isinstance(e, psycopg.errors.UniqueViolation):
        flash(f"{action} failed: that already exists.", "error")
    elif isinstance(e, psycopg.errors.CheckViolation):
        flash(f"{action} failed: some values are not allowed (check dates, times and numbers).", "error")
    else:
        flash(f"{action} failed: {e.diag.message_primary}", "error")


def back(default="home"):
    """Go back to the page the form was on."""
    return redirect(request.form.get("next") or request.referrer or url_for(default))


# ---------------------------------------------------------------------
# SQL
# ---------------------------------------------------------------------
SQL_ME = """
SELECT user_id, first_name, last_name, email, role FROM gym_user WHERE user_id = %(user_id)s::uuid;
"""

SQL_USER_LOGIN = """
SELECT u.user_id, u.email, u.role, l.password_hash
FROM gym_user u
JOIN user_login l ON l.user_id = u.user_id
WHERE lower(u.email) = lower(%(email)s);   -- emails are not case-sensitive
"""

SQL_UPDATE_LAST_LOGIN = """
UPDATE user_login SET last_login_at = now(), updated_at = now() WHERE user_id = %(user_id)s;
"""

SQL_EMAIL_TAKEN = "SELECT 1 FROM gym_user WHERE lower(email) = lower(%(email)s);"

SQL_CREATE_USER = """
INSERT INTO gym_user (first_name, last_name, email, phone_number, role)
VALUES (%(first_name)s, %(last_name)s, %(email)s, %(phone_number)s, %(role)s)
RETURNING user_id, email, role;
"""

# Creates the login if the user doesn't have one yet, otherwise changes the password
SQL_SET_PASSWORD = """
INSERT INTO user_login (user_id, password_hash)
VALUES (%(user_id)s, %(password_hash)s)
ON CONFLICT (user_id) DO UPDATE
SET password_hash = EXCLUDED.password_hash, updated_at = now();
"""

SQL_MY_ACCOUNT = """
SELECT u.first_name, u.last_name, u.email, u.phone_number, u.role, u.date_joined,
       l.password_hash, l.last_login_at
FROM gym_user u
JOIN user_login l ON l.user_id = u.user_id
WHERE u.user_id = %(user_id)s;
"""

SQL_UPDATE_PROFILE = """
UPDATE gym_user SET first_name = %(first_name)s, last_name = %(last_name)s, phone_number = %(phone_number)s
WHERE user_id = %(user_id)s;
"""

# Membership: a plan counts as current while it is active and not past its end date
SQL_CURRENT_PLAN = """
SELECT subscription_id, subscription_type, start_date, end_date, price,
       end_date - CURRENT_DATE AS days_left
FROM subscription
WHERE user_id = %(user_id)s::uuid AND status = 'active' AND end_date >= CURRENT_DATE
ORDER BY end_date DESC
LIMIT 1;
"""

SQL_PLAN_HISTORY = """
SELECT subscription_type, start_date, end_date, price,
       CASE WHEN status = 'active' AND end_date < CURRENT_DATE THEN 'expired' ELSE status END AS status
FROM subscription
WHERE user_id = %(user_id)s::uuid
ORDER BY start_date DESC, end_date DESC;
"""

SQL_BUY_PLAN = """
INSERT INTO subscription (user_id, subscription_type, start_date, end_date, status, price)
VALUES (%(user_id)s::uuid, %(type)s, CURRENT_DATE,
        (CURRENT_DATE + %(length)s::interval)::date, 'active', %(price)s);
"""

SQL_CANCEL_PLAN = """
UPDATE subscription SET status = 'cancelled'
WHERE user_id = %(user_id)s::uuid AND status = 'active' AND end_date >= CURRENT_DATE;
"""

# Mark old plans as expired so the table matches reality
SQL_EXPIRE_PLANS = """
UPDATE subscription SET status = 'expired' WHERE status = 'active' AND end_date < CURRENT_DATE;
"""

# Gyms and check-ins
SQL_LOCATIONS = """
SELECT
    l.location_id, l.name, l.address, l.capacity,
    COALESCE(occ.no_checked_in, 0)                                   AS no_checked_in,
    ROUND(100.0 * COALESCE(occ.no_checked_in, 0) / l.capacity, 1)    AS percent_full,
    h.open_time AS today_open_time, h.close_time AS today_close_time,
    COALESCE(h.is_closed, true)                                      AS closed_today,
    COALESCE(NOT h.is_closed AND n.ts::time >= h.open_time AND n.ts::time < h.close_time, false) AS is_open_now
FROM location l
CROSS JOIN (SELECT now() AT TIME ZONE %(tz)s AS ts) n
LEFT JOIN (SELECT location_id, COUNT(*) AS no_checked_in FROM session WHERE is_active GROUP BY location_id) occ
       ON occ.location_id = l.location_id
LEFT JOIN location_hours h ON h.location_id = l.location_id AND h.day_of_week = to_char(n.ts, 'dy')
ORDER BY l.name;
"""

SQL_LOCATION_HOURS = """
SELECT day_of_week, open_time, close_time, is_closed
FROM location_hours
WHERE location_id = %(location_id)s::uuid
ORDER BY array_position(ARRAY['mon','tue','wed','thu','fri','sat','sun']::varchar[], day_of_week);
"""

SQL_MY_ACTIVE_VISIT = """
SELECT s.session_id, s.check_in, l.name AS location_name,
       (now() AT TIME ZONE %(tz)s) - s.check_in AS so_far
FROM session s JOIN location l ON l.location_id = s.location_id
WHERE s.user_id = %(user_id)s::uuid AND s.is_active;
"""

# Locks the gym row so two people can't take the last spot at the same time
SQL_GYM_FOR_CHECKIN = """
SELECT l.name, l.capacity,
       (SELECT COUNT(*) FROM session s WHERE s.location_id = l.location_id AND s.is_active) AS inside
FROM location l WHERE l.location_id = %(location_id)s::uuid
FOR UPDATE;
"""

SQL_CHECK_IN = """
INSERT INTO session (user_id, location_id, date, check_in, is_active)
SELECT %(user_id)s::uuid, %(location_id)s::uuid, n.ts::date, n.ts, true
FROM (SELECT date_trunc('second', now() AT TIME ZONE %(tz)s) AS ts) n;
"""

# GREATEST makes sure check_out is after check_in even if you check out the same second
SQL_CHECK_OUT = """
UPDATE session
SET check_out = GREATEST(date_trunc('second', now() AT TIME ZONE %(tz)s), check_in + INTERVAL '1 second'),
    is_active = false
WHERE is_active AND {who}
RETURNING session_id;
"""

SQL_MY_VISITS = """
SELECT l.name AS location_name, s.check_in, s.check_out, s.duration, s.is_active
FROM session s JOIN location l ON l.location_id = s.location_id
WHERE s.user_id = %(user_id)s::uuid
ORDER BY s.check_in DESC
LIMIT 200;
"""

# Classes (activities)
SQL_ACTIVITIES = """
SELECT a.activity_id, a.name, a.description, a.start_time, a.end_time, a.capacity,
       g.name AS group_name, l.name AS location_name, l.address,
       i.first_name || ' ' || i.last_name AS instructor_name,
       COUNT(r.user_id) AS signed_up,
       COALESCE(BOOL_OR(r.user_id = %(user_id)s::uuid), false) AS is_registered,
       a.start_time <= (now() AT TIME ZONE %(tz)s) AS has_started
FROM activity a
JOIN gym_group g ON g.group_id = a.group_id
JOIN gym_user i  ON i.user_id = g.instructor_id
JOIN location l  ON l.location_id = a.location_id
LEFT JOIN registration r ON r.activity_id = a.activity_id
WHERE (%(show_past)s OR a.end_time >= (now() AT TIME ZONE %(tz)s))
GROUP BY a.activity_id, g.name, l.name, l.address, i.first_name, i.last_name
ORDER BY (a.start_time <= (now() AT TIME ZONE %(tz)s)), a.start_time;   -- upcoming first
"""

SQL_ACTIVITY_FOR_REGISTER = """
SELECT a.capacity, a.start_time <= (now() AT TIME ZONE %(tz)s) AS has_started,
       (SELECT COUNT(*) FROM registration r WHERE r.activity_id = a.activity_id) AS signed_up
FROM activity a
WHERE a.activity_id = %(activity_id)s::uuid
FOR UPDATE;
"""

SQL_REGISTER = """
INSERT INTO registration (user_id, activity_id) VALUES (%(user_id)s::uuid, %(activity_id)s::uuid)
ON CONFLICT DO NOTHING;
"""

SQL_UNREGISTER = """
DELETE FROM registration WHERE user_id = %(user_id)s::uuid AND activity_id = %(activity_id)s::uuid;
"""

SQL_MY_UPCOMING = """
SELECT a.name, a.start_time, l.name AS location_name
FROM registration r
JOIN activity a ON a.activity_id = r.activity_id
JOIN location l ON l.location_id = a.location_id
WHERE r.user_id = %(user_id)s::uuid AND a.start_time > (now() AT TIME ZONE %(tz)s)
ORDER BY a.start_time
LIMIT 5;
"""

# Groups
SQL_GROUPS = """
SELECT g.group_id, g.name, g.description, g.start_date,
       i.first_name || ' ' || i.last_name AS instructor_name,
       (SELECT COUNT(*) FROM gym_group_membership m WHERE m.group_id = g.group_id) AS members,
       (SELECT COUNT(*) FROM activity a WHERE a.group_id = g.group_id
          AND a.start_time > (now() AT TIME ZONE %(tz)s)) AS upcoming_classes,
       EXISTS (SELECT 1 FROM gym_group_membership m
               WHERE m.group_id = g.group_id AND m.user_id = %(user_id)s::uuid) AS is_member
FROM gym_group g
JOIN gym_user i ON i.user_id = g.instructor_id
ORDER BY g.name;
"""

SQL_JOIN_GROUP = """
INSERT INTO gym_group_membership (group_id, user_id) VALUES (%(group_id)s::uuid, %(user_id)s::uuid)
ON CONFLICT DO NOTHING;
"""

SQL_LEAVE_GROUP = """
DELETE FROM gym_group_membership WHERE group_id = %(group_id)s::uuid AND user_id = %(user_id)s::uuid;
"""

# Instructor pages. Staff see every group; instructors only see their own.
SQL_TEACH_GROUPS = """
SELECT g.group_id, g.name, g.description, g.start_date, g.instructor_id,
       i.first_name || ' ' || i.last_name AS instructor_name,
       (SELECT COUNT(*) FROM gym_group_membership m WHERE m.group_id = g.group_id) AS members
FROM gym_group g JOIN gym_user i ON i.user_id = g.instructor_id
WHERE %(is_staff)s OR g.instructor_id = %(user_id)s::uuid
ORDER BY g.name;
"""

SQL_TEACH_ACTIVITIES = """
SELECT a.activity_id, a.name, a.description, a.start_time, a.end_time, a.capacity,
       a.group_id, a.location_id, g.name AS group_name, l.name AS location_name,
       COUNT(r.user_id) AS signed_up,
       a.start_time <= (now() AT TIME ZONE %(tz)s) AS has_started
FROM activity a
JOIN gym_group g ON g.group_id = a.group_id
JOIN location l ON l.location_id = a.location_id
LEFT JOIN registration r ON r.activity_id = a.activity_id
WHERE (%(is_staff)s OR g.instructor_id = %(user_id)s::uuid)
  AND a.end_time >= (now() AT TIME ZONE %(tz)s) - INTERVAL '30 days'
GROUP BY a.activity_id, g.name, l.name
ORDER BY (a.start_time <= (now() AT TIME ZONE %(tz)s)), a.start_time;
"""

SQL_CAN_TEACH_GROUP = """
SELECT 1 FROM gym_group WHERE group_id = %(group_id)s::uuid
  AND (%(is_staff)s OR instructor_id = %(user_id)s::uuid);
"""

SQL_CAN_TEACH_ACTIVITY = """
SELECT 1 FROM activity a JOIN gym_group g ON g.group_id = a.group_id
WHERE a.activity_id = %(activity_id)s::uuid AND (%(is_staff)s OR g.instructor_id = %(user_id)s::uuid);
"""

SQL_ROSTER_ACTIVITY = """
SELECT u.user_id, u.first_name || ' ' || u.last_name AS name, u.email, r.registration_date AS since
FROM registration r JOIN gym_user u ON u.user_id = r.user_id
WHERE r.activity_id = %(id)s::uuid ORDER BY u.last_name, u.first_name;
"""

SQL_ROSTER_GROUP = """
SELECT u.user_id, u.first_name || ' ' || u.last_name AS name, u.email, m.joined_date AS since
FROM gym_group_membership m JOIN gym_user u ON u.user_id = m.user_id
WHERE m.group_id = %(id)s::uuid ORDER BY u.last_name, u.first_name;
"""

SQL_INSTRUCTORS = """
SELECT user_id, first_name || ' ' || last_name AS name FROM gym_user
WHERE role IN ('instructor', 'staff') ORDER BY last_name, first_name;
"""

SQL_GYM_CHOICES = "SELECT location_id, name FROM location ORDER BY name;"

# Staff pages
SQL_MEMBERS = """
SELECT u.user_id, u.first_name, u.last_name, u.email, u.phone_number, u.role, u.date_joined,
       l.user_id IS NOT NULL AS has_login, l.last_login_at,
       (SELECT s.subscription_type || ' until ' || to_char(s.end_date, 'Mon DD, YYYY')
          FROM subscription s WHERE s.user_id = u.user_id AND s.status = 'active' AND s.end_date >= CURRENT_DATE
          ORDER BY s.end_date DESC LIMIT 1) AS plan,
       (SELECT COUNT(*) FROM session s WHERE s.user_id = u.user_id) AS visits
FROM gym_user u
LEFT JOIN user_login l ON l.user_id = u.user_id
WHERE %(search)s = '' OR (u.first_name || ' ' || u.last_name || ' ' || u.email) ILIKE '%%' || %(search)s || '%%'
ORDER BY u.last_name, u.first_name;
"""

SQL_ALL_MEMBERSHIPS = """
SELECT s.subscription_id, u.first_name || ' ' || u.last_name AS name, u.email,
       s.subscription_type, s.start_date, s.end_date, s.price,
       CASE WHEN s.status = 'active' AND s.end_date < CURRENT_DATE THEN 'expired' ELSE s.status END AS status
FROM subscription s JOIN gym_user u ON u.user_id = s.user_id
ORDER BY s.start_date DESC, u.last_name
LIMIT 300;
"""

SQL_ACTIVE_VISITS = """
SELECT s.session_id, u.first_name || ' ' || u.last_name AS name, u.email, l.name AS location_name,
       s.check_in, (now() AT TIME ZONE %(tz)s) - s.check_in AS so_far
FROM session s
JOIN gym_user u ON u.user_id = s.user_id
JOIN location l ON l.location_id = s.location_id
WHERE s.is_active
ORDER BY l.name, s.check_in;
"""

# Foreign keys on registration, session and subscription have no ON DELETE CASCADE,
# so a member's rows are removed first, all in one transaction.
SQL_DELETE_USER_STEPS = [
    "DELETE FROM registration WHERE user_id = %(user_id)s::uuid",
    "DELETE FROM gym_group_membership WHERE user_id = %(user_id)s::uuid",
    "DELETE FROM session WHERE user_id = %(user_id)s::uuid",
    "DELETE FROM subscription WHERE user_id = %(user_id)s::uuid",
    "DELETE FROM gym_user WHERE user_id = %(user_id)s::uuid",   # user_login goes with it (cascade)
]

SQL_DELETE_ACTIVITY_STEPS = [
    "DELETE FROM registration WHERE activity_id = %(activity_id)s::uuid",
    "DELETE FROM activity WHERE activity_id = %(activity_id)s::uuid",
]

SQL_DELETE_GROUP_STEPS = [
    "DELETE FROM registration WHERE activity_id IN (SELECT activity_id FROM activity WHERE group_id = %(group_id)s::uuid)",
    "DELETE FROM activity WHERE group_id = %(group_id)s::uuid",
    "DELETE FROM gym_group WHERE group_id = %(group_id)s::uuid",   # memberships go with it (cascade)
]

SQL_DELETE_GYM_STEPS = [
    "DELETE FROM location_hours WHERE location_id = %(location_id)s::uuid",
    "DELETE FROM location WHERE location_id = %(location_id)s::uuid",
]


# ---------------------------------------------------------------------
# Login, roles and the logged-in user
# ---------------------------------------------------------------------
@app.before_request
def load_user():
    g.me = None
    if request.endpoint in ("login", "signup", "static"):
        return None
    if "user_id" in session:
        g.me = query_one(SQL_ME, {"user_id": session["user_id"]})
        if g.me is not None:
            session["role"] = g.me["role"]  # picks up role changes right away
            return None
        session.clear()
        flash("Your account no longer exists.", "error")
    if request.path.startswith("/api/"):
        return jsonify(error="Login required"), 401
    return redirect(url_for("login"))


@app.context_processor
def template_helpers():
    return {"me": g.get("me"), "role_names": ROLE_NAMES, "plans": PLANS}


def role_required(*roles):
    """Only lets users with one of these roles open the page (checked against the database)."""
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if g.me is None or g.me["role"] not in roles:
                flash("You don't have access to that page.", "error")
                return redirect(url_for("home"))
            return view(*args, **kwargs)
        return wrapped
    return decorator


staff_required = role_required("staff")
teacher_required = role_required("instructor", "staff")


def is_staff():
    return g.me is not None and g.me["role"] == "staff"


def me_params(**extra):
    return {"user_id": session["user_id"], "tz": GYM_TZ, "is_staff": is_staff(), **extra}


def read_new_password():
    """Returns the submitted password, or None after flashing what's wrong with it."""
    password = request.form.get("password", "")
    if len(password) < MIN_PASSWORD_LENGTH:
        flash(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.", "error")
        return None
    if password != request.form.get("confirm_password", ""):
        flash("Passwords do not match.", "error")
        return None
    return password


def read_person_form():
    return {
        "first_name": request.form.get("first_name", "").strip(),
        "last_name": request.form.get("last_name", "").strip(),
        "email": request.form.get("email", "").strip().lower(),
        "phone_number": request.form.get("phone_number", "").strip() or None,
    }


def email_taken(email):
    return query_one(SQL_EMAIL_TAKEN, {"email": email}) is not None


def start_session(user):
    session.clear()
    session["user_id"] = str(user["user_id"])
    session["email"] = user["email"]
    session["role"] = user["role"]


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        if "user_id" in session:
            return redirect(url_for("home"))
        return render_template("login.html")

    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")
    with get_conn() as conn:
        cur = conn.cursor(row_factory=dict_row)
        user = cur.execute(SQL_USER_LOGIN, {"email": email}).fetchone()
        # Same message for both failures, so the form doesn't reveal which emails exist
        if user is None or not check_password_hash(user["password_hash"], password):
            flash("Invalid email or password.", "error")
            return render_template("login.html", email=email), 401
        conn.execute(SQL_UPDATE_LAST_LOGIN, {"user_id": user["user_id"]})
    start_session(user)
    return redirect(url_for("home"))


@app.post("/logout")
def logout():
    session.clear()
    flash("You are logged out.", "ok")
    return redirect(url_for("login"))


@app.route("/signup", methods=["GET", "POST"])
def signup():
    if request.method == "GET":
        if "user_id" in session:
            return redirect(url_for("home"))
        return render_template("signup.html", form={})

    form = read_person_form()
    if not (form["first_name"] and form["last_name"] and form["email"]):
        flash("First name, last name and email are required.", "error")
        return render_template("signup.html", form=form), 400
    password = read_new_password()
    if password is None:
        return render_template("signup.html", form=form), 400
    if email_taken(form["email"]):
        flash("An account with that email already exists. Try logging in.", "error")
        return render_template("signup.html", form=form), 400

    try:
        # One transaction: the gym_user row and its login are saved together or not at all
        with get_conn() as conn:
            cur = conn.cursor(row_factory=dict_row)
            user = cur.execute(SQL_CREATE_USER, {**form, "role": "gym_user"}).fetchone()
            cur.execute(SQL_SET_PASSWORD, {"user_id": user["user_id"],
                                           "password_hash": generate_password_hash(password)})
            cur.execute(SQL_UPDATE_LAST_LOGIN, {"user_id": user["user_id"]})
    except psycopg.Error as e:
        db_error("Sign up", e)
        return render_template("signup.html", form=form), 400

    start_session(user)
    flash(f"Welcome to HokieFit, {form['first_name']}! Next step: pick a membership plan.", "ok")
    return redirect(url_for("membership"))


@app.route("/account", methods=["GET", "POST"])
def account():
    me = query_one(SQL_MY_ACCOUNT, {"user_id": session["user_id"]})
    if me is None:
        session.clear()
        flash("Your account has no login. Please log in again.", "error")
        return redirect(url_for("login"))

    if request.method == "POST":
        if request.form.get("action") == "profile":
            form = read_person_form()
            if not (form["first_name"] and form["last_name"]):
                flash("First and last name are required.", "error")
            else:
                with get_conn() as conn:
                    conn.execute(SQL_UPDATE_PROFILE, {**form, "user_id": session["user_id"]})
                flash("Your profile was updated.", "ok")
            return redirect(url_for("account"))

        # Users must type their current password to change it
        if not check_password_hash(me["password_hash"], request.form.get("current_password", "")):
            flash("Current password is incorrect.", "error")
            return redirect(url_for("account"))
        password = read_new_password()
        if password is None:
            return redirect(url_for("account"))
        with get_conn() as conn:
            conn.execute(SQL_SET_PASSWORD, {"user_id": session["user_id"],
                                            "password_hash": generate_password_hash(password)})
        flash("Your password was changed.", "ok")
        return redirect(url_for("account"))

    return render_template("account.html", acct=me)


# ---------------------------------------------------------------------
# Home dashboard (all users)
# ---------------------------------------------------------------------
@app.route("/")
def home():
    p = me_params()
    data = {
        "plan": query_one(SQL_CURRENT_PLAN, p),
        "visit": query_one(SQL_MY_ACTIVE_VISIT, p),
        "upcoming": query(SQL_MY_UPCOMING, p),
        "stats": query_one("""
            SELECT COUNT(*) AS visits,
                   COUNT(*) FILTER (WHERE check_in >= date_trunc('month', now() AT TIME ZONE %(tz)s)) AS visits_month,
                   COALESCE(ROUND(EXTRACT(EPOCH FROM SUM(duration)) / 3600, 1), 0) AS hours,
                   ROUND(EXTRACT(EPOCH FROM AVG(duration)) / 60) AS avg_minutes
            FROM session WHERE user_id = %(user_id)s::uuid""", p),
        "gyms_busy": query("""
            SELECT l.name, COUNT(s.session_id) AS inside, l.capacity
            FROM location l LEFT JOIN session s ON s.location_id = l.location_id AND s.is_active
            GROUP BY l.location_id ORDER BY COUNT(s.session_id) DESC, l.name LIMIT 5"""),
    }
    if g.me["role"] in ("instructor", "staff"):
        data["teaching"] = query("""
            SELECT a.name, a.start_time, l.name AS location_name, a.capacity,
                   (SELECT COUNT(*) FROM registration r WHERE r.activity_id = a.activity_id) AS signed_up
            FROM activity a JOIN gym_group g ON g.group_id = a.group_id
            JOIN location l ON l.location_id = a.location_id
            WHERE g.instructor_id = %(user_id)s::uuid AND a.start_time > (now() AT TIME ZONE %(tz)s)
            ORDER BY a.start_time LIMIT 5""", p)
    if g.me["role"] == "staff":
        data["overview"] = query_one("""
            SELECT (SELECT COUNT(*) FROM gym_user) AS users,
                   (SELECT COUNT(*) FROM subscription WHERE status = 'active' AND end_date >= CURRENT_DATE) AS active_plans,
                   (SELECT COUNT(*) FROM session WHERE is_active) AS inside_now,
                   (SELECT COALESCE(SUM(price), 0) FROM subscription
                     WHERE start_date >= date_trunc('month', CURRENT_DATE)) AS revenue_month""")
    return render_template("home.html", **data)


# ---------------------------------------------------------------------
# Gyms, check in / check out, visit history
# ---------------------------------------------------------------------
def fetch_locations():
    return query(SQL_LOCATIONS, {"tz": GYM_TZ})


def format_hours(row):
    if row["is_closed"] or row["open_time"] is None or row["close_time"] is None:
        return "Closed"
    opens, closes = (t.strftime("%I:%M %p").lstrip("0") for t in (row["open_time"], row["close_time"]))
    return f"{opens} - {closes}"


@app.route("/locations")
def show_locations():
    p = me_params()
    return render_template("locations.html", locations=fetch_locations(),
                           visit=query_one(SQL_MY_ACTIVE_VISIT, p),
                           plan=query_one(SQL_CURRENT_PLAN, p))


@app.route("/api/locations/status")
def locations_status():
    return jsonify([
        {"location_id": str(loc["location_id"]), "percent_full": float(loc["percent_full"]),
         "is_open_now": loc["is_open_now"], "inside": loc["no_checked_in"]}
        for loc in fetch_locations()
    ])


@app.route("/api/locations/<uuid:location_id>/hours")
def location_hours(location_id):
    rows = query(SQL_LOCATION_HOURS, {"location_id": location_id})
    return jsonify([{"day": DAY_NAMES.get(r["day_of_week"], r["day_of_week"]), "hours": format_hours(r)}
                    for r in rows])


@app.post("/locations/<uuid:location_id>/checkin")
def check_in(location_id):
    p = me_params(location_id=location_id)
    # Members need a current membership; instructors and staff work here
    if g.me["role"] == "gym_user" and query_one(SQL_CURRENT_PLAN, p) is None:
        flash("You need an active membership to check in. Pick a plan below.", "error")
        return redirect(url_for("membership"))
    try:
        with get_conn() as conn:
            cur = conn.cursor(row_factory=dict_row)
            if cur.execute(SQL_MY_ACTIVE_VISIT, p).fetchone():
                flash("You are already checked in somewhere. Check out first.", "error")
                return redirect(url_for("show_locations"))
            gym = cur.execute(SQL_GYM_FOR_CHECKIN, p).fetchone()
            if gym is None:
                flash("That gym no longer exists.", "error")
            elif gym["inside"] >= gym["capacity"]:
                flash(f"{gym['name']} is full right now. Try another gym.", "error")
            else:
                cur.execute(SQL_CHECK_IN, p)
                flash(f"Checked in at {gym['name']}. Have a good workout!", "ok")
    except psycopg.Error as e:
        db_error("Check in", e)
    return redirect(url_for("show_locations"))


@app.post("/checkout")
def check_out():
    with get_conn() as conn:
        done = conn.execute(SQL_CHECK_OUT.format(who="user_id = %(user_id)s::uuid"), me_params()).rowcount
    flash("Checked out. Nice work!" if done else "You were not checked in.", "ok" if done else "error")
    return back("show_locations")


@app.route("/visits")
def my_visits():
    return render_template("visits.html", visits=query(SQL_MY_VISITS, me_params()))


# ---------------------------------------------------------------------
# Membership
# ---------------------------------------------------------------------
@app.route("/membership")
def membership():
    p = me_params()
    return render_template("membership.html", plan=query_one(SQL_CURRENT_PLAN, p),
                           history=query(SQL_PLAN_HISTORY, p))


@app.post("/membership/buy")
def buy_plan():
    plan_type = request.form.get("plan", "")
    if plan_type not in PLANS:
        flash("Pick a plan.", "error")
        return redirect(url_for("membership"))
    p = me_params(type=plan_type, price=PLANS[plan_type]["price"], length=PLANS[plan_type]["length"])
    if query_one(SQL_CURRENT_PLAN, p):
        flash("You already have an active membership. Cancel it first to switch plans.", "error")
        return redirect(url_for("membership"))
    try:
        with get_conn() as conn:
            conn.execute(SQL_BUY_PLAN, p)
        flash(f"You bought the {PLANS[plan_type]['label']} plan. You can check in now!", "ok")
    except psycopg.Error as e:
        db_error("Purchase", e)
    return redirect(url_for("membership"))


@app.post("/membership/cancel")
def cancel_plan():
    with get_conn() as conn:
        done = conn.execute(SQL_CANCEL_PLAN, me_params()).rowcount
    flash("Your membership was cancelled." if done else "You have no active membership.", "ok" if done else "error")
    return redirect(url_for("membership"))


# ---------------------------------------------------------------------
# Classes
# ---------------------------------------------------------------------
@app.route("/activities")
def show_activities():
    show_past = request.args.get("past") == "1"
    activities = query(SQL_ACTIVITIES, me_params(show_past=show_past))
    return render_template("activities.html", activities=activities, show_past=show_past)


@app.post("/activities/<uuid:activity_id>/register")
def register_activity(activity_id):
    p = me_params(activity_id=activity_id)
    try:
        with get_conn() as conn:
            cur = conn.cursor(row_factory=dict_row)
            activity = cur.execute(SQL_ACTIVITY_FOR_REGISTER, p).fetchone()
            if activity is None:
                flash("That class no longer exists.", "error")
            elif activity["has_started"]:
                flash("That class has already started.", "error")
            elif activity["signed_up"] >= activity["capacity"]:
                flash("That class is full.", "error")
            elif conn.execute(SQL_REGISTER, p).rowcount == 0:
                flash("You are already signed up for that class.", "ok")
            else:
                flash("You are signed up!", "ok")
    except psycopg.Error as e:
        db_error("Sign up", e)
    return back("show_activities")


@app.post("/activities/<uuid:activity_id>/unregister")
def unregister_activity(activity_id):
    with get_conn() as conn:
        conn.execute(SQL_UNREGISTER, me_params(activity_id=activity_id))
    flash("Your spot was cancelled.", "ok")
    return back("show_activities")


# ---------------------------------------------------------------------
# Groups
# ---------------------------------------------------------------------
@app.route("/groups")
def show_groups():
    return render_template("groups.html", groups=query(SQL_GROUPS, me_params()))


@app.post("/groups/<uuid:group_id>/join")
def join_group(group_id):
    try:
        with get_conn() as conn:
            conn.execute(SQL_JOIN_GROUP, me_params(group_id=group_id))
        flash("You joined the group.", "ok")
    except psycopg.Error as e:
        db_error("Join", e)
    return back("show_groups")


@app.post("/groups/<uuid:group_id>/leave")
def leave_group(group_id):
    with get_conn() as conn:
        conn.execute(SQL_LEAVE_GROUP, me_params(group_id=group_id))
    flash("You left the group.", "ok")
    return back("show_groups")


# ---------------------------------------------------------------------
# Teach (instructors run their own groups/classes; staff can run all of them)
# ---------------------------------------------------------------------
def can_teach_group(group_id):
    return query_one(SQL_CAN_TEACH_GROUP, me_params(group_id=group_id)) is not None


def can_teach_activity(activity_id):
    return query_one(SQL_CAN_TEACH_ACTIVITY, me_params(activity_id=activity_id)) is not None


@app.route("/teach")
@teacher_required
def teach():
    p = me_params()
    return render_template("teach.html", groups=query(SQL_TEACH_GROUPS, p),
                           activities=query(SQL_TEACH_ACTIVITIES, p),
                           gyms=query(SQL_GYM_CHOICES), instructors=query(SQL_INSTRUCTORS),
                           edit_group=request.args.get("edit_group"),
                           edit_activity=request.args.get("edit_activity"))


@app.post("/teach/groups/save")
@teacher_required
def save_group():
    group_id = request.form.get("group_id") or None
    params = {
        "group_id": group_id,
        "name": request.form.get("name", "").strip(),
        "description": request.form.get("description", "").strip() or None,
        "start_date": request.form.get("start_date") or None,
        # Instructors always own their groups; staff can pick the instructor
        "instructor_id": request.form.get("instructor_id") if is_staff() else session["user_id"],
    }
    if not params["name"]:
        flash("The group needs a name.", "error")
        return redirect(url_for("teach"))
    if group_id and not can_teach_group(group_id):
        flash("You can only edit your own groups.", "error")
        return redirect(url_for("teach"))
    try:
        with get_conn() as conn:
            if group_id:
                conn.execute("""UPDATE gym_group SET name = %(name)s, description = %(description)s,
                                start_date = %(start_date)s, instructor_id = %(instructor_id)s::uuid
                                WHERE group_id = %(group_id)s::uuid""", params)
                flash(f"Saved group {params['name']}.", "ok")
            else:
                conn.execute("""INSERT INTO gym_group (instructor_id, name, description, start_date)
                                VALUES (%(instructor_id)s::uuid, %(name)s, %(description)s,
                                        COALESCE(%(start_date)s::date, CURRENT_DATE))""", params)
                flash(f"Created group {params['name']}.", "ok")
    except psycopg.Error as e:
        db_error("Saving the group", e)
    return redirect(url_for("teach"))


@app.post("/teach/groups/<uuid:group_id>/delete")
@teacher_required
def delete_group(group_id):
    if not can_teach_group(group_id):
        flash("You can only delete your own groups.", "error")
        return redirect(url_for("teach"))
    try:
        with get_conn() as conn:  # one transaction
            for step in SQL_DELETE_GROUP_STEPS:
                conn.execute(step, {"group_id": group_id})
        flash("The group and its classes were deleted.", "ok")
    except psycopg.Error as e:
        db_error("Delete", e)
    return redirect(url_for("teach"))


@app.post("/teach/activities/save")
@teacher_required
def save_activity():
    activity_id = request.form.get("activity_id") or None
    params = {
        "activity_id": activity_id,
        "group_id": request.form.get("group_id", ""),
        "location_id": request.form.get("location_id", ""),
        "name": request.form.get("name", "").strip(),
        "description": request.form.get("description", "").strip() or None,
        "start_time": request.form.get("start_time", ""),
        "end_time": request.form.get("end_time", ""),
        "capacity": request.form.get("capacity", ""),
    }
    if not all(params[k] for k in ("group_id", "location_id", "name", "start_time", "end_time", "capacity")):
        flash("Fill in the group, gym, name, start, end and capacity.", "error")
        return redirect(url_for("teach"))
    if not can_teach_group(params["group_id"]) or (activity_id and not can_teach_activity(activity_id)):
        flash("You can only schedule classes for your own groups.", "error")
        return redirect(url_for("teach"))
    if params["end_time"] <= params["start_time"]:
        flash("The class must end after it starts.", "error")
        return redirect(url_for("teach"))
    try:
        with get_conn() as conn:
            if activity_id:
                taken = conn.execute("SELECT COUNT(*) FROM registration WHERE activity_id = %(activity_id)s::uuid",
                                     params).fetchone()[0]
                if int(params["capacity"]) < taken:
                    flash(f"{taken} people are already signed up, so capacity can't be lower than that.", "error")
                    return redirect(url_for("teach"))
                conn.execute("""UPDATE activity SET group_id = %(group_id)s::uuid, location_id = %(location_id)s::uuid,
                                name = %(name)s, description = %(description)s, start_time = %(start_time)s,
                                end_time = %(end_time)s, capacity = %(capacity)s
                                WHERE activity_id = %(activity_id)s::uuid""", params)
                flash(f"Saved class {params['name']}.", "ok")
            else:
                conn.execute("""INSERT INTO activity (group_id, location_id, name, description, start_time, end_time, capacity)
                                VALUES (%(group_id)s::uuid, %(location_id)s::uuid, %(name)s, %(description)s,
                                        %(start_time)s, %(end_time)s, %(capacity)s)""", params)
                flash(f"Scheduled {params['name']}.", "ok")
    except psycopg.Error as e:
        db_error("Saving the class", e)
    return redirect(url_for("teach"))


@app.post("/teach/activities/<uuid:activity_id>/delete")
@teacher_required
def delete_activity(activity_id):
    if not can_teach_activity(activity_id):
        flash("You can only cancel your own classes.", "error")
        return redirect(url_for("teach"))
    with get_conn() as conn:
        for step in SQL_DELETE_ACTIVITY_STEPS:
            conn.execute(step, {"activity_id": activity_id})
    flash("The class was cancelled and everyone's spot was removed.", "ok")
    return redirect(url_for("teach"))


@app.route("/teach/<kind>/<uuid:item_id>/roster")
@teacher_required
def roster(kind, item_id):
    if kind == "group" and can_teach_group(item_id):
        title = query_one("SELECT name FROM gym_group WHERE group_id = %(id)s", {"id": item_id})["name"]
        people = query(SQL_ROSTER_GROUP, {"id": item_id})
    elif kind == "activity" and can_teach_activity(item_id):
        title = query_one("SELECT name FROM activity WHERE activity_id = %(id)s", {"id": item_id})["name"]
        people = query(SQL_ROSTER_ACTIVITY, {"id": item_id})
    else:
        flash("You can only see rosters for your own groups and classes.", "error")
        return redirect(url_for("teach"))
    return render_template("roster.html", kind=kind, item_id=item_id, title=title, people=people)


@app.post("/teach/<kind>/<uuid:item_id>/remove")
@teacher_required
def roster_remove(kind, item_id):
    params = {"id": item_id, "user_id": request.form.get("user_id")}
    if kind == "group" and can_teach_group(item_id):
        text = "DELETE FROM gym_group_membership WHERE group_id = %(id)s AND user_id = %(user_id)s::uuid"
    elif kind == "activity" and can_teach_activity(item_id):
        text = "DELETE FROM registration WHERE activity_id = %(id)s AND user_id = %(user_id)s::uuid"
    else:
        flash("Not allowed.", "error")
        return redirect(url_for("teach"))
    with get_conn() as conn:
        conn.execute(text, params)
    flash("Removed.", "ok")
    return redirect(url_for("roster", kind=kind, item_id=item_id))


# ---------------------------------------------------------------------
# Manage (staff / admin only)
# ---------------------------------------------------------------------
@app.route("/manage/members")
@staff_required
def manage_members():
    search = request.args.get("q", "").strip()
    return render_template("manage_members.html", members=query(SQL_MEMBERS, {"search": search}), search=search)


@app.post("/manage/members/add")
@staff_required
def manage_add_user():
    form = read_person_form()
    role = request.form.get("role", "gym_user")
    if role not in ROLE_NAMES or not (form["first_name"] and form["last_name"] and form["email"]):
        flash("First name, last name, email and role are required.", "error")
        return back("manage_members")
    if email_taken(form["email"]):
        flash(f"A user with email {form['email']} already exists.", "error")
        return back("manage_members")
    password = read_new_password()
    if password is None:
        return back("manage_members")
    try:
        with get_conn() as conn:  # user and login in one transaction
            user_id = conn.execute(SQL_CREATE_USER, {**form, "role": role}).fetchone()[0]
            conn.execute(SQL_SET_PASSWORD, {"user_id": user_id, "password_hash": generate_password_hash(password)})
        flash(f"Created {ROLE_NAMES[role].lower()} account for {form['email']}.", "ok")
    except psycopg.Error as e:
        db_error("Create", e)
    return back("manage_members")


@app.post("/manage/members/<uuid:user_id>/update")
@staff_required
def manage_update_user(user_id):
    form = read_person_form()
    role = request.form.get("role", "")
    if role not in ROLE_NAMES or not (form["first_name"] and form["last_name"] and form["email"]):
        flash("Name, email and role are required.", "error")
        return back("manage_members")
    if str(user_id) == session["user_id"] and role != "staff":
        flash("You can't remove your own admin role.", "error")
        return back("manage_members")
    try:
        with get_conn() as conn:
            conn.execute("""UPDATE gym_user SET first_name = %(first_name)s, last_name = %(last_name)s,
                            email = %(email)s, phone_number = %(phone_number)s, role = %(role)s
                            WHERE user_id = %(user_id)s""", {**form, "role": role, "user_id": user_id})
        flash(f"Saved {form['first_name']} {form['last_name']}.", "ok")
    except psycopg.Error as e:
        db_error("Save", e)
    return back("manage_members")


@app.post("/manage/members/<uuid:user_id>/delete")
@staff_required
def manage_delete_user(user_id):
    if str(user_id) == session["user_id"]:
        flash("You can't delete your own account.", "error")
        return back("manage_members")
    if query_one("SELECT 1 FROM gym_group WHERE instructor_id = %(id)s", {"id": user_id}):
        flash("This person still teaches groups. Give their groups to another instructor first (Teach page).", "error")
        return back("manage_members")
    try:
        with get_conn() as conn:
            for step in SQL_DELETE_USER_STEPS:
                conn.execute(step, {"user_id": user_id})
        flash("The user and all of their records were deleted.", "ok")
    except psycopg.Error as e:
        db_error("Delete", e)
    return back("manage_members")


@app.post("/manage/members/<uuid:user_id>/password")
@staff_required
def manage_set_password(user_id):
    password = read_new_password()
    if password is not None:
        with get_conn() as conn:
            conn.execute(SQL_SET_PASSWORD, {"user_id": user_id, "password_hash": generate_password_hash(password)})
        flash("Password set.", "ok")
    return back("manage_members")


@app.route("/admin")
@staff_required
def admin():
    admins = query("""SELECT u.first_name, u.last_name, u.email, l.last_login_at
                      FROM gym_user u LEFT JOIN user_login l ON l.user_id = u.user_id
                      WHERE u.role = 'staff' ORDER BY u.last_name""")
    return render_template("admin.html", admins=admins)


@app.post("/admin/create")
@staff_required
def admin_create():
    # Same as adding a user, with the role fixed to staff
    form = read_person_form()
    if not (form["first_name"] and form["last_name"] and form["email"]):
        flash("First name, last name and email are required.", "error")
        return redirect(url_for("admin"))
    if email_taken(form["email"]):
        flash(f"A user with email {form['email']} already exists.", "error")
        return redirect(url_for("admin"))
    password = read_new_password()
    if password is None:
        return redirect(url_for("admin"))
    try:
        with get_conn() as conn:
            user_id = conn.execute(SQL_CREATE_USER, {**form, "role": "staff"}).fetchone()[0]
            conn.execute(SQL_SET_PASSWORD, {"user_id": user_id, "password_hash": generate_password_hash(password)})
        flash(f"Created admin {form['email']}.", "ok")
    except psycopg.Error as e:
        db_error("Create", e)
    return redirect(url_for("admin"))


@app.route("/manage/gyms")
@staff_required
def manage_gyms():
    gyms = fetch_locations()
    hours = {}
    for row in query("SELECT location_id, day_of_week, open_time, close_time, is_closed FROM location_hours"):
        hours.setdefault(str(row["location_id"]), {})[row["day_of_week"]] = row
    return render_template("manage_gyms.html", gyms=gyms, hours=hours, days=DAYS, day_names=DAY_NAMES,
                           edit=request.args.get("edit"))


@app.post("/manage/gyms/save")
@staff_required
def manage_save_gym():
    location_id = request.form.get("location_id") or None
    params = {"location_id": location_id or str(uuid.uuid4()),
              "name": request.form.get("name", "").strip(),
              "address": request.form.get("address", "").strip(),
              "capacity": request.form.get("capacity", "")}
    if not (params["name"] and params["address"] and params["capacity"]):
        flash("Name, address and capacity are required.", "error")
        return redirect(url_for("manage_gyms"))
    try:
        with get_conn() as conn:  # gym and its 7 days of hours in one transaction
            if location_id:
                conn.execute("""UPDATE location SET name = %(name)s, address = %(address)s, capacity = %(capacity)s
                                WHERE location_id = %(location_id)s::uuid""", params)
            else:
                conn.execute("""INSERT INTO location (location_id, name, address, capacity)
                                VALUES (%(location_id)s::uuid, %(name)s, %(address)s, %(capacity)s)""", params)
            for day in DAYS:
                closed = request.form.get(f"closed_{day}") == "on"
                opens = request.form.get(f"open_{day}") or None
                closes = request.form.get(f"close_{day}") or None
                if not closed and not (opens and closes):
                    closed, opens, closes = True, None, None
                conn.execute("""
                    INSERT INTO location_hours (location_id, day_of_week, open_time, close_time, is_closed)
                    VALUES (%(id)s::uuid, %(day)s, %(o)s, %(c)s, %(closed)s)
                    ON CONFLICT (location_id, day_of_week) DO UPDATE
                    SET open_time = EXCLUDED.open_time, close_time = EXCLUDED.close_time, is_closed = EXCLUDED.is_closed
                """, {"id": params["location_id"], "day": day, "o": None if closed else opens,
                      "c": None if closed else closes, "closed": closed})
        flash(f"Saved {params['name']}.", "ok")
    except psycopg.Error as e:
        db_error("Saving the gym", e)
    return redirect(url_for("manage_gyms"))


@app.post("/manage/gyms/<uuid:location_id>/delete")
@staff_required
def manage_delete_gym(location_id):
    try:
        with get_conn() as conn:
            for step in SQL_DELETE_GYM_STEPS:
                conn.execute(step, {"location_id": location_id})
        flash("Gym deleted.", "ok")
    except psycopg.errors.ForeignKeyViolation:
        flash("This gym has visits or classes on record, so it can't be deleted. You can rename it or close it on all days instead.", "error")
    except psycopg.Error as e:
        db_error("Delete", e)
    return redirect(url_for("manage_gyms"))


@app.route("/manage/checkins")
@staff_required
def manage_checkins():
    return render_template("manage_checkins.html", visits=query(SQL_ACTIVE_VISITS, {"tz": GYM_TZ}))


@app.post("/manage/checkins/checkout")
@staff_required
def manage_checkout():
    session_id = request.form.get("session_id")
    with get_conn() as conn:
        if session_id:
            n = conn.execute(SQL_CHECK_OUT.format(who="session_id = %(sid)s::uuid"),
                             {"sid": session_id, "tz": GYM_TZ}).rowcount
        else:  # check everyone out (closing time)
            n = conn.execute(SQL_CHECK_OUT.format(who="true"), {"tz": GYM_TZ}).rowcount
    flash(f"Checked out {n} {'person' if n == 1 else 'people'}.", "ok")
    return redirect(url_for("manage_checkins"))


@app.route("/manage/memberships")
@staff_required
def manage_memberships():
    users = query("SELECT user_id, first_name || ' ' || last_name || ' (' || email || ')' AS label "
                  "FROM gym_user ORDER BY last_name, first_name")
    return render_template("manage_memberships.html", rows=query(SQL_ALL_MEMBERSHIPS), users=users,
                           types=["daily", "monthly", "student", "staff"])


@app.post("/manage/memberships/add")
@staff_required
def manage_add_membership():
    params = {k: request.form.get(k, "") for k in ("user_id", "subscription_type", "start_date", "end_date", "price")}
    if not all(params.values()):
        flash("Fill in every field.", "error")
        return redirect(url_for("manage_memberships"))
    try:
        with get_conn() as conn:
            conn.execute("""INSERT INTO subscription (user_id, subscription_type, start_date, end_date, status, price)
                            VALUES (%(user_id)s::uuid, %(subscription_type)s, %(start_date)s, %(end_date)s,
                                    CASE WHEN %(end_date)s::date < CURRENT_DATE THEN 'expired' ELSE 'active' END,
                                    %(price)s)""", params)
        flash("Membership added.", "ok")
    except psycopg.Error as e:
        db_error("Add", e)
    return redirect(url_for("manage_memberships"))


@app.post("/manage/memberships/<uuid:subscription_id>/status")
@staff_required
def manage_membership_status(subscription_id):
    status = request.form.get("status")
    if status not in ("active", "cancelled"):
        return redirect(url_for("manage_memberships"))
    with get_conn() as conn:
        conn.execute("""UPDATE subscription
                        SET status = CASE WHEN %(s)s = 'active' AND end_date < CURRENT_DATE THEN 'expired' ELSE %(s)s END
                        WHERE subscription_id = %(id)s""", {"s": status, "id": subscription_id})
    flash("Membership updated.", "ok")
    return redirect(url_for("manage_memberships"))


@app.post("/manage/memberships/expire")
@staff_required
def manage_expire():
    with get_conn() as conn:
        n = conn.execute(SQL_EXPIRE_PLANS).rowcount
    flash(f"Marked {n} finished memberships as expired.", "ok")
    return redirect(url_for("manage_memberships"))


# ---------------------------------------------------------------------
# Raw data browser (staff). Shows names instead of IDs.
# ---------------------------------------------------------------------
# For each table: the SELECT that shows it with names, and how to find one row
DATA_VIEWS = {
    "gym_user": ("Users", "SELECT first_name, last_name, email, phone_number, role, date_joined FROM gym_user ORDER BY last_name"),
    "location": ("Gyms", "SELECT name, address, capacity FROM location ORDER BY name"),
    "location_hours": ("Gym hours", """SELECT l.name AS gym, h.day_of_week, h.open_time, h.close_time, h.is_closed
        FROM location_hours h JOIN location l USING (location_id)
        ORDER BY l.name, array_position(ARRAY['mon','tue','wed','thu','fri','sat','sun']::varchar[], h.day_of_week)"""),
    "gym_group": ("Groups", """SELECT g.name, u.first_name || ' ' || u.last_name AS instructor, g.description, g.start_date
        FROM gym_group g JOIN gym_user u ON u.user_id = g.instructor_id ORDER BY g.name"""),
    "gym_group_membership": ("Group members", """SELECT g.name AS group_name, u.first_name || ' ' || u.last_name AS member, m.joined_date
        FROM gym_group_membership m JOIN gym_group g USING (group_id) JOIN gym_user u USING (user_id) ORDER BY g.name, u.last_name"""),
    "activity": ("Classes", """SELECT a.name, g.name AS group_name, l.name AS gym, a.start_time, a.end_time, a.capacity
        FROM activity a JOIN gym_group g USING (group_id) JOIN location l USING (location_id) ORDER BY a.start_time DESC"""),
    "registration": ("Class sign-ups", """SELECT a.name AS class, a.start_time, u.first_name || ' ' || u.last_name AS member, r.registration_date
        FROM registration r JOIN activity a USING (activity_id) JOIN gym_user u USING (user_id) ORDER BY a.start_time DESC"""),
    "subscription": ("Memberships", """SELECT u.first_name || ' ' || u.last_name AS member, s.subscription_type, s.start_date, s.end_date, s.status, s.price
        FROM subscription s JOIN gym_user u USING (user_id) ORDER BY s.start_date DESC"""),
    "session": ("Gym visits", """SELECT u.first_name || ' ' || u.last_name AS member, l.name AS gym, s.check_in, s.check_out, s.duration, s.is_active
        FROM session s JOIN gym_user u USING (user_id) JOIN location l USING (location_id) ORDER BY s.check_in DESC"""),
}


@app.route("/manage/data")
@app.route("/manage/data/<name>")
@staff_required
def show_data(name="gym_user"):
    if name not in DATA_VIEWS:
        return redirect(url_for("show_data"))
    title, text = DATA_VIEWS[name]
    with get_conn() as conn:
        cur = conn.cursor(row_factory=dict_row)
        cur.execute(text + " LIMIT 500")
        rows = cur.fetchall()
        columns = [c.name for c in cur.description]
        total = conn.execute(sql.SQL("SELECT COUNT(*) FROM {}").format(sql.Identifier(name))).fetchone()[0]
        version = conn.execute("SHOW server_version").fetchone()[0].split(" ")[0]
    return render_template("table.html", name=name, title=title, views=DATA_VIEWS, rows=rows,
                           columns=columns, total=total, version=version)


# ---------------------------------------------------------------------
# Reports (MIN / MAX / AVG / COUNT / SUM) - see reports.py
# ---------------------------------------------------------------------
@app.route("/reports")
def reports():
    role = g.me["role"]
    # Each type of user gets its own set of reports (most important first)
    if role == "staff":
        sections = [("Manager reports (whole gym)", "staff"), ("Class & group reports", "instructor")]
    elif role == "instructor":
        sections = [("Instructor reports", "instructor"), ("My workout reports", "member")]
    else:
        sections = [("My workout reports", "member")]

    p = me_params()
    results = []
    for heading, key in sections:
        items = []
        for rep in REPORTS[key]:
            rows = query(rep["sql"], p)
            chart_max = max([float(r[rep["chart"][1]] or 0) for r in rows] or [0]) if rep["chart"] else 0
            items.append({**rep, "rows": rows, "columns": list(rows[0].keys()) if rows else [],
                          "chart_max": chart_max})
        results.append((heading, items))
    return render_template("reports.html", sections=results)


if __name__ == "__main__":
    app.run(debug=True)
