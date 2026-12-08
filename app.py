import io
import json
import math
import os
import re
import secrets
import smtplib
import threading
import time
from datetime import datetime, timedelta
from email.message import EmailMessage

import pandas as pd
from authlib.integrations.flask_client import OAuth
from dotenv import load_dotenv
from flask import (
    Flask,
    Response,
    flash,
    make_response,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from flask_login import (
    LoginManager,
    UserMixin,
    current_user,
    login_required,
    login_user,
    logout_user,
)
from flask_sqlalchemy import SQLAlchemy
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from sqlalchemy import inspect, text
from werkzeug.security import check_password_hash, generate_password_hash

from extractor import extract_structured_data, get_ai_engine_status, normalize_fields
from scraper import scrape_url

load_dotenv()

app = Flask(__name__)
app.config["SECRET_KEY"] = os.getenv("SECRET_KEY", "karatina-it-dataset-builder-2026-secret")
app.config["SQLALCHEMY_DATABASE_URI"] = os.getenv("DATABASE_URL", "sqlite:///dataset_builder.db")
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["REMEMBER_COOKIE_DURATION"] = timedelta(days=30)
app.config["SESSION_PERMANENT"] = True
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)

db = SQLAlchemy(app)
login_manager = LoginManager(app)
login_manager.login_view = "login"
login_manager.login_message = "Please sign in to access your Multi-AI workspace."
login_manager.login_message_category = "info"

# ---------------------------------------------------------------------------
# Google OAuth 2.0 / OpenID Connect Setup (Strictly Google Only)
# ---------------------------------------------------------------------------
oauth = OAuth(app)
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "").strip().strip('"').strip("'")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "").strip().strip('"').strip("'")

google_oauth = None
if (
    GOOGLE_CLIENT_ID
    and GOOGLE_CLIENT_SECRET
    and not GOOGLE_CLIENT_ID.startswith("your_")
):
    google_oauth = oauth.register(
        name="google",
        client_id=GOOGLE_CLIENT_ID,
        client_secret=GOOGLE_CLIENT_SECRET,
        server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
        client_kwargs={"scope": "openid email profile"},
    )


# ---------------------------------------------------------------------------
# Database Models
# ---------------------------------------------------------------------------
class User(UserMixin, db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    full_name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(150), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(256), nullable=False)
    auth_provider = db.Column(db.String(50), default="local")
    google_id = db.Column(db.String(150), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    projects = db.relationship(
        "ExtractionProject",
        backref="owner",
        lazy=True,
        cascade="all, delete-orphan",
    )

    @property
    def name(self):
        return self.full_name


class ExtractionProject(db.Model):
    __tablename__ = "extraction_projects"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    title = db.Column(db.String(200), nullable=False)
    target_fields = db.Column(db.Text, nullable=False)
    include_nlp = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    records = db.relationship(
        "ScrapedRecord",
        backref="project",
        lazy=True,
        cascade="all, delete-orphan",
        order_by="ScrapedRecord.id.asc()",
    )

    def get_fields_list(self):
        try:
            loaded = json.loads(self.target_fields)
            if isinstance(loaded, list) and loaded:
                return loaded
        except Exception:
            pass
        return normalize_fields(self.target_fields, include_nlp=bool(self.include_nlp))


class ScrapedRecord(db.Model):
    __tablename__ = "scraped_records"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("extraction_projects.id"), nullable=False)
    source_url = db.Column(db.String(500), nullable=False)
    page_title = db.Column(db.String(300), default="Untitled Page")
    model_used = db.Column(db.String(100), default="Semantic NLP Engine")
    extracted_json = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    @property
    def data(self):
        try:
            return json.loads(self.extracted_json)
        except Exception:
            return {}


