"""The data of a Casals 0.6 conductor, carried into this model when it is upgraded.

Delete this module, its line in docs/migrations/0.6.md and tests/migration once no 0.6 conductor is left
(staging lcbqk-5qaaa-aaaai-ravda-cai and production g7h7d-hiaaa-aaaad-qmg3q-cai run 0.6 as of 22 Dec 2026).

What runs it is the data, never a marker of its own: a 0.6 conductor has a ``Settings`` row and an orchestra that
was never built, so the step is pending while both hold. The last batch builds the orchestra (``built_at``), which is
what ends it. It never changes or deletes a field 0.6 reads, so reinstalling 0.6 finds its data as it left it; the
rows the two versions share (Section, Stand, Canister) only gain the fields 0.6 does not have. A batch that is cut
short is undone by the IC and done again; one cut by an upgrade starts the run again from the first table: rows are
matched by key and events by the 0.6 id they carry, so nothing is written twice. Each step reads one page of one
table, so no message reads a whole table. docs/migrations/0.6.md maps every 0.6 field and says why the dropped ones are dropped.
"""


import chain
from ic_python_db import Database
from model import (Canister, Event, Grant, Orchestra, Section, Stand, Wasm, hide_checksums, keep_governor, keep_row,
                   loads as read_json, orchestra)
from op import op
from orchestra import new_read_key
from rounds import step

EVENTS_BATCH = 100
CONDUCTOR_SECTION = "Casals"  # 0.6 keeps conductor.commanders on this section: they act on the whole orchestra
MULTISIG = "multisig"  # 0.6's own rule (lifecycle._governance_multisig_id): the canister of that name
WASM_NAMESPACE = "wasm"
# 0.6 permission → this model's (casals_cli/normalize.py has the same table for sheets).
RENAMED = {
    "canister.snapshot": "canister.lifecycle", "canister.revert": "canister.lifecycle",
    "canister.topup": "cycles.top_up", "canister.rename": "canister.config", "canister.tag": "canister.config",
    "stand.rename": "stand.edit", "arrangement.edit": "section.edit", "commander.assign": "grant.assign",
    "subnet.whitelist": "orchestra.settings", "settings.general": "orchestra.settings",
    "settings.cycles": "orchestra.settings", "settings.monitor": "orchestra.settings",
}
DROPPED = {"canister.shell", "notification.manage"}  # no counterpart: no shell; contacts are the controllers'
# 0.6 keys whose key here allows more than they did (a rename's is all of canister.config, config calls included; a
# snapshot's all of canister.lifecycle; one setting's all of orchestra.settings): not carried, but named in the migrated
# event (`permissions_not_carried`), for a controller to grant what each holder should have.
WIDER = {"canister.snapshot", "canister.revert", "canister.rename", "canister.tag", "stand.rename",
         "subnet.whitelist", "settings.general", "settings.cycles", "settings.monitor"}
progress = {}  # this run's place (table, next 0.6 id) and each step's instructions. An upgrade starts it again.


def settings06():
    db = Database.get_instance()
    sid = db.load("Settings_key_alias", "singleton")
    return (db.load("Settings", sid) if sid else None) or next((d for _, d in db.load_page("Settings", 1, 1)), None)


def pending():
    o = Orchestra["orchestra"]
    return ["0.6"] if not (o and o.built_at) and settings06() else []


def loads(text, default):
    try:
        value = read_json(text or "")
    except ValueError:
        return default
    return value if isinstance(value, type(default)) else default


def keys06(stored):
    return stored if isinstance(stored, list) else [k.strip() for k in str(stored or "").split(",") if k.strip()]


def permissions(stored):
    """A 0.6 stored grant: "" and "*" are everything, "-" nothing, else keys separated by commas. A key whose key here
    is wider than it is left out (WIDER)."""
    keys = keys06(stored)
    if stored in ("", "*", None) or "*" in keys:
        return ["*"]
    return sorted({RENAMED.get(k, k) for k in keys if k != "-" and k not in DROPPED and k not in WIDER})


def calls(entries):
    out = []
    for c in entries or []:
        target = c.get("canister", "")
        row = Canister[target[10:]] if target.startswith("$canister:") else None
        out.append({"canister_id": row.canister_id if row and row.canister_id else target, "method": c.get("method", "")})
    return out


