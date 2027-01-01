import json

import chain
from ic_python_db import Boolean, Database, Entity, Integer, ManyToOne, OneToMany, String


PAGE = 200
PAGE_MAX = 500
# Rows the backfill moves per message. One 289 KB row (the largest on the staging snapshot) took 5.8 billion
# instructions of the 40 billion an update may run; the median row took 7 million (PocketIC, 11 Nov 2026).
PROPS_BATCH = 1
# Instructions one message of the backfill of Governor spends at most, of the 40 billion an update may: it reads one
# row at a time, as rows are not bounded in size (events had no limit before AUDIT_MAX), and stops past this.
KEPT_BUDGET = 10_000_000_000


def wire(value):
    """JSON text as the conductor writes it everywhere, on a laptop as on the canister: non-ASCII as it is."""
    return json.dumps(value, ensure_ascii=False)


HEX = frozenset("0123456789abcdefABCDEF")


def hidden(text):
    """``text`` with each access-code checksum in it (``sha256:`` and its hex digits, whole or cut short) written
    ``sha256:hidden``. Without the re module: the conductor's runtime has none."""
    out, i = [], 0
    while (j := text.find("sha256:", i)) >= 0:
        k = j + 7
        while k < len(text) and text[k] in HEX:
            k += 1
        out.append(text[i:j] + ("sha256:hidden" if k > j + 7 else "sha256:"))
        i = k
    return "".join(out) + text[i:]


def hide_checksums(value, may_see=None, scope="orchestra"):
    """``value`` with every access-code checksum in it, at any depth and in any string, written ``sha256:hidden``,
    unless ``may_see(scope)`` for the scope it is under: the ``scope`` of the object it is in, else the one around."""
    if isinstance(value, dict):
        here = value.get("scope") if isinstance(value.get("scope"), str) and value.get("scope") else scope
        return {k: hide_checksums(v, may_see, here) for k, v in value.items()}
    if isinstance(value, list):
        return [hide_checksums(v, may_see, scope) for v in value]
    if isinstance(value, str) and "sha256:" in value and not (may_see and may_see(scope)):
        return hidden(value)
    return value


def size(value):
    """The UTF-8 bytes of ``value`` as JSON: what a reply carries and what stable memory keeps of it."""
    return len(wire(value).encode())


def clip(text, most):
    """``text`` cut to at most ``most`` UTF-8 bytes, never inside a character."""
    raw = text.encode()
    return text if len(raw) <= most else raw[:most].decode("utf-8", "ignore")


HEX = frozenset("0123456789abcdefABCDEF")


def _unit(text, i):
    """The UTF-16 code unit of a ``\\uXXXX`` escape at ``text[i]``, or None."""
    digits = text[i + 2:i + 6]
    return int(digits, 16) if text.startswith("\\u", i) and len(digits) == 4 and set(digits) <= HEX else None


def paired(text):
    """JSON text with each escaped surrogate pair written as the character it stands for and each lone escaped
    surrogate as U+FFFD. Any other escape, an escaped backslash among them, is passed over whole."""
    out, start, i = [], 0, text.find("\\")
    while i >= 0:
        unit = _unit(text, i)
        if unit is not None and 0xD800 <= unit <= 0xDFFF:
            low = _unit(text, i + 6) if unit <= 0xDBFF else None
            if low is not None and 0xDC00 <= low <= 0xDFFF:
                out += [text[start:i], chr(0x10000 + ((unit - 0xD800) << 10) + low - 0xDC00)]
                start = i + 12
            else:
                out += [text[start:i], "\ufffd"]
                start = i + 6
            i = start
        else:
            i += 6 if unit is not None else 2
        i = text.find("\\", i)
    return "".join(out) + text[start:]


def loads(text):
    """json.loads of text somebody else wrote (a caller's arguments, a canister's reply, a file in the store): an
    escaped surrogate pair is read as the character it stands for and a lone one as U+FFFD, so that no text with a
    lone surrogate, which no stable map can keep, comes out of it, whatever the runtime's json does with them."""
    if isinstance(text, (bytes, bytearray)):
        text = bytes(text).decode("utf-8")
    if "\\u" in text:
        text = paired(text)
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:  # a lone surrogate as it is, which no Candid text carries but a str can
        text = "".join("\ufffd" if "\ud800" <= ch <= "\udfff" else ch for ch in text)
    return json.loads(text)


