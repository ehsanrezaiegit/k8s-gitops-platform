.PHONY: test rules drill drill-local drill-cached
test:
	python3 -B -m unittest discover -s tests -v
	bash -n labs/checkout/run.sh

rules:
	docker run --rm --entrypoint /bin/promtool -v "$(CURDIR)/labs/checkout:/work:ro" -w /work prom/prometheus:v3.5.1@sha256:38c3b05c3bc744ff1b0b7b4eb82196026442845e62a1e2073795565da506d7a2 test rules rules.test.yml

drill: test rules
	bash labs/checkout/run.sh

drill-local: test rules
	python3 -B -u -m labs.checkout.local

drill-cached: test rules
	python3 -B -u -m labs.checkout.local --cached