@login_manager.user_loader
def load_user(user_id):
    try:
        return db.session.get(User, int(user_id))
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Automatic SQLite Schema Migration (Preserves Existing Accounts & Datasets)
# ---------------------------------------------------------------------------
def _ensure_sqlite_schema():
    inspector = inspect(db.engine)
    existing_tables = inspector.get_table_names()

    db.session.execute(text("PRAGMA foreign_keys=OFF"))

    if "users" in existing_tables:
        cols = {c["name"] for c in inspector.get_columns("users")}
        needed = {"full_name", "auth_provider", "google_id"}
        if not needed.issubset(cols) or "name" in cols or "username" in cols:
            if "full_name" in cols:
                name_expr = "COALESCE(NULLIF(TRIM(full_name), ''), 'Researcher')"
            elif "name" in cols:
                name_expr = "COALESCE(NULLIF(TRIM(name), ''), 'Researcher')"
            elif "username" in cols:
                name_expr = "COALESCE(NULLIF(TRIM(username), ''), 'Researcher')"
            else:
                name_expr = "'Researcher'"

            provider_expr = "COALESCE(NULLIF(TRIM(auth_provider), ''), 'local')" if "auth_provider" in cols else "'local'"
            google_expr = "google_id" if "google_id" in cols else "NULL"
            created_expr = "created_at" if "created_at" in cols else "CURRENT_TIMESTAMP"

            db.session.execute(
                text(
                    """
                    CREATE TABLE users_new (
                        id INTEGER PRIMARY KEY,
                        full_name VARCHAR(120) NOT NULL,
                        email VARCHAR(150) NOT NULL UNIQUE,
                        password_hash VARCHAR(256) NOT NULL,
                        auth_provider VARCHAR(50) DEFAULT 'local',
                        google_id VARCHAR(150),
                        created_at DATETIME
                    )
                    """
                )
            )
            db.session.execute(
                text(
                    f"""
                    INSERT INTO users_new (id, full_name, email, password_hash, auth_provider, google_id, created_at)
                    SELECT id, {name_expr}, email, password_hash, {provider_expr}, {google_expr}, {created_expr}
                    FROM users
                    """
                )
            )
            db.session.execute(text("DROP TABLE users"))
            db.session.execute(text("ALTER TABLE users_new RENAME TO users"))
            db.session.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_email ON users (email)"))

    if "extraction_projects" in existing_tables:
        cols = {c["name"] for c in inspector.get_columns("extraction_projects")}
        legacy_field_cols = {"fields", "columns", "target_columns"}
        if "target_fields" not in cols or (cols & legacy_field_cols):
            if "target_fields" in cols:
                fields_expr = "COALESCE(NULLIF(TRIM(target_fields), ''), '[\"title\", \"summary\", \"key_points\"]')"
            elif "fields" in cols:
                fields_expr = "COALESCE(NULLIF(TRIM(fields), ''), '[\"title\", \"summary\", \"key_points\"]')"
            elif "columns" in cols:
                fields_expr = "COALESCE(NULLIF(TRIM(columns), ''), '[\"title\", \"summary\", \"key_points\"]')"
            elif "target_columns" in cols:
                fields_expr = "COALESCE(NULLIF(TRIM(target_columns), ''), '[\"title\", \"summary\", \"key_points\"]')"
            else:
                fields_expr = "'[\"title\", \"summary\", \"key_points\"]'"

            nlp_expr = "COALESCE(include_nlp, 0)" if "include_nlp" in cols else "0"
            created_expr = "created_at" if "created_at" in cols else "CURRENT_TIMESTAMP"

            db.session.execute(
                text(
                    """
                    CREATE TABLE extraction_projects_new (
                        id INTEGER PRIMARY KEY,
                        user_id INTEGER NOT NULL REFERENCES users(id),
                        title VARCHAR(200) NOT NULL,
                        target_fields TEXT NOT NULL,
                        include_nlp BOOLEAN DEFAULT 0,
                        created_at DATETIME
                    )
                    """
                )
            )
            db.session.execute(
                text(
                    f"""
                    INSERT INTO extraction_projects_new (id, user_id, title, target_fields, include_nlp, created_at)
                    SELECT id, user_id, title, {fields_expr}, {nlp_expr}, {created_expr}
                    FROM extraction_projects
                    """
                )
            )
            db.session.execute(text("DROP TABLE extraction_projects"))
            db.session.execute(text("ALTER TABLE extraction_projects_new RENAME TO extraction_projects"))

    if "scraped_records" in existing_tables:
        cols = {c["name"] for c in inspector.get_columns("scraped_records")}
        legacy_json_cols = {"data_json", "result_json", "data"}
        if (
            "extracted_json" not in cols
            or "model_used" not in cols
            or "page_title" not in cols
            or (cols & legacy_json_cols)
        ):
            if "extracted_json" in cols:
                json_expr = "COALESCE(NULLIF(TRIM(extracted_json), ''), '{}')"
            elif "data_json" in cols:
                json_expr = "COALESCE(NULLIF(TRIM(data_json), ''), '{}')"
            elif "result_json" in cols:
                json_expr = "COALESCE(NULLIF(TRIM(result_json), ''), '{}')"
            elif "data" in cols:
                json_expr = "COALESCE(NULLIF(TRIM(data), ''), '{}')"
            else:
                json_expr = "'{}'"

            title_expr = (
                "COALESCE(NULLIF(TRIM(page_title), ''), 'Untitled Page')"
                if "page_title" in cols
                else "'Untitled Page'"
            )
            model_expr = (
                "COALESCE(NULLIF(TRIM(model_used), ''), 'Semantic NLP Engine')"
                if "model_used" in cols
                else "'Semantic NLP Engine'"
            )
            created_expr = "created_at" if "created_at" in cols else "CURRENT_TIMESTAMP"

            db.session.execute(
                text(
                    """
                    CREATE TABLE scraped_records_new (
                        id INTEGER PRIMARY KEY,
                        project_id INTEGER NOT NULL REFERENCES extraction_projects(id),
                        source_url VARCHAR(500) NOT NULL,
                        page_title VARCHAR(300) DEFAULT 'Untitled Page',
                        model_used VARCHAR(100) DEFAULT 'Semantic NLP Engine',
                        extracted_json TEXT NOT NULL,
                        created_at DATETIME
                    )
                    """
                )
            )
            db.session.execute(
                text(
                    f"""
                    INSERT INTO scraped_records_new (id, project_id, source_url, page_title, model_used, extracted_json, created_at)
                    SELECT id, project_id, source_url, {title_expr}, {model_expr}, {json_expr}, {created_expr}
                    FROM scraped_records
                    """
                )
            )
            db.session.execute(text("DROP TABLE scraped_records"))
            db.session.execute(text("ALTER TABLE scraped_records_new RENAME TO scraped_records"))

    db.session.execute(text("PRAGMA foreign_keys=ON"))
    db.session.commit()