class Json(String):
    # Read gives a copy; write by assignment, in-place edits are not saved.
    def __init__(self, default=None):
        super().__init__(default=wire(default))

    def __get__(self, obj, t=None):
        return self if obj is None else loads(super().__get__(obj, t))

    def __set__(self, obj, value):
        super().__set__(obj, wire(value))


class Orchestra(Entity):
    __alias__ = "key"
    key = String(default="orchestra")
    name = String(default="")
    description = String(default="")
    env = String(default="")
    network = String(default="")
    vars = Json({})
    deployer = String(default="")
    built_at = Integer(default=0)
    store_id = String(default="")
    frontend_id = String(default="")
    multisig_id = String(default="")
    reserve = Integer(default=0)
    policy = Json({})
    balances_at = Integer(default=0)
    currency = String(default="USD")
    subnets = Json([])
    creatable_subnets = Json([])
    subnets_at = Integer(default=0)
    monitor = Json({})
    # Bearer the monitor's per-instance routes ask for; "" while there is no monitor. A field of its own so
    # no view or export of `monitor` can carry it.
    monitor_read_key = String(default="")
    log_viewer = String(default="")  # reads every canister's logs besides its controllers; "" for no one
    aliases = Json({})
    contacts = Json({})
    snapshots_keep = Integer(default=2)
    up_cursor = Integer(default=1)  # next grant id the `up` round re-resolves
    limits = Json({})  # src/limits.py; a section's and a stand's own come first
    icp_blocks = Json([])  # ledger blocks of the ICP sent to be converted, until the minting canister has answered
    store_writers = Json({})  # {principal: {holder: until}}: who holds Commit on the store for an upload (src/wasms.py)


class Section(Entity):
    __alias__ = "name"
    name = String()
    description = String(default="")
    template = Json(None)
    policy = Json({})
    subnet = String(default="")
    limits = Json({})
    template_by = String(default="")  # who last wrote the template; its members' config_by
    template_by_controller = String(default="")  # "yes"/"no": was template_by a controller as they wrote it (wrote)
    stands = OneToMany("Stand", "section")


class Stand(Entity):
    __alias__ = "name"
    name = String()
    description = String(default="")
    section = ManyToOne("Section", "stands")
    members = Json([])
    built_at = Integer(default=0)
    build_error = String(default="")
    # "pending" | "failed" | None (built), kept by set_build. Built is None so the index, one id list per
    # value, only holds the few stands still to build; rows from before it existed are None until reindex.
    state = String(default=None, indexed=True)
    policy = Json({})
    subnet = String(default="")
    release = String(default="")
    baton_synced = Integer(default=0)  # proposed_at of the last baton action baton_sync applied
    limits = Json({})
    created = Json({})  # {day, count}: the canisters created on it that day (src/limits.py)
    asked_by = String(default="")  # who last asked for members; its build is held to the limits unless a controller
    asked_template = String(default="")  # the template as it was then (template_hash): a later one is not what was asked
    created_by = String(default="")  # who created it, or last renamed it unless a controller: whose stand_create grows it
    canisters = OneToMany("Canister", "stand")

    def __init__(self, **kw):
        # Only values given to the constructor are indexed, not defaults.
        if not kw.get("_loaded"):
            kw.setdefault("state", None if kw.get("built_at") else "failed" if kw.get("build_error") else "pending")
        super().__init__(**kw)

    @classmethod
    def migrate(cls, obj, from_version, to_version):
        # ic-python-db rejects an upgrade adding a default-None field unless the entity has its own migrate().
        # Stored rows load with state None; reindex_pending derives it.
        return obj


