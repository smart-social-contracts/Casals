import hashlib

import chain
import locks
import progress
import store
from auth import Unauthorized, find, holds, reader_scopes, readable
from model import Canister, Event, clip, loads, orchestra, resolve
from op import op
from rounds import schedule, step

MAX_FILES = 25  # files written, with their reads and uploads in flight together, per round
MANIFEST = ".casals-bundle.json"
PROPERTIES = ".casals-assets.json"  # the bundle's .ic-assets.json5, resolved per file by the CLI
TYPES = {"js": "text/javascript", "json": "application/json", "html": "text/html", "css": "text/css"}
deploys = {}
bundles = {}  # (canister, namespace) -> (when, wanted): listing the store costs a call per 100 keys, so a deploy's rounds share it; dropped when its sync finishes
BUNDLE_TTL = 300  # seconds; a bundle uploaded again mid-deploy is picked up by the next listing after at most this, or by the next content_deploy
# hashlib costs some 85,000 instructions a byte on the canister: what the conductor hashes is bounded, and checked
# when it is written or built, never when a row that is over is read.
FILES_BYTES = 32_000  # a canister's per-deployment files, paths and texts, as its rounds resolve them
BUNDLE_LIST_BYTES = 100_000  # the list a bundle's hash covers, about 110 bytes a file: about 900 files


def sha(data):
    return hashlib.sha256(data).hexdigest()


NO_PROPERTIES = sha(b"")  # the props_sha256 of a bundle without a .casals-assets.json


def bundle_list(want):
    """What a bundle's hash covers: the bundle as published, a per-deployment file counting as the copy it replaces."""
    return "".join(f"{want[k].get('bundle_sha256', want[k]['sha256'])}  {k[1:]}\n" for k in sorted(want)
                   if "text" not in want[k] or "bundle_sha256" in want[k]).encode()


def bundle_hash(want):
    return sha(bundle_list(want))


def checked_hash(want, content):
    """``bundle_hash``, for a bundle whose list is within BUNDLE_LIST_BYTES: a deploy or a build of a larger one is
    refused before it is hashed."""
    listed = bundle_list(want)
    if len(listed) > BUNDLE_LIST_BYTES:
        raise ValueError(f"bundle {content} lists {len(want)} files, {len(listed):,} bytes to hash: at most "
                         f"{BUNDLE_LIST_BYTES:,} (about 900 files); ship it as fewer files")
    return sha(listed)


def check_files(files, what):
    """A canister's per-deployment files, as they are written: paths to texts, at most FILES_BYTES."""
    if not isinstance(files, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in files.items()):
        raise ValueError(f"{what}: files are a path to its text")
    total = sum(len(k.encode()) + len(v.encode()) for k, v in files.items())
    if total > FILES_BYTES:
        raise ValueError(f"{what}: its per-deployment files are {total:,} bytes, at most {FILES_BYTES:,}")
    return files


def checked_props(p, key):
    """A file's asset properties as the store's Candid takes them: max_age a whole number, headers text to text, the
    two flags true or false. They come from the store's .casals-assets.json, outside the bundle hash, so they are
    checked before any goes into a call."""
    def flag(v):
        return v is None or isinstance(v, bool)
    if not isinstance(p, dict):
        p = {"max_age": "not an object"}  # refused below, with the same sentence
    age, headers = p.get("max_age"), p.get("headers") or {}
    if not (age is None or (isinstance(age, int) and not isinstance(age, bool) and 0 <= age < 2 ** 64)) or \
            not isinstance(headers, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in headers.items()) or \
            not flag(p.get("enable_aliasing")) or not flag(p.get("allow_raw_access")):
        raise ValueError(f"the asset properties of {key} are not max_age (a whole number), headers (text to text), "
                         "enable_aliasing and allow_raw_access (true or false)")
    return p


def wanted(c, content=None):
    """The files `content` ships to `c`, and the sha256 of the file their asset properties come from."""
    content = c.content if content is None else content
    prefix = f"/{content}"
    published = (yield from store.files(orchestra().store_id, prefix + "/")) if content else {}
    props, props_sha = {}, NO_PROPERTIES
    if prefix + "/" + PROPERTIES in published:
        props_sha = published[prefix + "/" + PROPERTIES]["sha256"]
        props = loads((yield from store.read(orchestra().store_id, prefix + "/" + PROPERTIES, props_sha)))
        if not isinstance(props, dict):
            raise ValueError(f"{prefix}/{PROPERTIES} is not an object of files' asset properties")
        props = {k: checked_props(v, k) for k, v in props.items()}
    want = {k[len(prefix):]: v for k, v in published.items() if not k.endswith((MANIFEST, PROPERTIES))}
    if content and not want:
        raise ValueError(f"store namespace {content} is empty: upload the bundle first (casals upgrade --content {content})")
    files = resolve(c.files, c.stand, c.canister_id)
    if files:
        check_files(files, c.name)  # before they are hashed, as their tokens resolve
    for key, text in files.items():
        replaced = {"bundle_sha256": want[key]["sha256"]} if key in want else {}
        want[key] = {"sha256": sha(text.encode()), "type": TYPES.get(key.rsplit(".", 1)[-1], "text/plain"), "text": text,
                     **replaced}
    return {k: {**v, "props": props.get(k, {})} for k, v in want.items()}, props_sha