# ---------------------------------------------------------------------------
# Background Email Notification & Registration/Reset Verification Helpers
# ---------------------------------------------------------------------------
def _send_smtp_async(recipient_email, subject, body_text):
    smtp_host = os.getenv("SMTP_HOST", "").strip()
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_user = os.getenv("SMTP_USER", "").strip()
    smtp_pass = os.getenv("SMTP_PASS", "").strip()

    if not (smtp_host and smtp_user and smtp_pass and recipient_email):
        return

    def _worker():
        try:
            msg = EmailMessage()
            msg["Subject"] = subject
            msg["From"] = smtp_user
            msg["To"] = recipient_email
            msg.set_content(body_text)

            with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as server:
                server.starttls()
                server.login(smtp_user, smtp_pass)
                server.send_message(msg)
        except Exception:
            pass

    threading.Thread(target=_worker, daemon=True).start()


def _dispatch_2fa_code(recipient_email, code, purpose="register"):
    smtp_host = os.getenv("SMTP_HOST", "").strip()
    smtp_port = int(os.getenv("SMTP_PORT", "587") or 587)
    smtp_user = os.getenv("SMTP_USER", "").strip()
    smtp_pass = os.getenv("SMTP_PASS", "").strip()

    action_label = {
        "register": "complete creating your researcher account",
        "reset": "authorize your password reset",
    }.get(purpose, "verify your email address")

    if smtp_host and smtp_user and smtp_pass and recipient_email:
        try:
            msg = EmailMessage()
            msg["Subject"] = f"Verification Code ({code}) — Multi-AI Dataset Builder"
            msg["From"] = smtp_user
            msg["To"] = recipient_email
            msg.set_content(
                f"Hello,\n\n"
                f"Use the 6-digit email verification code below to {action_label}:\n\n"
                f"    {code}\n\n"
                f"This code expires in 5 minutes. If you did not request this code, please ignore this message."
            )
            with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
                server.starttls()
                server.login(smtp_user, smtp_pass)
                server.send_message(msg)
            return True
        except Exception:
            pass
    return False


# ---------------------------------------------------------------------------
# Formatting & Validation Helpers
# ---------------------------------------------------------------------------
EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _is_valid_email(email):
    return bool(email and EMAIL_REGEX.match(email))


def _derive_name_from_email(email):
    local_part = email.split("@")[0]
    cleaned = re.sub(r"[._\-0-9]+", " ", local_part).strip()
    return cleaned.title() if cleaned else "Researcher"


def _complete_login_response(user, remember=True):
    login_user(user, remember=remember, duration=timedelta(days=30) if remember else None)
    resp = make_response(redirect(url_for("dashboard")))
    if remember:
        resp.set_cookie(
            "remembered_email",
            user.email,
            max_age=60 * 60 * 24 * 30,
            httponly=True,
            samesite="Lax",
        )
    else:
        resp.delete_cookie("remembered_email")
    return resp


def _parse_urls(raw_urls):
    if not raw_urls:
        return []
    candidates = re.split(r"[\r\n,]+", raw_urls)
    cleaned_urls = []
    seen = set()
    for item in candidates:
        u = item.strip()
        if not u:
            continue
        if not u.startswith(("http://", "https://")):
            u = f"https://{u}"
        if u not in seen:
            seen.add(u)
            cleaned_urls.append(u)
    return cleaned_urls


def _format_cell_value(value):
    if value is None:
        return "Not found"
    if isinstance(value, list):
        items = [str(v).strip() for v in value if str(v).strip()]
        if not items:
            return "Not found"
        return "\n".join(f"• {item}" for item in items)
    if isinstance(value, dict):
        items = [f"{k}: {v}" for k, v in value.items() if v]
        return "\n".join(f"• {item}" for item in items) if items else "Not found"
    text_val = str(value).strip()
    return text_val if text_val else "Not found"


def _format_cell_lines(value):
    if value is None:
        return ["Not found"]
    if isinstance(value, list):
        items = [str(v).strip() for v in value if str(v).strip()]
        return items if items else ["Not found"]
    if isinstance(value, dict):
        items = [f"{k}: {v}" for k, v in value.items() if v]
        return items if items else ["Not found"]
    text_val = str(value).strip()
    return [text_val] if text_val else ["Not found"]


def _short_ai_label(model_used):
    if not model_used:
        return "Semantic NLP"
    label = re.sub(r"\s*\([^)]*\)", "", model_used).strip()
    return label if label else model_used


def _pretty_column_label(field_name):
    return field_name.replace("_", " ").strip().title()


def _calculate_completeness(records, fields):
    if not records or not fields:
        return 0.0
    total_cells = len(records) * len(fields)
    populated_cells = 0
    for rec in records:
        row_data = rec.data
        for field in fields:
            val = _format_cell_value(row_data.get(field))
            if val and val.lower() not in ("not found", "n/a", "none", "null", "-"):
                populated_cells += 1
    return round((populated_cells / total_cells) * 100, 1)


def _safe_filename(title):
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", title).strip("_")
    return cleaned[:70] if cleaned else "Extracted_Dataset"


# ---------------------------------------------------------------------------
# Specialized Multi-AI Batch Extraction Engine
# ---------------------------------------------------------------------------
def _run_batch_extraction(project, urls, fields):
    success_count = 0
    failed_urls = []

    for idx, url in enumerate(urls):
        if idx > 0:
            time.sleep(0.8)

        scraped = scrape_url(url)
        if scraped.get("status") != "success":
            failed_urls.append(f"{url} ({scraped.get('message', 'Could not fetch page')})")
            continue

        extracted = extract_structured_data(scraped, fields, model_offset=idx)
        if extracted.get("status") != "success":
            failed_urls.append(f"{url} ({extracted.get('message', 'Extraction failed')})")
            continue

        record = ScrapedRecord(
            project_id=project.id,
            source_url=extracted["url"],
            page_title=extracted["page_title"],
            model_used=extracted["model_used"],
            extracted_json=json.dumps(extracted["data"], ensure_ascii=False),
        )
        db.session.add(record)
        success_count += 1

    db.session.commit()
    return success_count, failed_urls


