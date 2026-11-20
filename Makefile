# Assistente del Condominio sul cluster Kind di ../control-plane/k8s (come ../sprar).
# Guida: docs/KUBERNETES.md
#
#   make up              immagini, Secret, manifest e include /condominio su ingress-root
#   make down            toglie l'app dal cluster (i dati in ../data-plane/condominio restano)
#   make redeploy-fast   riapplica i manifest e riavvia, senza ricostruire le immagini
#   make status | logs S=core | dashboard | bao ARGS="kv list condominio/"
#
# Configurazione: config.toml (l'unica fonte, come ../control-plane/k8s/config.toml). A ogni
# esecuzione scripts/kind_config.py la traduce in .config.mk; `make config` mostra i valori effettivi.
# Da riga di comando si cambia un valore per una volta, es. make up SHARED_REDIS=0 WITH_EMAIL=1,
# o si usa un altro file: make up CONFIG=altro.toml.

CONDOMINIO_MAKEFILE := $(abspath $(lastword $(MAKEFILE_LIST)))
CONDOMINIO_DIR := $(abspath $(dir $(CONDOMINIO_MAKEFILE)))
CONFIG ?= $(CONDOMINIO_DIR)/config.toml
CONFIG_PY := python3 $(CONDOMINIO_DIR)/scripts/kind_config.py -c $(CONFIG)
CONFIG_MK := $(CONDOMINIO_DIR)/.config.mk
_config_ok := $(shell $(CONFIG_PY) mk >$(CONFIG_MK).tmp && mv $(CONFIG_MK).tmp $(CONFIG_MK) && echo ok)
ifneq ($(_config_ok),ok)
$(error Impossibile leggere $(CONFIG): vedi il messaggio qui sopra)
endif
include $(CONFIG_MK)

# INGRESS_HOST dal control plane; il TLS_SECRET di config.env non sostituisce quello di config.toml
-include $(K8S_DIR)/config.env
INGRESS_HOST ?= echo.example.com
TLS_SECRET := $(CONDOMINIO_TLS_SECRET)

KIND_NODE := $(KIND_CLUSTER)-control-plane
REGISTRY_HOST := localhost:$(REGISTRY_PORT)
export DOCKER_BUILDKIT := 1

# Un'immagine per target del Dockerfile
SERVICES := core telegram whatsapp web
ifeq ($(WITH_EMAIL),1)
SERVICES += email
endif
DEPLOYMENTS := $(addprefix condominio-,$(SERVICES))

MANIFEST_DIR := $(CONDOMINIO_DIR)/manifests
EMAIL_MANIFEST_DIR := $(CONDOMINIO_DIR)/manifests/email
KUSTOMIZE := kubectl kustomize --load-restrictor LoadRestrictionsNone
KUBECTL := kubectl --context $(KUBE_CONTEXT) -n $(NAMESPACE)
KIND_REGISTRY_SCRIPT := $(CONDOMINIO_DIR)/scripts/kind-registry.sh
INCLUDE_SCRIPT := $(K8S_DIR)/scripts/httpproxy-include.sh
BAO_ROOT_TOKEN := $(DATA_DIR)/openbao/bootstrap/init/root.token

# Servizi propri del condominio (manifests/local/<nome>) solo dove non si usano quelli condivisi
LOCAL_INFRA := $(if $(filter 1,$(SHARED_OPENBAO)),,openbao) $(if $(filter 1,$(SHARED_POSTGRES)),,db) \
	$(if $(filter 1,$(SHARED_REDIS)),,redis) $(if $(filter 1,$(SHARED_NATS)),,nats)
SHARED_INFRA := $(filter-out $(LOCAL_INFRA),openbao db redis nats)
INFRA := $(addprefix condominio-,$(LOCAL_INFRA))
SERVICES_SCRIPT := $(CONDOMINIO_DIR)/scripts/kind-services.sh
# Per scripts/kind-services.sh
export K8S_DIR KUBE_CONTEXT NAMESPACE MANIFEST_DIR SERVICES_NS CP_DATA_PLANE_DIR \
	SHARED_OPENBAO SHARED_POSTGRES SHARED_REDIS SHARED_NATS BAO_URL BAO_ADMIN_POD OPENBAO_MODE \
	PG_HOST PG_PORT PG_DATABASE PG_USER PG_ADMIN_POD PG_ADMIN_USER PG_ADMIN_DB \
	REDIS_URL_BASE REDIS_PASSWORD_SECRET NATS_URL_BASE NATS_TOKEN_SECRET

