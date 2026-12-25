.PHONY: build build-baton build-multisig test test-unit test-integration clean

CASALS_ROOT := $(abspath ../..)
BATON_DIR := $(abspath baton)
MULTISIG_DIR := $(abspath multisig)
PYTEST_FLAGS ?= -v
# The root pyproject.toml's coverage addopts need pytest-cov, which these jobs do not install.
PYTEST := python3 -m pytest -o addopts=""

build: build-baton build-multisig

build-baton:
	cd $(BATON_DIR) && \
		CANISTER_CANDID_PATH=./baton.did \
		python3 -m basilisk baton src/main.py && \
		python3 $(CASALS_ROOT)/scripts/fix_asset_permission_did.py baton.did

build-multisig:
	cd $(MULTISIG_DIR) && icp build multisig 2>/dev/null || true

test: test-unit

# Run each package from its own directory (avoids pytest module-name clashes:
# both baton/ and multisig/ ship a tests/test_unit.py).
# Every unit and integration test file, by pattern, so that none is left out of `make` and CI: test_unit.py and
# test_<name>_unit.py, test_integration.py and test_<name>_integration.py. The integration tests need a local
# replica; the committee's test_pocketic.py needs moc and a PocketIC server (it skips without them).
test-unit:
	cd $(BATON_DIR) && $(PYTEST) tests/test_*unit.py $(PYTEST_FLAGS)
	cd $(MULTISIG_DIR) && $(PYTEST) tests/test_*unit.py $(PYTEST_FLAGS)

test-integration:
	cd $(BATON_DIR) && $(PYTEST) tests/test_*integration.py $(PYTEST_FLAGS)
	cd $(MULTISIG_DIR) && $(PYTEST) tests/test_*integration.py $(PYTEST_FLAGS)

clean:
	rm -rf $(BATON_DIR)/.basilisk $(BATON_DIR)/.icp $(MULTISIG_DIR)/.icp