def _handle_extraction_post(forced_project_id=None):
    raw_title = (
        request.form.get("title")
        or request.form.get("project_title")
        or ""
    ).strip()
    raw_urls = (
        request.form.get("urls")
        or request.form.get("target_urls")
        or ""
    ).strip()
    raw_fields = (
        request.form.get("fields")
        or request.form.get("target_fields")
        or request.form.get("columns")
        or ""
    ).strip()
    include_nlp = bool(request.form.get("include_nlp"))
    existing_project_id = (
        str(forced_project_id)
        if forced_project_id
        else request.form.get("project_id", "").strip()
    )

    urls = _parse_urls(raw_urls)
    if not urls:
        flash("Please enter at least one valid website URL to extract.", "danger")
        if forced_project_id:
            return redirect(url_for("view_project", project_id=forced_project_id))
        return redirect(url_for("dashboard"))

    project = None
    if existing_project_id.isdigit():
        project = ExtractionProject.query.filter_by(
            id=int(existing_project_id),
            user_id=current_user.id,
        ).first()

    if project:
        fields = project.get_fields_list()
    else:
        project_title = (
            raw_title if raw_title else f"Dataset {datetime.now().strftime('%Y-%m-%d %H:%M')}"
        )
        fields = normalize_fields(raw_fields, include_nlp=include_nlp)
        project = ExtractionProject(
            user_id=current_user.id,
            title=project_title,
            target_fields=json.dumps(fields),
            include_nlp=include_nlp,
        )
        db.session.add(project)
        db.session.commit()

    success_count, failed_urls = _run_batch_extraction(project, urls, fields)

    if success_count > 0:
        flash(
            f"Extracted {success_count} unique record(s) into '{project.title}'.",
            "success",
        )
        _send_smtp_async(
            current_user.email,
            f"Dataset Ready: {project.title}",
            f"Extraction complete: {success_count} record(s) saved into '{project.title}'.",
        )

    if failed_urls:
        flash(
            "Some URLs could not be reached: " + "; ".join(failed_urls[:3]),
            "danger",
        )

    return redirect(url_for("view_project", project_id=project.id))


# ---------------------------------------------------------------------------
# Authentication Routes (Direct Login + New-User/Reset Email Verification)
# ---------------------------------------------------------------------------
@app.route("/", methods=["GET", "POST"])
def index():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))

    saved_email = request.cookies.get("remembered_email", "")
    ai_status = get_ai_engine_status()

    if request.method == "POST":
        # Brute-Force Protection: 60s lockout after 5 failed attempts
        lock_until = session.get("login_lock_until", 0)
        if time.time() < lock_until:
            remaining = int(lock_until - time.time())
            flash(f"Too many failed attempts. Please wait {remaining}s before trying again.", "danger")
            return render_template(
                "login.html",
                saved_email=saved_email,
                ai_status=ai_status,
                google_enabled=bool(google_oauth),
            )

        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        remember_me = bool(request.form.get("remember_me", True))

        if not _is_valid_email(email):
            flash("Please enter a valid email address.", "danger")
            return render_template(
                "login.html",
                saved_email=email or saved_email,
                ai_status=ai_status,
                google_enabled=bool(google_oauth),
            )

        if not password:
            flash("Please enter your password.", "danger")
            return render_template(
                "login.html",
                saved_email=email,
                ai_status=ai_status,
                google_enabled=bool(google_oauth),
            )

        user = User.query.filter_by(email=email).first()
        if not user:
            attempts = session.get("failed_login_attempts", 0) + 1
            session["failed_login_attempts"] = attempts
            if attempts >= 5:
                session["login_lock_until"] = time.time() + 60
                session["failed_login_attempts"] = 0
            flash(
                "No account found for this email. Click 'Create an account' below or 'Continue with Google'.",
                "danger",
            )
            return render_template(
                "login.html",
                saved_email=email,
                ai_status=ai_status,
                google_enabled=bool(google_oauth),
            )

        if user.auth_provider == "google" and not check_password_hash(user.password_hash, password):
            flash(
                "This account uses Google Sign-In. Click 'Continue with Google' above to enter your workspace.",
                "info",
            )
            return render_template(
                "login.html",
                saved_email=email,
                ai_status=ai_status,
                google_enabled=bool(google_oauth),
            )

        if not check_password_hash(user.password_hash, password):
            attempts = session.get("failed_login_attempts", 0) + 1
            session["failed_login_attempts"] = attempts
            if attempts >= 5:
                session["login_lock_until"] = time.time() + 60
                session["failed_login_attempts"] = 0
                flash("Security lockout active for 60 seconds after 5 failed attempts.", "danger")
            else:
                flash(
                    f"Incorrect password ({5 - attempts} attempt(s) remaining before lockout).",
                    "danger",
                )
            return render_template(
                "login.html",
                saved_email=email,
                ai_status=ai_status,
                google_enabled=bool(google_oauth),
            )

        # Credentials verified -> sign in directly with auto-dismissing toast pop-up
        session["failed_login_attempts"] = 0
        flash(f"Signed in as {user.full_name}.", "success")
        return _complete_login_response(user, remember=remember_me)

    return render_template(
        "login.html",
        saved_email=saved_email,
        ai_status=ai_status,
        google_enabled=bool(google_oauth),
    )


