"""What the orchestra's one row keeps, which every call loads: aliases and notification addresses within their bounds,
and the store's writers only while they hold an open upload and may still upload. Principals a caller names are in
their canonical text."""
import orchestra as orchestra_ops
import wasms
from fake_chain import state
from kit import call, grant
from model import Grant, Section, Stand, Upload, each, orchestra
from op import run
from test_canisters import catalog
from test_store_writers import sweeps_due, uploading
from test_uploads import items

EMOJI = "\U0001F600"


def test_an_alias_names_a_principal_in_its_canonical_text_with_printable_text_of_its_bytes():
    catalog()
    grant("ops", "orchestra", "alias.manage")
    assert "canonical text" in call("alias_set", "ops", principal="Ann ", name="Ann")["error"]
    for bad in (7, {"x": 1}, "", "   ", "a\nb", EMOJI * 16 + "a"):
        assert "printable text of at most 64 bytes" in call("alias_set", "ops", principal="ann", name=bad)["error"]
    assert call("alias_set", "ops", principal="ann", name=f" {EMOJI * 16} ")["ok"]
    assert orchestra().aliases == {"ann": EMOJI * 16}


def test_an_orchestra_keeps_at_most_its_aliases_and_any_alias_can_be_removed(monkeypatch):
    catalog()
    monkeypatch.setattr(orchestra_ops, "ALIASES_MAX", 2)
    o = orchestra()
    o.aliases = {"Old Text": "kept from before"}
    assert call("alias_set", principal="ann", name="Ann")["ok"]
    assert "at most 2 aliases" in call("alias_set", principal="bob", name="Bob")["error"]
    assert call("alias_set", principal="ann", name="Ann B")["ok"]  # renaming takes no room
    assert call("alias_set", principal="Old Text", name=None)["ok"]
    assert call("alias_set", principal="bob", name="Bob")["ok"]
    assert orchestra().aliases == {"ann": "Ann B", "bob": "Bob"}


def test_who_gives_grants_on_one_stand_fills_that_stands_share_of_addresses_only(monkeypatch):
    catalog()
    monkeypatch.setattr(orchestra_ops, "CONTACTS_PER_SCOPE", 2)
    for who in ("p-1", "p-2", "p-3"):
        grant(who, "stand:d1", "canister.tag")
    grant("q-1", "stand:d2", "canister.tag")
    grant("ops", "orchestra", "cycles.top_up")
    assert call("me_set", "p-1", email="p1@x.org")["ok"] and call("me_set", "p-2", email="p2@x.org")["ok"]
    out = call("me_set", "p-3", email="p3@x.org")
    assert "already have 2 notification addresses each" in out["error"] and "p-3" not in orchestra().contacts
    assert call("me_set", "q-1", email="q1@x.org")["ok"]  # another stand's share
    assert call("me_set", "ops", email="ops@x.org")["ok"]  # a grant on the whole orchestra
    assert call("me_set", "ctl", email="ctl@x.org")["ok"]
    assert call("me_set", "p-2", email="p2@y.org")["ok"]  # changing one's own takes no room
    grant("p-3", "stand:d2", "canister.tag")
    assert call("me_set", "p-3", email="p3@x.org")["ok"]  # one of its stands has room


def test_a_writers_holds_that_ran_out_go_even_while_another_of_its_holds_lives():
    uploading()
    first = f"upload:{1}"
    state["now"] += wasms.UPLOAD_SECS - 10
    second = f"upload:{call('upload_start', 'dev', items=items())['id']}"
    state["now"] += 20
    sweeps_due()
    assert list(orchestra().store_writers["dev"]) == [second] and first != second
    assert state["permits"]["dev"] is True


def test_a_writer_keeps_at_most_its_open_uploads(monkeypatch):
    uploading()
    monkeypatch.setattr(wasms, "HOLDS_MAX", 2)
    assert call("upload_start", "dev", items=items())["ok"]
    out = call("upload_start", "dev", items=items())
    assert "2 uploads of yours are open" in out["error"]
    assert len(list(each(Upload))) == 2  # the refused one wrote nothing


def test_the_store_takes_back_a_writers_commit_once_its_grant_no_longer_lets_it_upload():
    uploading()
    assert state["permits"]["dev"] is True
    assert call("grant_set", scope="orchestra", principal="dev", permissions=["canister.deploy"])["ok"]
    assert state["permits"]["dev"] is False and "dev" not in orchestra().store_writers
    grant("eve", "orchestra", "wasm.upload")
    out = call("upload_start", "eve", items=items())
    assert out["ok"], out
    assert state["permits"]["eve"] is True
    assert call("grant_remove", scope="orchestra", principal="eve")["ok"]
    assert state["permits"]["eve"] is False and orchestra().store_writers == {}


def test_a_sweep_ends_the_holds_of_whoever_may_no_longer_upload():
    uploading()
    Grant["orchestra|dev"].delete()  # as a grant from before this check went
    run(wasms.sweep())
    assert state["permits"]["dev"] is False and orchestra().store_writers == {}


def test_a_template_names_its_commanders_in_canonical_text_or_a_placeholder():
    catalog()
    out = call("section_set", section="s1", template={"commanders": [{"principal": "Ann", "permissions": []}]})
    assert "template commander 'Ann' is not a principal in its canonical text" in out["error"]
    out = call("section_set", section="s1", template={"commanders": [{"principal": 7, "permissions": []}]})
    assert "names its principal" in out["error"]
    assert call("section_set", section="s1", template={"commanders": [
        {"principal": "ann", "permissions": ["canister.tag"]}, {"principal": "$stand.c1", "permissions": []}]})["ok"]
    assert Section["s1"].template["commanders"][1]["principal"] == "$stand.c1"


def test_a_build_grants_no_text_that_names_no_principal():
    from fake_chain import run_timers
    from test_stands import TEMPLATE, tenants
    tenants()
    template = {**TEMPLATE, "commanders": [{"principal": "$nothing.here", "permissions": ["canister.deploy"]}]}
    assert call("section_set", section="Tenants", template=template)["ok"]
    assert call("stand_create", section="Tenants", name="t1")["ok"]
    run_timers()
    assert "template commander '$nothing.here'" in Stand["t1"].build_error and not Stand["t1"].built_at
    assert not [g for g in each(Grant) if "$" in g.principal]


def test_a_sheet_names_its_grants_principals_in_canonical_text():
    out = call("orchestra_up", grants=[{"scope": "orchestra", "principal": "Ann", "permissions": []}])
    assert "grant at orchestra: principal 'Ann' is not a principal in its canonical text" in out["error"]
    out = call("orchestra_up", sections=[{"name": "s9", "template": {"commanders": [{"principal": "B B",
                                                                                     "permissions": []}]}}])
    assert "template commander" in out["error"]


def test_a_sheet_names_the_conductors_canisters_in_canonical_text():
    for key in ("store_id", "frontend_id", "multisig_id"):
        assert f"{key} 'Store' is not a principal in its canonical text" in call("orchestra_up", **{key: "Store"})["error"]
    assert "canonical" not in str(call("orchestra_up", multisig_id="$canister:casals-multisig", dry_run=True))
