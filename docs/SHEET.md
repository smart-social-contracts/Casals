# Sheet reference (`casals.json`, version 2)

A sheet describes an orchestra: its environments, the conductor, the optional
governance multisig, the wasm and bundle registry, and the sections, stands and
canisters to build. `casals up` validates it and builds what it declares on day
one; after that the orchestra is operated, not reconciled (see
[OPERATIONS.md](OPERATIONS.md)).

The rules below are what `validate` in [`src/sheetv2.py`](../src/sheetv2.py)
enforces; when this page and the code disagree, the code wins. Keys that start
with `$comment` are prose: validation skips them and the conductor drops them
before it stores the sheet.

Example sheets: [`casals_cli/examples/`](../casals_cli/examples) and the e2e
corpus under [`tests/e2e/orchestras/`](../tests/e2e/orchestras).

## Top level

| Key | Required | Meaning |
|---|---|---|
| `version` | yes | `2` |
| `name` | no | The orchestra name (default: the file name). Bindings are saved as `<name>.<env>.json` in `$CASALS_HOME` (default `~/.casals`). |
| `description` | no | Shown in the UI when Settings has none. |
| `environments` | yes | Non-empty object, one block per environment (below). |
| `conductor` | yes | The conductor's three canisters and orchestra-wide commanders. |
| `governance` | no | `{"multisig": <canister block>}`; no other keys. |
| `registry` | yes | Where every wasm and frontend bundle comes from. |
| `sections` | yes | List of sections (may be empty). |
| `domains` | no | Custom domains for frontends. |
| `cycles` | yes | Orchestra-wide cycle policy (may be `{}`). |
| `snapshots` | no | `{"keep": N}`: snapshots each canister keeps, newest first, 1 to 9 (default 2). See [RELEASES.md](RELEASES.md#snapshots). |
| `limits` | no | What one stand may create without a controller of the conductor; see [`limits`](#limits). |

## `environments.<env>`

`casals -e <env>` picks the block. Every key not listed here is a free value a
placeholder can read (`$env.website_host`, `$env.flags.x`).

| Key | Meaning |
|---|---|
| `network` | Required. `"local"` for a local replica, `"ic"` for mainnet. |
| `public_read` | `true` or `false`. It has no effect in this release: reading the orchestra needs a commander's grant or a controller of the conductor (and the enabled monitor reads it). |
| `controller_grants` | `true` lets this environment's Batons accept controller-grant proposals (a commander holding `propose:controller_grant`, two approvals; see the Baton README). Default `false`; validation refuses `true` on `production`, which guards against mistakes: a raw `set_config` or the top commander can still turn it on. |
| `principals` | Alias → principal text, `"$deployer"`, `"sha256:<hex>"` (an access-code slot, see below), or `"$new_access_code"`: `casals up` mints a code, stores only its checksum, and prints the code once, just before it sends the sheet; later runs reuse the checksum the bindings file keeps, and name that file (delete the alias under `access_codes` there for a new code). Referenced as `$principal:<alias>`. |
| `monitor` | `{"principal": …, "url": …}`: the off-chain cycle monitor. `url` is the service base, without `/v1/…`; the conductor stores `<url>/v1/<its id>`. On `ic` the default is the hosted service, `https://service.ic-casals.tech`; `false` runs without a monitor. |
| `log_viewer` | The one principal besides a canister's controllers that may read its logs, on every canister the conductor creates. Default none: controllers only. Logs are never public; see [OPERATIONS.md](OPERATIONS.md#canister-logs). |
| `cycles` | `{"budget_tc": …}`: what `casals up` refills the conductor treasury to (see `cycles` below). |
| `bindings` | Canister name → id, for `adopted` canisters only, each written as its id (no `$orchestra:` or other reference). `casals up` lists each adopted canister it will add the conductor to as a controller, with its controllers now, and asks first (`--adopt` answers yes; `--yes` does not). It refuses a canister of another orchestra bound on this machine. |
| `dns` | `{"provider": "none" \| "manual" \| "cloudflare", "zone", "token_env", "ttl"}`. `token_env` applies to `cloudflare` only. Read by product CLIs; `casals up` reports domains as unverifiable. |

On any network other than `local`, a `sha256:` slot whose checksum belongs to a
code that has been public is refused (`PUBLISHED_ACCESS_CODE_CHECKSUMS` in
`casals_cli/access_code.py`, the example code of this repository among them).
Mint a new one with `casals code new`.

## `conductor`

| Key | Meaning |
|---|---|
| `backend` | Canister block for `casals-backend`. Its controllers must include `$multisig`, `$deployer` or a `$principal:` alias; with `$multisig` alone, `conductor.commanders` must not be empty. |
| `frontend` | Canister block for `casals-frontend` (the Casals UI). |
| `store` | Canister block for `casals-store`, the wasm and bundle store. `kind` must be `frontend` (a certified-assets canister). |
| `commanders` | Orchestra-wide commanders (format below). |
| `settings` | Stored with the sheet, not applied: change conductor settings in Settings or with `set_settings`. |

These blocks take no `name`; the names are fixed. `conductor.file_registry*`
and `conductor.wasms` are refused (both were renamed or retired).

## `governance.multisig`

A canister block named `multisig`, plus `signers` (a list of principals or
placeholders) and `threshold` (how many must sign). `casals up` keeps the live
signers and threshold equal to these; removing a signer is a destructive item.

## Canister block

Used by the conductor blocks, the multisig, every stand member and every
stand-template member.

| Key | Meaning |
|---|---|
| `name` | Required in sections and templates; unique across the whole sheet. |
| `kind` | `backend` or `frontend`. |
| `mode` | `managed` (default: Casals installs and upgrades it) or `adopted` (an existing canister, id under `environments.<env>.bindings`; Casals never installs code on it). |
| `wasm` | `family` or `family@version`, matching a `registry.wasms` row. |
| `controllers` | Non-empty list. |
| `install_arg` | Init argument. |
| `upgrade` | `upgrade` (default) or `reinstall`; `reinstall` needs `allow_destructive: true` and has no effect in this release: `casals upgrade` always upgrades in place. |
| `retire` | `true` leaves the canister out of `casals up`; one that exists is not stopped or deleted. Needs `allow_destructive: true`. |
| `config` | List of `{"method", "args", "converged_when"?}` calls made after install. `converged_when` is `{"query", …}` with one of `equals_args: true`, `contains: {…}` or `equals: …`; it has no effect in this release: nothing queries it. |
| `health` | List of checks: `{"query", "expect"}` or `{"http": "/path", "status": 200}`. They have no effect in this release: nothing runs them. |
| `content` | Frontends only: the `registry.bundles` path this canister serves. |
| `files` | Frontends only: `"/key": "text"`, rendered with placeholders (e.g. `/canister_ids.js`). |
| `grants` | Frontends only: `[{"principal", "permission": "Commit" \| "Prepare" \| "ManagePermissions"}]`, granted after each install while Casals still controls the canister. |
| `commanders` | Commanders of this canister (format below). |
| `cycles` | This canister's cycles policy, `{"min_balance_tc", "top_up_tc"?, "create_tc"?}` (see [`cycles`](#cycles)). |
| `optional` | Template members only: built when `create_stand` asks for it. Required for numbered (`{n}`) members. |
| `public` | `true` lets any caller look up this canister's id with `resolve`. Without it, only the orchestra's canisters, its controllers and conductor commanders can. |

Rules that span keys:

- `content` and `files` need `$self` among the controllers, because Casals
  writes the assets. A member a Baton takes over (`hand_off: "sole"`) is
  exempt: Casals writes them before it leaves.
- A canister named `*-baton` must list `$multisig` and must not list `$self`
  as a controller, and its `install_arg.top_commander` must be `$self`.
- A canister's controllers cannot consist only of itself, and the backend's
  cannot be only `$self`.
- Every stand canister, quarters and other numbered members included, gets
  the orchestra's multisig as a controller when it is handed off, whether or
  not its block lists `$multisig`. A block without `controllers` keeps the
  conductor and gains the multisig.
- A raw principal anywhere outside `environments.<env>.principals` (or
  `bindings`) is refused: name it as an alias and use `$principal:<alias>`.
- A stand-template member's `config` calls go to the member itself or another
  canister of its stand (`$this`, `$stand.<role>`), and its `controllers` are
  those, `$self` or `$multisig`, unless whoever last wrote the template is a
  controller of the conductor or holds `*` on the whole orchestra (a sheet's
  template is the deployer's). A `*` holder's calls may go to another stand's
  own canister too, and it may name other controllers; only a controller of the
  conductor sends a config call anywhere else (see the next items). The
  conductor checks a template when it is saved, for the targets it already
  names, and when it hands each member off; a stand whose template breaks it
  stops with the reason in `build_error`. `canister_create` and `canister_set`
  hold their `config` and `controllers` to the same rule for any other caller,
  before anything is created.
- A canister counts as its stand's own only when the conductor created it or a
  controller of the conductor adopted it (the sheet's adopted canisters, or
  `canister_register` by a controller, which also vouches for a row registered
  before): one another grant holder registered is no target of config calls and
  no controller. No stand holds the management canister, the ICP or cycles
  ledger, the cycles minting canister, the conductor, its store, its page or the
  multisig; `canister_register` refuses them.
- No `config` call goes to a Baton, a multisig or an adopted canister (whose
  code the conductor does not know) unless whoever wrote it is a controller of
  the conductor: they act on their own proposals and approvals. Nor, for anyone
  but a controller of the conductor (a `*` holder included), to a canister that
  is no stand's own: the canisters no stand holds (above), a canister outside
  the orchestra, or a row nobody vouched for. A template last
  saved by a section editor who is not a controller therefore no longer
  configures its stands' Batons; a controller saves it again (`section_set`).
- Whether the writer of a template, or of a canister's `config`, is a controller
  of the conductor is recorded when they write it (`template_by_controller` in
  `orchestra_get`), and the rules above ask that, not whether they are one when
  a stand is built. So a template the deployer wrote through `casals up` keeps
  configuring its stands after the conductor is handed to its multisig. A
  controller who is removed leaves their templates working: to withdraw one, a
  controller saves it again (it becomes theirs) or a section editor changes it
  (it is then held to the rules as theirs), or the section is deleted.
  `casals upgrade --templates` lists the templates whose writer is no longer a
  controller. A row from before this record is asked as before: whether its
  writer is a controller now. Nobody sets the record: it is not an argument of
  any call, nor read from a sheet.

## `sections[]` and `stands[]`

A section: `name`, `description`, `commanders`, `subnet`, `subnet_type`,
`stands`, and optionally `arrangements.stand_template`.

A stand: `name`, `description`, `commanders`, `subnet`, `subnet_type`, `baton`,
`limits` (its own, see [`limits`](#limits)) and `canisters` (canister blocks).

New canisters are created on the stand's `subnet` (a principal), else the
stand's `subnet_type` (a CMC subnet type such as `fiduciary`), else the
section's subnet, else the section's type, else the conductor's own subnet.
A local replica has one subnet, so placement is ignored there.

A member's *role* is its name suffix: `motoko-baton` is the stand's `baton`,
`alpha-worker-2` is a numbered `worker`. For `backend` and `frontend` the
`kind` also counts.

### `baton` (stand policy)

The Baton canister itself is the stand's `*-baton` member; this block is its
policy. All four keys are required.

| Key | Meaning |
|---|---|
| `commanders` | Non-empty list of principals or `{"principal", "weight"}` (weight ≥ 1, default 1). |
| `threshold` | Approval weight needed; at most the commanders' total weight. |
| `manages` | List of member roles, or `"*"` for every member but the Baton. |
| `hand_off` | `false`, `true` (Casals stays a controller), or `"sole"` (the Baton, plus `$this` if listed, becomes the members' only controller; managed members then must not list `$self`). |

### `arrangements.stand_template`

What `create_stand` builds for a stand minted at runtime.

| Key | Meaning |
|---|---|
| `name_pattern` | Required. Stand names it accepts; `*` is the only wildcard. |
| `created_by` | Required. The principal that calls `create_stand`; Casals makes it a section commander with `stand.create`. |
| `canisters` | Required, non-empty. Names use `{stand}` (the stand name) and `{n}` (a number, for optional repeated members). |
| `baton`, `commanders`, `controllers`, `subnet`, `subnet_type` | As on a stand. |
| `limits` | The limits of every stand of this section, where a stand has none of its own. |

## Commanders

```json
{ "principal": "$principal:operator", "permissions": "*", "calls": [] }
```

- `principal`: a principal or placeholder. A `sha256:` alias is allowed here
  and nowhere else: it is an unclaimed slot until someone redeems the code
  (`casals code new` mints one).
- `permissions`: a string. `"*"` is full access; otherwise a comma-separated
  list of keys or group globs (`"canister.deploy, canister.topup"`,
  `"canister.*"`). An empty string is no access. Unknown keys are refused; the
  conductor's `list_permissions` query (or the Commanders page) lists them.
- `calls`: what a `canister.call` grant may call, as
  `[{"canister": "<id or $canister:name>", "method": "<name>"}]`. Methods that
  start with `__` are refused: shell and browse have their own permissions.

## `registry`

```json
"registry": {
  "wasms": [{ "family": "hello", "version": "1.0.0", "source": "local:build/hello.wasm.gz", "sha256": "…" }],
  "bundles": [{ "path": "frontend/site/main", "source": "local:dist" }]
}
```

`wasms` is required and non-empty; each row needs `family`, `version` and
`source`. `bundles` rows need `path` (the store namespace a frontend's
`content` names; not under `wasm/`) and `source`.

Sources:

| Form | Meaning |
|---|---|
| `local:<path>` | A file or directory, relative to the sheet's directory or the project. Anything resolving outside both is refused unless its directory is listed in `CASALS_LOCAL_ROOTS`. |
| `build:<canister>` | Built by the CLI from this checkout, only when the CLI runs from that checkout (not from a `pip install` in another folder). A conductor wasm with no row at all falls back to the checkout's build the same way, and off a local network the plan names it with its sha256. |
| `https://…` | Downloaded. |
| `release:<owner>/<repo>@<tag>:<asset>` | A GitHub release asset. |

A `.gz` source is inflated; downloads and inflated data are capped at 256 MiB.
`sha256` is the sha256 of the raw wasm, or the bundle hash
([BUNDLES.md](BUNDLES.md)). When present, a source that resolves to anything
else is an error. What else is required depends on the environment's
`network`, not its name; `casals up`, `casals upgrade` and `casals pins` apply
the same rule, before anything is installed. On any network but `local`:

- A remote row (`release:`, `https://`) needs a `sha256`. `@latest` and any
  `http://` source are refused, and so is a redirect from https to http.
- A `release:` row is checked against the release's checksum file signed by the
  release key. A differing line, a bad signature, or a check that could not be
  made is refused, and no flag lifts it. A release with no signed checksum file
  at all is refused unless the run names the row:
  `--allow-unsigned <family@version>` (repeatable; only for a row with a
  `sha256`). The plan then says "release not signed, pinned by sha256 only".
- A `local:` or `build:` row may omit `sha256`: the plan shows the sha256 of
  what it installs ("local build, not pinned"), and exactly those bytes are
  installed.

On a `local` network rows without a pin are reported, not refused.

## `domains[]`

`{"host": "…", "canister": "<frontend name>"}`. An empty host (e.g.
`"$env.demo_alias_host"` resolving to `""` in some environment) is skipped.
The conductor writes `/.well-known/ic-domains` on each frontend from this list.

## `cycles`

Amounts are in trillions of cycles. The top-level block is the orchestra's
default top-up policy; a canister block's own `cycles` (a stand template
member's too) is that canister's policy and wins over the default.

| Key | Meaning |
|---|---|
| `min_balance_tc` | Top a canister up when it drops below this. |
| `top_up_tc` | How much each top-up adds. Default: `min_balance_tc`. |
| `create_tc` | The cycles a new canister is created with. The IC keeps the creation fee out of it (0.5 TC on a 13-node subnet, more on larger ones; at least 0.6), and the rest is the canister's first balance. Default: 2 TC. Set it on `backend`/`frontend` or a canister's own block to create many small canisters (a realm's quarters) without parking 1.5 TC in each. |
| `backend`, `frontend` | Top-level only. `{"min_balance_tc", "top_up_tc"?}` for every canister of that `kind` without its own `cycles` block (stand templates included). Backends hold state and pay for upgrades, so give them more than frontends, e.g. `"backend": {"min_balance_tc": 1}`. |
| `conductor_min_balance_tc` | Top-level only. The treasury's reserve: top-ups and sends never take it below this. When the treasury is under it, `casals up` refills it from the deployer to `environments.<env>.cycles.budget_tc`. The conductor itself has no policy: it holds the treasury, so it is never topped up. |
| `reuse_pool` | `true` lets new canisters come from the conductor's pool before fresh ones are created. |

A stand template's Baton spends cycles on every release it runs (staging a
frontend bundle costs it about 0.35 TC), so give the `{stand}-baton` member
a minimum that covers a release with room to spare:

```json
{"name": "{stand}-baton", "wasm": "orchestration-baton@2.5.0", "controllers": ["$multisig"],
 "cycles": {"min_balance_tc": 5}}
```

## `limits`

What one stand may take from the treasury when anyone but a controller of the
conductor asks (its commanders, a stand's backend growing it, an installer, the
monitor):

| Key | Default | Meaning |
|---|---|---|
| `stand_canisters` | 128 | The most canisters one stand holds. |
| `stand_creations_per_day` | 10 | The most canisters created on one stand in a day (UTC); each takes a creation deposit. |
| `notification_addresses` | 100 | Top-level only: the most notification addresses (`me_set`, one per person) the orchestra keeps. |
| `canister_topups_per_day` | 8 | The most top-ups (`cycles_top_up`) each canister of the stand gets in a day (UTC). A top-up counts by its size in the canister's own top-up amount (its `top_up_tc`), rounded up: the monitor's refills count one each, a top-up of three times the amount counts three. On a canister whose policy has no top-up amount, each 1 TC counts one. |

The top-level block sets them for the orchestra, a stand template's for the
stands of its section, a stand's own for that stand; the nearest one that sets
a key wins, then the default. Whatever the limits, a creation never takes the
treasury under its reserve (`cycles.conductor_min_balance_tc`) unless a
controller asks for it. A refusal names the limit and what to do. After day
one, a controller changes them with `orchestra_set`, `section_set` or
`stand_set` `{limits}` (the Settings page for the orchestra's).

## Placeholders

| Token | Resolves to |
|---|---|
| `$self` | The conductor (`casals-backend`). |
| `$multisig` | The governance multisig. |
| `$deployer` | The identity running `casals up`. In `production` only when an alias in `environments.production.principals` is `"$deployer"`. |
| `$this` | The canister's own id; only inside a canister block. |
| `$principal:<alias>` | `environments.<env>.principals.<alias>`. |
| `$canister:<name>` | Another canister's id. |
| `$stand.<role>` | The id of this stand's member playing `<role>` (`$stand.backend`, `$stand.baton`). |
| `$env.<key>` | A value from the environment block; dotted paths read nested objects. |
| `$orchestra:<sheet>/<canister>` | Under `environments.<env>` only, and not in its `bindings`: a canister of another orchestra in the same environment, read by the CLI from that orchestra's bindings. |

A placeholder that names nothing (an unknown alias, canister, role or
environment key) is a validation error.