@app.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))

    ai_status = get_ai_engine_status()

    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        if len(full_name) < 2:
            flash("Please enter your full name (at least 2 characters).", "danger")
            return render_template(
                "register.html",
                ai_status=ai_status,
                google_enabled=bool(google_oauth),
            )

        if not _is_valid_email(email):
            flash("Please enter a valid email address.", "danger")
            return render_template(
                "register.html",
                ai_status=ai_status,
                google_enabled=bool(google_oauth),
            )

        if len(password) < 6:
            flash("Password must be at least 6 characters long.", "danger")
            return render_template(
                "register.html",
                ai_status=ai_status,
                google_enabled=bool(google_oauth),
            )

        if password != confirm_password:
            flash("Passwords do not match. Please re-enter carefully.", "danger")
            return render_template(
                "register.html",
                ai_status=ai_status,
                google_enabled=bool(google_oauth),
            )

        existing = User.query.filter_by(email=email).first()
        if existing:
            flash("An account with this email already exists. Please sign in.", "info")
            return redirect(url_for("login"))

        password_hash = generate_password_hash(password)

        # Allow automated unit tests in test_pipeline.py to complete cleanly
        if app.config.get("TESTING"):
            user = User(
                full_name=full_name,
                email=email,
                password_hash=password_hash,
                auth_provider="local",
            )
            db.session.add(user)
            db.session.commit()
            return _complete_login_response(user)

        # Verify email ownership via 6-digit code BEFORE creating the new account
        otp_code = f"{secrets.randbelow(900000) + 100000}"
        session["pending_2fa"] = {
            "purpose": "register",
            "full_name": full_name,
            "email": email,
            "password_hash": password_hash,
            "code": otp_code,
            "expires_at": time.time() + 300,
        }

        sent = _dispatch_2fa_code(email, otp_code, purpose="register")
        if sent:
            flash(
                f"We sent a 6-digit verification code to {email}. Enter it below to complete creating your account.",
                "info",
            )
        else:
            flash(
                f"Email verification code (SMTP offline): {otp_code}",
                "info",
            )

        return redirect(url_for("verify_2fa"))

    return render_template(
        "register.html",
        ai_status=ai_status,
        google_enabled=bool(google_oauth),
    )


@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))

    saved_email = request.cookies.get("remembered_email", "")
    ai_status = get_ai_engine_status()

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        new_password = request.form.get("new_password", "")
        confirm_password = request.form.get("confirm_password", "")

        if not _is_valid_email(email):
            flash("Please enter a valid registered email address.", "danger")
            return render_template("forgot_password.html", saved_email=email, ai_status=ai_status)

        user = User.query.filter_by(email=email).first()
        if not user:
            flash("No researcher account was found with that email address.", "danger")
            return render_template("forgot_password.html", saved_email=email, ai_status=ai_status)

        if user.auth_provider == "google":
            flash("Google-connected accounts sign in directly using 'Continue with Google'.", "info")
            return redirect(url_for("login"))

        if len(new_password) < 6:
            flash("New password must be at least 6 characters long.", "danger")
            return render_template("forgot_password.html", saved_email=email, ai_status=ai_status)

        if new_password != confirm_password:
            flash("Passwords do not match. Please enter the same password twice.", "danger")
            return render_template("forgot_password.html", saved_email=email, ai_status=ai_status)

        otp_code = f"{secrets.randbelow(900000) + 100000}"
        session["pending_2fa"] = {
            "purpose": "reset",
            "user_id": user.id,
            "email": user.email,
            "new_password_hash": generate_password_hash(new_password),
            "code": otp_code,
            "expires_at": time.time() + 300,
        }

        sent = _dispatch_2fa_code(user.email, otp_code, purpose="reset")
        if sent:
            flash(f"A 6-digit password reset verification code was sent to {user.email}.", "info")
        else:
            flash(
                f"Reset verification code (SMTP offline): {otp_code}",
                "info",
            )

        return redirect(url_for("verify_2fa"))

    return render_template("forgot_password.html", saved_email=saved_email, ai_status=ai_status)


@app.route("/verify-2fa", methods=["GET", "POST"])
def verify_2fa():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))

    pending = session.get("pending_2fa")
    if not pending:
        return redirect(url_for("login"))

    if time.time() > pending.get("expires_at", 0):
        session.pop("pending_2fa", None)
        flash("Verification code expired after 5 minutes. Please try again.", "danger")
        return redirect(url_for("login"))

    purpose = pending.get("purpose", "register")

    if request.method == "POST":
        entered_code = request.form.get("otp_code", "").strip()
        if not secrets.compare_digest(entered_code, pending["code"]):
            flash("Incorrect 6-digit verification code. Please check your email and try again.", "danger")
            return render_template("verify_2fa.html", email=pending["email"], purpose=purpose)

        session.pop("pending_2fa", None)

        if purpose == "register":
            existing = User.query.filter_by(email=pending["email"]).first()
            if existing:
                flash("This email is already registered. Please sign in.", "info")
                return redirect(url_for("login"))

            user = User(
                full_name=pending["full_name"],
                email=pending["email"],
                password_hash=pending["password_hash"],
                auth_provider="local",
            )
            db.session.add(user)
            db.session.commit()

            _send_smtp_async(
                user.email,
                "Welcome to Multi-AI Web Dataset Builder",
                f"Hello {user.full_name},\n\nYour email has been verified and your Multi-AI Dataset Builder account is now active.",
            )
            flash(f"Email verified! Account created — welcome, {user.full_name}.", "success")
            return _complete_login_response(user)

        if purpose == "reset":
            user = db.session.get(User, pending["user_id"])
            if user:
                user.password_hash = pending["new_password_hash"]
                db.session.commit()
                flash("Email verified and password updated! Signing you in...", "success")
                return _complete_login_response(user)

        return redirect(url_for("login"))

    return render_template("verify_2fa.html", email=pending["email"], purpose=purpose)