def listed(c, content):
    """The bundle's files as listed, their hash and their properties': all from the same listing, and dropped with it."""
    key = (c.name, content)
    when, want, found, props = bundles.get(key, (0, None, "", ""))
    if want is None or chain.now() - when > BUNDLE_TTL:
        want, props = yield from wanted(c, content)
        found = checked_hash(want, content)
        bundles[key] = (chain.now(), want, found, props)
    return want, found, props


def body(file, content, key):
    """A file's bytes: a per-deployment file's text is in hand, any other is read from the store, as the store holds it
    under the sha256 the listing gave (store.read refuses another)."""
    if "text" in file:
        return file["text"].encode()
    return (yield from store.read(orchestra().store_id, f"/{content}{key}", file["sha256"]))


def mismatch(c, content, found, pin, expected, build):
    """The refusal of a bundle other than the one pinned, with the way out for where the pin came from."""
    head = f"store bundle {content} is {found[:12]}"
    if expected:
        return f"{head}, expected {expected[:12]}"
    if build:
        return (f"{head}, but the stand template of section '{c.stand.section.name}' pins {pin[:12]} (content_sha256). "
                f"If {content} was uploaded again on purpose, write the template again with content_sha256 {found} "
                "(section_set), then create the stand again")
    return (f"{head}, not the {pin[:12]} this frontend was shipped with: it changed in the store since. Deploy it "
            "again (content_deploy) to ship what the store holds now")


def sync(c, expected="", content=None, build=""):
    """Write up to MAX_FILES files of `content` (the row's own by default) to `c`; returns how many are left.
    `build` names the stand whose build this is, if it is one: its progress is noted.

    Every round ships only the bundle `expected` names or, for the row's own content, the one its `content_sha256`
    names; a row with none takes the hash of what its first round ships, so the later rounds and builds ship the
    same bundle whoever writes to the store meanwhile. `props_sha256` does the same for the asset properties."""
    own = content is None or content == c.content
    content = c.content if content is None else content
    want, found, props = yield from listed(c, content)
    pin = expected or (c.content_sha256 if own else "")
    if pin and found != pin:
        raise ValueError(mismatch(c, content, found, pin, expected, build))
    if own and c.props_sha256 and props != c.props_sha256:
        raise ValueError(f"the asset properties of store bundle {content} ({PROPERTIES}) are {props[:12]}, not the "
                         f"{c.props_sha256[:12]} this deploy is pinned to: they changed in the store since. Deploy it "
                         "again (content_deploy) to ship what the store holds now")
    if own and not c.content_sha256:
        c.content_sha256 = found
    if own and not c.props_sha256:
        c.props_sha256 = props
    live = yield from store.files(c.canister_id)
    applied = c.applied_props()  # each read of a Json field parses it again
    writes = [k for k in sorted(want) if live.get(k, {}).get("sha256") != want[k]["sha256"]
              or applied.get(k, {}) != want[k]["props"]]
    keys = writes[:MAX_FILES]
    try:
        bodies = yield from chain.gather([body(want[key], content, key) for key in keys])
    except store.Changed as e:  # the store's file changed since the bundle was listed
        bundles.pop((c.name, content), None)
        key = e.key[len(content) + 1:]
        raise ValueError(f"store file {e.key} is {e.found[:12] or 'without a sha256'}, not the "
                         f"{want[key]['sha256'][:12]} of bundle {found[:12]}: it changed in the store since; deploy "
                         "the bundle again") from None
    # The bytes are not hashed here (store.read): the target checks them against each file's sha256 (asset_content).
    puts = [{**want[key], "key": key, "data": data, "replace": key in live} for key, data in zip(keys, bodies)]
    deletes = sorted(set(live) - set(want)) if len(writes) == len(puts) else []
    if puts or deletes:
        yield from store.apply(c.canister_id, puts, deletes)
    kept = {k: p for k, p in applied.items() if k not in deletes and k not in writes[:MAX_FILES]}
    c.set_applied_props({**kept, **{f["key"]: f["props"] for f in puts if f["props"]}})
    remaining = len(writes) - len(puts)
    if build:
        progress.note(build, "content", c.name, len(want) - remaining, len(want))
    if not remaining:
        bundles.pop((c.name, content), None)
    return remaining


def record(name, remaining, error=""):
    """``remaining`` is None while the first round runs: it has not counted the files yet."""
    status = "failed" if error else "done" if remaining == 0 else "running"
    cid = Canister[name].canister_id if Canister[name] else ""
    deploys[name] = {"canister": name, "canister_id": cid, "status": status, "remaining": remaining, "error": error,
                     "at": chain.now()}
    if status != "running":
        Event(type=f"content_{status}", canister_id=cid, payload=deploys[name], ts=chain.now())
    return deploys[name]


