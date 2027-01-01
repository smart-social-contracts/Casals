# Operating a Casals orchestra

One file describes an environment; one command builds it on the Internet
Computer. After that the orchestra is operated, not reconciled: releases,
controller changes, new stands and retirements are explicit actions from the
UI or the CLI, and nothing on-chain re-reads the sheet on a timer.

```
day one:   casals.json  ──casals up──▶  conductor (Casals backend on the IC)  ──plan/apply──▶  canisters
later:     UI / casals upgrade / create_stand / upgrade_to / set_canister_controllers …  ──▶  canisters
```

The cleanup that fixed this shape is issue #52; the original declarative design
is `docs/issues/declarative-orchestra-spec.md` (historical). This page is the
runbook.

## Prerequisites

- `icp` CLI (dfinity icp-cli), Python 3.10+, `pip install -r requirements-dev.txt`
  in this repo (the CLI is `python -m casals_cli.main`; `casals` below means that).
- An identity known to `icp`: `local-dev` for the local replica; on the IC, the
  YubiKey-backed deployer identity of the environment.
- For a product's own sheet, the artifacts it lists as `local:` must be built
  first, with that product's own build steps.

## Local replica

```sh
casals up path/to/casals.json --yes --local    # creates local-dev, starts the replica, funds local-dev
# equivalent, by hand (the identity first: a network funds the identities that exist when it starts):
icp identity new local-dev --storage plaintext
icp network start -e local --background        # once
casals -e local --identity local-dev up path/to/casals.json --yes
```

An identity created while the network already runs gets no ICP; `--local`
then transfers it cycles from the anonymous identity, which every local
network funds. Outside an `icp` project (an empty directory after
`pip install ic-casals`), `--local` writes the replica a project under
`$CASALS_HOME/replica` (default `~/.casals/replica`), on `:8000`.

Before it creates anything, `casals up` prints its plan: the conductor's
canisters, each canister with its code, controllers, install argument, config
calls and files, every grant, the monitor, and each registry row with its pin.
On a terminal it then asks; `--yes` builds without asking, and without a
terminal it stops unless `--yes` is given. A sheet with adopted canisters is
also asked whether the conductor becomes their controller: `--adopt` answers
that, `--yes` does not. `--dry-run` prints the plan, also
before a conductor exists, and changes nothing.

`casals up` prints a short step log and ends with the UI address. The full
log is one file per run under `$CASALS_HOME/logs` (default `~/.casals/logs`);
`--verbose` also prints it on the terminal, and `--json` prints the result
on stdout.

The advertised install path is `pip install ic-casals`, `casals init hello-world`,
`casals up hello-world --yes --local` in an empty directory. `casals.json` holds
named orchestras; `casals up <name>` applies that one. A path to a sheet file
still works. CI runs it in
`tests/e2e/pip_install_up.sh` (this checkout's wheel, the latest release's
artifacts) and again from PyPI once a release is published
(`release-verify.yml`).

The same three commands, from PyPI, in a container. Port 8001 leaves a replica
already listening on `:8000` alone. `--network host` is what makes the printed
`http://….localhost:8001/` address open in a browser on the host. `icp` needs
`libdbus-1-3` in this image. `-i` without `-t` is required: the heredoc is
stdin, and `docker run -it` rejects that. The replica stops when the container
exits; add `sleep infinity` before `EOF` to leave the UI up.

```sh
docker run --rm -i --network host -e CASALS_REPLICA_PORT=8001 node:22-bookworm bash -s <<'EOF'
set -euo pipefail
apt-get update
apt-get install -y python3 python3-venv ca-certificates curl libdbus-1-3
npm install -g @icp-sdk/icp-cli@1.6.0
python3 -m venv /opt/casals
. /opt/casals/bin/activate
pip install ic-casals
mkdir -p /tmp/hello
cd /tmp/hello
casals init hello-world
casals up hello-world --yes --local
EOF
```