def commanders(data):
    """0.6 commanders of a section or stand row: the JSON list, else the single legacy commander."""
    entries = [e for e in loads(data.get("commanders_json"), []) if isinstance(e, dict) and e.get("principal")]
    if not entries and data.get("commander_principal"):
        entries = [{"principal": data["commander_principal"], "permissions": data.get("permissions", "")}]
    return entries


def grant(scope, entry):
    """An unclaimed 0.6 slot (``sha256:<code checksum>``) stays one: grant_claim takes the same checksum."""
    g = Grant[f"{scope}|{entry['principal']}"] or Grant(key=f"{scope}|{entry['principal']}", scope=scope,
                                                        principal=entry["principal"])
    g.permissions = sorted(set(g.permissions) | set(permissions(entry.get("permissions", ""))))
    narrow = sorted(set(keys06(entry.get("permissions", ""))) & WIDER)
    # The migrated event names a slot as sha256:hidden: its grant row (grant_list at that scope) has the checksum.
    slot = hide_checksums(entry["principal"])
    if narrow and "*" not in g.permissions:
        progress.setdefault("narrow", []).append({"scope": scope, "principal": slot, "keys": narrow})
    listed = [c for c in calls(entry.get("calls")) if c not in g.calls]
    if {"canister.call", "*"} & set(permissions(entry.get("permissions", ""))):
        g.calls = g.calls + listed
    elif listed:  # 0.6 ran a call only for an entry that held canister.call; here calls add up across a scope's chain
        progress.setdefault("narrow", []).append({"scope": scope, "principal": slot, "calls": listed})


def policy(data):
    return {k: int(data.get(f) or 0) for k, f in (("min", "min_cycles"), ("topup", "topup_cycles")) if data.get(f)}


def tokens(value, swap):
    """``value`` with each ``$token`` in its strings replaced by ``swap(token)``."""
    if isinstance(value, dict):
        return {k: tokens(v, swap) for k, v in value.items()}
    if isinstance(value, list):
        return [tokens(v, swap) for v in value]
    if not isinstance(value, str):
        return value
    out, i = [], 0
    while (j := value.find("$", i)) >= 0:
        k = j + 1
        while k < len(value) and (value[k].isalnum() or value[k] in "_.:-"):
            k += 1
        out += [value[i:j], swap(value[j:k])]
        i = k
    return "".join(out) + value[i:]


def member(stand, role):
    """casals_cli.sheetv2.stand_member: the stand's canister named `-<role>`, or of that kind for backend/frontend."""
    found = [c for c in stand.get("canisters") or [] if c.get("name", "").endswith(f"-{role}")]
    found += [c for c in stand.get("canisters") or []
              if role in ("backend", "frontend") and c.get("kind") == role and not c.get("name", "").endswith("-baton")]
    return found[0]["name"] if found else ""


def sheet_specs():
    """``{canister name: (stand name, spec)}`` of the stored 0.6 sheet's sections, its tokens turned into ones this
    model resolves: `$stand.<role>` and `$multisig` name a canister, `$principal:` and `$env.` take the stored
    environment's value. `$self` and `$deployer` stay: the orchestra's vars hold them."""
    doc = next((d for _, d in Database.get_instance().load_page("SheetDocument", 1, 1)), None) or {}
    sheet = loads(doc.get("sheet_json"), {})
    env = (sheet.get("environments") or {}).get(doc.get("env") or "local") or {}
    out = {}
    for sec in sheet.get("sections") or []:
        for st in sec.get("stands") or []:
            def swap(t, st=st):
                if t == "$multisig":
                    return f"$canister:{MULTISIG}"
                if t.startswith("$stand.") and member(st, t[7:]):
                    name = member(st, t[7:])  # `$stand.<role>` names only a canister of its own stand: kept where it can be
                    return t if name == f"{st.get('name')}-{t[7:]}" else f"$canister:{name}"
                if t.startswith("$principal:") and isinstance((env.get("principals") or {}).get(t[11:]), str):
                    return env["principals"][t[11:]]
                if t.startswith("$env.") and isinstance(env.get(t[5:]), str):
                    return env[t[5:]]
                return t
            for spec in st.get("canisters") or []:
                out[spec.get("name", "")] = (st.get("name", ""), tokens(spec, swap))
    return doc, sheet, env, out


