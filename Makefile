export BLOOD_TOOLCHAIN_AUTO := 0
export BLOOD_OFFLINE := 1
export PYTHONDONTWRITEBYTECODE := 1

BLOOD ?= /Users/lestercrafton/.blood/bin/blood
PYTHON ?= python3

.PHONY: all check lint test test-vm test-release build negative conformance mcp-test bench recount agensi clean

all: check lint test test-vm test-release build negative conformance mcp-test agensi recount

check:
	$(BLOOD) --json check

lint:
	$(BLOOD) lint

test:
	$(BLOOD) test

test-vm:
	$(BLOOD) test --seeds 256 --engine vm

test-release:
	$(BLOOD) test --seeds 256 --release

build:
	$(BLOOD) build cli.main --release --opt 3 -o cli/blood-meter

negative:
	$(PYTHON) -B -I bench/verify_negative.py

conformance: build
	$(PYTHON) -B -I bench/schema_conformance.py

mcp-test: build
	$(PYTHON) -B -I bench/test_mcp.py

agensi:
	$(PYTHON) -B -I agensi/blood-meter-check/scripts/meter_verify.py demo
	$(PYTHON) -B -I agensi/blood-meter-check/scripts/meter_verify.py example | $(PYTHON) -B -I agensi/blood-meter-check/scripts/meter_verify.py verify

bench: build
	$(PYTHON) -B -I bench/run_bench.py

recount:
	$(PYTHON) -B -I bench/recount.py

clean:
	rm -f cli/blood-meter core/blood-meter *.wasm *.profdata
	find . -name '__pycache__' -type d -exec rm -rf {} +
	find . -name '*.pyc' -delete
