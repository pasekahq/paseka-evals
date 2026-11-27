#!/bin/bash
# E18 on the rented VM: toolchain, then the musl daemon (base+count, fix+count) and the native helper.
set -euxo pipefail
exec > /root/results/build.log 2>&1
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q --no-install-recommends build-essential musl-tools curl ca-certificates sysstat python3
curl -sSf https://sh.rustup.rs | sh -s -- -y -q --profile minimal --default-toolchain 1.100.0 --target x86_64-unknown-linux-musl
. /root/.cargo/env
export CARGO_BUILD_JOBS=1
mkdir -p /root/e18/b && cd /root/e18/b && tar xf /root/e18/src/base.tar
T=x86_64-unknown-linux-musl
date -u
cargo build --release --locked -p ulei-garden --bin ulei-garden --target $T
cp target/$T/release/ulei-garden /root/e18/bin-base/
date -u
cargo build --release --locked -p ulei-garden --features native --bin ulei-garden-embed --target $T
cp target/$T/release/ulei-garden-embed /root/e18/bin-base/
cp target/$T/release/ulei-garden-embed /root/e18/bin-fix/
date -u
# fix: only crates/garden/src/matrix.rs differs from base
tar xf /root/e18/src/fix.tar crates/garden/src/matrix.rs
cargo build --release --locked -p ulei-garden --bin ulei-garden --target $T
cp target/$T/release/ulei-garden /root/e18/bin-fix/
date -u
sha256sum /root/e18/bin-*/*
echo BUILD-DONE
