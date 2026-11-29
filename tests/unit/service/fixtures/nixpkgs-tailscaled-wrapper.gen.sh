# Make the two wrapper fixtures with the real makeWrapper of nixpkgs (PR2-A, ruling 3b).
#
# Usage: bash5 nixpkgs-tailscaled-wrapper.gen.sh <scratch folder> <linux|darwin> <make-wrapper.sh>
# <make-wrapper.sh> is pkgs/build-support/setup-hooks/make-wrapper.sh of nixpkgs master
# (https://raw.githubusercontent.com/NixOS/nixpkgs/master/pkgs/build-support/setup-hooks/make-wrapper.sh,
# read 2026-11-28). It needs bash 4.4 or later (${v@Q}).
# The wrapProgram arguments are those of pkgs/by-name/ta/tailscale/package.nix (postInstall).
# The script writes the store under <scratch folder>/nix/store. Remove that prefix from the
# wrapper text to get the fixture: sed "s#<scratch folder>##g" .../bin/tailscaled
# The store hashes are made up. Only the text that makeWrapper writes is from nixpkgs.
set -euo pipefail
P="$1"; platform="$2"; source_file="$3"
die() { echo "$*" >&2; exit 1; }
sed "s#@shell@#$P/nix/store/9y2r1i8kk3rmlfrxmgsdbpgxyb7qb4sl-bash-5.2p37/bin/bash#" "$source_file" > "$P.make-wrapper.sh"
source "$P.make-wrapper.sh"
out="$P/nix/store/1f2pzjbzx3g8y1lb0v9s1w0zm1x0m7q4-tailscale-1.90.6"
mkdir -p "$out/bin"; printf 'binary' > "$out/bin/tailscaled"; chmod +x "$out/bin/tailscaled"
s="$P/nix/store"
if [ "$platform" = linux ]; then
  wrapProgram "$out/bin/tailscaled" \
    --prefix PATH : "$s/3k8m6b1y9l0q2z4r5t7v8w0x1c2d3f4g-getent-glibc-2.40-66/bin:$s/4h5j6k7l8m9n0p1q2r3s4t5v6w7x8y9z-iproute2-6.15.0/bin:$s/5a6b7c8d9f0g1h2j3k4l5m6n7p8q9r0s-iptables-1.8.11/bin:$s/6t7v8w9x0y1z2a3b4c5d6f7g8h9j0k1l-shadow-4.17.4/bin" \
    --suffix PATH : "$s/7m8n9p0q1r2s3t4v5w6x7y8z9a0b1c2d-procps-4.0.4/bin"
else
  wrapProgram "$out/bin/tailscaled" --prefix PATH : "$s/8f9g0h1j2k3l4m5n6p7q8r9s0t1v2w3x-lsof-4.99.4/bin"
fi
ln -s tailscaled "$out/bin/tailscale"
