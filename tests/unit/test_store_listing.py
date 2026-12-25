"""src/store.py's listing over a stub of the Basilisk runtime: the orchestra's own store is listed to its end, any
other asset canister to store.MAX_LISTED keys."""
import importlib.util
import pathlib
import sys
import types

import pytest

import ids
from model import orchestra


@pytest.fixture
def real_store(monkeypatch):
    basilisk = types.ModuleType("basilisk")
    for name in ("Opt", "Record", "Variant", "Vec", "blob", "nat", "text", "void"):
        setattr(basilisk, name, type(name, (), {"__class_getitem__": classmethod(lambda cls, item: cls),
                                                "__init_subclass__": classmethod(lambda cls, **kw: None)}))

    class Service:
        def __init__(self, principal):
            self.principal = principal

    basilisk.Service, basilisk.service_query, basilisk.service_update = Service, (lambda f: f), (lambda f: f)
    basilisk.Principal = types.SimpleNamespace(from_str=lambda text: text)
    chain = types.ModuleType("chain")
    chain.ok = lambda res: res
    monkeypatch.setitem(sys.modules, "basilisk", basilisk)
    monkeypatch.setitem(sys.modules, "chain", chain)
    spec = importlib.util.spec_from_file_location("real_store", pathlib.Path(ids.__file__).with_name("store.py"))
    store = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(store)
    return store


def listed(store, canister_id, keys):
    """Run store.files against an asset canister holding ``keys``, 100 a page as the asset canister answers."""
    gen, sent, reply = store.files(canister_id, "/app/"), 0, None
    try:
        while True:
            gen.send(reply)
            reply, sent = keys[sent:sent + 100], sent + 100
    except StopIteration as done:
        return done.value


def entries(n):
    return [{"key": f"/app/v{i // 380}/f{i}.js", "content_type": "text/javascript",
             "encodings": [{"content_encoding": "identity", "sha256": bytes(32)}]} for i in range(n)]


def test_the_orchestras_own_store_is_listed_to_its_end(real_store):
    o = orchestra()
    o.store_id = "store-id"
    keys = entries(real_store.MAX_LISTED + 1)
    assert len(listed(real_store, "store-id", keys)) == real_store.MAX_LISTED + 1


def test_any_other_canister_is_listed_to_max_listed_keys(real_store):
    orchestra().store_id = "store-id"
    with pytest.raises(ValueError, match=f"lists more than {real_store.MAX_LISTED} files"):
        listed(real_store, "other-id", entries(real_store.MAX_LISTED + 1))
    assert len(listed(real_store, "other-id", entries(real_store.MAX_LISTED))) == real_store.MAX_LISTED
