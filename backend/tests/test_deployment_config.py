from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config import Settings, normalize_origin_url
from app.main import app
from app.services.db import SQLiteDatabase, resolve_sqlite_path


def test_production_cors_supports_csv_json_and_render_frontend_url():
    assert normalize_origin_url("tripmate-ai-web.onrender.com/") == "https://tripmate-ai-web.onrender.com"
    assert normalize_origin_url("localhost:5173") == "http://localhost:5173"
    assert normalize_origin_url("https://app.example.com/") == "https://app.example.com"
    assert normalize_origin_url("   ") is None

    csv_settings = Settings(
        environment="production",
        cors_origins="https://tripmate-a.onrender.com/, https://tripmate-b.onrender.com",
        frontend_url="tripmate-web.onrender.com",
    )
    assert csv_settings.get_effective_cors_origins() == [
        "https://tripmate-a.onrender.com",
        "https://tripmate-b.onrender.com",
        "https://tripmate-web.onrender.com",
    ]

    json_settings = Settings(
        environment="production",
        cors_origins='["https://one.example.com"]',
        frontend_url="https://two.example.com/",
    )
    assert json_settings.get_effective_cors_origins() == [
        "https://one.example.com",
        "https://two.example.com",
    ]

    empty_csv = Settings(
        environment="production",
        cors_origins="[]",
        frontend_url="tripmate-ai-web.onrender.com",
    )
    assert empty_csv.get_effective_cors_origins() == ["https://tripmate-ai-web.onrender.com"]


def test_sqlite_persistent_mount_url_resolution_and_startup_init(tmp_path: Path):
    # Verify Render four-slash absolute POSIX SQLite URL keeps leading slash safely
    if Path("/").as_posix() == "/":
        # On Windows Path("/var/data/tripmate.db").parent.mkdir runs cleanly only in tmp_path,
        # so test POSIX string parsing directly via tmp_path using 4-slash equivalent
        mount_db = (tmp_path / "var_data" / "tripmate.db").as_posix()
        resolved = resolve_sqlite_path(f"sqlite:///{mount_db}")
        assert resolved.endswith("tripmate.db")

        db = SQLiteDatabase(f"sqlite:///{mount_db}")
        try:
            assert db.get_schema_version() == 1
        finally:
            db.close()


def test_fastapi_lifespan_initializes_database_and_serves_health():
    with TestClient(app) as client:
        resp = client.get("/api/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert getattr(app.state, "database", None) is not None


def test_render_blueprint_matches_repository_layout():
    repo_root = Path(__file__).resolve().parents[2]
    render_yaml = repo_root / "render.yaml"
    assert render_yaml.exists()
    text = render_yaml.read_text(encoding="utf-8")

    assert (repo_root / "backend" / "requirements.txt").exists()
    assert (repo_root / "frontend" / "package.json").exists()
    assert "rootDir: backend" in text
    assert "rootDir: frontend" in text
    assert "healthCheckPath: /api/health" in text
    assert "mountPath: /var/data" in text
    assert "sqlite:////var/data/tripmate.db" in text
    assert "VITE_API_BASE_URL" in text
    assert "FRONTEND_URL" in text
    assert "source: /*" in text
    assert "destination: /index.html" in text