class Canister(Entity):
    __alias__ = "name"
    name = String()
    stand = ManyToOne("Stand", "canisters")
    canister_id = String(default="", indexed=True)
    kind = String(default="backend")
    wasm = String(default="")
    wasm_hash = String(default="")
    status = String(default="created")
    adopted = Boolean(default=False)
    # Adopted by a controller of the conductor (canister_register, a sheet's orchestra_up): only then does an adopted row
    # count as its stand's own (canisters.own). A row from before this field, or registered by anyone else, does not.
    vouched = Boolean(default=False)
    public = Boolean(default=False)
    install_arg = Json(None)
    content = String(default="")
    content_sha256 = String(default="")  # the bundle hash `content` ships; "" until the first round of a ship sets it
    props_sha256 = String(default="")  # the same for the bundle's .casals-assets.json, which content_sha256 does not cover
    assets_props = Json({})  # empty: earlier conductors kept the applied props here, see applied_props
    files = Json({})
    controllers = Json([])
    config = Json([])
    config_by = String(default="")  # who wrote config and controllers: unless orchestra-wide, they stay on the stand
    config_by_controller = String(default="")  # "yes"/"no": was config_by a controller as they wrote it (wrote)
    policy = Json({})
    tags = Json([])
    cycles = Integer(default=0)
    snapshot = String(default="")
    snapshot_labels = Json({})  # snapshot id → what took it, for the snapshots the conductor took
    topups = Json({})  # {day, count, noted}: its top-ups that day, and whether its limit was noted (src/cycles.py)

    def applied_props(self):
        """The props (headers, aliasing) content sync applied to this frontend's assets, ``{asset key: props}``."""
        held = self.assets_props  # only a conductor from before AssetProps fills it, so when it does it is the newest
        if held:
            return held
        row = AssetProps.load(self._id)
        return row.props if row else {}

    def set_applied_props(self, props):
        row = AssetProps.load(self._id)
        if row:
            row.props = props
        elif props:
            AssetProps(_id=self._id, props=props)
        if self.assets_props:  # the copy an earlier conductor kept in this row
            self.assets_props = {}

    def delete(self):
        row = AssetProps.load(self._id)
        if row:
            row.delete()
        super().delete()


class AssetProps(Entity):
    """The props content sync applied to one frontend's assets, apart from its Canister row, with that row's id.
    A realm frontend has ~200 assets that repeat the same headers: 150-300 KB. A list read decodes every
    Canister row it returns, about 3,400 instructions per byte, so seven such rows kept `orchestra_get` and
    `cycles_get` of the staging conductor over the 5 billion instructions a query may run (11 Nov)."""
    props = Json({})


class Wasm(Entity):
    __alias__ = "key"
    key = String()
    path = String(default="")
    sha256 = String(default="", indexed=True)
    kind = String(default="backend")
    type = String(default="")
    memory_keep = String(default="")


class Governor(Entity):
    """A Baton or a multisig the conductor created, installed or was told of, by its canister id. Kept apart from the
    Canister rows and never deleted with one: a row dropped and registered again names no code, and this id still says
    what runs there (canisters.governance)."""
    __alias__ = "canister_id"
    canister_id = String()
    kind = String(default="")  # "baton" or "multisig"
    stand_id = String(default="")  # the row id of its stand when it was kept, "" when it had none


class Grant(Entity):
    __alias__ = "key"
    key = String()
    scope = String(indexed=True)
    principal = String(indexed=True)
    permissions = Json([])
    calls = Json([])


class Event(Entity):
    type = String()
    caller = String(default="")
    canister_id = String(default="")
    stand_id = String(default="")  # the row id of the canister's stand when it was written: who reads it (orchestra_events)
    payload = Json({})
    ts = Integer(default=0)


class Deployment(Entity):
    """One canister moved to another WASM (src/deployments.py); its id is what a link to it carries."""
    canister = String()  # its name then; canister_id is what identifies it
    canister_id = String()
    wasm = String()
    wasm_hash = String()
    previous = String(default="")
    previous_hash = String(default="")
    mode = String(default="upgrade")
    caller = String(default="")
    undone_by = String(default="")
    step = String(default="queued")
    log = Json([])  # [[step, when it began]]
    snapshot = String(default="")
    resumed = Boolean(default=False)  # an install was begun, so a round that takes it up again must look first
    error = String(default="")
    restored = Boolean(default=False)  # after a failure: the snapshot was loaded, so the previous version runs again
    untouched = Boolean(default=False)  # after a failure: nothing had been installed, so nothing was loaded either
    active = String(default=None, indexed=True)  # "yes" while there is work left, so a restart finds it


