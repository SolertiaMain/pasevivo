.PHONY: install install-infra local synth deploy diff test
install:
	python3 -m venv .venv && .venv/bin/python -m pip install -r requirements-dev.txt
install-infra:
	python3 -m venv .venv && .venv/bin/python -m pip install -r infra/requirements.txt
local:
	. .venv/bin/activate && uvicorn app.local:app --reload --port 8100
synth:
	. .venv/bin/activate && cdk synth
diff:
	. .venv/bin/activate && cdk diff
deploy:
	. .venv/bin/activate && cdk deploy KafenikaRewardsStack
test:
	. .venv/bin/activate && python -m pytest -q
