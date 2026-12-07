"""Configuration loader for MetricBrief."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path


@dataclass(frozen=True)
class AppConfig:
    project_root: Path
    host: str
    port: int
    db_path: Path
    storage_dir: Path
    key_path: Path
    schema_path: Path
    static_dir: Path
    secure_cookies: bool
    enable_scheduler: bool
    session_ttl_hours: int
    pbkdf2_iterations: int
    default_retention_days: int


def load_config() -> AppConfig:
    project_root = Path(__file__).resolve().parent.parent
    var_dir = Path(os.environ.get("METRICBRIEF_VAR_DIR", str(project_root / "var")))
    db_path = Path(os.environ.get("METRICBRIEF_DB_PATH", str(var_dir / "metricbrief.db")))
    storage_dir = Path(os.environ.get("METRICBRIEF_STORAGE_DIR", str(var_dir / "storage")))
    key_path = Path(os.environ.get("METRICBRIEF_KEY_PATH", str(var_dir / "secrets" / "master.key")))

    return AppConfig(
        project_root=project_root,
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "8101")),
        db_path=db_path,
        storage_dir=storage_dir,
        key_path=key_path,
        schema_path=project_root / "db" / "schema.sql",
        static_dir=Path(__file__).resolve().parent / "static",
        secure_cookies=os.environ.get("METRICBRIEF_SECURE_COOKIES", "0") == "1",
        enable_scheduler=os.environ.get("METRICBRIEF_ENABLE_SCHEDULER", "1") == "1",
        session_ttl_hours=int(os.environ.get("METRICBRIEF_SESSION_TTL_HOURS", "24")),
        pbkdf2_iterations=int(os.environ.get("METRICBRIEF_PBKDF2_ITERS", "200000")),
        default_retention_days=int(os.environ.get("METRICBRIEF_RETENTION_DAYS", "90")),
    )