class Upload(Entity):
    """Artifacts a browser page sent to the store (src/uploads.py); its id is what /artifacts/upload/<id> carries."""
    caller = String(default="")
    started = Integer(default=0)
    seen = Integer(default=0)  # the last word from the page that sends; a page gone quiet has closed
    ended = Integer(default=0)
    items = Json([])  # [{name, kind, target, size, sha256, state, store_sha256, files, error, at}]


def orchestra():
    return Orchestra["orchestra"] or Orchestra(key="orchestra")


def set_writer(row, field, writer, controller):
    """``row``'s ``field`` ("template_by" or "config_by") and, with it, whether that writer was a controller of the
    conductor as they wrote it ("yes"/"no", or "" as a row from before the record has it). The only way either is
    written, so that one never goes without the other."""
    setattr(row, field, writer)
    setattr(row, f"{field}_controller", controller)


def wrote(row, field, principal, changed=True):
    """``principal`` saves what ``row``'s ``field`` is the writer of (a section's template, a canister's config). A
    controller of the conductor is recorded as its writer, as one, on every explicit save: an unchanged save vouches for
    it. Anyone else is recorded, as no controller, only when the save changes it: an unchanged save by them neither
    raises nor lowers what was recorded."""
    controller = bool(principal) and chain.is_controller(principal)
    if controller or changed:
        set_writer(row, field, principal, "yes" if controller else "no")


def writer_controller(writer, recorded):
    """Whether ``writer`` counts as a controller of the conductor for what they wrote: as recorded when they wrote it
    (wrote), or, for a row from before the record, whether they are one now, as before."""
    if recorded in ("yes", "no"):
        return recorded == "yes"
    return bool(writer) and chain.is_controller(writer)


GOVERNANCE = ("orchestration-baton@", "orchestration-multisig@")  # the labels of a Baton's and a multisig's code
KINDS = ("backend", "frontend")  # what a canister or a wasm is


def check_kind(kind):
    """``kind`` when it is one of KINDS: a kind is shown, and printed into commands, as it is stored."""
    if kind not in KINDS:
        raise ValueError(f"kind is {' or '.join(KINDS)}, not {clip(wire(kind), 80)}")
    return kind


def governor_kind(label):
    """"baton" or "multisig" for a label of their code, else ""."""
    label = label if isinstance(label, str) else ""
    return "baton" if label.startswith(GOVERNANCE[0]) else "multisig" if label.startswith(GOVERNANCE[1]) else ""


def keep_governor(canister_id, kind, stand_id=""):
    """Keep ``canister_id`` as a Baton's or a multisig's for good; the first kind kept stays. Only a canister id."""
    if isinstance(canister_id, str) and canister_id and kind and "$" not in canister_id \
            and chain.is_canister_id(canister_id) and Governor[canister_id] is None:
        Governor(canister_id=canister_id, kind=kind, stand_id=str(stand_id or ""))


def keep_row(c):
    """Keep ``c``'s canister id when its row names a Baton's or a multisig's code."""
    keep_governor(c.canister_id, governor_kind(c.wasm), c.stand._id if c.stand else "")


def kept_governor(canister_id):
    """The kept row of ``canister_id`` when it is a Baton's or a multisig's, else None."""
    return Governor[canister_id] if canister_id else None


def page(cls, start=1, count=PAGE):
    """Rows of ``cls`` from id ``start``, at most ``count`` (≤ PAGE_MAX), and the id the next page
    starts at (None after the last)."""
    count = max(1, min(int(count), PAGE_MAX))
    got = cls.load_some(max(1, int(start)), count)
    return got, (int(got[-1]._id) + 1 if len(got) == count else None)


def page_of(cls, args, name):
    """The page of ``cls`` a list op's caller asked for: ``<name>_from`` (absent: the first page; null:
    none, the caller has the whole list) and ``count``. Callers pass a reply's ``next`` back as is."""
    key = f"{name}_from"
    if key in args and not args[key]:
        return [], None
    return page(cls, args.get(key) or 1, args.get("count") or PAGE_MAX)