def install_arg(value):
    """casals_cli.normalize.install_arg: the Baton's `{top_commander}` record as Candid text."""
    if isinstance(value, dict) and value.get("top_commander"):
        return f'(record {{ top_commander = principal "{value["top_commander"]}" }})'
    return value or None


def copy_settings(o, s):
    # 0.6 reports an empty name or description as the stored sheet's (main.py _orchestra_identity, never persisted):
    # staging's lcbqk keeps both empty in Settings and shows "casals", "Casals Demo".
    _, sheet, _, _ = sheet_specs()
    o.name = (s.get("orchestra_name") or "").strip() or (sheet.get("name") or "").strip()
    o.description = (s.get("orchestra_description") or "").strip() or (sheet.get("description") or "").strip()
    o.store_id, o.frontend_id = s.get("wasm_store_canister_id") or "", s.get("casals_frontend_canister_id") or ""
    o.reserve = int(s.get("treasury_reserve") or 0)
    o.policy = {k: int(s[f]) for k, f in (("min", "default_min_cycles"), ("topup", "default_topup_cycles"),
                                         ("create", "create_cycles")) if s.get(f)}
    o.currency = s.get("display_currency") or "USD"
    o.subnets = loads(s.get("subnet_whitelist_json"), [])
    if s.get("monitor_enabled") and s.get("monitor_principal"):
        o.monitor = {"principal": s["monitor_principal"], "url": (s.get("monitor_service_url") or "").rstrip("/")}
        if not o.monitor_read_key:
            o.monitor_read_key = yield from new_read_key()


def copy_wasms(o, got):
    for _, w in got:
        if w.get("key") and Wasm[w["key"]] is None:
            ns, path = (w.get("registry_namespace") or WASM_NAMESPACE).strip("/"), (w.get("registry_path") or "").lstrip("/")
            Wasm(key=w["key"], path=f"/{ns}/{path}", sha256=w.get("wasm_hash") or "", kind=w.get("kind") or "backend",
                 type=w.get("wasm_type") or "", memory_keep=w.get("memory_keep") or "")


def copy_aliases(o, got):
    """An alias set in this version wins."""
    o.aliases = {**{d["principal"]: d["name"] for _, d in got if d.get("principal")}, **o.aliases}


def copy_contacts(o, got):
    """The addresses 0.6 sent notices to: verified and not unsubscribed. One set in this version wins."""
    o.contacts = {**{d["principal"]: d["notification_email"] for _, d in got
                     if d.get("notification_email") and d.get("notification_email_verified")
                     and not d.get("notification_email_unsubscribed_at")}, **o.contacts}


def copy_sections(o, got):
    for sid, data in got:
        sec = Section.load(sid)
        if sec is None:
            continue
        sec.policy = policy(data)
        for entry in commanders(data):
            grant("orchestra" if sec.name == CONDUCTOR_SECTION else f"section:{sec.name}", entry)
        if data.get("stand_template_json") or data.get("orchestration_policies_json"):
            progress["templates"].append(sec.name)


def copy_stands(o, got):
    for sid, data in got:
        stand = Stand.load(sid)
        if stand is None:
            continue
        stand.policy, stand.members = policy(data), loads(data.get("members_json"), [])
        for entry in commanders(data):
            grant(f"stand:{stand.name}", entry)


def copy_canisters(o, got):
    _, _, _, specs = sheet_specs()
    for cid, data in got:
        c = Canister.load(cid)
        if c is None:
            continue
        if c.name == MULTISIG and c.canister_id and "wasm_key" in data:  # a row 0.6 wrote, not one registered since
            progress["multisig"] = c.canister_id
        key = data.get("wasm_key") or ""
        c.wasm = key if "@" in key or Wasm[key] else ""
        keep_row(c)
        c.snapshot, c.policy = data.get("snapshot_id") or "", policy(data)
        c.controllers, c.tags = loads(data.get("ic_controllers"), []), loads(data.get("user_tags_json"), [])
        stand_name, spec = specs.get(c.name, ("", None))
        if spec is not None and c.stand is not None and c.stand.name == stand_name:
            c.content, c.files, c.install_arg = spec.get("content") or "", spec.get("files") or {}, install_arg(
                spec.get("install_arg"))