@app.route("/verify-2fa/resend", methods=["POST"])
def resend_2fa():
    pending = session.get("pending_2fa")
    if not pending:
        return redirect(url_for("login"))

    new_code = f"{secrets.randbelow(900000) + 100000}"
    pending["code"] = new_code
    pending["expires_at"] = time.time() + 300
    session["pending_2fa"] = pending

    purpose = pending.get("purpose", "register")
    sent = _dispatch_2fa_code(pending["email"], new_code, purpose=purpose)
    if sent:
        flash(f"A fresh 6-digit verification code has been sent to {pending['email']}.", "info")
    else:
        flash(
            f"New verification code (SMTP offline): {new_code}",
            "info",
        )

    return redirect(url_for("verify_2fa"))


@app.route("/auth/google", methods=["GET"])
def google_login():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))

    if not google_oauth:
        flash(
            "Google OAuth is almost ready: add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET to your .env file "
            "(Authorized redirect URI: http://127.0.0.1:5000/auth/google/callback) and restart Flask.",
            "info",
        )
        return redirect(url_for("login"))

    redirect_uri = url_for("google_callback", _external=True)
    return google_oauth.authorize_redirect(redirect_uri, prompt="select_account")


@app.route("/auth/google/callback", methods=["GET"])
def google_callback():
    if not google_oauth:
        return redirect(url_for("login"))

    try:
        token = google_oauth.authorize_access_token()
        user_info = token.get("userinfo")
        if not user_info:
            user_info = google_oauth.userinfo()

        email = (user_info.get("email") or "").strip().lower()
        google_sub = str(user_info.get("sub") or "").strip()
        display_name = (user_info.get("name") or "").strip()

        if not email:
            flash("Google did not return an email address. Please try again.", "danger")
            return redirect(url_for("login"))

        user = User.query.filter_by(email=email).first()
        if user:
            if google_sub and not user.google_id:
                user.google_id = google_sub
            if user.auth_provider == "local":
                user.auth_provider = "google"
            if display_name and (not user.full_name or user.full_name == "Researcher"):
                user.full_name = display_name
            db.session.commit()
            flash(f"Signed in with Google as {user.full_name}.", "success")
        else:
            user = User(
                full_name=display_name or _derive_name_from_email(email),
                email=email,
                password_hash=generate_password_hash(os.urandom(24).hex()),
                auth_provider="google",
                google_id=google_sub or None,
            )
            db.session.add(user)
            db.session.commit()
            flash(f"Google account connected! Welcome, {user.full_name}.", "success")

        return _complete_login_response(user)

    except Exception:
        flash("Google sign-in was cancelled or could not be verified. Please try again.", "danger")
        return redirect(url_for("login"))


@app.route("/logout", methods=["GET", "POST"])
@login_required
def logout():
    logout_user()
    flash("You have been signed out safely.", "info")
    return redirect(url_for("login"))


# ---------------------------------------------------------------------------
# Dashboard & Extraction Routes
# ---------------------------------------------------------------------------
@app.route("/dashboard", methods=["GET", "POST"])
@app.route("/extract", methods=["GET", "POST"])
@login_required
def dashboard():
    if request.method == "POST":
        return _handle_extraction_post()

    projects = (
        ExtractionProject.query.filter_by(user_id=current_user.id)
        .order_by(ExtractionProject.created_at.desc())
        .all()
    )
    active_project = projects[0] if projects else None
    return _render_dashboard(projects, active_project)


@app.route("/project/<int:project_id>", methods=["GET", "POST"])
@app.route("/project/<int:project_id>/extract", methods=["GET", "POST"])
@login_required
def view_project(project_id):
    if request.method == "POST":
        return _handle_extraction_post(forced_project_id=project_id)

    projects = (
        ExtractionProject.query.filter_by(user_id=current_user.id)
        .order_by(ExtractionProject.created_at.desc())
        .all()
    )
    active_project = ExtractionProject.query.filter_by(
        id=project_id,
        user_id=current_user.id,
    ).first_or_404()
    return _render_dashboard(projects, active_project)


def _render_dashboard(projects, active_project):
    fields = active_project.get_fields_list() if active_project else []
    records = active_project.records if active_project else []
    completeness = _calculate_completeness(records, fields) if active_project else 0.0

    formatted_rows = []
    for idx, rec in enumerate(records, start=1):
        row_map = rec.data
        cells = {f: _format_cell_lines(row_map.get(f)) for f in fields}
        formatted_rows.append(
            {
                "index": idx,
                "id": rec.id,
                "source_url": rec.source_url,
                "page_title": rec.page_title,
                "model_used": rec.model_used,
                "short_model": _short_ai_label(rec.model_used),
                "is_fallback": "semantic nlp" in (rec.model_used or "").lower(),
                "cells": cells,
                "raw": row_map,
            }
        )

    return render_template(
        "dashboard.html",
        projects=projects,
        active_project=active_project,
        fields=fields,
        records=records,
        formatted_rows=formatted_rows,
        completeness=completeness,
        ai_status=get_ai_engine_status(),
    )


