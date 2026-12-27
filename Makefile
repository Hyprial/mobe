.PHONY: debug-gui

MODE ?= normal
PORT ?= 4173

debug-gui:
	@bash scripts/build/docker/run-gui-debug.sh "$(MODE)" "$(PORT)"

.PHONY: accept-gui
accept-gui:
	@bash scripts/build/docker/run-gui-debug.sh "$(MODE)" "$(PORT)" acceptance

ifneq ($(filter test-isolated clean-isolated,$(MAKECMDGOALS)),)
override CMD := $(value CMD)
override REF := $(value REF)
override TIMEOUT := $(value TIMEOUT)
override PLAN := $(value PLAN)
override RUN := $(value RUN)
override ISOLATED_GUARD := $(value ISOLATED_GUARD)
override ISOLATED_INPUTS := $(value ISOLATED_INPUTS)
override ISOLATED_FINALIZE := $(value ISOLATED_FINALIZE)
override ISOLATED_PYTHON := $(value ISOLATED_PYTHON)
override ISOLATED_PORT := $(value ISOLATED_PORT)
override ISOLATED_CHILDREN := $(value ISOLATED_CHILDREN)
override MAKEOVERRIDES :=
export ISOLATED_PYTHON ISOLATED_PORT ISOLATED_CHILDREN
export CMD REF TIMEOUT PLAN RUN ISOLATED_GUARD ISOLATED_INPUTS ISOLATED_FINALIZE
endif

.PHONY: test-isolated clean-isolated
test-isolated clean-isolated:
	@case "$$ISOLATED_PYTHON" in /*) exec "$$ISOLATED_PYTHON" -I -S scripts/ci/run_isolated.py $@ ;; \
	  *) printf '%s\n' 'Set ISOLATED_PYTHON to the absolute offline uv interpreter path' >&2; exit 125 ;; esac
