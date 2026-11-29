#!/usr/bin/env bash
# Generate local ephemeral self-signed development TLS certificates for FIX over TLS testing.
# Certificates are written into certs/ which is git-ignored; never commit private keys.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CERT_DIR="${ROOT_DIR}/certs"
mkdir -p "${CERT_DIR}"

openssl req -x509 -newkey rsa:2048 \
  -keyout "${CERT_DIR}/server.key" \
  -out "${CERT_DIR}/server.pem" \
  -days 7 -nodes \
  -subj "/CN=localhost"

cp "${CERT_DIR}/server.pem" "${CERT_DIR}/ca.pem"
chmod 600 "${CERT_DIR}/server.key"

echo "Generated local development TLS certificates in ${CERT_DIR} (valid 7 days)."
