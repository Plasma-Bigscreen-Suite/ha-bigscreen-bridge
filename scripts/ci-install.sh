#!/bin/sh
# What CI installs (the `install` input of the `ci` job in .github/workflows/ci.yml); the
# shared workflow runs it in each of its jobs, so it installs per job ($GITHUB_JOB):
#
#   unit, component  this repository's lock (requirements-test.txt: the Home Assistant version
#                    pytest-homeassistant-custom-component pins).
#   integration      a shallow checkout of bigscreen-bridge in $RUNNER_TEMP and the bridge's own
#                    lock (requirements-test-ha.txt); the level runs the bridge's tests against
#                    this checkout of the integration. The two locks pin different Home
#                    Assistant versions, so they cannot share one environment.
#   lint             nothing; the workflow installs its pinned ruff.
#
# The bridge branch: the same-named branch (a stacked pair tests together), else main.
# BIGSCREEN_INTEGRATION and BRIDGE_TESTS (the pytest arguments) go to $GITHUB_ENV.
set -eu
echo "Installing for job: ${GITHUB_JOB:-unknown}"

case "${GITHUB_JOB:-}" in
lint)
    exit 0
    ;;
integration) ;;
*)
    python -m pip install -r requirements-test.txt
    exit 0
    ;;
esac

repository=https://github.com/Plasma-Bigscreen-Suite/bigscreen-bridge.git
bridge="${RUNNER_TEMP:?}/bigscreen-bridge"
wanted="${GITHUB_HEAD_REF:-${GITHUB_REF_NAME:-}}"

ref=
for candidate in "$wanted" main; do
    if [ -n "$candidate" ] && git ls-remote --exit-code --heads "$repository" "$candidate" > /dev/null; then
        ref=$candidate
        break
    fi
done
[ -n "$ref" ] || { echo "No bridge branch found" >&2; exit 1; }
echo "Bridge branch: $ref"

rm -rf "$bridge"
git clone --quiet --depth 1 --branch "$ref" "$repository" "$bridge"
python -m pip install -r "$bridge/requirements-test-ha.txt"
python -m pip install --no-deps -e "$bridge"

# The bridge keeps these tests in tests/integration; an older bridge branch has them flat in tests/.
if [ -f "$bridge/tests/integration/conftest.py" ]; then
    tests="$bridge/tests/integration"
else
    tests=$(grep -l custom_components "$bridge"/tests/test_*.py | tr '\n' ' ')
fi
{
    echo "BIGSCREEN_INTEGRATION=$(pwd)"
    echo "BRIDGE_TESTS=$tests"
} >> "${GITHUB_ENV:?}"
