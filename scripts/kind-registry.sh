#!/usr/bin/env bash
# Local registry for Kind: push only changed layers instead of re-importing the full image.
# See https://kind.sigs.k8s.io/docs/user/local-registry/
set -euo pipefail

REGISTRY_NAME="${REGISTRY_NAME:-kind-registry}"
REGISTRY_PORT="${REGISTRY_PORT:-5001}"
REGISTRY_IMAGE="registry:2"
KIND_CLUSTER="${KIND_CLUSTER:-k8s}"
REGISTRY_HOST="localhost:${REGISTRY_PORT}"

usage() {
  cat <<EOF
Usage: $0 ensure|push <image[:tag]>

  ensure   Start the local registry and connect it to the Kind cluster.
  push     Tag and push an image to ${REGISTRY_HOST} (runs ensure first).

Environment:
  REGISTRY_PORT   Host port (default: 5001)
  KIND_CLUSTER    Kind cluster name (default: k8s)
EOF
}

ensure_containerd_registry_config() {
  local config_path='config_path = "/etc/containerd/certs.d"'
  for node in $(kind get nodes --name "${KIND_CLUSTER}"); do
    if docker exec "${node}" grep -qF "${config_path}" /etc/containerd/config.toml 2>/dev/null; then
      continue
    fi
    echo "Enabling containerd registry config_path on ${node}"
    docker exec -i "${node}" tee -a /etc/containerd/config.toml >/dev/null <<TOML

[plugins."io.containerd.grpc.v1.cri".registry]
  ${config_path}
TOML
    docker exec "${node}" systemctl restart containerd
    sleep 2
  done
}

ensure_registry() {
  if ! docker inspect "${REGISTRY_NAME}" >/dev/null 2>&1; then
    echo "Starting local registry on ${REGISTRY_HOST}"
    docker run -d --restart=always \
      -p "127.0.0.1:${REGISTRY_PORT}:5000" \
      --network bridge \
      --name "${REGISTRY_NAME}" \
      "${REGISTRY_IMAGE}"
  elif [ "$(docker inspect -f '{{.State.Running}}' "${REGISTRY_NAME}")" != "true" ]; then
    echo "Restarting stopped registry ${REGISTRY_NAME}"
    docker start "${REGISTRY_NAME}" >/dev/null
  fi

  # Wait until the registry answers on the host port.
  for _ in $(seq 1 20); do
    curl -fsS "http://${REGISTRY_HOST}/v2/" >/dev/null 2>&1 && break
    sleep 0.5
  done

  if ! kind get clusters 2>/dev/null | grep -qx "${KIND_CLUSTER}"; then
    echo "Kind cluster ${KIND_CLUSTER} not found; skip registry connect"
    return 0
  fi

  if [ "$(docker inspect -f='{{json .NetworkSettings.Networks.kind}}' "${REGISTRY_NAME}")" = 'null' ]; then
    echo "Connecting ${REGISTRY_NAME} to Kind network"
    docker network connect "kind" "${REGISTRY_NAME}" || true
  fi

  ensure_containerd_registry_config

  # localhost:PORT inside a Kind node is not the host registry; route pulls to the
  # registry container on the kind Docker network (see kind local-registry guide).
  REGISTRY_DIR="/etc/containerd/certs.d/${REGISTRY_HOST}"
  for node in $(kind get nodes --name "${KIND_CLUSTER}"); do
    docker exec "${node}" mkdir -p "${REGISTRY_DIR}"
    docker exec -i "${node}" tee "${REGISTRY_DIR}/hosts.toml" >/dev/null <<TOML
[host."http://${REGISTRY_NAME}:5000"]
TOML
  done
}

push_image() {
  local src="$1"
  local name tag
  name="${src%%:*}"
  tag="${src#*:}"
  if [ "${name}" = "${tag}" ]; then
    tag="latest"
  fi
  local dst="${REGISTRY_HOST}/${name}:${tag}"
  echo "Pushing ${src} -> ${dst}"
  docker tag "${src}" "${dst}"
  docker push "${dst}"
  echo "${dst}"
}

cmd="${1:-ensure}"
case "${cmd}" in
  ensure)
    ensure_registry
    ;;
  push)
    [ -n "${2:-}" ] || { usage; exit 1; }
    ensure_registry
    push_image "$2"
    ;;
  -h|--help|help)
    usage
    ;;
  *)
    usage
    exit 1
    ;;
esac
