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


class _Bus:
    def __init__(self):
        self.handlers = []

    def subscribe(self, name, handler):
        self.handlers.append((name, handler))

    def unsubscribe(self, name, handler):
        self.handlers.remove((name, handler))


def test_plugin_listens_to_status_changes_and_stops_on_uninstall():
    from app.plugins.amazon import runtime

    bus = _Bus()
    runtime.subscribe(bus)
    assert bus.handlers == [("order.status_changed", runtime.on_status_changed)]
    runtime.unsubscribe(bus)
    assert bus.handlers == []


def test_only_the_shipped_status_triggers_a_confirmation(monkeypatch):
    from app.plugins.amazon import runtime

    opened = []

    class Boom:
        def __enter__(self):
            opened.append(1)
            raise RuntimeError("must not open a session")

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(runtime, "SqlAlchemyUnitOfWork", Boom)
    runtime.on_status_changed(order_id=1, new_status="processing")
    assert opened == []
    runtime.on_status_changed(order_id=1, new_status="shipped")  # a failing confirmation is swallowed, never raised
    assert opened == [1]


def test_shipped_order_is_confirmed_once_through_the_confirmer(monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace

    from app.plugins.amazon import runtime

    calls = []

    @contextmanager
    def uow():
        yield SimpleNamespace(session=object())

    class Manager:
        def is_enabled(self, plugin_id, session=None):
            return plugin_id == "amazon"

    monkeypatch.setattr(runtime, "SqlAlchemyUnitOfWork", uow)
    monkeypatch.setattr(runtime, "get_plugin_manager", lambda: Manager())
    monkeypatch.setattr(runtime, "config_of", lambda session: SimpleNamespace(configured=True))
    monkeypatch.setattr(runtime, "confirmer_for", lambda session, config: SimpleNamespace(confirm=calls.append))
    runtime.on_status_changed(order_id=7, new_status="shipped")
    assert calls == [7]


def test_orders_not_from_amazon_are_ignored_silently(monkeypatch, caplog):
    from contextlib import contextmanager
    from types import SimpleNamespace

    from app.plugins.amazon import runtime
    from app.plugins.amazon.errors import AmazonOrderNotImportedError

    @contextmanager
    def uow():
        yield SimpleNamespace(session=object())

    def refuse(order_id):
        raise AmazonOrderNotImportedError("not amazon")

    monkeypatch.setattr(runtime, "SqlAlchemyUnitOfWork", uow)
    monkeypatch.setattr(runtime, "get_plugin_manager", lambda: SimpleNamespace(is_enabled=lambda *a, **k: True))
    monkeypatch.setattr(runtime, "config_of", lambda session: SimpleNamespace(configured=True))
    monkeypatch.setattr(runtime, "confirmer_for", lambda session, config: SimpleNamespace(confirm=refuse))
    runtime.on_status_changed(order_id=7, new_status="shipped")
    assert not caplog.records
