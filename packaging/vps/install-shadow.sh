#!/usr/bin/env bash
# First installation only. Run from a trusted, extracted offline bundle.
set -euo pipefail
cd -- "$(dirname -- "$0")"
case "${1:-check}" in
  check|install) ;;
  *) echo "Usage: bash install-shadow.sh [check|install]" >&2; exit 2 ;;
esac
sha256sum --quiet -c SHA256SUMS.txt
wheels=(agh_cgk_evoquant-*.whl)
[[ ${#wheels[@]} == 1 && -f ${wheels[0]} ]] || { echo 'Expected one EvoQuant wheel' >&2; exit 1; }
for file in "${wheels[0]}" evo-shadow.service; do
  grep -Fxq "$(sha256sum "$file")" SHA256SUMS.txt || exit 1
done
python3 -I -c 'import sys; sys.exit(sys.version_info < (3,11))'
prepare_runtime() {
  python3 -I -m venv "$1"
  "$1/bin/python" -I -m pip --isolated install --no-index --no-deps "./${wheels[0]}"
  "$1/bin/python" -I -m pip check
}
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
prepare_runtime "$scratch/venv"
"$scratch/venv/bin/python" -I -m evoquant shadow-service status --workspace "$scratch/runs"
if [[ ${1:-check} == check ]]; then
  echo 'Offline runtime OK. No service installed.'
  exit 0
fi
[[ $EUID == 0 && -d /run/systemd/system ]] || { echo 'Requires root and running systemd' >&2; exit 1; }
for tool in systemctl systemd-analyze useradd getent runuser; do command -v "$tool" >/dev/null; done
unit=/etc/systemd/system/evo-shadow.service
for path in /opt/evo-shadow /var/lib/evo-shadow "$unit"; do
  [[ ! -e $path && ! -L $path ]] || { echo "Already exists: $path" >&2; exit 1; }
done
if getent passwd evo-shadow || getent group evo-shadow || systemctl cat evo-shadow.service >/dev/null 2>&1; then
  echo 'Existing account or service, refusing installation' >&2
  exit 1
fi
umask 022
mkdir /opt/evo-shadow
prepare_runtime /opt/evo-shadow/venv
systemd-analyze verify "$PWD/evo-shadow.service"
useradd --system --user-group --no-create-home --home-dir /var/lib/evo-shadow --shell /usr/sbin/nologin evo-shadow
install -d -m 0700 -o evo-shadow -g evo-shadow /var/lib/evo-shadow
install -m 0644 evo-shadow.service "$unit"
systemctl daemon-reload
systemctl enable --now evo-shadow.service
systemctl is-active evo-shadow.service
