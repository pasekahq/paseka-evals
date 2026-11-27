#!/bin/bash
# E18 fix verification, on the VM: toolchain (as in e18/vm-build.sh), then musl daemon + native helper
# for the parent commit (base) and for 89b1d241 (fix: only crates/garden/src/matrix.rs differs).
set -euxo pipefail
exec > /root/results/build.log 2>&1
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q --no-install-recommends build-essential musl-tools curl ca-certificates sysstat python3
curl -sSf https://sh.rustup.rs | sh -s -- -y -q --profile minimal --default-toolchain 1.100.0 --target x86_64-unknown-linux-musl
. /root/.cargo/env
export CARGO_BUILD_JOBS=1
mkdir -p /root/e18/b /root/e18/bin-base /root/e18/bin-fix && cd /root/e18/b && tar xf /root/e18/src/base.tar
T=x86_64-unknown-linux-musl
date -u
cargo build --release --locked -p ulei-garden --bin ulei-garden --target $T
cp target/$T/release/ulei-garden /root/e18/bin-base/
date -u
cargo build --release --locked -p ulei-garden --features native --bin ulei-garden-embed --target $T
cp target/$T/release/ulei-garden-embed /root/e18/bin-base/
cp target/$T/release/ulei-garden-embed /root/e18/bin-fix/
date -u
tar xf /root/e18/src/fix.tar crates/garden/src/matrix.rs
touch crates/garden/src/matrix.rs  # git archive keeps the commit time; cargo would think it is unchanged
cargo build --release --locked -p ulei-garden --bin ulei-garden --target $T
cp target/$T/release/ulei-garden /root/e18/bin-fix/
date -u
sha256sum /root/e18/bin-*/*
file /root/e18/bin-*/* || true
echo BUILD-DONE
