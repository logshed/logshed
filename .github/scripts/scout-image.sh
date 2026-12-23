#!/usr/bin/env bash
# Scan a container image with Docker Scout, whose findings match those on its Docker Hub page, and
# fail on a Critical or High vulnerability that has a fix and is not accepted in .grype.yaml. It takes
# the same arguments as scan-image.sh, which finds less but needs no account:
#
#   docker login && .github/scripts/scout-image.sh docker:logshed:dev; docker logout
#
# Scout needs a Docker account: DOCKER_SCOUT_HUB_USER and DOCKER_SCOUT_HUB_PASSWORD, or docker login.
# Exit status: 0 nothing found, 1 findings, 2 wrong arguments, 3 Scout could not scan.
set -euo pipefail

# Pinned by digest (v1.30.0), because it is given the Docker account.
SCANNER="docker/scout-cli@sha256:01f7e63d8ee0668b2c19f09920d7e7eff8d3e507ca931df2b8c00ae19b71d588"

IMAGE="${1:?usage: scout-image.sh docker:<image>|registry:<image> [platform ...]}"
shift
CONFIG="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/.grype.yaml"

# The image has no /tmp and a user of its own, which cannot read the login or the Docker socket.
run=(docker run --rm --user 0:0 -v /tmp -e HOME=/tmp)
if [ -n "${DOCKER_SCOUT_HUB_PASSWORD:-}" ]; then
    run+=(-e DOCKER_SCOUT_HUB_USER -e DOCKER_SCOUT_HUB_PASSWORD)
elif [ -f "$HOME/.docker/config.json" ]; then
    run+=(-e DOCKER_CONFIG=/docker-config -v "$HOME/.docker/config.json:/docker-config/config.json:ro")
fi
case "$IMAGE" in
    docker:*)
        source="local://${IMAGE#docker:}"
        run+=(-v /var/run/docker.sock:/var/run/docker.sock)
        ;;
    registry:*) source="registry://${IMAGE#registry:}" ;;
    *) echo "Start the image with docker: or registry:, not $IMAGE" >&2; exit 2 ;;
esac

# The CVE IDs accepted in .grype.yaml, as a JSON list (its commented example is skipped)
accepted="$(sed -nE 's/^ *- +vulnerability: *"?(CVE-[0-9-]+).*/\1/p' "$CONFIG" | jq -Rn '[inputs]')"
report="$(mktemp)"
trap 'rm -f "$report"' EXIT

found=0
not_scanned=0
scan() {
    local lines
    if ! "${run[@]}" "$SCANNER" cves --only-fixed --only-severity critical,high --format sarif "$@" "$source" > "$report" ||
        ! lines="$(jq -er --argjson accepted "$accepted" '
            .runs[0].tool.driver | if .name then (.rules // []) else error("not a Scout report") end
            | map(select(.id | IN($accepted[]) | not))
            | "\(length) found", (.[] | "\(.properties.cvssV3_severity)  \(.id)  fixed in \(.properties.fixed_version)  \(.properties.purls | join(" "))")
        ' "$report")"; then
        echo "::warning::Docker Scout could not scan the image, so only Grype has checked it"
        not_scanned=1
        return
    fi
    echo "$lines"
    [ "$lines" = "0 found" ] || found=1
}

if [ $# -eq 0 ]; then
    scan
fi
for platform in "$@"; do
    echo "== $platform"
    scan --platform "$platform"
done
if [ "$found" -eq 1 ]; then exit 1; fi
if [ "$not_scanned" -eq 1 ]; then exit 3; fi