.PHONY: up down build load push image registry data-plane documenti secrets shared apply tls rollout \
	redeploy redeploy-fast status logs dashboard bao bao-shell bao-ui services-info config

up: image apply rollout
	@echo
	@echo "condominio è pubblicato su $(CONTEXT_ROOT)/ di $(INGRESS_HOST)"
	@echo "  servizi: $(SERVICES)"
	@echo "  dal control plane ($(SERVICES_NS)): $(or $(strip $(SHARED_INFRA)),nessuno)   propri: $(or $(strip $(LOCAL_INFRA)),nessuno)"
	@echo "  dati: $(DATA_DIR)"
	@echo "  chat web: curl -H \"Host: $(INGRESS_HOST)\" http://127.0.0.1$(CONTEXT_ROOT)/"
	@if $(KUBECTL) get secret $(TLS_SECRET) >/dev/null 2>&1; then \
		echo "            https://$(INGRESS_HOST)$(CONTEXT_ROOT)/"; \
	else \
		echo "  TLS non ancora attivo: in $(K8S_DIR) eseguire make cert"; \
	fi
	@echo "  amministrazione: make dashboard  (http://127.0.0.1:$(DASHBOARD_PORT)/, solo in locale)"
	@echo "  configurazione: OpenBao $(if $(filter 1,$(SHARED_OPENBAO)),condiviso del control plane,del condominio), KV condominio/ vuoto al primo avvio -> docs/KUBERNETES.md"

down:
	@$(INCLUDE_SCRIPT) remove $(KUBE_CONTEXT) $(NAMESPACE) $(INGRESS_ROOT) condominio $(NAMESPACE) $(CONTEXT_ROOT) || true
	$(KUSTOMIZE) $(EMAIL_MANIFEST_DIR) | kubectl delete -f - --context $(KUBE_CONTEXT) --ignore-not-found
	$(KUSTOMIZE) $(MANIFEST_DIR) | kubectl delete -f - --context $(KUBE_CONTEXT) --ignore-not-found
	@echo "condominio tolto dal cluster $(KIND_CLUSTER). Restano i dati in $(DATA_DIR), quelli nei servizi"
	@echo "condivisi di $(SERVICES_NS) e i Secret condominio-db / condominio-endpoints / condominio-email-config"

# --- Immagini ------------------------------------------------------------------

build:
	@for s in $(SERVICES); do \
		echo "== condominio-$$s:$(TAG)"; \
		docker build --target $$s -t condominio-$$s:$(TAG) $(CONDOMINIO_DIR) || exit 1; \
	done

load: build
	@for s in $(SERVICES); do kind load docker-image condominio-$$s:$(TAG) --name $(KIND_CLUSTER) || exit 1; done

registry:
	@$(KIND_REGISTRY_SCRIPT) ensure

push: build registry
	@for s in $(SERVICES); do $(KIND_REGISTRY_SCRIPT) push condominio-$$s:$(TAG) || exit 1; done

image:
ifeq ($(USE_REGISTRY),1)
	$(MAKE) push
else
	$(MAKE) load
endif

# --- Dati e Secret ---------------------------------------------------------------

# Cartelle su ../data-plane/condominio (montato sul nodo Kind come /data-plane/condominio).
# Quelle scritte dai container del condominio appartengono all'utente "node" (1000),
# openbao/data all'utente "openbao" dell'immagine (100:1000).
data-plane:
	@mkdir -p $(DATA_DIR)
	@touch $(DATA_DIR)/.kind-mount
	@docker exec $(KIND_NODE) test -f $(NODE_DATA_DIR)/.kind-mount >/dev/null 2>&1 || { \
		echo "Il nodo Kind $(KIND_NODE) non monta $(DATA_DIR) in $(NODE_DATA_DIR)."; \
		echo "Ricreare il cluster perché valgano gli extraMounts:"; \
		echo "  cd $(K8S_DIR) && make down && make up"; \
		exit 1; \
	}
	@docker exec $(KIND_NODE) sh -c 'set -e; cd $(NODE_DATA_DIR); \
		mkdir -p openbao/data openbao/bootstrap db redis nats pi-agent documenti-scaricati whatsapp-auth webchat documenti; \
		chown 1000:1000 pi-agent documenti-scaricati whatsapp-auth webchat; \
		chown $(shell id -u):$(shell id -g) documenti; \
		chown 100:1000 openbao/data'

