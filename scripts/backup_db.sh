#!/usr/bin/env bash
set -euo pipefail
DEST_DIR="/opt/med-study-app/data/backups"
mkdir -p "$DEST_DIR"
STAMP="$(date +%F)"
sqlite3 /opt/med-study-app/data/study.db ".backup ${DEST_DIR}/study-${STAMP}.db"
chmod 600 "${DEST_DIR}/study-${STAMP}.db"
find "$DEST_DIR" -name "study-*.db" -mtime +7 -delete
