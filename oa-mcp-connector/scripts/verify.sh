#!/usr/bin/env bash
# Offline checks of the connector: format, vet, tests with the race detector, build.
set -euo pipefail
cd "$(dirname "$0")/.."
unformatted=$(gofmt -l .)
[ -z "$unformatted" ] || { echo "gofmt needed: $unformatted" >&2; exit 1; }
go vet ./...
go test -race -count=1 ./...
go build -trimpath -o /dev/null ./cmd/server
echo "oa-mcp-connector: OK"
