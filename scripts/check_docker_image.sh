#!/bin/sh
# Use only freshly built, local images. No mounted data, network or real credentials.
set -eu
if [ "$#" -lt 1 ]; then
    echo 'Usage: scripts/check_docker_image.sh IMAGE [PACK ... | --all]' >&2
    exit 2
fi
image=$1
shift
NEXUS_HTTP_BEARER_TOKEN=$(python3 -I -c 'import secrets; print(secrets.token_urlsafe(32))')
export NEXUS_HTTP_BEARER_TOKEN
container=$(docker run -d --pull=never --network none --read-only --tmpfs /tmp:rw,nosuid,nodev,size=192m \
    --security-opt=no-new-privileges --cap-drop ALL -e NEXUS_HTTP_BEARER_TOKEN "$image")
trap 'docker rm -f "$container" >/dev/null' EXIT
docker exec -i "$container" python -IB - "$@" < "$(dirname "$0")/check_docker_image.py"
