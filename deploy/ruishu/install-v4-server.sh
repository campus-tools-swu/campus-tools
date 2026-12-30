#!/bin/bash
# Install the v4.0.0 Rust release on the server: unpack into the versioned
# /opt/swu-checkin-releases/<tag> directory, verify SHA256SUMS, and repoint the
# /opt/swu-checkin-rust symlink.  Previous Rust releases stay under
# /opt/swu-checkin-releases/ as the archive; only the symlink moves.
set -euo pipefail

release_tag="v4.0.0"
base_url="https://github.com/matchallcode/swu-checkin/releases/download/${release_tag}"
arch="$(uname -m)"                       # x86_64 or aarch64
variant="with-ocr"
stage="$(mktemp -d)"

cd "${stage}"
curl -fsSL -o SHA256SUMS.txt "${base_url}/SHA256SUMS.txt"
tarball="$(awk -v a="${arch}" -v v="${variant}" '$2 ~ ("swu-checkin-.*-linux-" a "-" v "\\.tar\\.gz$") { print $2; exit }' SHA256SUMS.txt)"
test -n "${tarball}"
curl -fsSL -o "${tarball}" "${base_url}/${tarball}"

awk -v t="${tarball}" '$2 == t && $1 ~ /^[0-9a-f]{64}$/ { print $1 "  " $2 }' SHA256SUMS.txt > outer.sha256
test "$(wc -l < outer.sha256)" -eq 1
sha256sum -c outer.sha256

release_dir="/opt/swu-checkin-releases/${release_tag}"
sudo rm -rf -- "${release_dir}.tmp"
sudo mkdir -p "${release_dir}.tmp"
sudo tar --no-same-owner -xzf "${tarball}" -C "${release_dir}.tmp"
(cd "${release_dir}.tmp" && sha256sum -c SHA256SUMS.txt)
sudo chown -R root:root "${release_dir}.tmp"
sudo chmod 0755 "${release_dir}.tmp" "${release_dir}.tmp/bin" "${release_dir}.tmp/bin/swu-checkin"
sudo mv "${release_dir}.tmp" "${release_dir}"

sudo ln -sfn "${release_dir}" /opt/swu-checkin-rust.next
sudo mv -Tf /opt/swu-checkin-rust.next /opt/swu-checkin-rust
rm -rf -- "${stage}"

echo "installed ${release_dir} -> $(readlink -f /opt/swu-checkin-rust)"
/opt/swu-checkin-rust/bin/swu-checkin --version