LIST_BYTES = 400_000  # UTF-8 bytes of one list of a reply: the four of orchestra_get stay under the 2 MiB of a reply


def fitted(rows, nxt, view, most=None):
    """``view`` of each of ``rows`` (one page; ``view`` gives None for a row the caller does not see) while they fit
    in ``most`` UTF-8 bytes, and where the next page starts: at the first row left out, else at ``nxt``."""
    out, left = [], LIST_BYTES if most is None else most
    for row in rows:
        v = view(row)
        if v is None:
            continue
        left -= size(v) + 2
        if left < 0 and out:
            return out, int(row._id)
        out.append(v)
    return out, nxt


def each(cls):
    """Every row of ``cls``, a page at a time. Only for loops that await per row, so that no
    message handles more than a page; lists use page_of, lookups matching."""
    start = 1
    while start:
        got, start = page(cls, start)
        yield from got


def stand_state(stand):
    return None if stand.built_at else "failed" if stand.build_error else "pending"


def set_build(stand, built_at=0, error=""):
    stand.built_at, stand.build_error = built_at, clip(error, 2000)
    stand.state = stand_state(stand)


# (entity, indexed field, how a row's value is derived when the row predates the field)
INDEXES = ((Grant, "principal", None), (Grant, "scope", None), (Canister, "canister_id", None),
           (Wasm, "sha256", None), (Stand, "state", stand_state))


def _system(key, value=None):
    db = Database.get_instance()
    if value is None:
        return int(db.load("_system", f"casals_{key}") or 0)
    db.save("_system", f"casals_{key}", str(value))


def indexed(cls, field):
    return any(c is cls and f == field for c, f, _ in INDEXES[:_system("indexes")])


def matching(cls, field, value, limit=None):
    """Rows whose ``field`` is ``value``, through the field's index: the cost follows the matches."""
    if not indexed(cls, field):
        derive = next(d for c, f, d in INDEXES if c is cls and f == field) or (lambda r: getattr(r, field))
        out = []
        for row in each(cls):
            if derive(row) == value:
                out.append(row)
                if limit and len(out) >= limit:
                    break
        return out
    out, start = [], 1
    while start and not (limit and len(out) >= limit):
        got, start = cls.find_by(field, value, from_id=start, count=min(limit or PAGE, PAGE))
        out += got
    return out[:limit] if limit else out


def first(cls, field, value):
    return next(iter(matching(cls, field, value, limit=1)), None)


def reindex_pending():
    return ["indexes"] if _system("indexes") < len(INDEXES) or not _system("props_moved") or \
        _system("governors") < len(KEPT_FROM) else []


def kept_from_canister(c):
    keep_row(c)


def kept_from_deployment(d):
    row = first(Canister, "canister_id", d.canister_id)
    for label in (d.wasm, d.previous):
        keep_governor(d.canister_id, governor_kind(label), row.stand._id if row and row.stand else "")


def named_codes(value):
    """(canister id, label) of every object in ``value``, at any depth, that names both: a sheet's canisters in the
    audit of orchestra_up, a 0.6 event's."""
    if isinstance(value, dict):
        cid, label = value.get("canister_id"), value.get("wasm") or value.get("wasm_key")
        if isinstance(cid, str) and isinstance(label, str):
            yield cid, label
        for v in value.values():
            yield from named_codes(v)
    elif isinstance(value, list):
        for v in value:
            yield from named_codes(v)


# Events whose op installed the code their top-level label names on their own canister: this conductor's audit of
# canister_create and canister_upgrade and its deployments' outcome (canister_upgrade), and 0.6's deployment events
# (its audit.DEPLOYMENT_EVENT_KINDS), carried over with their 0.6 id (v06). An earlier conductor's audit kept every
# argument an op was sent, read or not, so no other event's labels say what runs anywhere.
DEPLOYED = frozenset({"canister_create", "canister_upgrade"})
DEPLOYED_06 = frozenset({"canister_created", "upgraded", "reinstalled", "canister_reinstalled"})
# Names of ops that a conductor from 0.7.0 to 0.8.1-rc4 had and this one has not: none, every one is in op.OPS (checked
# against each tag). An op this conductor drops later keeps its name here.
OPS_BEFORE = frozenset()