def standing(d):
    """The record as it stands: rounds.py watches every round but the first, so one that outlasts its lock trapped."""
    if d["status"] == "running" and d.get("remaining", 0) is None and chain.now() - d["at"] >= locks.UPGRADE_MAX:
        return {**d, "status": "failed", "remaining": 0,
                "error": "the first round trapped (e.g. the instruction limit); fix the cause, then deploy again"}
    return d


def copying(name):
    return name in deploys and standing(deploys[name])["status"] == "running"


def check_page(c):
    """Refused while a page deploy of `c` has rounds left: its files would go with a snapshot loaded after a failure."""
    if copying(c.name):
        raise ValueError(f"a content deploy of '{c.name}' is still running")


def running():
    return [n for n, d in deploys.items() if d["status"] == "running"]


@step("content", lambda name, error: record(name, 0, error), running)
def deploy_round(name):
    remaining = yield from sync(find(Canister, name))
    record(name, remaining)
    return not remaining


def may_write(c):
    """Let the conductor write to a frontend it controls but did not install: whoever installs an asset canister gets
    its Commit permission, so the conductor has none on its own page or on an adopted one."""
    try:
        yield from store.permit(c.canister_id, chain.self_id(), True)
    except Exception:
        pass  # not a controller; it may hold Commit all the same, and if not the first write says so


def check_deploy_target(c, principal):
    """Content goes onto a stand's own frontend (canisters.own), not onto one somebody registered, whose replies a
    content round would wait on; onto the conductor's page for whoever deploys across the whole orchestra; anywhere
    for a controller of the conductor."""
    from canisters import own  # here: canisters imports this module

    if c.kind != "frontend":
        raise ValueError(f"'{c.name}' is a {c.kind}: content goes onto a frontend")
    if c.canister_id and c.canister_id == orchestra().store_id:
        raise ValueError(f"'{c.name}' is the orchestra's store: a bundle deployed onto it would take the place of "
                         "everything it keeps")
    if chain.is_controller(principal) or own(c):
        return
    if c.canister_id and c.canister_id == orchestra().frontend_id and holds(principal, "canister.deploy", "orchestra"):
        return
    raise Unauthorized(f"'{c.name}' is not its stand's own (one somebody registered, or one of the conductor's): only "
                       "a controller of the conductor deploys content onto it")


@op("canister.deploy", at="canister")
def content_deploy(principal, args):
    c = find(Canister, args["canister"])
    check_deploy_target(c, principal)
    if copying(c.name):
        raise ValueError(f"a content deploy of '{c.name}' is already running")
    pin, props_pin = check_hash(args.get("bundle_sha256", "")), check_hash(args.get("props_sha256", ""), "props_sha256")
    namespace = args.get("namespace", c.content)
    if not isinstance(namespace, str) or not isinstance(pin, str) or not isinstance(props_pin, str):
        raise ValueError("namespace, bundle_sha256 and props_sha256 are text")
    if not c.canister_id:
        raise ValueError(f"'{c.name}' has no canister yet")
    locks.hold(c)  # nothing between this and the try below can raise
    bundles.pop((c.name, namespace), None)
    before, name = (c.content, c.content_sha256, c.props_sha256), c.name
    # A deploy pins what it ships anew: the bundle_sha256 and props_sha256 it names, else what its first round finds.
    c.content, c.content_sha256, c.props_sha256 = namespace, pin, props_pin
    record(name, None)  # the caller's request may time out before this round ends: content_status then tells
    try:
        yield from may_write(c)
        remaining = yield from sync(c, pin)
    except Exception as e:
        c.content, c.content_sha256, c.props_sha256 = before
        deploys.pop(name, None)  # the canister may have another name by now
        record(c.name, 0, clip(str(e) or repr(e), 1000))
        raise
    finally:
        locks.release(c)
    if remaining:
        schedule("content", c.name)
    deploys.pop(name, None)
    return {**record(c.name, remaining), "canister_id": c.canister_id, "bundle_sha256": c.content_sha256}


def check_hash(sha, name="bundle_sha256"):
    if sha and (len(sha) != 64 or set(sha) - set("0123456789abcdef")):
        raise ValueError(f"{name} {sha!r} is 64 hex digits")
    return sha


@op("reader", read=True)
def content_status(principal, args):
    scopes = reader_scopes(principal)
    # A record goes with the canister it was made for, not with another one given its name since.
    mine = [standing(d) for d in deploys.values() if Canister[d["canister"]] and Canister[d["canister"]].canister_id ==
            d.get("canister_id") and readable(scopes, f"stand:{Canister[d['canister']].stand.name}")]
    return {"deploys": sorted(mine, key=lambda d: -d["at"])}