One laptop can run several replicas at once. icp binds one gateway per project
directory; Casals defaults to the implicit `local` network on `:8000`. To give
a run its own gateway (a corpus beside a product's sheet, two corpora, …):

```sh
# corpus on a free port; does not touch :8000
CASALS_HOME=~/casals-home-corpus CASALS_REPLICA_PORT=auto KEEP=1 \
  python3 tests/e2e/run_e2e.py minimal

# a product's sheet on another free port
CASALS_HOME=~/casals-home-b CASALS_REPLICA_PORT=auto KEEP=1 \
  python3 tests/e2e/run_e2e.py path/to/product/casals.json
```

`CASALS_REPLICA=1` is the same as `CASALS_REPLICA_PORT=auto`. Bindings stay
under `CASALS_HOME`; replica state lives in `$CASALS_HOME/.replica`
(`~/casals-home/.replica` when `CASALS_HOME` is unset; `CASALS_REPLICA_HOME`
overrides both).
`--down` / a harness teardown without `KEEP=1` stop only that replica.
`python3 -m casals_cli.replica status|stop` inspects or kills it.

`up` validates the sheet, checks the deployer's cycles, bootstraps the
conductor's three canisters (backend, frontend, `casals-store` store) if they
are not bound yet, uploads the wasms and content the `registry` block names,
stores the sheet (`set_sheet`), then runs `plan` → `apply` until the plan is
empty. It is safe to interrupt and re-run at any point: the next `up` continues
from whatever the IC already has.

On mainnet, transient boundary-node errors (502/503, `read_state` not coming
back, "The request timed out") are retried with backoff — five attempts — for
the operations that are safe to repeat (calls, status, settings, balance);
never for `canister create`, `top-up`, `install` or a cycles transfer. A plan
that comes back `stale` or `busy` six rounds in a row stops the run instead of
looping. When the deployer's last item hands the conductor's controllers to
the multisig, the refused plan that follows (`caller is not a commander`) is
read as converged: bindings are saved and the conductor's new controllers are
printed.

Cycles: the deployer pays 2 TC per conductor canister it creates (`icp canister
create`'s default deposit; the IC keeps 0.5 TC of it as the creation fee) and
then tops the conductor treasury up to `environments.<env>.cycles.budget_tc`
whenever it is under `cycles.conductor_min_balance_tc`. The conductor pays for
everything it creates from that treasury (2 TC per canister by default), so a
budget must cover the product canisters plus the 1 TC reserve, and a resumed
`up` refills the treasury again if the conductor has spent it under the floor.
The preflight sums exactly what this run will pull (creates + top-up) and
prints it; a fresh production deploy with `budget_tc: 20` needs roughly 25 TC
on the deployer. The top-up never asks for more than the deployer holds, and
refuses (spending nothing) when it could not even reach the floor.

Bindings (sheet name → canister id) live in `$CASALS_HOME` (default
`~/.casals`) as `<orchestra>.<env>.json`; every other command reads them, so
`-e` and the sheet path (or `--conductor <id>`) are all a command needs.

## Hardware keys: one touch per run

Every `icp` call Casals makes is a separate signature. With a YubiKey whose
touch policy is `cached` that is a touch every 15 s for the whole run (an
`up` with a dist publish is hundreds of calls). The touch policy is fixed at
key generation, so the fix is `icp`'s **delegation**: the key signs one
short-lived delegation to a throwaway session key, the session key signs
everything after, and canisters still see the hardware key's principal.

```sh
# 0. a folder only you can read, for this run's files; removed on exit
work=$(umask 077; mktemp -d) && trap 'rm -rf "$work"' EXIT

# 1. a session key and a pending identity for it (no hardware involved); note the key's fingerprint
icp identity delegation request prod-session > "$work/session.pub.pem"
fp=$(sha256sum < "$work/session.pub.pem")

# 2. the one touch: the hardware identity signs a delegation to that key, once the key is the one step 1 wrote
#    (the PIN goes through a file in the private folder that is removed at once)
[ "$(sha256sum < "$work/session.pub.pem")" = "$fp" ] || { echo "the session key changed since step 1" >&2; exit 1; }
(umask 077; printf '%s' "$DFX_HSM_PIN" > "$work/pin")
icp identity delegation sign --identity my-hsm-identity --identity-password-file "$work/pin" \
  --key-pem "$work/session.pub.pem" --duration 2h > "$work/session.chain.json"
rm -f "$work/pin"

# 3. attach the chain; the session identity is now usable
icp identity delegation use --from-json "$work/session.chain.json" prod-session

# 4. run Casals as the session identity — no more touches, the key can be unplugged
casals -e production --identity prod-session up sheet.json --yes
casals -e production --identity prod-session upgrade sheet.json --content frontend/site/main

# 5. when done
icp identity delete prod-session
```

The session key carries the hardware key's full authority until the
delegation expires, and it lives on this machine (`icp`'s keyring by default),
so keep `--duration` to what the job needs and delete the identity after.
`--canisters <ids>` can pin the delegation to specific canisters; note that
management-canister calls (`set_controllers`, `install_code`) are checked
against the *effective* canister id, so a restricted delegation must list
every canister the run will touch. `casals` prints `signing <call> as
<identity>` before each HSM-signed call (`CASALS_QUIET_SIGNING=1` silences
it); with a session identity those lines no longer mean a touch.

## Day to day

| Want to… | Run |
|---|---|
| see what `up` would still add | `casals -e local plan sheet.json` (a caller who is not a conductor controller gets the plan of the *stored* sheet, with a warning when the file differs) |
| build the sheet (first time, or after adding to it) | `casals -e local up sheet.json` (or `apply`) |
| grade the live state independently of the conductor | `casals -e local oracle sheet.json` |
| the live orchestra, ids, controllers, commanders | `casals -e local show sheet.json` |
| the control graph | `casals -e local graph sheet.json` (Mermaid; `--ascii` for text) |
| the sheet the conductor runs, with bindings | `casals -e local export sheet.json` |
| the audit log / cycles / wasm catalog | `casals -e local events\|cycles\|wasms sheet.json` |
| check every release pin of a sheet against the signed release, before a production proposal is signed | `casals -e production pins sheet.json`: for each `release:` row it downloads the release's checksum file and its `.asc`, checks the signature against the release key that ships with the CLI (`casals_cli/release-key.asc`, fingerprint `6B7B038D…AA09`), and compares the row's sha256 with the release's `(module)` or `(bundle)` line. Off a local network (the environment's `network`, whatever its name) a remote row without sha256, with `@latest` or over `http://` is refused, and so is a release with no signed checksum file unless named with `--allow-unsigned <family@version>`; `up` and `upgrade` apply the same check first (docs/SHEET.md). Reads public files only (needs `gpg`), no identity, changes nothing; exit 1 on any failure |
| invite an operator whose principal you don't know yet | `casals code new` → put the `sha256:` checksum in `environments.<env>.principals`, reference it from a `commanders` block, `up`; hand them the code |
| build the conductor's own release files (on the pinned CPython template, `scripts/basilisk_template.py`; the release workflow and CI's build use it too) | `scripts/release.sh [--version V]` → `release/casals-backend@V.wasm.gz` (module hash in `RELEASE.txt`; upload on *Artifacts*, then *Platform committee → Upgrade canister*) and `release/casals-frontend@V.tgz` (the UI bundle, `casals bundle` format). `V` defaults to the git short sha |
| ship a new wasm | build (or bump the `wasm` version in the sheet), then `casals -e <env> upgrade sheet.json --wasm <family>[@<version>]`: uploads the build to the store when missing, authorizes it, and runs `upgrade_to` on every canister that runs the family (`--stand`/`--section` to narrow). Rows print `upgraded` / `skipped` (already at that hash) / `failed`. The Orchestra page's per-canister *Upgrade* does the same for one canister |
| upgrade a member its baton controls (`hand_off: "sole"`) | same `casals upgrade --wasm`: Casals files the proposal on the baton and votes; the row is `pending` with the `action_id` (`deferred` while the baton is running another action — a baton takes one at a time; run again once it finishes). The other baton commanders (the orchestra multisig alone, or the stand's backend with Casals) call `submit_approval` on the baton; it runs the pipeline on its own timers |
| checksum an artifact a sheet installs | put its sha256 on the `registry.wasms` / `registry.bundles` row (`sha256sum` for a wasm, `casals bundle --verify <dist\|tgz>` for a bundle). Optional; when present, `up` / `upgrade` refuse a source that resolves to anything else, in every environment. Leave it off a `build:` target or a bundle that changes with every deploy |
| ship a new frontend build | build `dist/` (or `casals bundle dist/ -o app-1.2.0.tgz`, `docs/BUNDLES.md`) and have the `registry.bundles` row's `source` point at it, then `casals -e <env> upgrade sheet.json --content <namespace>`: the bundle is uploaded when missing and every frontend whose `content` is that namespace serves exactly what the store holds (`sync_content`, repeated until no file remains). From the browser instead: `/artifacts` → *Upload*, then Orchestra → select the frontend → *Deploy frontend bundle* (`deploy_content`: the conductor runs the rounds itself and the modal shows progress), or *Platform committee → Propose → Deploy frontend bundle* when the release should be approved by the signers. The Casals UI itself is `frontend/casals-ui/main` (`conductor.frontend.content`) |
| move a whole stand to a product release (backends and frontends in lockstep, maintenance page, rollback) | `casals -e <env> upgrade sheet.json --release <casals-release.json source> --stand <name> [--dry-run] [--wait]`, or the baton page's *Release the whole stand*: see [RELEASES.md](RELEASES.md) |
| move the treasury to another orchestra | `casals -e production treasury-send sheet.json --to <conductor id> --all` (controller/multisig; see *Retiring an orchestra*) |
| tear everything down | `casals -e local destroy sheet.json --confirm-destructive` |
| ship this checkout's conductor | `scripts/deploy.sh -e <env>` (`frontend`, `backend`, or both; `-e` is required). Signs with a delegated session identity: the longest-lived unexpired `prod-session*`, or `--identity` / `$CASALS_IDENTITY`. `--skip-build` ships artifacts already built |

Add `--json` for machine-readable output. The conductor's frontend shows the
same things: Orchestra tree and Control graph.

### Changing an environment

The sheet is the day-one document and `casals up` is bootstrap + resume: it
plans the sheet against the world and applies until the plan is empty, so a
re-run on a built orchestra is a no-op, and a sheet that gained a canister, a
stand, a section or a commander block gets it created. Nothing on-chain runs
that loop by itself, and it is not the release procedure: a new build for a
running canister is `casals upgrade --wasm` (or *Upgrade* in the UI), new
frontend content is `casals upgrade --content`, a controller change is *Set
controllers* in the UI (`set_canister_controllers`), a commander change is
*Operator access*, retiring a canister is *Destroy* / `casals destroy`. Keep
the sheet file in step after a structural change so a future rebuild — a new
environment, a disaster — reproduces what you run; `casals export` prints what
the conductor stored, and the conductor records each release in it (the
canister's `wasm`/`content`, the registry row's `sha256`), so that document
stays true on its own.

`set_sheet` and `apply` are controller-only. On a governed orchestra the
deployer hands the conductor to the multisig at the end of day one, so its
later `up` runs are no-ops (the CLI skips `set_sheet` when the file is the
stored document) and a *changed* sheet is refused with the controllers named:
after day one, adding or removing canisters is an operation from the UI as
well.

Items the conductor cannot do itself on day one (it is not a controller of the
target) are `requires: multisig`; the deployer executes them during bootstrap,
the multisig thereafter.

### Inviting an operator with an access code

When someone should get commander access before you know their Internet
Identity principal, declare the slot by the checksum of a secret code:

```bash
casals code new
# code:     K7MQ2-XTR4V-9BCDF-HJ3NP
# checksum: sha256:…
```

Add the checksum under `environments.<env>.principals` (say `"new_operator"`),
reference `$principal:new_operator` from any `commanders` block, run `up`, and
send the code to the person. They log in to the Casals frontend, get the
*Access Denied* dialog, and enter the code there; from then on their principal
holds that slot with its permissions. The code works once. The same can be
done without touching the sheet from the Operator access page (*Assign* →
*Access code*), which mints a code in the browser and sends only its checksum
to the conductor. To revoke, remove the alias (or the claimed commander) and
`up` — the usual path.

A code that has been public (the example code of this repository among them,
`PUBLISHED_ACCESS_CODE_CHECKSUMS`) opens nothing off a local network: the
sheet does not validate with it, and the conductor refuses it in `grant_set`
and `grant_claim`, so an open slot that carries one is worth nothing. The
conductor counts as local only when its sheet's network is `local`; one that
cannot tell (carried over from an earlier release) is not. A slot somebody
claimed before is that principal's own grant and stays: look at who holds it
on the Operator access page and remove it if it is not who you meant.

### Moving a pre-store environment onto casals-store

An environment deployed before the wasm store (its conductor block still had
`file_registry` / `file_registry_frontend`) is migrated by the same `up`,
with a sheet that declares `conductor.store`:

```bash
casals up -e production casals.json --conductor <casals-backend id>
```

`--conductor` is needed on any machine that has no bindings for the
environment (the original deploy ran elsewhere, or with the old tooling):
`up` asks the live conductor for its canister ids and upgrades those in
place — only the store is new. On the conductor's side the retired
file-registry pair is re-homed if the sheet still declares a canister under
that name in a section (a product may keep its registry, with its data, as a
product canister) and pooled otherwise. `plan` before `up` shows exactly that.

### Retiring an orchestra without burning its cycles

`delete_canister` on the IC refunds nothing: whatever a canister holds when
it is deleted is gone. `casals destroy --all --confirm-destructive` does the
move first:

1. If the deployer is not a controller of the conductor (prod: only the
   multisig is), it is added through a `SetCanisterControllers` proposal
   (the deployer must be a signer).
2. Every product canister goes through the conductor's `destroy_canister`:
   drain into the treasury, then delete. A failed drain stops everything.
3. The conductor canisters themselves (frontend, store, multisig, backend
   last) are `icp canister delete`'d: each balance, including the treasury,
   returns to the **deployer's cycles-ledger account**.

Only drain fees plus a few billion cycles of dust are lost. To move a
treasury without deleting the old conductor: `casals treasury-send --to
<id> --all`.

### Who writes to the store

The store's `Commit` permission belongs to its controllers (the deployer that
`casals up` makes one) and, for an hour after their last word, to an upload
page or a `wasm_upload_begin` caller. The conductor keeps those grants in
stable memory and sweeps them on a timer and when it starts, upgrades
included: a grant that ran out is revoked, and so is Commit held by anyone
else who is neither a controller of the store nor uploading. An account that
was given Commit on the store by hand (a build account, say) loses it at the
first sweep: make it a controller of the store or let it use the upload
grant. A revoke the store refuses (stopped, out of cycles) is tried again an
hour later, with one line in the conductor's log. When a grant is removed or
changed so that its principal no longer holds `wasm.upload` on the orchestra,
the store takes its Commit back at once, not when the hour runs out. One
principal keeps at most 20 uploads open at once.

### Notification addresses

Anyone with a grant saves their own notification address on the Settings page
(`me_set`): one address of at most 254 bytes (UTF-8), in the form
`name@domain.tld`. The orchestra keeps at most `notification_addresses` of them
(default 100, [SHEET.md](SHEET.md#limits)); past that, a new address is refused
with the limit named. Principals whose grants are on stands or sections only,
not on the whole orchestra, keep at most 10 addresses per stand or section
(a new one needs room on one of the stands or sections its grants are on), so
whoever gives grants on one stand cannot use up everybody's addresses. A controller of the conductor removes anyone's address
with **Settings → Notification recipients → Remove** (`contact_remove
{principal}`, recorded in the events), for example one stored before addresses
were checked.

### Aliases

A holder of `alias.manage` on the orchestra names a principal for the pages
(`alias_set {principal, name}`; `name` null removes it): the principal in its
canonical text, the name printable text of at most 64 bytes. The orchestra
keeps at most 200 aliases; an alias kept from before these checks can still be
removed.

### Canister ids and principals

The conductor takes a canister id, a principal or a subnet from a caller only in
its canonical text: the one computed from the principal's bytes (lower case, in
groups of five), as `icp` and the IC print it. Anything else, the same id in
upper case or without its dashes included, is refused with the text it should
be (`src/ids.py`). That holds for `canister_register`, grants and their `calls`,
`config` and `controllers`, subnets, the monitor and the log viewer, the sheet's
adopted canisters, and everything the conductor writes into a call.

A canister registered with `canister_register` is its stand's own (a target of config calls, a controller of new
canisters) only when a controller of the conductor registered it; a controller registering a row again vouches for it.
No stand holds the management canister, the ledgers, the cycles minting canister or the conductor's own canisters, and
an adopted canister, like a Baton or a multisig, takes config calls from a controller of the conductor only
(docs/SHEET.md, stand templates).

### Stands created at runtime

Products mint stands from a section's `stand_template` with `create_stand`
(for example, a hosting platform's installer canister mints one per tenant).
`create_stand` builds the stand it minted on its own: a one-shot
timer plans only that stand and applies until every member is bound, then the
stand shows `built` in `get_tree` / `casals tree`. A round that fails leaves
its message in the stand's `build_error` (visible in the tree); calling
`create_stand` on the stand again clears it and retries. `plan`/`show`/`oracle`
treat built stands like any declared canister. A later template change (new
wasm, new bundle) reaches the existing stands with
`casals upgrade --wasm` / `--content` (narrow with `--section <name>` or
`--stand <name>`).

A stand grows by its template's optional rows (a name with `{n}`, such as
`{stand}-quarter-{n}`): `stand_grow {stand, members}` adds them and builds what
is missing. It needs `stand.create` on the stand, which a template's
`commanders` block can give the stand's own canister (`$stand.backend`), so a
realm asks for its next quarter itself.

A member's `config` calls run as the conductor, so they reach only the
member and the canisters of its own stand, and its controllers are those, the
conductor or the multisig, unless whoever wrote them is a controller or holds
`*` on the orchestra ([SHEET.md](SHEET.md#canister-block)). The same holds for
`canister_create` and `canister_set` `config`.

Unless a controller of the conductor asks, a stand is held to its limits
(`stand_canisters`, `stand_creations_per_day`, [SHEET.md](SHEET.md#limits)) and
a creation never takes the treasury under its reserve. `stand_create` and
`stand_grow` refuse such a request at once, with the limit and what to do; a
build that meets one later (the stand filled up meanwhile) stops with it in
`build_error`. Each stand row of `orchestra_get` shows its `limits` and
`created_today`.

The daily count belongs to the stand: a stand deleted and created again the
same day starts at 0, as any new stand does. Whoever may create stands in a
section may create more of them, so for that holder (an installer) the bound is
the reserve, not the per-stand counts.

## DNS

`casals up` does not write DNS records; the `dns` block in `environments.<env>` is read only by product CLIs. Since 2026-10-29 the registrar and DNS for `ic-casals.tech` are at Infomaniak (`ns11.infomaniak.ch`, `ns12.infomaniak.ch`). Edit records at manager.infomaniak.com → Domain → DNS zone → **Advanced view**.

Infomaniak cannot put a CNAME at the zone apex, so an IC custom domain's apex uses A records for what `icp1.io` resolves to:

| Type | Name | Value |
|---|---|---|
| A | `@` | `195.5.171.242` |
| A | `@` | `212.71.124.188` |
| TXT | `_canister-id` | the canister id |
| CNAME | `_acme-challenge` | `_acme-challenge.<domain>.icp2.io` |

A subdomain keeps `CNAME <host>.icp1.io`, with the same `_canister-id` and `_acme-challenge` records. The hosted monitor's `service` records are in [casals-monitor's deploy README](https://github.com/smart-social-contracts/casals-monitor/blob/main/deploy/README.md#dns).

`realmsgos.dev` is the exception: its services run on Cloudflare Tunnels, so its DNS stays on Cloudflare.

## Off-chain cycle monitor

On an `ic` network the hosted monitor is on unless the sheet says otherwise: `casals up` takes the environment's
`monitor` block, else `https://service.ic-casals.tech`, reads the monitor's principal from `<url>/v1/service`, and
registers the conductor with the service at the end of the run. That principal then reads the whole orchestra as a
reader of the whole orchestra does, can see every canister's status, and may ask the conductor for top-ups within the
policy and limits below. To leave it out, set `"monitor": false` in `environments.<env>` before the first `up`; a
local network has none.

Balance checks and auto top-ups can run in casals-monitor, a hosted service, instead of the conductor's timers. The hosted service is `https://service.ic-casals.tech` (staging: `https://service.staging.ic-casals.tech`). A self-hosted monitor works the same way; its origin has to be in `connect-src` in `frontend/static/.ic-assets.json5`, or the two fields below are filled by hand.

In **Settings → Monitor**, choose **Off-chain monitor**, paste the service base URL, and click **Use this service**. The UI reads the principal from `GET /v1/service` and fills **Monitor service URL** (`<base>/v1/<this conductor>`) and **Monitor principal**. **Save** stores `monitor_enabled`, `monitor_principal`, and `monitor_service_url`, grants the monitor `status_visibility` on canisters the conductor still controls, and `POST`s `/v1/instances`. The status card shows `active`, `consent revoked`, or `unreachable`. **Register / check status** repeats that registration.

The monitor is an allowed viewer, never a controller. It can read `canister_status`, ask the conductor to top up (the conductor deposits what its own policy says: nothing when the canister is above the floor, and never below the reserve), and have it convert treasury ICP. It cannot install, stop, delete, or reconfigure.

**Top-up limit.** A canister gets at most `canister_topups_per_day` top-ups a day (default 8, [SHEET.md](SHEET.md#limits)) from anyone but a controller of the conductor, the monitor included. A top-up counts by its size in the canister's own top-up amount, rounded up (1 TC where the policy has none), so a manual top-up of a large amount uses the day's top-ups as the monitor's refills would. Whoever may both change a canister's policy (`canister.config`, or `stand.edit` for its stand) and top it up (`cycles.top_up`) also sets the size each counted top-up has: give the two together only to someone trusted with that canister's cycles (the reserve still holds). One past the limit is refused before any cycles move, with the limit named and how much is left today, and the first refusal of the day is an event, `topup_limit_reached`, on the Activity page; the Cycles page marks the canister *top-up limit reached*. The monitor records each refusal as a failed refill, and its *Canister low* mail quotes it once the canister is critical. To keep such a canister running before midnight UTC, a controller tops it up (the limit never refuses a controller) or raises the limit with `stand_set {stand, limits: {canister_topups_per_day: N}}`; first find why it burns cycles that fast.

**Read key.** Setting a monitor makes the conductor draw a random read key (`raw_rand`) and keep it; the monitor fetches it with the monitor-only query `monitor_key_get` on each poll and requires it as `Authorization: Bearer <key>` on its per-instance routes (`/status`, `/cycles`, `/history`, …). The operator token still works there. Readers of the whole orchestra may ask for it too, with the same query: the Casals frontend does so on each use and never stores it, and it is in no `orchestra_get` view or export, so it is in no browser cache; scoped readers are refused. **Settings → Monitor → Rotate read key** (`monitor_key_rotate`, `orchestra.settings`) replaces it, and the monitor takes the new one on its next poll; switching the monitor off removes it. A conductor that predates read keys has none until you rotate the key once, or save the monitor setting again with a changed value; that is how an existing conductor gets its first key. Roll out in this order: this conductor and frontend, then the monitor with `TENANT_READ_ENFORCE=false`, then `TENANT_READ_ENFORCE=true`.

Every orchestra canister lets the conductor read its status, plus the monitor named at that time: `casals up` sets it on the conductor's own canisters before handing them over, the conductor on every canister it creates, before any baton or multisig hand-off, and on adopted canisters at the end of the build. A monitor set later is added where the conductor is still a controller (`orchestra_set` returns the rest as `unreachable`). For those, the monitor uses the balance the conductor read instead of its own `canister_status`.

Declare it on a fresh orchestra so the first canisters are created with the grant:

```json
"environments": {
  "production": {
    "monitor": {
      "principal": "<monitor principal>",
      "url": "https://service.ic-casals.tech"
    }
  }
}
```

`url` is the service base; the conductor appends `/v1/<its canister id>`. The block's URL and principal are used only while the conductor has none yet; a later deploy keeps whatever Settings holds. The block itself is not a one-off: while it stays in the sheet, every `set_sheet` (a `casals up` with a changed sheet) switches off-chain mode back on, which also sets `cycles_sampling` and `cycles_autopilot` to false. Registering with the service is still **Register / check status** (or `POST /v1/instances`). Switching back to **On-chain** and saving stops top-ups on the monitor's next pass; the instance is disabled after 24 hours, and the next **Sync monitor access** drops the viewer grant. Remove the sheet's `monitor` block as well, or the next changed-sheet `up` turns the monitor back on.

Each signed-in user can save a **Notification email** under Settings → Your settings. The monitor mails operational notices (treasury cannot fund a top-up, consent withdrawn, and later notices of the same kind). `scripts/examples/wire_monitor.py` does the same wiring from a JSON config.

**Who sets the monitor.** Holders of `orchestra.settings` on the whole orchestra choose the monitor (its principal
and URL), the reserve and the orchestra's policy: they are trusted with what the treasury funds and with where the read
key goes. When you remove such a holder, check **Settings → Monitor** first: the monitor URL and principal
they left stay, and a rotated read key goes to that URL on the next use. Set the monitor you mean, then rotate the key.

**Who names the code.** Holders of `wasm.authorize` on the whole orchestra write the catalog's rows, any key and over
an existing one, so they decide which code the names `orchestration-baton@…`, `orchestration-multisig@…` and
`casals-maintenance@…` stand for. The conductor's rules for Batons, multisigs and the maintenance page go by those
names, and so trust whoever holds `wasm.authorize` there.

## Canister logs

A canister's log holds whatever its code prints, so Casals never makes it public. To read one, open the canister on the
Orchestra page: *Canister logs* shows the newest lines (at most 1 MB) to every reader of the whole orchestra, with any
principal or email address the code printed. Of a line over 10 KB it shows the start and the end. The conductor reads the
log for the page (`canister_logs`) and pays for the call: about 0.00005 TC, and up to 0.01 TC where `log_memory_limit`
lets a canister keep 2 MB.

The conductor may read the log of a canister it controls or is a log viewer of. It is a viewer of every canister it
creates, also once a Baton controls that canister, and `casals up` makes it one of its own three when it builds the
orchestra. On an orchestra built before this, the page says that Casals may not read the log of a canister that the
conductor does not control: its own, and those of Batons. A controller of that canister allows it once:

```bash
icp canister settings update <canister id> --add-log-viewer <casals-backend id> -n ic --identity <controller>
```

Where only Batons and the multisig control it, nobody can run that command: a multisig proposal
(`SetCanisterControllers`) adds a person as a controller, they run it, and a second proposal takes them off again.

Besides, one principal can fetch the logs itself (`icp canister logs`): the environment's `log_viewer`, which every
canister the conductor creates gets too. It is how the monitor reads them (below).

Declare it on a fresh orchestra:

```json
"environments": {
  "production": { "log_viewer": "<viewer principal>" }
}
```

On a built orchestra, a controller of the conductor sets or changes it with `orchestra_set`. Holding
`orchestra.settings` is not enough: the log viewer reads what every canister prints, so choosing it stays with
the controllers. On a governed orchestra that is the platform committee, as a `CallCanister` of the conductor's
`orchestra_set` with `arg_json` `{"log_viewer": "<viewer principal>"}`. Where you are a controller yourself:

```bash
icp canister call <casals-backend id> orchestra_set '("{\"log_viewer\": \"<viewer principal>\"}")' \
  -n ic --identity <controller>
```

Saving it, even unchanged, applies it again to every canister the conductor created and still controls; the
reply names the canisters it cannot change as `unreachable`, and their own controllers change them directly:

```bash
icp canister settings update <canister id> --set-log-viewer <casals-backend id> \
  --set-log-viewer <viewer principal> -n ic --identity <controller>   # without a viewer, only the first
```

**The Health page reads them through the monitor.** Casals opens on its Health page: which canisters are down, crashed,
logged an error, run a program Casals does not know or need cycles. The monitor emails the same alarms. It sees crashes
and error lines only in logs it may read, so set `log_viewer` to the monitor's principal (**Settings →
Monitor**). Those lines are then shown to every reader of the whole orchestra, without principals of people and
email addresses, and kept for 7 days by the monitor; the emails never quote them. For the conductor's own three
canisters run the last `settings update` command above. A canister's own errors count when its code logs a line that starts
with `[ERROR]` or `[CRITICAL]`; crashes are logged by the IC itself.

Adopted canisters, the conductor's own three among them, keep the log setting their owner chose: the conductor sets
log visibility only on canisters it created, and `casals up` only adds the conductor as a viewer to its own three.

`"log_viewer": ""` leaves the logs to the controllers and the conductor. Casals before this setting made the logs of the
canisters it created public; saving the setting once after upgrading the conductor makes them private.

## Testing

```sh
python tests/e2e/run_e2e.py                       # the corpus: 7 orchestras, 8 scenarios
KEEP=1 python tests/e2e/run_e2e.py minimal        # one orchestra, left running to browse
SCENARIOS=fresh,idempotent python tests/e2e/run_e2e.py path/to/casals.json
make unit                                         # unit tests, no replica
```

The harness starts the replica if needed, funds `local-dev`, gives every
orchestra its own conductor, grades each scenario with the oracle and prints
one line per orchestra with its frontend URL. `CASALS_HOME=/tmp/x` reuses an
orchestra between runs.

## When something is off

- `plan` not empty after `up` and a second `up` "changed nothing": read the
  items — a `config_call` whose `converged_when` never matches the canister's
  reply is the usual cause; `casals show` prints the reply.
- `busy: an apply is in progress`: a stand build (`create_stand`) or another
  operator's apply is running; `up` waits and re-plans by itself.
- A runtime stand stays unbuilt: `casals tree` shows its `build_error`; fix
  the cause (usually a missing/unauthorized wasm or an empty store namespace)
  and call `create_stand` for it again.
- A runtime stand is slow to build, or looks stuck: its `progress` in `orchestra_get`
  names the step, the canister and `at`, the time it last moved. `provision` is canisters
  installed out of all members; `content` is files in place on the frontend out of files
  wanted; `hand_off` is the canisters handed off so far out of those still to hand off in
  this build. A frontend with a hundred files takes many rounds; an `at` that has not
  advanced for several minutes is a stall (a trapped round is failed after 15 minutes,
  with a `stand_build_failed` event). `progress` is empty for a built stand, a failed one
  and right after an upgrade (it is kept in the heap), so tell a built stand by its
  `built_at`, not by an empty `progress`. `casals up` provisions directly, not through
  these rounds, so its provision phase reports no progress.
- Frontend serves 404 for a file the sheet declares: `casals upgrade
  --content <namespace>` syncs the store's bundle to every frontend that uses
  it.
- Replica calls "timed out": the local replica is slow under load; every
  `read_state` retries, and `up` can simply be re-run.
- Lost bindings file: every command accepts `--conductor <backend id>`;
  `casals export --conductor <id> --json` prints the bindings the conductor
  holds, which is the content of the file.
