"""Settings → Appearance: the theme colour."""
from starlette.testclient import TestClient

from homebase import config, db
from homebase.main import app


def test_default_colour_is_sage():
    with TestClient(app) as c:
        assert c.get("/api/state").json()["settings"]["accent"] == "sage"


def test_presets_and_own_colour_are_saved():
    with TestClient(app) as c:
        assert c.put("/api/settings", json={"accent": "ocean"}).json()["accent"] == "ocean"
        assert c.put("/api/settings", json={"accent": "#b04f68"}).json()["accent"] == "#b04f68"


def test_bad_colours_are_refused():
    with TestClient(app) as c:
        for v in ("rainbow", "#12345", "red", "#gggggg", ""):
            assert c.put("/api/settings", json={"accent": v}).status_code == 400, v
        assert c.get("/api/settings").json()["accent"] == "sage"


def test_presets_match_the_web_app():
    js = (config.WEB_DIR / "app.js").read_text(encoding="utf-8")
    for key in config.ACCENT_PRESETS:
        assert f"{key}: \"#" in js
        for lang in ("en", "zh"):
            assert f"ac_{key}:" in (config.WEB_DIR / "i18n.js").read_text(encoding="utf-8")


def test_state_masks_secrets():
    db.set_setting("elevenlabs_key", "sk-secret")
    with TestClient(app) as c:
        s = c.get("/api/state").json()["settings"]
    assert s["elevenlabs_key"] != "sk-secret" and s["elevenlabs_key"]