def carried_06(e, payload):
    """Whether ``e`` is one the 0.6 migration carried over: it holds its 0.6 id (v06), and its type is the name of no op
    of 0.7 or later. Their audit kept every argument a caller sent, a v06 too, so a 0.6 type that is also an op's name
    is not trusted."""
    from op import OPS  # here: op imports this module

    return "v06" in payload and e.type not in OPS and e.type not in OPS_BEFORE


def kept_from_event(e):
    """The Batons and multisigs ``e`` says the conductor installed or was told of: the top-level label of a DEPLOYED
    (or carried DEPLOYED_06) event on its own canister, and the (canister id, label) pairs in the sheet of orchestra_up,
    which only a controller sends, or in an event 0.6 wrote itself and the migration carried over."""
    payload = e.payload if isinstance(e.payload, dict) else {}
    carried = carried_06(e, payload)
    if e.type in (DEPLOYED_06 if carried else DEPLOYED):
        keep_governor(e.canister_id, governor_kind(payload.get("wasm_key" if carried else "wasm")), e.stand_id)
    if carried or e.type == "orchestra_up":
        for cid, label in named_codes(payload):
            keep_governor(cid, governor_kind(label))


# The rows the backfill of Governor reads after an upgrade, in this order: what an earlier conductor knew of its
# Batons and its multisig, though a row was dropped since.
KEPT_FROM = ((Canister, kept_from_canister), (Deployment, kept_from_deployment), (Event, kept_from_event))


def keep_governors_batch():
    """One message of the backfill of Governor from the rows (KEPT_FROM): row after row, from where the last message
    stopped, until this one has spent KEPT_BUDGET instructions, and at least one row; then the orchestra's multisig."""
    done = _system("governors")
    cls, keep = KEPT_FROM[done]
    at, last = _system("governors_from") or 1, cls.max_id()
    while at <= last:
        row = cls.load(str(at))
        at += 1
        if row is not None:
            keep(row)
        if chain.instructions() > KEPT_BUDGET:
            break
    if at > last:
        _system("governors_from", 1)
        _system("governors", done + 1)
    else:
        _system("governors_from", at)
    if _system("governors") >= len(KEPT_FROM):
        keep_governor(resolve(orchestra().multisig_id), "multisig")


def move_props_batch():
    """One batch of the backfill that moves the applied asset props of rows from before AssetProps existed out of
    their Canister row. Until a row is moved, applied_props() reads the copy in it."""
    start = _system("props_from") or 1
    rows, nxt = page(Canister, start, PROPS_BATCH)
    for c in rows:
        held = c.assets_props  # each read of a Json field parses it again
        if held:
            c.set_applied_props(held)
    _system("props_from", nxt or 1)
    if not nxt:
        _system("props_moved", 1)


def reindex_batch():
    """One batch of the backfill that adds rows from before an index existed to it, then of the one that moves
    applied asset props, then of the one that keeps the Batons and multisigs the rows name (Governor); True once all
    are complete. Until then matching() reads an index's field by paging through rows."""
    done = _system("indexes")
    if done < len(INDEXES):
        cls, field, derive = INDEXES[done]
        start = _system("index_from") or 1
        if derive:
            for row in page(cls, start)[0]:
                setattr(row, field, derive(row))
        nxt = cls.rebuild_field_index(field, from_id=start, batch=PAGE)
        _system("index_from", nxt or 1)
        if not nxt:
            _system("indexes", done + 1)
    elif not _system("props_moved"):
        move_props_batch()
    elif _system("governors") < len(KEPT_FROM):
        keep_governors_batch()
    return not reindex_pending()


NAME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")
NAME_MAX = 100


