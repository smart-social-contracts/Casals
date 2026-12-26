"""`casals upgrade --templates` shows a controller everything it vouches for before it saves a template as its own:
every field in full, and the sha256 of what is saved."""

import json

from casals_cli import upgrade

PAD = "".join(f'"note{i}": "keeps the stand settings in step", ' for i in range(30))
LATE = "zzzzz-late-principal"


def template():
    arg = "{" + PAD + f'"controllers": ["{LATE}"]}}'
    return {"commanders": [{"principal": "ops", "permissions": ["canister.deploy"]}],
            "canisters": [{"name": "{stand}-backend", "wasm": "app@1.0.0", "controllers": ["$self"],
                           "install_arg": {"top_commander": "$self", "padding": PAD, "admin": LATE},
                           "config": [{"canister": "$this", "method": "set_canister_config_json", "arg": arg}],
                           "files": {"/canister_ids.js": PAD + LATE}, "public": True}],
            "limits": {"canisters": 9}}


def test_every_field_is_shown_in_full():
    lines = upgrade.template_review(template())
    text = "\n".join(lines)
    assert text.count(LATE) == 3  # the config call's argument, the install argument and the files, past 200 characters
    assert "{stand}-backend files:" in text and "{stand}-backend public: true" in text
    assert 'template limits: {"canisters": 9}' in text
    assert "…" not in text


def test_the_review_ends_with_the_sha256_of_what_is_saved():
    t = template()
    last = upgrade.template_review(t)[-1]
    assert last.startswith(f"template sha256 {upgrade.template_sha256(t)}")
    assert upgrade.template_sha256(json.loads(json.dumps(t))) == upgrade.template_sha256(t)
    t["canisters"][0]["controllers"].append("another")
    assert upgrade.template_sha256(t) not in last
