"""Append-only EMV client HTML report versions.

Each saved Client HTML report is a new file and a new html_reports row.
Existing report files, version rows, and stored savings percents are never
rewritten. A version is listable only when the five tracking savings
percents are present.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

VERSION_COLUMNS = (
    ("kwh_savings", "DOUBLE NULL"),
    ("kw_peak_savings", "DOUBLE NULL"),
    ("pf_savings", "DOUBLE NULL"),
    ("kvar_savings", "DOUBLE NULL"),
    ("kva_savings", "DOUBLE NULL"),
    ("analysis_date", "VARCHAR(32) NULL"),
    ("off_period_start", "VARCHAR(64) NULL"),
    ("off_period_end", "VARCHAR(64) NULL"),
    ("on_period_start", "VARCHAR(64) NULL"),
    ("on_period_end", "VARCHAR(64) NULL"),
    ("content_hash", "CHAR(64) NULL"),
    ("project_id", "INT NULL"),
    ("tracking_analysis_id", "INT NULL"),
    ("generated_at", "VARCHAR(32) NULL"),
)

SAVINGS_KEYS = (
    "kwh_savings",
    "kw_peak_savings",
    "pf_savings",
    "kvar_savings",
    "kva_savings",
)


def _to_tracking_decimal(value):
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    return number / 100.0 if number > 1 else number


def _first_present(mapping, keys):
    if not isinstance(mapping, dict):
        return None
    for key in keys:
        if key in mapping and mapping.get(key) is not None and mapping.get(key) != "":
            return mapping.get(key)
    return None


def extract_tracking_savings(results):
    """Return the five savings percents Push to Tracking already sends."""
    results = results if isinstance(results, dict) else {}
    financial = results.get("financial_debug") or results.get("bill_weighted") or results
    if not isinstance(financial, dict):
        financial = results
    executive = results.get("executive_summary") if isinstance(results.get("executive_summary"), dict) else {}
    savings = results.get("savings") if isinstance(results.get("savings"), dict) else {}

    def pick(financial_keys, executive_keys, savings_keys):
        value = _first_present(financial, financial_keys)
        if value is None:
            value = _first_present(executive, executive_keys)
        if value is None:
            value = _first_present(savings, savings_keys)
        if value is None:
            value = _first_present(results, financial_keys)
        return _to_tracking_decimal(value)

    return {
        "kwh_savings": pick(
            ("kwh_savings_percent", "kwhSavingsPercent", "kwhSavings"),
            ("kwh_savings_percent",),
            ("kwh_percent",),
        ),
        "kw_peak_savings": pick(
            ("kw_peak_savings_percent", "kwPeakSavingsPercent", "kwPeakSavings"),
            ("kw_peak_savings_percent",),
            ("kw_percent",),
        ),
        "pf_savings": pick(
            ("pf_savings_percent", "pfSavings"),
            ("pf_savings_percent",),
            ("pf_percent",),
        ),
        "kvar_savings": pick(
            ("kvar_savings_percent", "kvarSavings"),
            ("kvar_savings_percent",),
            ("kvar_percent",),
        ),
        "kva_savings": pick(
            ("kva_savings_percent", "kvaSavings"),
            ("kva_savings_percent",),
            ("kva_percent",),
        ),
    }


def savings_complete(savings):
    return all(savings.get(key) is not None for key in SAVINGS_KEYS)


def content_hash(html_content):
    return hashlib.sha256((html_content or "").encode("utf-8")).hexdigest()


def safe_project_folder(project_name):
    cleaned = re.sub(r"[^A-Za-z0-9_\-]+", "_", str(project_name or "")).strip("_")
    return cleaned or "HTML_Export"


def normalize_project_key(project_name):
    return re.sub(r"[^a-z0-9]+", "", str(project_name or "").lower())


def project_name_aliases(project_name):
    name = str(project_name or "").strip()
    aliases = {name}
    if name:
        aliases.add(name.replace(" ", "_"))
        aliases.add(name.replace("_", " "))
        aliases.add(safe_project_folder(name))
    return [alias for alias in aliases if alias]


def project_names_match(left, right):
    left_key = normalize_project_key(left)
    right_key = normalize_project_key(right)
    if not left_key or not right_key:
        return False
    return left_key == right_key or left_key in right_key or right_key in left_key


def unique_report_path(reports_root, project_name, timestamp=None):
    """Return a new report path. Never reuse or overwrite an existing file."""
    folder = Path(reports_root) / safe_project_folder(project_name)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = timestamp or datetime.now().strftime("%Y%m%d_%H%M%S")
    base = f"{safe_project_folder(project_name)}_Client_HTML_Report_{stamp}"
    candidate = folder / f"{base}.html"
    suffix = 1
    while candidate.exists():
        candidate = folder / f"{base}_{suffix}.html"
        suffix += 1
    return candidate


def ensure_version_columns(conn, column_exists):
    for column_name, column_ddl in VERSION_COLUMNS:
        if column_exists(conn, "html_reports", column_name):
            continue
        conn.execute(f"ALTER TABLE html_reports ADD COLUMN {column_name} {column_ddl}")
    conn.commit()


def _row_value(row, key, index):
    if row is None:
        return None
    if isinstance(row, dict):
        return row.get(key)
    try:
        return row[key]
    except Exception:
        return row[index]


def insert_report_version(
    conn,
    *,
    project_name,
    report_name,
    file_path,
    file_size,
    html_content,
    generated_by,
    savings,
    analysis_date=None,
    off_period_start=None,
    off_period_end=None,
    on_period_start=None,
    on_period_end=None,
    project_id=None,
    tracking_analysis_id=None,
    generated_at=None,
    analysis_session_id=None,
    column_exists=None,
):
    """Insert a new version row. Never updates an existing report row."""
    generated_at = generated_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    digest = content_hash(html_content)
    preview = (html_content or "")[:10000]
    columns = [
        "project_name",
        "report_name",
        "report_type",
        "file_path",
        "file_size",
        "report_data",
        "generated_by",
        "status",
    ]
    values = [
        project_name,
        report_name,
        "Client HTML Report",
        str(file_path),
        file_size,
        preview,
        generated_by or 1,
        "final",
    ]
    optional = {
        "analysis_session_id": analysis_session_id,
        "kwh_savings": savings.get("kwh_savings"),
        "kw_peak_savings": savings.get("kw_peak_savings"),
        "pf_savings": savings.get("pf_savings"),
        "kvar_savings": savings.get("kvar_savings"),
        "kva_savings": savings.get("kva_savings"),
        "analysis_date": analysis_date,
        "off_period_start": off_period_start,
        "off_period_end": off_period_end,
        "on_period_start": on_period_start,
        "on_period_end": on_period_end,
        "content_hash": digest,
        "project_id": project_id,
        "tracking_analysis_id": tracking_analysis_id,
        "generated_at": generated_at,
    }
    for column_name, value in optional.items():
        if column_exists and not column_exists(conn, "html_reports", column_name):
            continue
        columns.append(column_name)
        values.append(value)

    placeholders = ", ".join(["?"] * len(columns))
    sql = f"INSERT INTO html_reports ({', '.join(columns)}) VALUES ({placeholders})"
    cursor = conn.cursor()
    cursor.execute(sql, tuple(values))
    conn.commit()
    return cursor.lastrowid


def version_already_seeded(conn, tracking_analysis_id, digest):
    cursor = conn.cursor()
    if tracking_analysis_id is not None:
        cursor.execute(
            "SELECT id FROM html_reports WHERE tracking_analysis_id = ? LIMIT 1",
            (tracking_analysis_id,),
        )
        if cursor.fetchone():
            return True
    if digest:
        cursor.execute(
            "SELECT id FROM html_reports WHERE content_hash = ? LIMIT 1",
            (digest,),
        )
        if cursor.fetchone():
            return True
    return False


def find_existing_html_by_hash(reports_root, digest):
    root = Path(reports_root)
    if not root.exists() or not digest:
        return None
    for path in root.rglob("*Client_HTML_Report_*.html"):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if content_hash(text) == digest:
            return path
    return None


def list_report_versions(conn, project_name=None, project_id=None):
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT id, project_name, project_id, file_path, generated_at, created_at,
               kwh_savings, kw_peak_savings, pf_savings, kvar_savings, kva_savings,
               analysis_date, off_period_start, off_period_end, on_period_start, on_period_end,
               tracking_analysis_id, content_hash
        FROM html_reports
        WHERE kwh_savings IS NOT NULL
          AND kw_peak_savings IS NOT NULL
          AND pf_savings IS NOT NULL
          AND kvar_savings IS NOT NULL
          AND kva_savings IS NOT NULL
        ORDER BY COALESCE(generated_at, created_at) DESC, id DESC
        """
    )
    aliases = set(project_name_aliases(project_name)) if project_name else set()
    versions = []
    for row in cursor.fetchall():
        item = {
            "id": _row_value(row, "id", 0),
            "project_name": _row_value(row, "project_name", 1),
            "project_id": _row_value(row, "project_id", 2),
            "file_path": _row_value(row, "file_path", 3),
            "generated_at": _row_value(row, "generated_at", 4) or _row_value(row, "created_at", 5),
            "kwh_savings": _row_value(row, "kwh_savings", 6),
            "kw_peak_savings": _row_value(row, "kw_peak_savings", 7),
            "pf_savings": _row_value(row, "pf_savings", 8),
            "kvar_savings": _row_value(row, "kvar_savings", 9),
            "kva_savings": _row_value(row, "kva_savings", 10),
            "analysis_date": _row_value(row, "analysis_date", 11),
            "off_period_start": _row_value(row, "off_period_start", 12),
            "off_period_end": _row_value(row, "off_period_end", 13),
            "on_period_start": _row_value(row, "on_period_start", 14),
            "on_period_end": _row_value(row, "on_period_end", 15),
            "tracking_analysis_id": _row_value(row, "tracking_analysis_id", 16),
            "content_hash": _row_value(row, "content_hash", 17),
        }
        if project_id and item["project_id"] and int(item["project_id"]) == int(project_id):
            versions.append(item)
            continue
        if project_name and not project_names_match(project_name, item["project_name"]):
            continue
        versions.append(item)
    return versions


