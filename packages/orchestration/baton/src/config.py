"""Per-Baton configuration defaults (overridable by top commander)."""

BATON_VERSION = "2.4.1"

# Seconds to wait after verify before deleting snapshots (bake window).
DEFAULT_BAKE_WINDOW_SECONDS = 0

# Days without governance approval before multisig accelerant is allowed.
DEFAULT_ACCELERANT_DAYS = 7

# Conservative cycles buffer for pre-flight install_code cost estimate.
DEFAULT_INSTALL_CYCLES_BUFFER = 500_000_000_000  # 500B

# Snapshots each managed canister keeps after a successful upgrade or release
# (the newest ones, whatever took them). The IC holds 10 per canister and an
# upgrade takes its own before pruning, so at most 9.
DEFAULT_SNAPSHOTS_KEEP = 2
MAX_SNAPSHOTS_KEEP = 9

# The most characters a proposal's label (a release's, a snapshot restore's) and a registry path may have.
LABEL_MAX = 200
REGISTRY_PATH_MAX = 512

# The longest bake window a proposal or the config may set, how far ahead not_before may lie, and the longest delay a
# resume timer is armed with: each delay fits the timer's range.
MAX_BAKE_WINDOW_SECONDS = 30 * 86400
MAX_NOT_BEFORE_AHEAD_SECONDS = 365 * 86400
MAX_TIMER_DELAY_SECONDS = 365 * 86400

# Days a proposal may wait to be approved and started. An older PENDING or
# APPROVED action becomes EXPIRED instead of running; 0 turns expiry off.
DEFAULT_ACTION_EXPIRY_DAYS = 30

# The size of an entry of _actions (main.py). A filed action takes at most FILED_RECORD_MAX of it, a release counted
# with the progress its largest bundle will add, which leaves the rest for its log; a release step after which less
# than RECORD_HEADROOM is left fails, and its rollback writes into that room.
ACTION_RECORD_MAX = 500_000
FILED_RECORD_MAX = 300_000
RECORD_HEADROOM = 50_000