def check_name(name, what):
    """A name the conductor keeps for a section, a stand or a canister, and writes into grants' scopes, `$tokens`, install
    arguments, config calls and files: letters, digits, '.', '-' and '_', at most 100, starting with a letter or digit.
    Nothing in it can end a quoted text, start a `$token` or a `{placeholder}`, or split a grant's key."""
    if not isinstance(name, str) or not name or len(name) > NAME_MAX or not set(name) <= NAME_CHARS or \
            not name[0].isalnum():
        raise ValueError(f"{what} {name!r}: a name is letters, digits, '.', '-' and '_', at most {NAME_MAX}, starting "
                         "with a letter or digit")
    return name


def rename(row, name):
    # ic-python-db keeps the old alias mapping when the alias field changes.
    row.db().delete(row._alias_key(), row.name)
    row.name = name


def lookup(token, stand, this):
    known = orchestra().vars
    if token in known:
        return known[token]
    if token == "$this" and this:
        return this
    row = (Canister[token[10:]] if token.startswith("$canister:")
           else Canister[f"{stand.name}-{token[7:]}"] if stand and token.startswith("$stand.") else None)
    if row and token.startswith("$stand.") and (row.stand is None or row.stand.name != stand.name):
        row = None  # a canister of that name on another stand is not this stand's role: the token stays unresolved
    if row and row.adopted and not row.vouched and row.canister_id not in conductors():
        row = None  # one somebody registered under that name: nothing is resolved to it until a controller vouches
    return row.canister_id if row and row.canister_id else token


def unresolved(value):
    """The ``$canister:<name>`` and ``$stand.<role>`` tokens left in ``value`` once it is resolved (resolve), in order."""
    out = []
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        for v in value:
            out += [t for t in unresolved(v) if t not in out]
        return out
    if not isinstance(value, str):
        return out
    i = 0
    while (j := value.find("$", i)) >= 0:
        k = j + 1
        while k < len(value) and (value[k].isalnum() or value[k] in "_.:-"):
            k += 1
        token, i = value[j:k], k
        if token.startswith(("$canister:", "$stand.")) and token not in out:
            out.append(token)
    return out


def why_unresolved(token, stand):
    """Why ``token`` names no canister id, as a sentence a build stops with."""
    if token.startswith("$canister:"):
        row = Canister[token[10:]]
    else:
        row = Canister[f"{stand.name}-{token[7:]}"] if stand else None
        if row is not None and (row.stand is None or row.stand.name != stand.name):
            row = None
    if row is None:
        return f"{token}, which no canister of the orchestra has" if token.startswith("$canister:") else \
            f"{token}, which no member of stand '{stand.name if stand else ''}' has"
    if not row.canister_id:
        return f"{token}, which has no canister yet (a member is installed only after those its install argument names)"
    if row.adopted and not row.vouched:
        return (f"{token}, which is registered but no controller has vouched for it: casals register "
                f"{row.stand.name if row.stand else '<stand>'} {row.name} {row.canister_id} {row.kind}")
    return f"{token}, which is not resolved"


def install_text(c):
    """``c``'s install argument as it goes onto the chain, in an install or in a release's upgrade: resolved, else the
    empty one of its kind. A ``$canister:`` or ``$stand.`` token that names no canister id stops it, with a sentence
    that says which and why: installed as it was, the text would be the canister's init argument."""
    arg = resolve(c.install_arg, c.stand, c.canister_id) or ("(null)" if c.kind == "frontend" else "()")
    left = unresolved(arg)
    if left:
        raise ValueError(f"{c.name}: its install argument names {why_unresolved(left[0], c.stand)}")
    return arg


def conductors():
    """The ids of the conductor and of its store, page and multisig, as the orchestra keeps them."""
    o = orchestra()
    return {o.vars.get("$self", ""), o.store_id, o.frontend_id, o.multisig_id} - {""}


def resolve(value, stand=None, this=""):
    if isinstance(value, dict):
        return {k: resolve(v, stand, this) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve(v, stand, this) for v in value]
    if not isinstance(value, str):
        return value
    value, out, i = value.replace("{stand}", stand.name) if stand else value, [], 0
    while (j := value.find("$", i)) >= 0:
        k = j + 1
        while k < len(value) and (value[k].isalnum() or value[k] in "_.:-"):
            k += 1
        out += [value[i:j], lookup(value[j:k], stand, this)]
        i = k
    return "".join(out) + value[i:]
