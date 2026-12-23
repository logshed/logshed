#!/usr/bin/env bash
# Scan a container image for vulnerabilities with the settings in .grype.yaml, and fail on a Critical
# or High one that has a fix. The workflows run it, and so can you before you push:
#
#   docker build -t logshed:dev . && .github/scripts/scan-image.sh docker:logshed:dev
#   .github/scripts/scan-image.sh registry:logshed/logshed:latest linux/amd64 linux/arm64
#
# The first argument is where the image is (docker: for this machine's Docker, registry: for a
# registry), the others are the platforms to scan (default: the image's own).
set -euo pipefail

# Pinned by digest (v0.124.0). It gets no credentials and downloads the current vulnerability list itself.
SCANNER="anchore/grype@sha256:4a04a5aa499cf7b31034a7a64adc098d642ab35b76535db878503dfacf8e9a77"

IMAGE="${1:?usage: scan-image.sh docker:<image>|registry:<image> [platform ...]}"
shift
CONFIG="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/.grype.yaml"

# The scanner's temporary files go on its volume, because /tmp in its container may be small.
run=(docker run --rm -v grype-db:/db -e GRYPE_DB_CACHE_DIR=/db -e TMPDIR=/db -v "$CONFIG:/grype.yaml:ro")
case "$IMAGE" in
    docker:*) run+=(-v /var/run/docker.sock:/var/run/docker.sock) ;;
    registry:*) ;;
    *) echo "Start the image with docker: or registry:, not $IMAGE" >&2; exit 2 ;;
esac

failed=0
if [ $# -eq 0 ]; then
    "${run[@]}" "$SCANNER" --config /grype.yaml "$IMAGE" || failed=1
fi
for platform in "$@"; do
    echo "== $platform"
    "${run[@]}" "$SCANNER" --config /grype.yaml --platform "$platform" "$IMAGE" || failed=1
done
exit "$failed"
