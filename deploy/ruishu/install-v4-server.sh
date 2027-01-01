#!/bin/bash
# Install the v4 Ruishu WAF adapter line on the server in one shot:
#
#   1. unpack the Rust release into the versioned /opt/swu-checkin-releases/<tag>
#      directory (outer + inner SHA256SUMS verified) and repoint the
#      /opt/swu-checkin-rust symlink;
#   2. build the adapter venv /opt/swu-checkin-v4/venv from deploy/ruishu/
#      requirements-v4.txt of the same tag (pins taken from the production venv),
#      place deploy/ruishu/ruishu.py at /opt/swu-checkin-rust-v4/
#      ruishu.py, and fetch Playwright Chromium into /opt/swu-checkin-v4/ms-playwright;
#   3. install swu-checkin-v4.{service,timer} and verify them statically.
#
# Previous Rust releases stay under /opt/swu-checkin-releases/ as the archive;
# only the symlink moves.  The timer is installed but NOT enabled here: enabling
# swu-checkin-v4.timer starts real addKqInfo.do submissions on its next trigger.
#
# Usage: install-v4-server.sh [tag] [variant]
#   tag      release tag to install            (default: v4.0.0)
#   variant  with-ocr | no-ocr                 (default: with-ocr)
# Env:   SWU_PY  python interpreter >= 3.13 for the adapter venv
#        (default: python3.13)
set -euo pipefail

release_tag="${1:-v4.0.0}"
variant="${2:-with-ocr}"
arch="$(uname -m)"                       # x86_64 or aarch64
py="${SWU_PY:-python3.13}"
base_url="https://github.com/campus-tools-swu/campus-tools/releases/download/${release_tag}"
raw_url="https://raw.githubusercontent.com/campus-tools-swu/campus-tools/${release_tag}"

die() { echo "install-v4-server: $*" >&2; exit 1; }

command -v "${py}" >/dev/null 2>&1 || die "interpreter '${py}' not found (set SWU_PY=/path/to/python)"
"${py}" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 13) else 1)' \
  || die "'${py}' is older than 3.13 (set SWU_PY=/path/to/python)"

stage="$(mktemp -d)"
trap 'rm -rf -- "${stage}"' EXIT

# --- 1. Rust release -----------------------------------------------------
cd "${stage}"
curl -fsSL -o SHA256SUMS.txt "${base_url}/SHA256SUMS.txt" \
  || die "cannot download ${base_url}/SHA256SUMS.txt"
tarball="$(awk -v a="${arch}" -v v="${variant}" '$2 ~ ("swu-checkin-.*-linux-" a "-" v "\\.tar\\.gz$") { print $2; exit }' SHA256SUMS.txt)"
[ -n "${tarball}" ] || die "no asset 'swu-checkin-*-linux-${arch}-${variant}.tar.gz' in SHA256SUMS.txt"
curl -fsSL -o "${tarball}" "${base_url}/${tarball}"

awk -v t="${tarball}" '$2 == t && $1 ~ /^[0-9a-f]{64}$/ { print $1 "  " $2 }' SHA256SUMS.txt > outer.sha256
[ "$(wc -l < outer.sha256)" -eq 1 ] || die "manifest line for ${tarball} missing or duplicated"
sha256sum -c outer.sha256 || die "outer SHA256 mismatch for ${tarball}"

release_dir="/opt/swu-checkin-releases/${release_tag}"
sudo rm -rf -- "${release_dir}.tmp"
sudo mkdir -p "${release_dir}.tmp"
sudo tar --no-same-owner -xzf "${tarball}" -C "${release_dir}.tmp"
(cd "${release_dir}.tmp" && sha256sum -c SHA256SUMS.txt) || die "inner SHA256 mismatch in ${tarball}"
[ -x "${release_dir}.tmp/bin/swu-checkin" ] || die "release layout unexpected: '${release_dir}.tmp/bin/swu-checkin' missing"
sudo chown -R root:root "${release_dir}.tmp"
sudo chmod 0755 "${release_dir}.tmp" "${release_dir}.tmp/bin" "${release_dir}.tmp/bin/swu-checkin"

# Print the version currently under the target tag before replacing it, so a
# same-tag reinstall is visible; rm the old dir first so mv replaces instead
# of nesting <tag>.tmp inside an existing <tag> directory.
if [ -e "${release_dir}" ]; then
  echo "replacing existing ${release_dir} ($("${release_dir}"/bin/swu-checkin --version 2>/dev/null || echo unknown))"
  sudo rm -rf -- "${release_dir}"
fi
sudo mv "${release_dir}.tmp" "${release_dir}"

sudo ln -sfn "${release_dir}" /opt/swu-checkin-rust.next
sudo mv -Tf /opt/swu-checkin-rust.next /opt/swu-checkin-rust
[ -x /opt/swu-checkin-rust/bin/swu-checkin ] || die "symlink swap failed: /opt/swu-checkin-rust/bin/swu-checkin missing"

# --- 2. v4 adapter venv + ruishu.py ---------------------------------------
sudo install -d -m 0755 /opt/swu-checkin-v4
if [ ! -x /opt/swu-checkin-v4/venv/bin/python ]; then
  sudo "${py}" -m venv /opt/swu-checkin-v4/venv
fi
curl -fsSL -o requirements-v4.txt "${raw_url}/deploy/ruishu/requirements-v4.txt" \
  || die "cannot fetch deploy/ruishu/requirements-v4.txt from ${release_tag}"
sudo /opt/swu-checkin-v4/venv/bin/pip install -r requirements-v4.txt
curl -fsSL -o ruishu.py "${raw_url}/deploy/ruishu/ruishu.py" \
  || die "cannot fetch deploy/ruishu/ruishu.py from ${release_tag}"
sudo install -d -m 0755 /opt/swu-checkin-rust-v4
sudo install -m 0755 ruishu.py /opt/swu-checkin-rust-v4/ruishu.py
sudo env PLAYWRIGHT_BROWSERS_PATH=/opt/swu-checkin-v4/ms-playwright \
  /opt/swu-checkin-v4/venv/bin/python -m playwright install chromium

# --- 3. v4 units + static verification -------------------------------------
sudo install -m 0644 "${release_dir}/deploy/systemd/swu-checkin-v4.service" /etc/systemd/system/swu-checkin-v4.service
sudo install -m 0644 "${release_dir}/deploy/systemd/swu-checkin-v4.timer" /etc/systemd/system/swu-checkin-v4.timer
sudo systemctl daemon-reload
systemd-analyze verify swu-checkin-v4.service swu-checkin-v4.timer

echo "installed ${release_dir} -> $(readlink -f /opt/swu-checkin-rust)"
/opt/swu-checkin-rust/bin/swu-checkin --version
echo "v4 adapter ready: /opt/swu-checkin-v4/venv/bin/python /opt/swu-checkin-rust-v4/ruishu.py"
echo "units installed (timer not enabled); first real run submits via addKqInfo.do — confirm before:"
echo "  sudo systemctl start swu-checkin-v4.service && sudo systemctl enable --now swu-checkin-v4.timer"