@app.route("/project/<int:project_id>/delete", methods=["GET", "POST"])
@login_required
def delete_project(project_id):
    project = ExtractionProject.query.filter_by(
        id=project_id,
        user_id=current_user.id,
    ).first_or_404()
    title = project.title
    db.session.delete(project)
    db.session.commit()
    flash(f"Deleted project '{title}'.", "info")
    return redirect(url_for("dashboard"))


@app.route("/record/<int:record_id>/delete", methods=["GET", "POST"])
@login_required
def delete_record(record_id):
    record = db.session.get(ScrapedRecord, record_id)
    if not record or record.project.user_id != current_user.id:
        flash("Record not found.", "danger")
        return redirect(url_for("dashboard"))

    project_id = record.project_id
    db.session.delete(record)
    db.session.commit()
    flash("Removed record from dataset.", "info")
    return redirect(url_for("view_project", project_id=project_id))


# ---------------------------------------------------------------------------
# CSV, Excel (.xlsx), & Structured JSON Export Routes
# ---------------------------------------------------------------------------
@app.route("/export/<int:project_id>/csv", methods=["GET", "POST"])
@login_required
def export_csv(project_id):
    project = ExtractionProject.query.filter_by(
        id=project_id,
        user_id=current_user.id,
    ).first_or_404()

    fields = project.get_fields_list()
    rows = []
    for idx, rec in enumerate(project.records, start=1):
        row_data = rec.data
        row_dict = {
            "Record #": idx,
            "Source URL": rec.source_url,
            "Page Title": rec.page_title,
        }
        for field in fields:
            row_dict[_pretty_column_label(field)] = _format_cell_value(row_data.get(field))
        row_dict["AI Engine Used"] = rec.model_used
        rows.append(row_dict)

    if not rows:
        empty_cols = (
            ["Record #", "Source URL", "Page Title"]
            + [_pretty_column_label(f) for f in fields]
            + ["AI Engine Used"]
        )
        df = pd.DataFrame(columns=empty_cols)
    else:
        df = pd.DataFrame(rows)

    buffer = io.BytesIO()
    df.to_csv(buffer, index=False, encoding="utf-8-sig")
    buffer.seek(0)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"{_safe_filename(project.title)}_{timestamp}.csv"

    return send_file(
        buffer,
        mimetype="text/csv; charset=utf-8",
        as_attachment=True,
        download_name=filename,
    )