def note_pool(o, got):
    """This model keeps no pool: a 0.6 pool canister out of service is named in the migrated event."""
    progress["pool"] += [d.get("canister_id") for _, d in got if d.get("status") != "in_use"]


def copy_events(o, got):
    for eid, e in got:
        payload = loads(e.get("payload_json"), {})
        Event(type=e.get("btype") or "", caller=e.get("caller") or "", canister_id=e.get("canister_id") or "",
              payload={**payload, "v06": int(eid)}, ts=int(e.get("timestamp_secs") or 0))


# The 0.6 tables in the order they are carried, how many rows one step reads, and what is done with them.
TABLES = (("AuthorizedWasm", 50, copy_wasms), ("PrincipalAlias", 100, copy_aliases),
          ("UserSettings", 100, copy_contacts), ("Section", 50, copy_sections), ("Stand", 50, copy_stands),
          ("Canister", 50, copy_canisters), ("PooledCanister", 100, note_pool),
          ("OrchestrationEvent", EVENTS_BATCH, copy_events))


def resume_events():
    """One page of this version's events, from the newest back: the newest that carries a 0.6 id (``v06``) is the
    last one an earlier run, cut short by an upgrade, copied. Returns the 0.6 id to copy next, or None to read the
    page before."""
    back = progress["back"]
    got = Event.load_some(max(1, back - EVENTS_BATCH + 1), EVENTS_BATCH) if back > 0 else []
    copied = [int(e.payload["v06"]) for e in got if isinstance(e.payload, dict) and "v06" in e.payload]
    progress["back"] = back - EVENTS_BATCH
    return max(copied) + 1 if copied else 1 if progress["back"] < 1 else None


def finish(o):
    doc, sheet, env, _ = sheet_specs()
    o.env, o.network = doc.get("env") or "", env.get("network") or ""
    o.deployer = doc.get("deployer") or ""
    o.vars = {**o.vars, "$deployer": o.deployer, "$self": chain.self_id()}
    o.multisig_id = progress.get("multisig", "")  # the multisig 0.6 recorded (copy_canisters), not a name taken since
    keep_governor(o.multisig_id, "multisig")
    # Last: an orchestra with a deployer and no built_at is one `up` still has to build.
    o.built_at = chain.now()
    Event(type="migrated", payload={"from": "0.6", **summary(), "instructions": progress.get("cost", [])}, ts=chain.now())


def count(type_name):
    return int(Database.get_instance().load("_system", f"{type_name}_count") or 0)


def summary():
    return {"events": count("OrchestrationEvent"), "wasms": count("AuthorizedWasm"), "grants": Grant.count(),
            "templates_not_carried": progress["templates"], "pool_not_carried": progress["pool"],
            "permissions_not_carried": progress.get("narrow", [])}


def failed(name, error):
    Event(type="migrate_failed", payload={"from": "0.6", "error": error[:1000]}, ts=chain.now())


def spent():
    progress.setdefault("cost", []).append(chain.instructions())


@step("migrate06", failed, pending)
def carry(name):
    """One page of one 0.6 table a step: settings first, then TABLES in order, then finish."""
    o = orchestra()
    if "table" not in progress:
        yield from copy_settings(o, settings06())
        progress.update(table=0, start=1, templates=[], pool=[], narrow=[], multisig="")
        return spent()
    if progress["table"] == len(TABLES):
        finish(o)
        progress.clear()
        return True
    type_name, size, copy = TABLES[progress["table"]]
    if progress["start"] is None:  # the events: where an earlier run stopped
        progress["start"] = resume_events()
        return spent()
    got = Database.get_instance().load_page(type_name, progress["start"], size)
    copy(o, got)
    if len(got) == size:
        progress["start"] = int(got[-1][0]) + 1
    else:
        progress["table"] += 1
        events = progress["table"] < len(TABLES) and TABLES[progress["table"]][0] == "OrchestrationEvent"
        progress["start"], progress["back"] = (None, Event.max_id()) if events else (1, 0)
    return spent()


@op("reader.all", read=True)
def migration_get(principal, args):
    """Whether this conductor still carries 0.6 data over, and how far it is."""
    table = progress.get("table")
    return {"from": "0.6" if settings06() else "", "pending": bool(pending()),
            "table": TABLES[table][0] if table is not None and table < len(TABLES) else None,
            "next_id": progress.get("start"), "instructions": progress.get("cost", [])}