def load_report_version(conn, report_id):
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT id, project_name, project_id, file_path, generated_at, created_at,
               kwh_savings, kw_peak_savings, pf_savings, kvar_savings, kva_savings,
               analysis_date, off_period_start, off_period_end, on_period_start, on_period_end,
               tracking_analysis_id, content_hash
        FROM html_reports
        WHERE id = ?
        LIMIT 1
        """,
        (report_id,),
    )
    row = cursor.fetchone()
    if not row:
        return None
    return {
        "id": _row_value(row, "id", 0),
        "project_name": _row_value(row, "project_name", 1),
        "project_id": _row_value(row, "project_id", 2),
        "file_path": _row_value(row, "file_path", 3),
        "generated_at": _row_value(row, "generated_at", 4) or _row_value(row, "created_at", 5),
        "kwh_savings": _row_value(row, "kwh_savings", 6),
        "kw_peak_savings": _row_value(row, "kw_peak_savings", 7),
        "pf_savings": _row_value(row, "pf_savings", 8),
        "kvar_savings": _row_value(row, "kvar_savings", 9),
        "kva_savings": _row_value(row, "kva_savings", 10),
        "analysis_date": _row_value(row, "analysis_date", 11),
        "off_period_start": _row_value(row, "off_period_start", 12),
        "off_period_end": _row_value(row, "off_period_end", 13),
        "on_period_start": _row_value(row, "on_period_start", 14),
        "on_period_end": _row_value(row, "on_period_end", 15),
        "tracking_analysis_id": _row_value(row, "tracking_analysis_id", 16),
        "content_hash": _row_value(row, "content_hash", 17),
    }


def read_report_html(base_dir, file_path):
    path = Path(file_path)
    if not path.is_absolute():
        path = Path(base_dir) / path
    resolved = path.resolve()
    reports_root = (Path(base_dir) / "reports").resolve()
    if reports_root not in resolved.parents and resolved != reports_root:
        raise ValueError("Report path is outside the reports directory")
    return resolved.read_text(encoding="utf-8", errors="replace")


def fetch_published_tracking_analyses():
    """Read published tracking analyses. Does not write to tracking."""
    config = tracking_db_config()
    if not config:
        return []
    import pymysql

    conn = pymysql.connect(
        host=config["host"],
        port=config["port"],
        user=config["user"],
        password=config["password"],
        database=config["database"],
        cursorclass=pymysql.cursors.DictCursor,
    )
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT ea.id, ea.project_id, ea.kwh_savings, ea.kw_peak_savings, ea.pf_savings,
                       ea.kvar_savings, ea.kva_savings, ea.report_html, ea.analysis_date,
                       ea.off_period_start, ea.off_period_end, ea.on_period_start, ea.on_period_end,
                       p.name AS project_name
                FROM emv_analysis ea
                LEFT JOIN projects p ON p.id = ea.project_id
                WHERE ea.report_html IS NOT NULL
                  AND ea.kwh_savings IS NOT NULL
                  AND ea.kw_peak_savings IS NOT NULL
                  AND ea.pf_savings IS NOT NULL
                  AND ea.kvar_savings IS NOT NULL
                  AND ea.kva_savings IS NOT NULL
                ORDER BY ea.id ASC
                """
            )
            return list(cursor.fetchall())
    finally:
        conn.close()


