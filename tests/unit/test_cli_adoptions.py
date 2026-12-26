"""`up` adds its conductor as a controller of an adopted canister only after listing it and being told yes, never to
a canister of another orchestra bound on this machine, and a sheet names an adopted canister by its id."""

import pytest

import cli_kit
from casals_cli import main, sheetv2, up
from casals_cli.bindings import Bindings

THEIRS = "rrkah-fqaaa-aaaaa-aaaaq-cai"   # an adopted canister the deployer controls
OTHERS = "ryjl3-tyaaa-aaaaa-aaaba-cai"   # a canister of the operator's other orchestra "gos"
OTHER_CONDUCTOR = "r7inp-6aaaa-aaaaa-aaabq-cai"
NEW = "new-canister-001"                 # RecordingIc's first new canister: the new conductor


def adopting(root, cid):
    doc = cli_kit.sheet()
    doc["sections"][0]["stands"][0]["canisters"].append(
        {"name": "kept", "mode": "adopted", "kind": "backend", "wasm": "hello@1.0.0", "controllers": ["$self"]})
    doc["environments"]["local"]["bindings"] = {"kept": cid}
    return doc, cli_kit.write(root, doc)


def another_orchestra(ic):
    Bindings(sheet_name="gos", env="local", network_url=ic.network_url, deployer=ic.deployer,
             conductor={"casals-backend": OTHER_CONDUCTOR}).save()
    ic.controllers[OTHER_CONDUCTOR] = [ic.deployer]
    ic.queries[(OTHER_CONDUCTOR, "orchestra_get")] = {"ok": True, "canisters": [
        {"name": "realm-backend", "canister_id": OTHERS}]}
    ic.controllers[OTHERS] = [ic.deployer]


def added(ic, cid):
    return [kw for op, args, kw in ic.calls if op == "settings_update" and args[0] == cid]


def test_an_orchestra_reference_in_bindings_is_refused(tmp_path, monkeypatch):
    root = cli_kit.operator(tmp_path, monkeypatch)
    ic, _ = cli_kit.chain(root)
    another_orchestra(ic)
    doc, path = adopting(root, "$orchestra:gos/realm-backend")
    with pytest.raises(RuntimeError, match="named by its id"):
        up.run_up(ic, path, "local", yes=True, project_root=root, sheet=doc, adopt=True)
    assert added(ic, OTHERS) == [] and ic.controllers[OTHERS] == [ic.deployer]
    assert not [c for c in ic.calls if c[0] in ("create_detached", "install_wasm")]


def test_validation_names_the_reference():
    doc = cli_kit.sheet()
    doc["sections"][0]["stands"][0]["canisters"].append(
        {"name": "kept", "mode": "adopted", "kind": "backend", "wasm": "hello@1.0.0", "controllers": ["$self"]})
    doc["environments"]["local"]["bindings"] = {"kept": "$orchestra:gos/realm-backend"}
    assert any("bindings.kept" in e and "named by its id" in e for e in sheetv2.validate(doc, "local"))


def test_a_canister_of_another_bound_orchestra_is_refused(tmp_path, monkeypatch):
    root = cli_kit.operator(tmp_path, monkeypatch)
    ic, _ = cli_kit.chain(root)
    another_orchestra(ic)
    doc, path = adopting(root, OTHERS)
    with pytest.raises(RuntimeError, match="belong to another orchestra bound on this machine.*gos local"):
        up.run_up(ic, path, "local", yes=True, project_root=root, sheet=doc, adopt=True)
    assert added(ic, OTHERS) == [] and ic.controllers[OTHERS] == [ic.deployer]
    assert not [c for c in ic.calls if c[0] in ("create_detached", "install_wasm")]  # refused before anything


def test_another_orchestras_conductor_is_refused_too(tmp_path, monkeypatch):
    root = cli_kit.operator(tmp_path, monkeypatch)
    ic, _ = cli_kit.chain(root)
    another_orchestra(ic)
    doc, path = adopting(root, OTHER_CONDUCTOR)
    with pytest.raises(RuntimeError, match="another orchestra"):
        up.run_up(ic, path, "local", yes=True, project_root=root, sheet=doc, adopt=True)


def test_without_a_terminal_or_adopt_nothing_is_added(tmp_path, monkeypatch, capsys):
    root = cli_kit.operator(tmp_path, monkeypatch)
    ic, _ = cli_kit.chain(root)
    ic.controllers[THEIRS] = [ic.deployer]
    doc, path = adopting(root, THEIRS)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    with pytest.raises(RuntimeError, match="pass --adopt"):
        up.run_up(ic, path, "local", yes=True, project_root=root, sheet=doc)
    assert added(ic, THEIRS) == []
    assert not [c for c in ic.calls if c[0] in ("create_detached", "install_wasm")]
    shown = capsys.readouterr()
    text = shown.out + shown.err
    assert THEIRS in text and ic.deployer in text and "the new conductor" in text


def test_a_no_adds_nothing(tmp_path, monkeypatch):
    root = cli_kit.operator(tmp_path, monkeypatch)
    ic, _ = cli_kit.chain(root)
    ic.controllers[THEIRS] = [ic.deployer]
    doc, path = adopting(root, THEIRS)
    asked = []
    with pytest.raises(RuntimeError, match="not confirmed"):
        up.run_up(ic, path, "local", yes=True, project_root=root, sheet=doc, ask=lambda q: asked.append(q) or False)
    assert asked and added(ic, THEIRS) == []


def test_a_yes_adds_the_conductor(tmp_path, monkeypatch):
    root = cli_kit.operator(tmp_path, monkeypatch)
    ic, _ = cli_kit.chain(root)
    ic.controllers[THEIRS] = [ic.deployer]
    doc, path = adopting(root, THEIRS)
    up.run_up(ic, path, "local", yes=True, project_root=root, sheet=doc, ask=lambda q: True)
    assert added(ic, THEIRS) == [{"add_controllers": [NEW]}]


def test_adopt_answers_without_asking(tmp_path, monkeypatch):
    root = cli_kit.operator(tmp_path, monkeypatch)
    ic, _ = cli_kit.chain(root)
    ic.controllers[THEIRS] = [ic.deployer]
    doc, path = adopting(root, THEIRS)
    up.run_up(ic, path, "local", yes=True, project_root=root, sheet=doc, adopt=True,
              ask=lambda q: pytest.fail("asked although --adopt"))
    assert added(ic, THEIRS) == [{"add_controllers": [NEW]}]


def test_yes_is_not_adopt():
    args = main._build_parser().parse_args(["up", "casals.json", "--yes"])
    assert args.adopt is False
    assert main._build_parser().parse_args(["up", "casals.json", "--adopt"]).adopt is True
