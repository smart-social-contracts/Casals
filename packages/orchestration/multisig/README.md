# Multisig

Minimal n-of-m multisig canister (version 1.9.0, `CODE_VERSION` in `src/main.mo`; a build is
`seed/templates/orchestration-multisig@<CODE_VERSION>.wasm.gz`, made by `scripts/build_orchestration.py`). An IC controller of every
Baton in the orchestra; Casals is the Batons' top commander.

The canister takes no install argument. A controller calls
`configure(signers, threshold, expiry_secs)` once; during `casals up` the
conductor does this from the sheet's `governance.multisig` block, while it is
still a controller. A second call returns `already configured`.

## Design choices

- **Auto-execute on threshold** — when the nth approval arrives (including the proposer's implicit approval in `propose`), the action runs immediately. No separate `execute` call.
- **Single threshold** — per-action-type thresholds deferred.
- **Default proposal expiry** — the `expiry_secs` passed to `configure` (604800, 7 days, until then); `default_proposal_expiry_secs()` reads it.
- **Execute failure ≠ reject** — failed actions land as `#failed` (audit `execute_failed`); signer `reject` stays `#rejected`.
- **Destroy ops (v1.4)** — `DestroyCanisters` accepts many canister IDs plus the Casals treasury principal in one proposal. Approval executes, as the multisig (the sole platform controller): reinstall a tiny sweeper → `deposit_cycles` to `casals_backend` **before** `stop_canister` + `delete_canister` on `aaaaa-aa`. If the drain fails, the canister is not deleted; it already runs the sweeper by then (its code and data are gone, its cycles stay), so the proposal can be filed again. IC `delete_canister` does not credit the caller; leftover cycles are burned if they are not drained first. There is no raw stop+delete path. Casals is never added as a controller.
- **CallCanister (v1.5)** — a generic text→text IC call; replies land in `proposal.result` (4 KiB max). A call that ran is `#executed` also when its reply is not text (the result says so). `ApplySheet` no longer runs (the conductor has no `apply`): a new one is refused, a stored one still loads and ends `#failed` with nothing called.
- **UpgradeCanister (v1.6)** — `{ canister_id, store, key, sha256, arg, wasm_memory_keep }`: stream the module from the `casals-store` store into the target's IC chunk store and `install_chunked_code` (upgrade mode) pinned to `sha256`. Only for canisters the multisig controls; refuses `canister_id == self`. Result text records the key, hash and chunk count.
- **Hardening (v1.7)**:
  - `configure` is controller-only. Signers must be distinct and not anonymous.
  - A proposal whose threshold is met is stored as `executing` before the action's first call, so a second approval arriving meanwhile gets `proposal not pending` and nothing runs twice.
  - Only approvals from current signers count. Removing a signer drops their approvals on pending proposals.
  - `UpdateBatonSettings` reads the Baton's controllers, adds and removes, and refuses to leave it without one.
  - Baton and Casals replies count as success only when their top-level JSON `ok` is `true`.
  - The sweeper's `sweep` is controller-only.
- **Who can read (v1.7)** — `get_proposal`, `list_proposals` and `list_events` answer signers and controllers only, unless `public_read` is on. `list_signers`, `cycles_balance`, `version`, `default_proposal_expiry_secs` and `get_public_read` stay public: the conductor plans against the signer set after it handed the multisig its own controllers. `set_public_read("true" | "false")` is controller-only. Text in and out, so the committee can call it on itself with a `CallCanister` proposal. `casals up` sets it from the sheet's `environments.<env>.public_read`.
- **Paged reads (v1.8)** — proposals live in a stable map and the audit log in a growable list, so a lookup or a new entry no longer copies every proposal. `list_proposals` returns the newest 100 (newest first) and `list_events` the newest 100 (oldest first). `list_proposals_page(before, count)` and `list_events_page(before, count)` go further back, newest first, at most 200 per page; `next` is the `before` of the page after, null at the oldest. The upgrade from 1.7 moves the stored proposals and events over once, in `postupgrade`.

- **Hardening (after 1.8)**:
  - Ingress calls are inspected: `propose`, `approve` and `reject` are taken from signers only, `configure` and `set_public_read` from controllers only, a read called as an update from those who may read; every argument but a `propose`'s is at most 64 KB. The methods keep their own checks.
  - `propose` refuses: a `SetCanisterControllers` with no controller or with the anonymous principal (to make a canister immutable on purpose, give it a blackhole canister as its only controller); an `UpdateBatonSettings` that adds the anonymous principal; an `AddCommander` with no capability or one that is not a Baton capability name (a-z, 0-9, `_ : . -`, at most 64); an `ApplySheet`; a 21st open proposal of the same signer. A proposal stored before these checks is held to them when it runs.
  - Text the committee sends as JSON (capabilities, a stand's name) is escaped, so the call carries what the signers approved.
  - `DestroyStand` calls the conductor's `stand_destroy`.
  - Removing a signer drops their approvals from pending proposals, so a signer removed and added again approves anew.
  - An action that traps while it runs ends `#failed` with a note that what it did before is not undone; an upgrade ends any proposal still marked `#executing` the same way.
  - `list_proposals` and `list_proposals_page` stop a page at about 1.5 MB of proposals (at least one), so large `UpgradeBaton` modules do not make the listing fail; `next` goes on from there.
  - `propose` refuses a proposal of more than about 1.9 MB, so that one proposal with its result and approvals fits a reply; a larger module goes through `UpgradeCanister`, which streams it from the store by its key. A larger proposal stored before (a canister signer could file one) is still listed, but without its module, arguments and texts, and its `result` in the listing says so; `get_proposal` returns it as stored, and it is approved or rejected by its id as any other.

## Build

```bash
mops install   # once
icp build sweeper
python3 scripts/embed_sweeper_wasm.py
icp build multisig
```

## Open questions

1. Confirm default proposal expiry window per deployment.
2. Per-action-type thresholds — deferred; current data model uses one threshold.