def seed_published_tracking_versions(conn, *, reports_root, column_exists, generated_by=1):
    """Index published tracking reports as new versions. Never overwrite files or rows."""
    ensure_version_columns(conn, column_exists)
    seeded = 0
    try:
        analyses = fetch_published_tracking_analyses()
    except Exception as exc:
        logger.warning("Could not read published tracking EMV analyses: %s", exc)
        return 0

    latest_by_project = {}
    for analysis in analyses:
        latest_by_project[analysis.get("project_id")] = analysis

    for analysis in latest_by_project.values():
        html_content = analysis.get("report_html") or ""
        digest = content_hash(html_content)
        if version_already_seeded(conn, analysis.get("id"), digest):
            continue
        project_name = analysis.get("project_name") or f"Tracking Project {analysis.get('project_id')}"
        existing = find_existing_html_by_hash(reports_root, digest)
        if existing is None:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            existing = unique_report_path(reports_root, project_name, timestamp=stamp)
            existing.write_text(html_content, encoding="utf-8")
        relative = existing
        try:
            relative = existing.resolve().relative_to(Path(reports_root).resolve().parent)
        except ValueError:
            relative = existing
        savings = {
            "kwh_savings": analysis.get("kwh_savings"),
            "kw_peak_savings": analysis.get("kw_peak_savings"),
            "pf_savings": analysis.get("pf_savings"),
            "kvar_savings": analysis.get("kvar_savings"),
            "kva_savings": analysis.get("kva_savings"),
        }
        insert_report_version(
            conn,
            project_name=project_name,
            report_name="Client_HTML_Report",
            file_path=str(relative),
            file_size=existing.stat().st_size,
            html_content=html_content,
            generated_by=generated_by,
            savings=savings,
            analysis_date=analysis.get("analysis_date"),
            off_period_start=analysis.get("off_period_start"),
            off_period_end=analysis.get("off_period_end"),
            on_period_start=analysis.get("on_period_start"),
            on_period_end=analysis.get("on_period_end"),
            tracking_analysis_id=analysis.get("id"),
            generated_at=str(analysis.get("analysis_date") or datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
            column_exists=column_exists,
        )
        seeded += 1
    return seeded


def tracking_db_config():
    url = os.getenv("TRACKING_DB_URL") or ""
    if url.startswith("mysql://"):
        # mysql://user:pass@host:port/db
        without = url[len("mysql://") :]
        creds, _, rest = without.partition("@")
        user, _, password = creds.partition(":")
        hostport, _, database = rest.partition("/")
        host, _, port = hostport.partition(":")
        return {
            "host": host or "mysql-tracking",
            "port": int(port or 3306),
            "user": user,
            "password": password,
            "database": database or "tracking",
        }
    host = os.getenv("TRACKING_DB_HOST")
    user = os.getenv("TRACKING_DB_USER")
    password = os.getenv("TRACKING_DB_PASSWORD")
    database = os.getenv("TRACKING_DB_NAME", "tracking")
    if host and user and password:
        return {
            "host": host,
            "port": int(os.getenv("TRACKING_DB_PORT", "3306")),
            "user": user,
            "password": password,
            "database": database,
        }
    return None
