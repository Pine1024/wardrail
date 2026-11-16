.PHONY: test sim gate clean

test:
	python3 -m pytest gateway/tests orchestrator/tests sandbox/tests -q

sim:
	python3 sim/verify_e2e.py
	python3 sim/verify_v2.py

gate: test sim

clean:
	rm -rf .pytest_cache **/__pycache__ */**/__pycache__ *.jsonl
