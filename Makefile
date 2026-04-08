.PHONY: demo monitor run

demo:
	python3 scripts/demo_run.py

monitor:
	python3 scripts/email_monitor.py

run:
	python3 scripts/pipeline_coordinator.py --candidate-batch $(BATCH)

