# Configurazione del server OpenBao (vedi docs/OPENBAO.md).
# Dati cifrati su disco nel volume "openbao-data" (storage integrato Raft, un solo nodo).
# All'avvio il server è sigillato (sealed) finché non riceve la chiave di sblocco: lo fa il
# servizio openbao-init, oppure a mano scripts/bao unseal.

storage "raft" {
  path    = "/openbao/file"
  node_id = "openbao-1"
}

# HTTP in chiaro: la porta è raggiungibile solo dalla rete interna di docker compose e da
# 127.0.0.1 di questo computer (vedi "ports" in compose.yaml). Non pubblicarla su internet.
listener "tcp" {
  address     = "0.0.0.0:8200"
  tls_disable = true
}

api_addr     = "http://openbao:8200"
cluster_addr = "http://openbao:8201"
ui           = true

# Registro di audit: ogni accesso ai segreti (chi, cosa, quando; valori cifrati con HMAC) finisce
# nei log del container: docker compose logs openbao
audit "file" "stdout" {
  options {
    file_path = "stdout"
  }
}
