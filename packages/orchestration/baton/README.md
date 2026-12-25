# Baton orchestrator

Application-agnostic managed-canister upgrade orchestrator (Basilisk / Python),
version 2.5.0 (`BATON_VERSION` in `src/config.py`; `get_config` reports it, and
the conductor files a Baton under `orchestration-baton@<that version>`). A build
is `seed/templates/orchestration-baton@<BATON_VERSION>.wasm.gz`, made by
`scripts/build_orchestration.py` on pinned tools; a change to the source takes a
new version, never an old name.

See [issue #9](https://github.com/smart-social-contracts/Casals/issues/9).

## Build

```bash
make -C .. build-baton
```

## Test

```bash
python3 -m pytest tests/test_unit.py -v
python3 -m pytest tests/test_integration.py -v   # requires icp-cli + local replica
```

The integration suite signs with icp's default identity. On a workstation whose
default is a hardware key, point it at a plaintext one:
`CASALS_TEST_IDENTITY=local-dev python3 -m pytest tests/test_integration.py`.

## Install argument

```candid
record { top_commander : principal; test_hooks : opt bool }
```

`top_commander` (normally the Casals conductor) configures the baton and files
proposals. `test_hooks = opt true` enables `set_test_trap`, the hook the
integration suite uses to trap mid-pipeline; it is fixed at install and off
everywhere else.

## Who can read

Unless `set_config({"public_read": true})` turns it on, `get_config`,
`list_commanders`, `list_managed_canisters`, `get_commander_policy`,
`get_action` and `list_actions` answer only the top commander, registered
commanders, the principals in `readers` and the baton's controllers; anyone
else gets `{"ok": false, "error": "unauthorized: …"}`. `set_config({"readers":
[…]})` replaces that list (at most 16). Casals sets `public_read` from the
sheet's `environments.<env>.public_read` and `readers` to the operator who ran
`casals up` plus the enabled monitor (`configure_baton`), so the oracle, the
console and the monitor can read a baton that hands nothing to them.
`read_cycle_balance` takes managed canisters only.

Since 2.1.0 `list_actions` returns summaries: each record without `payload`
and `release_state`, with only its last `phase_log` entry and a `phase_count`.
`get_action` returns the full record.

Since 2.2.0 no read decodes every record. `list_actions` returns the newest
100, newest first. `list_actions_page('{"before": seq, "count": n}')` goes
further back (at most 200 per page; `next` is the `before` of the following
page, null at the oldest). Each record carries its `seq` (1, 2, … in filing
order). The open action, `maintenance_status` and the resume after an upgrade
come from an index of non-terminal actions. The upgrade to 2.2.0 numbers and
indexes the existing records once, in `post_upgrade`.

Since 2.3.0 each record's summary is stored when the record is saved, and
listing reads those instead of decoding records (the upgrade to 2.3.0 fills
them in once). Summaries also drop `provision`. A summary over 64 KB is not
stored; listing then builds it from the full record.

## When a managed upgrade fails

Since 2.4.1 every stop, start and snapshot load of a managed upgrade is read
back: a call the IC refused is a failure, and one that failed without an answer
counts as done only when the canister's status shows it (stopped, running, or,
after a load, the module from before, and only when the upgrade changed the
module). No member is upgraded without a snapshot to go back to. A failed stop
or snapshot restarts the members it stopped (`FAILED_STOP`,
`FAILED_SNAPSHOT`); a failed upgrade loads the snapshots of the members
upgraded so far and of the one whose install failed, then restarts them
(`REVERTED_PARTIAL_FAILURE`); a failed
start, check or post-upgrade hook stops every member, loads its snapshot and
starts it (`REVERTED_PARTIAL_FAILURE`, `REVERTED_FAILED_VERIFY`). When a step of
that rollback does not take effect, the action ends in `NEEDS_ATTENTION`
instead, and its log lists each step that failed and, for each member,
whether it runs and on which module.

## Controller grants (not for production)

Since 2.4.0 `propose_controller_grant` files an action that makes a principal a
controller of managed canisters (or, with `revoke`, removes one). A controller
can delete a canister, so this is held back three ways:

- It is off: `set_config {"controller_grants": true}` (top commander) turns the
  proposal on, and it is meant for test and staging batons only. While it is off
  the proposal is refused, and so is the execution of one filed earlier. That
  includes revoking: a permanent grant can only be revoked with the flag back on.
- It has its own capability, `propose:controller_grant`, which no commander
  holds unless the top commander adds it to one.
- It has its own approval policy, `controller_grant_approval_policy` (default
  threshold 2; a proposal may only tighten it), and no accelerant: only the
  commanders can approve it.

`payload`: `{targets, principal, revoke?, expires_at?}`. With `expires_at` (ns)
the baton removes the principal again then (at most a year ahead). Grants are kept one row per
canister and principal (`list_controller_grants`); a repeated grant sets the new
expiry, and one without `expires_at` makes it permanent. `revoke` removes only a
principal a grant added, so the multisig, the conductor and the baton stay
controllers, and the top commander is refused outright. The baton cannot stop a
controller from removing the baton meanwhile: expiry guards against forgetting,
not against the grantee. No CLI or UI files these yet.

## Approvals

- The configured `upgrade_approval_policy` applies to every proposal. A
  proposal may carry its own `payload.approval_policy` only if it is at least as
  strict (no lower threshold, eligible approvers a subset, no required approver
  dropped); a laxer one is refused when filed.
- Weights are read when the quorum is checked: an approver who is no longer a
  commander holding `submit_approval:managed_upgrade`, or not in the policy's
  eligible list, counts 0.
- A proposal not approved and started within `action_expiry_days` (default 30;
  0 turns expiry off) becomes `EXPIRED` on the next approve, execute or
  proposal. Actions already past `PRE_FLIGHT` always run to the end.
- `action_id`s are never reused.

## Asset provisioning

`propose_asset_provision` pins a `manifest` (`{path: sha256}`) per target from
the store when it is filed (or takes the proposer's). Execution ships exactly
those files: a file changed or removed in the store since then fails the action
(`FAILED_PROVISION`), files added since are ignored, and each file goes to the
target's `store` with its pinned `sha256`, which the asset canister checks
against the bytes.

## Pipeline execution

Once quorum is met the baton drives itself: every phase arms a 0 s resume timer
(the bake window is the one longer wait). `execute_action` can still be called
to pump a phase by hand, but only one executor runs a phase of an action at a
time — a concurrent call (or a timer tick racing an operator) gets
`action <id> is already in progress` and nothing is done twice. Arming a resume
timer cancels the previous one, so a hand-pumped phase does not leave a second
timer ticking next to its own. (Before 1.5.1 two executors could run the
UPGRADE step at once; the second found the chunk store the first one had
already cleared and the action was reverted.)

## Health probe contract

Managed canisters should expose:

```candid
health_check : () -> (text) query;
```

Returning JSON `{"status":"ok"}` on success. This is a generic liveness check — not domain-specific validation.

## Open questions

1. `health_check` may not exist on all managed canisters yet.
2. Bake window, accelerant threshold and action expiry are per-Baton config (`set_config`).
3. Stop/snapshot phases run sequentially (see `SEQUENTIAL_INTRA_PHASE` in `pipeline.py`).
4. Capability enum: `propose:managed_upgrade`, `submit_approval:managed_upgrade`, `read_cycle_balance`, `manage_commanders`, `manage_managed_canisters`.
