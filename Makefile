.PHONY: build build-backend build-templates build-orchestration cli test unit clean

# Build the Basilisk conductor backend. icp-cli's prebuilt recipe then installs
# the artifact from .basilisk/casals_backend/casals_backend.wasm (see icp.yaml).
# The WASM store (casals-store) is a stock certified-assets canister from
# seed/templates/, so there is nothing else to build for the core.
build: build-backend

# On the CPython template pinned in scripts/basilisk_template.py (fetched once into the cache), so that a
# commit gives the same wasm here as in a release; basilisk would otherwise take whatever template it finds.
# PYTHONHASHSEED=0: basilisk orders the method metadata it embeds by Python's hash seed.
build-backend:
	python3 scripts/gen_main.py
	@template="$$(python3 scripts/basilisk_template.py)" && [ -f "$$template" ] || { \
	  echo "no pinned CPython template: run python3 scripts/basilisk_template.py and see what it says" >&2; exit 1; }; \
	echo "BASILISK_TEMPLATE_WASM=$$template"; \
	BASILISK_TEMPLATE_WASM="$$template" PYTHONHASHSEED=0 CANISTER_CANDID_PATH=./casals_backend.did \
	  python3 -m basilisk casals_backend src/main.py
	python3 scripts/fix_asset_permission_did.py casals_backend.did
	python3 scripts/embed_candid_metadata.py .basilisk/casals_backend/casals_backend.wasm casals_backend.did

# Rebuild the committed catalog template WASMs (seed/templates/*.wasm.gz).
# Needs the Rust + Motoko toolchains (see scripts/build_templates.sh). Run this
# only when changing a template; the gzipped artifacts are committed.
build-templates:
	bash scripts/build_templates.sh

# Baton + Multisig WASMs for the demo Orchestration section.
build-orchestration:
	bash scripts/build_orchestration_templates.sh

# Deploying an orchestra (conductor included) is the CLI's job:
#   python3 -m casals_cli.main up <sheet> -e local --yes

# Thin CLI for querying and commanding a deployed Casals backend.
# Usage: make cli ARGS="up seed/sheets/demo.json -e local --yes"
cli:
	python3 scripts/casals.py $(ARGS)

test:
	pytest -q

unit:
	pytest -q $(PYTEST_ARGS) tests/unit

clean:
	rm -rf .basilisk dist frontend/.svelte-kit frontend/node_modules \
		templates/hello-world-rust/target templates/hello-world-motoko/.icp \
		templates/hello-world-motoko/.mops
