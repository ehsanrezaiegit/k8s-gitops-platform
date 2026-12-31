.PHONY: test rules drill
test:
	python3 -B -m unittest discover -s tests -v
	bash -n labs/checkout/run.sh

rules:
	docker run --rm --entrypoint /bin/promtool -v "$(CURDIR)/labs/checkout:/work:ro" -w /work prom/prometheus:v3.5.1 test rules rules.test.yml

drill: test rules
	bash labs/checkout/run.sh