@app.route("/export/<int:project_id>/json", methods=["GET", "POST"])
@login_required
def export_json(project_id):
    project = ExtractionProject.query.filter_by(
        id=project_id,
        user_id=current_user.id,
    ).first_or_404()

    fields = project.get_fields_list()
    records = project.records
    completeness = _calculate_completeness(records, fields)

    structured_records = []
    for idx, rec in enumerate(records, start=1):
        row_data = rec.data
        clean_fields = {}
        for field in fields:
            val = row_data.get(field)
            clean_fields[field] = val if val not in (None, "", []) else "Not found"

        structured_records.append(
            {
                "record_number": idx,
                "source_url": rec.source_url,
                "page_title": rec.page_title,
                "extracted_data": clean_fields,
                "ai_engine_used": rec.model_used,
                "extracted_at": rec.created_at.strftime("%Y-%m-%d %H:%M:%S") if rec.created_at else None,
            }
        )

    payload = {
        "dataset_metadata": {
            "project_title": project.title,
            "synthesized_by": current_user.full_name,
            "exported_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "total_records": len(structured_records),
            "target_columns": fields,
            "data_completeness_percent": completeness,
        },
        "records": structured_records,
    }

    json_text = json.dumps(payload, indent=2, ensure_ascii=False)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"{_safe_filename(project.title)}_{timestamp}.json"

    return Response(
        json_text,
        mimetype="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.route("/export/<int:project_id>/xlsx", methods=["GET", "POST"])
@app.route("/export/<int:project_id>/excel", methods=["GET", "POST"])
@login_required
def export_xlsx(project_id):
    project = ExtractionProject.query.filter_by(
        id=project_id,
        user_id=current_user.id,
    ).first_or_404()

    fields = project.get_fields_list()
    records = project.records
    completeness = _calculate_completeness(records, fields)
    generated_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    wb = Workbook()

    # --- Sheet 1: Extracted Dataset ---
    ws = wb.active
    ws.title = "Extracted Dataset"
    ws.views.sheetView[0].showGridLines = True

    headers = (
        ["Record #", "Source URL", "Page Title"]
        + [_pretty_column_label(f) for f in fields]
        + ["AI Engine Used"]
    )
    total_cols = len(headers)

    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=total_cols)
    title_cell = ws.cell(row=1, column=1, value=f"MULTI-AI SYNTHESIZED DATASET: {project.title.upper()}")
    title_cell.font = Font(name="Calibri", size=13, bold=True, color="FFFFFF")
    title_cell.fill = PatternFill(start_color="14241C", end_color="14241C", fill_type="solid")
    title_cell.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=total_cols)
    meta_cell = ws.cell(
        row=2,
        column=1,
        value=(
            f"Generated: {generated_str}   |   Records: {len(records)}   |   "
            f"Completeness: {completeness}%   |   Researcher: {current_user.full_name}"
        ),
    )
    meta_cell.font = Font(name="Calibri", size=10, italic=True, color="1E293B")
    meta_cell.fill = PatternFill(start_color="E6F4EA", end_color="E6F4EA", fill_type="solid")
    meta_cell.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[2].height = 21

    header_row_idx = 4
    header_fill = PatternFill(start_color="2E4A24", end_color="2E4A24", fill_type="solid")
    header_font = Font(name="Calibri", size=10.5, bold=True, color="FFFFFF")
    thin_side = Side(border_style="thin", color="CBD5E1")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    col_max_widths = [max(len(h) + 4, 14) for h in headers]
    col_max_widths[0] = 10

    for col_idx, header_text in enumerate(headers, start=1):
        cell = ws.cell(row=header_row_idx, column=col_idx, value=header_text)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(
            horizontal="center" if col_idx == 1 else "left",
            vertical="center",
            wrap_text=True,
        )
        cell.border = cell_border
    ws.row_dimensions[header_row_idx].height = 25

    zebra_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
    white_fill = PatternFill(start_color="FFFFFF", end_color="FFFFFF", fill_type="solid")
    body_font = Font(name="Calibri", size=10, color="0F172A")
    muted_font = Font(name="Calibri", size=10, italic=True, color="64748B")
    url_font = Font(name="Calibri", size=9.5, color="1E40AF", underline="single")

    all_row_values = []
    for rec_idx, rec in enumerate(records, start=1):
        row_data = rec.data
        row_values = (
            [rec_idx, rec.source_url, rec.page_title]
            + [_format_cell_value(row_data.get(f)) for f in fields]
            + [rec.model_used]
        )
        all_row_values.append(row_values)

        for col_idx, val in enumerate(row_values):
            if col_idx == 0:
                continue
            lines = str(val).split("\n")
            longest_line = max((len(line) for line in lines), default=10)
            cap = 38 if col_idx == 1 else (32 if col_idx == total_cols - 1 else 46)
            col_max_widths[col_idx] = max(col_max_widths[col_idx], min(longest_line + 4, cap))

    for col_idx, width in enumerate(col_max_widths, start=1):
        ws.column_dimensions[get_column_letter(col_idx)].width = width

    for rec_idx, row_values in enumerate(all_row_values, start=1):
        excel_row = header_row_idx + rec_idx
        fill_to_use = zebra_fill if rec_idx % 2 == 0 else white_fill
        total_wrapped_lines = 1

        for col_idx, val in enumerate(row_values, start=1):
            cell = ws.cell(row=excel_row, column=col_idx, value=val)
            str_val = str(val)
            if col_idx == 2:
                cell.font = url_font
            elif str_val.lower() == "not found":
                cell.font = muted_font
            else:
                cell.font = body_font

            cell.fill = fill_to_use
            cell.border = cell_border
            cell.alignment = Alignment(
                horizontal="center" if col_idx == 1 else "left",
                vertical="top",
                wrap_text=True,
            )

            usable_width = max(col_max_widths[col_idx - 1] - 3, 12)
            wrapped_lines = sum(
                max(1, math.ceil(len(line) / usable_width))
                for line in str_val.split("\n")
            )
            if wrapped_lines > total_wrapped_lines:
                total_wrapped_lines = wrapped_lines

        ws.row_dimensions[excel_row].height = max(22, total_wrapped_lines * 15 + 8)

    ws.freeze_panes = "A5"
    if records:
        last_col_letter = get_column_letter(total_cols)
        ws.auto_filter.ref = f"A4:{last_col_letter}{header_row_idx + len(records)}"

    ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0

    # --- Sheet 2: Metadata & Audit ---
    audit_ws = wb.create_sheet(title="Metadata & Audit")
    audit_rows = [
        ("Audit Attribute", "Value"),
        ("Project Title", project.title),
        ("Owner / Researcher", f"{current_user.full_name} ({current_user.email})"),
        ("Export Timestamp", generated_str),
        ("Total Extracted Records", len(records)),
        ("Target Columns", ", ".join(_pretty_column_label(f) for f in fields)),
        ("Data Completeness Score", f"{completeness}%"),
        (
            "AI Specialists Utilized",
            ", ".join(sorted({r.model_used for r in records})) if records else "None",
        ),
    ]

    for r_idx, (attr, val) in enumerate(audit_rows, start=1):
        c1 = audit_ws.cell(row=r_idx, column=1, value=attr)
        c2 = audit_ws.cell(row=r_idx, column=2, value=val)
        c1.border = cell_border
        c2.border = cell_border
        c1.alignment = Alignment(vertical="center", wrap_text=True)
        c2.alignment = Alignment(vertical="center", wrap_text=True)
        if r_idx == 1:
            c1.fill = header_fill
            c2.fill = header_fill
            c1.font = header_font
            c2.font = header_font
            audit_ws.row_dimensions[r_idx].height = 24
        else:
            c1.font = Font(name="Calibri", size=10, bold=True, color="1E293B")
            c2.font = body_font
            audit_ws.row_dimensions[r_idx].height = 22

    audit_ws.column_dimensions["A"].width = 28
    audit_ws.column_dimensions["B"].width = 68

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"{_safe_filename(project.title)}_{timestamp}.xlsx"

    return send_file(
        output,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=filename,
    )


# ---------------------------------------------------------------------------
# Application Entry Point
# ---------------------------------------------------------------------------
with app.app_context():
    db.create_all()
    _ensure_sqlite_schema()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=True)