# documenti/ del repository (regolamento, tabelle...) -> letta dal core in sola lettura.
# La cartella è dell'utente che lancia make (vedi data-plane); proprietario e gruppo non si copiano.
documenti: data-plane
	rsync -rlt --chmod=Da+rx,Fa+r --delete $(CONDOMINIO_DIR)/documenti/ $(DATA_DIR)/documenti/

# Password del database (utente condominio, proprio o condiviso) generata una volta sola;
# condominio-endpoints con indirizzi e credenziali dei servizi; email.toml solo con WITH_EMAIL=1
secrets:
	@$(KUBECTL) get secret condominio-db >/dev/null 2>&1 || { \
		$(KUBECTL) create secret generic condominio-db --from-literal=password="$$(openssl rand -hex 24)" && \
		echo "Creato il Secret condominio-db"; \
	}
	@$(SERVICES_SCRIPT) endpoints
ifeq ($(WITH_EMAIL),1)
	@test -f $(EMAIL_CONFIG) || { echo "WITH_EMAIL=1 richiede $(EMAIL_CONFIG) (vedi email.example.toml)"; exit 1; }
	@$(KUBECTL) create secret generic condominio-email-config --from-file=email.toml=$(EMAIL_CONFIG) \
		--dry-run=client -o yaml | kubectl apply --context $(KUBE_CONTEXT) -f -
endif

# --- Deploy ------------------------------------------------------------------------

apply: documenti
	@kubectl get ns $(NAMESPACE) --context $(KUBE_CONTEXT) >/dev/null 2>&1 || { \
		echo "Manca il namespace $(NAMESPACE): eseguire prima make up in $(K8S_DIR)"; \
		exit 1; \
	}
	@$(MAKE) --no-print-directory secrets
	@$(MAKE) --no-print-directory shared
	@# Servizi passati al control plane: si tolgono quelli propri (i dati in $(DATA_DIR) restano)
	@for s in $(SHARED_INFRA); do \
		$(KUSTOMIZE) $(MANIFEST_DIR)/local/$$s | kubectl delete -f - --context $(KUBE_CONTEXT) --ignore-not-found; \
	done
	@dirs="$(MANIFEST_DIR)/base $(addprefix $(MANIFEST_DIR)/local/,$(LOCAL_INFRA))"; \
	if [ "$(WITH_EMAIL)" = "1" ]; then dirs="$$dirs $(EMAIL_MANIFEST_DIR)"; fi; \
	for d in $$dirs; do \
		manifest=$$($(KUSTOMIZE) $$d) || exit 1; \
		if [ "$(USE_REGISTRY)" = "1" ]; then \
			manifest=$$(printf '%s\n' "$$manifest" | sed \
				-e 's|image: condominio-|image: $(REGISTRY_HOST)/condominio-|g' \
				-e 's|imagePullPolicy: Never|imagePullPolicy: Always|g'); \
		fi; \
		printf '%s\n' "$$manifest" | kubectl apply -f - --context $(KUBE_CONTEXT) || exit 1; \
	done
	@$(INCLUDE_SCRIPT) add $(KUBE_CONTEXT) $(NAMESPACE) $(INGRESS_ROOT) condominio $(NAMESPACE) $(CONTEXT_ROOT)
	@$(MAKE) --no-print-directory tls

# Prepara i servizi condivisi: utente/database in PostgreSQL, KV/policy/AppRole in OpenBao.
# Redis e NATS non hanno bisogno di nulla oltre alle credenziali in condominio-endpoints.
shared:
ifeq ($(SHARED_POSTGRES),1)
	@$(SERVICES_SCRIPT) postgres
endif
ifeq ($(SHARED_OPENBAO),1)
	@$(SERVICES_SCRIPT) openbao
endif

config:
	@echo "# Configurazione effettiva da $(CONFIG)"
	@$(CONFIG_PY) show

services-info:
	@echo "Dal control plane ($(SERVICES_NS)): $(or $(strip $(SHARED_INFRA)),nessuno)"
	@echo "Propri del condominio ($(NAMESPACE)): $(or $(strip $(LOCAL_INFRA)),nessuno)"

