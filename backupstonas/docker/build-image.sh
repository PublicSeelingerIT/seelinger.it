#!/bin/bash
# Baut das Docker-Image und exportiert es als .tar für Container Station
# Ersteller Torsten Seelinger
# Datum 2026-09-07
# Version 1.1

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
IMAGE_NAME="backupstonas"
IMAGE_TAG="3.0.1"
OUTPUT_DIR="${SCRIPT_DIR}/output"

echo "=== Baue Docker-Image ${IMAGE_NAME}:${IMAGE_TAG} ==="

mkdir -p "${OUTPUT_DIR}"

docker build -t "${IMAGE_NAME}:${IMAGE_TAG}" "${SCRIPT_DIR}"

echo "=== Exportiere als .tar für QNAP Container Station ==="
docker save "${IMAGE_NAME}:${IMAGE_TAG}" -o "${OUTPUT_DIR}/${IMAGE_NAME}_${IMAGE_TAG}.tar"

SIZE=$(du -sh "${OUTPUT_DIR}/${IMAGE_NAME}_${IMAGE_TAG}.tar" | awk '{print $1}')

echo ""
echo "=== Fertig ==="
echo "  Image:   ${IMAGE_NAME}:${IMAGE_TAG}"
echo "  Datei:   ${OUTPUT_DIR}/${IMAGE_NAME}_${IMAGE_TAG}.tar"
echo "  Größe:   ${SIZE}"
echo ""
echo "Import in QNAP Container Station:"
echo "  1. Container Station öffnen"
echo "  2. Images → Erstellen → Image importieren"
echo "  3. .tar-Datei hochladen"
echo "  4. Container aus dem Image erstellen mit docker-compose.yml"
