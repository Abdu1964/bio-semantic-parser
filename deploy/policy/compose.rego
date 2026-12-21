package main

import rego.v1

# Every service must have a memory limit
deny contains msg if {
	some name, svc in input.services
	not svc.mem_limit
	msg := sprintf("service '%s' must set mem_limit", [name])
}

# Every service must restart on its own
deny contains msg if {
	some name, svc in input.services
	not svc.restart
	msg := sprintf("service '%s' must set a restart policy", [name])
}

# Every service must have a health check
deny contains msg if {
	some name, svc in input.services
	not svc.healthcheck
	msg := sprintf("service '%s' must define a healthcheck", [name])
}

# Images come from a registry with an explicit tag, never :latest
deny contains msg if {
	some name, svc in input.services
	endswith(svc.image, ":latest")
	msg := sprintf("service '%s' must not use the :latest tag", [name])
}

deny contains msg if {
	some name, svc in input.services
	svc.build
	msg := sprintf("service '%s' must use a pulled image, not build:", [name])
}

# Published ports only on localhost (nginx on the host is the public entry)
deny contains msg if {
	some name, svc in input.services
	some port in svc.ports
	not startswith(port, "127.0.0.1:")
	msg := sprintf("service '%s': port '%s' must be bound to 127.0.0.1", [name, port])
}

# Warn when the API has no start period (model loading takes minutes)
warn contains msg if {
	svc := input.services.api
	not svc.healthcheck.start_period
	msg := "service 'api' should set healthcheck.start_period"
}
