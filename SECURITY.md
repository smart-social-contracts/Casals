# Security Policy

## Reporting a vulnerability

**Do not open a public GitHub issue for a security vulnerability.** How to
report one privately is the same for every repository: see
[Security](https://github.com/smart-social-contracts#security) on the
organization page.

For Casals, also say which component (conductor, multisig, Baton, UI, `casals`
CLI) and its version: the release tag, or `version` from the conductor's
`get_status`.

Reproduce on a local replica (`casals init hello-world`, then
`casals up hello-world --yes --local`), not on the live demo at
[ic-casals.tech](https://ic-casals.tech): its canisters hold real cycles.

## Supported versions

Only the latest release gets security fixes.

## Verifying a release

Every GitHub release ships `checksums.txt` and its detached signature
`checksums.txt.asc`. How to verify them:
[Security](https://github.com/smart-social-contracts#security) on the
organization page. `ic-casals` on PyPI is published by the release
workflow through PyPI Trusted Publishing, not with a stored token.

## Security model

Casals is a conductor canister that creates, installs, upgrades, funds and
destroys the canisters an orchestra sheet declares. Around it are a governance
multisig, one Baton per governed stand, a web UI and the `casals` CLI.

Who can do what:

- **IC controllers** of a canister can replace its code. The sheet decides who
  they are (`controllers`). Every stand canister also keeps the orchestra's
  multisig as a controller once Casals hands it off, whether or not its block
  lists it: with `hand_off: "sole"` a member ends with its Baton and the
  multisig, so the multisig can replace a member's code without the Baton.
- **Commanders** are principals the conductor recognizes, each with a set of
  permissions (`canister.deploy`, `wasm.authorize`, …) on the orchestra, a
  section or a stand. A grant with no valid permission grants nothing.
- **A Baton** approves upgrades of the members it controls according to its
  approval policy.
- **The multisig** executes a proposal once its threshold of signers approve.
- **The log viewer** (`environments.<env>.log_viewer`) can read the logs of the canisters the conductor
  creates, and nothing else. Casals never makes canister logs public. Only a controller of the conductor names
  the log viewer, and adopted canisters keep their own setting.
- **Readers of the whole orchestra** (any grant on the orchestra itself, whatever it permits) read, through the
  conductor, the logs of the canisters it controls or is a log viewer of, adopted ones included, with whatever
  their code printed. The monitor does not: named the log viewer, it reads what a log viewer reads.
- **The cycle monitor.** On an `ic` network `casals up` uses the hosted monitor
  (`https://service.ic-casals.tech`) unless the environment says
  `"monitor": false` or names another one. It reads the monitor's principal
  from the service and registers the conductor there. That principal reads the
  whole orchestra as a reader of the whole orchestra does, can see every
  canister's status, and may ask the conductor to top a canister up within its
  policy and limits; it cannot install, stop, delete or reconfigure anything.
- **Everyone else** reads nothing: reading an orchestra needs a commander's
  grant or a controller of the conductor. `public_read` has no effect in this
  release. Update calls from the anonymous principal are refused at ingress;
  any other caller's update is refused by the method unless the caller holds
  the permission it needs, before the conductor spends cycles on its behalf.

Trust assumptions:

- The conductor's IC controllers are fully trusted: they can replace its code.
- A sheet may list `$deployer` as a controller. That identity can then change
  every canister directly, outside the multisig and the Batons. The public demo
  does this on purpose; an orchestra that relies on its governance should not.
- Access-code slots in a sheet are stored as checksums. Whoever holds the code
  can redeem the slot once, so a code must never appear in a public file.

Out of scope:

- The Internet Computer itself: subnet compromise, and node operators reading
  canister memory. Do not keep secrets in canister state.
- Internet Identity and other third-party canisters.
- `public_read`, which the public demo's sheet turns on: it has no effect in
  this release (reads need a grant or a controller of the conductor).

## Known limitations

- Casals is alpha software and has not had an independent security audit. See
  the [disclaimer](README.md#disclaimer).
- Reads are query calls answered by a single replica and are not certified.
- A Baton created through `create_stand` also gets the orchestra's
  `extra_controller_principals` as IC controllers, and an IC controller of a
  Baton can replace its code, bypassing its approval policy
  ([#44](https://github.com/smart-social-contracts/Casals/issues/44)).
