import json
from pathlib import Path

from app.plugins.amazon.plugin import AmazonPlugin

LOCALES = Path(__file__).resolve().parent.parent / "locales"


def test_plugin_identity_and_settings_keys():
    plugin = AmazonPlugin()
    assert (plugin.id, plugin.version, plugin.author) == ("amazon", "1.0.0", "ZenShop Team")
    keys = [s["key"] for s in plugin.get_extra_settings_schema()]
    assert all(k.startswith("amazon_") for k in keys) and len(keys) == len(set(keys))
    assert "amazon_sandbox" in keys
    secret_like = [k for k in keys if "secret" in k]
    assert set(secret_like) == {"amazon_lwa_client_secret", "amazon_refresh_token_secret"}
    assert [t.__tablename__ for t in plugin.get_models()] == ["amazon_sync_state", "amazon_shipments"]
    job, = plugin.get_background_jobs()
    assert job.interval_seconds == 900


def test_every_translatable_string_is_in_every_locale():
    plugin = AmazonPlugin()
    texts = set()
    for setting in plugin.get_extra_settings_schema():
        texts.update((setting["label"], setting["description"]))
    texts.add(plugin.get_navigation_items()[0]["title"])
    import re
    template = (Path(LOCALES).parent / "templates" / "admin.jinja2").read_text(encoding="utf-8")
    texts.update(re.findall(r"_\('((?:[^'\\]|\\.)*)'\)", template))
    for code in ("de", "es", "fr", "it"):
        catalog = json.loads((LOCALES / f"{code}.json").read_text(encoding="utf-8"))
        assert not [t for t in texts if t not in catalog], code
