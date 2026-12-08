from datetime import datetime, timezone

from flask_login import UserMixin
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()


class User(UserMixin, db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=True)
    auth_provider = db.Column(db.String(30), nullable=False, default="email")
    google_sub = db.Column(db.String(120), unique=True, nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    projects = db.relationship(
        "Project", backref="owner", lazy=True, cascade="all, delete-orphan"
    )


class Project(db.Model):
    __tablename__ = "projects"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    name = db.Column(db.String(150), nullable=False)
    target_fields = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    records = db.relationship(
        "ScrapedRecord", backref="project", lazy=True, cascade="all, delete-orphan"
    )
    exports = db.relationship(
        "ExportLog", backref="project", lazy=True, cascade="all, delete-orphan"
    )


class ScrapedRecord(db.Model):
    __tablename__ = "scraped_records"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id"), nullable=False)
    source_url = db.Column(db.Text, nullable=False)
    page_title = db.Column(db.String(255), nullable=True)
    model_used = db.Column(db.String(100), nullable=False)
    extracted_json = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))


class ExportLog(db.Model):
    __tablename__ = "export_logs"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id"), nullable=False)
    file_format = db.Column(db.String(20), nullable=False)
    file_path = db.Column(db.String(255), nullable=False)
    exported_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))