tls:
	@if $(KUBECTL) get secret $(TLS_SECRET) >/dev/null 2>&1; then \
		$(KUBECTL) patch httpproxy $(INGRESS_ROOT) --type merge \
			-p '{"spec":{"virtualhost":{"tls":{"secretName":"$(TLS_SECRET)"}}}}' >/dev/null; \
		echo "TLS $(TLS_SECRET) collegato a $(INGRESS_ROOT)"; \
	fi

# Stesso tag a ogni build: il riavvio fa ripartire i pod con l'immagine nuova.
# La chat web resta "non pronta" finché non è abilitata in OpenBao: non si aspetta.
rollout:
	@for d in $(INFRA); do $(KUBECTL) rollout status deployment/$$d --timeout=180s || exit 1; done
	$(KUBECTL) rollout restart $(addprefix deployment/,$(DEPLOYMENTS))
	@for d in $(filter-out condominio-web,$(DEPLOYMENTS)); do \
		$(KUBECTL) rollout status deployment/$$d --timeout=180s || exit 1; \
	done
	@$(KUBECTL) rollout status deployment/condominio-web --timeout=60s \
		|| echo "condominio-web non è pronta: WEBCHAT_ENABLED e WEBCHAT_ACCESS_CODE sono impostati in OpenBao? (docs/KUBERNETES.md)"

redeploy: image apply rollout

redeploy-fast: apply rollout

# --- Esercizio ---------------------------------------------------------------------

status: services-info
	@$(KUBECTL) get deploy,pods,svc -l app.kubernetes.io/part-of=condominio
	@$(KUBECTL) get httpproxy condominio

S ?= core
logs:
	$(KUBECTL) logs -f deployment/condominio-$(S) --all-containers --tail=100

# Interfaccia di amministrazione: mai sull'ingress, solo da questo computer
dashboard:
	@echo "Amministrazione: http://127.0.0.1:$(DASHBOARD_PORT)/  (Ctrl-C per chiudere)"
	$(KUBECTL) port-forward --address 127.0.0.1 service/condominio-core $(DASHBOARD_PORT):8080

# CLI "bao" come amministratore nell'OpenBao in uso: quello condiviso del control plane (token
# root dal control plane) o quello del condominio (token root scritto da openbao-init), es.
#   make bao ARGS="kv list condominio/"
#   make bao ARGS="kv patch condominio/webchat WEBCHAT_ENABLED=true WEBCHAT_ACCESS_CODE=AB12C"
ARGS ?= status
ifeq ($(SHARED_OPENBAO),1)
bao:
	@$(SERVICES_SCRIPT) bao $(ARGS)

bao-shell:
	@$(SERVICES_SCRIPT) bao-shell

bao-ui:
	@echo "OpenBao condiviso: http://127.0.0.1:8200/ui  (token: make openbao-token in $(K8S_DIR); Ctrl-C per chiudere)"
	kubectl --context $(KUBE_CONTEXT) -n $(SERVICES_NS) port-forward --address 127.0.0.1 $(BAO_ADMIN_POD) 8200:8200
else
bao:
	@test -s $(BAO_ROOT_TOKEN) || { echo "Manca $(BAO_ROOT_TOKEN): OpenBao è stato inizializzato? (make status)"; exit 1; }
	@# Il token passa da stdin, non dagli argomenti di kubectl exec
	@$(KUBECTL) exec -i deployment/condominio-openbao -c openbao -- \
		sh -c 'read -r BAO_TOKEN; export BAO_TOKEN BAO_ADDR=http://127.0.0.1:8200; exec bao "$$@"' bao $(ARGS) < $(BAO_ROOT_TOKEN)

bao-shell:
	@test -s $(BAO_ROOT_TOKEN) || { echo "Manca $(BAO_ROOT_TOKEN)"; exit 1; }
	@$(KUBECTL) exec -it deployment/condominio-openbao -c openbao -- \
		env BAO_ADDR=http://127.0.0.1:8200 BAO_TOKEN="$$(cat $(BAO_ROOT_TOKEN))" sh

bao-ui:
	@echo "OpenBao: http://127.0.0.1:8200/ui  (token: $(BAO_ROOT_TOKEN); Ctrl-C per chiudere)"
	$(KUBECTL) port-forward --address 127.0.0.1 service/condominio-openbao 8200:8200
endif
