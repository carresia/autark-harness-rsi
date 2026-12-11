#!/bin/sh
# Run from the repository root. Each invocation keeps its own evidence packs.
set -eu
out=$(mktemp -d)
echo "本次证据包目录 $out"
for case in content-type version forwarded-reviews; do
    "${PYTHON:-python3}" -m collector.evidence_collection \
        --request "docs/acceptance/historical-reads/$case.json" \
        --archive-root .data/archive --artifacts-root .data/artifacts \
        --output "$out/$case.json"
done
"${PYTHON:-python3}" docs/acceptance/historical-reads/check.py "$out"
