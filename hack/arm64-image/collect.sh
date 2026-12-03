#!/bin/bash
# Collect the pinned guest inputs for one architecture, build the OS and boot assets with
# images/guest from GUEST_COMMIT, and package the image. One-off builder for a demo image;
# every input is checked against versions.json, the kmx profile or its upstream checksum.
# The guest is built from GUEST_COMMIT (default: this checkout's HEAD, which must be clean), in a
# detached worktree under WORKDIR; WORKDIR must lie outside the checkout.
# Usage: collect.sh WORKDIR   (env: ARCH, IMAGE_PLATFORM, IMAGE_FORMAT, MIN_HOST, optional GUEST_COMMIT)
set -euo pipefail
W=$(realpath "${1:?work directory}")
export W
ARCH=${ARCH:?}
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(git -C "$HERE" rev-parse --show-toplevel)
GUEST_COMMIT=$(git -C "$REPO" rev-parse --verify "${GUEST_COMMIT:-HEAD}^{commit}")
case "$W/" in "$REPO"/*) echo "work directory must be outside the checkout" >&2; exit 2 ;; esac
G=$W/src/guest
ORKA=3cb1f0df36705af9ff81cb8b4e8a0f8d36ee6eea
KMX_REV=503b3ffcbdcc0a966e3b6de6235a8a98077b989e
DEBIAN_BASE=20261026-2643
SNAP=20261026T000000Z
case "$ARCH" in arm64) TARGET=aarch64-unknown-linux-musl ;; amd64) TARGET=x86_64-unknown-linux-musl ;; *) exit 2 ;; esac
mkdir -p "$W"/{dl,build,src,cache/anon-docker}
export ANON_DOCKER_CONFIG=$W/cache/anon-docker
step() { echo "::endgroup::"; echo "::group::$1 ($(date -u +%T))"; }
echo "::group::start"

step "guest source at $GUEST_COMMIT"
git -C "$REPO" worktree add --detach "$G" "$GUEST_COMMIT"
test -z "$(git -C "$G" status --porcelain)"

step "bridge-guest $TARGET"
(cd "$G" && RUSTFLAGS='-C linker=rust-lld -C link-self-contained=yes -C target-feature=+crt-static' \
  CARGO_TARGET_DIR=$W/cache/cargo-target cargo +1.98.1 build --manifest-path runtime/Cargo.toml --locked --release -p bridge-guest --target "$TARGET")
mkdir -p "$W/build/bridge-guest"
(cd "$G" && python3 runtime/artifact.py --target "$TARGET" --binary "$W/cache/cargo-target/$TARGET/release/bridge-guest" --out "$W/build/bridge-guest/provenance.json")
cp "$W/cache/cargo-target/$TARGET/release/bridge-guest" "$W/build/bridge-guest/bridge-guest"
test -z "$(git -C "$G" status --porcelain)"

step "kmx $KMX_REV"
git clone -q --filter=blob:none https://github.com/kaimahi-agents/kaimahi.git "$W/src/kaimahi"
git -C "$W/src/kaimahi" -c advice.detachedHead=false checkout -q "$KMX_REV"
mkdir -p "$W/build/kmx"
(cd "$W/src/kaimahi" && CGO_ENABLED=0 GOOS=linux GOARCH=$ARCH GOTOOLCHAIN=go1.26.10 go build -trimpath -ldflags='-s -w' -o "$W/build/kmx/kmx" ./cmd/kmx)
test -z "$(git -C "$W/src/kaimahi" status --porcelain)"
"$W/build/kmx/kmx" version | head -1
python3 -I "$HERE/extract_fixture.py" "$W/src/kaimahi" 3cb1f0df "$W/build/kmx-fixture"

step "OCI images ($ARCH)"
GOTOOLCHAIN=go1.26.10 GOBIN=$W/cache/bin go install github.com/google/go-containerregistry/cmd/crane@v0.20.2
PATH=$W/cache/bin:$PATH python3 -I "$HERE/fetch_oci.py" \
  --profile "$W/src/kaimahi/internal/kmx/app/offline_profiles/orka-3cb1f0df-native-v1.json" \
  --metadata "$W/build/kmx-fixture/metadata" --out "$W/dl/oci"

step "kind, kubectl, helm ($ARCH)"
mkdir -p "$W/dl/kind" "$W/dl/kubectl" "$W/dl/helm"
(cd "$W/dl/kind" && curl -sSfLO "https://github.com/kubernetes-sigs/kind/releases/download/v0.33.0/kind-linux-$ARCH" \
  && curl -sSfLO "https://github.com/kubernetes-sigs/kind/releases/download/v0.33.0/kind-linux-$ARCH.sha256sum" \
  && sha256sum -c "kind-linux-$ARCH.sha256sum")
(cd "$W/dl/kubectl" && curl -sSfLo kubectl "https://dl.k8s.io/release/v1.35.1/bin/linux/$ARCH/kubectl" \
  && echo "$(curl -sSfL "https://dl.k8s.io/release/v1.35.1/bin/linux/$ARCH/kubectl.sha256")  kubectl" | sha256sum -c -)
(cd "$W/dl/helm" && curl -sSfLO "https://get.helm.sh/helm-v3.20.0-linux-$ARCH.tar.gz" \
  && curl -sSfLO "https://get.helm.sh/helm-v3.20.0-linux-$ARCH.tar.gz.sha256sum" \
  && sha256sum -c "helm-v3.20.0-linux-$ARCH.tar.gz.sha256sum" \
  && mkdir x && tar -xzf "helm-v3.20.0-linux-$ARCH.tar.gz" -C x "linux-$ARCH/helm" && cp "x/linux-$ARCH/helm" helm)
chmod 755 "$W/dl/kind/kind-linux-$ARCH" "$W/dl/kubectl/kubectl"

step "Debian base $DEBIAN_BASE ($ARCH)"
BASE=debian-12-genericcloud-$ARCH-$DEBIAN_BASE.qcow2
mkdir -p "$W/dl/debian-base" "$W/build/base-meta"
(cd "$W/dl/debian-base" && curl -sSfLO "https://cloud.debian.org/images/cloud/bookworm/$DEBIAN_BASE/$BASE" \
  && curl -sSfL "https://cloud.debian.org/images/cloud/bookworm/$DEBIAN_BASE/SHA512SUMS" | grep " $BASE\$" | sha512sum -c -)
(cd "$W/build/base-meta" && guestfish --ro -a "$W/dl/debian-base/$BASE" -i download /var/lib/dpkg/status status)

step "Debian packages ($ARCH) at $SNAP"
KERNEL=$(python3 -c "import json,sys; k=json.load(open(sys.argv[1]))['arm64Kernel']; print(k['package']+'='+k['version'])" "$G/images/guest/versions.json")
EXTRA=""; [ "$ARCH" = arm64 ] && EXTRA=$KERNEL
mkdir -p "$W/dl/debs"
docker run --rm --platform "linux/$ARCH" -v "$W/build/base-meta/status:/base-status:ro" -v "$W/dl/debs:/out" \
  -e SNAP="$SNAP" -e EXTRA="$EXTRA" -e OWNER="$(id -u):$(id -g)" docker.io/library/debian:bookworm bash -euo pipefail -c '
rm -f /etc/apt/sources.list.d/*
for s in "debian $SNAP bookworm" "debian $SNAP bookworm-updates" "debian-security $SNAP bookworm-security" "debian $SNAP bookworm-backports"; do
  set -- $s; echo "deb [check-valid-until=no] https://snapshot.debian.org/archive/$1/$2 $3 main"; done > /etc/apt/sources.list
sed "s#https://#http://#" /etc/apt/sources.list > /tmp/http.list
apt-get -o Dir::Etc::SourceList=/tmp/http.list -o Acquire::Retries=5 update -qq
apt-get -o Dir::Etc::SourceList=/tmp/http.list install -y -qq --no-install-recommends ca-certificates >/dev/null
apt-get -o Acquire::Retries=5 update -qq
cp /base-status /var/lib/dpkg/status
apt-get -s install --no-install-recommends docker.io containerd jq $EXTRA | grep "^Inst"
apt-get -o Acquire::Retries=5 -o Dir::Cache::archives=/out install -y -qq --download-only --no-install-recommends docker.io containerd jq $EXTRA
rm -rf /out/partial /out/lock; chown -R "$OWNER" /out'
ls -l "$W/dl/debs"

step "lock and cache"
python3 -I "$HERE/make_lock.py" --guest-dir "$W/build/bridge-guest" --guest-commit "$GUEST_COMMIT" --out "$W/inputs"
(cd "$G" && python3 images/guest/lock.py validate --lock "$W/inputs/$ARCH.json" --mode source \
  && python3 images/guest/cache.py --lock "$W/inputs/$ARCH.json" --out "$W/build/cache" \
  && python3 images/guest/lock.py validate --lock "$W/build/cache/inputs.json" --mode source)

step "OS assembly"
start=$(date +%s)
(cd "$G" && LIBGUESTFS_BACKEND=direct python3 images/guest/build.py --lock "$W/build/cache/inputs.json" --out "$W/build/os")
echo "build.py: $(( $(date +%s) - start )) s"
DISK=$W/build/os/os.$IMAGE_FORMAT

step "boot assets"
start=$(date +%s)
(cd "$G" && LIBGUESTFS_BACKEND=direct python3 images/guest/boot_assets.py --lock "$W/build/cache/inputs.json" \
  --image "$DISK" --build-receipt "$W/build/os/build.json" --out "$W/build/boot-assets")
echo "boot_assets.py: $(( $(date +%s) - start )) s"

step "package"
python3 -I - "$W/build/cache/inputs.json" "$W/build/metadata.json" <<PY
import json, sys
lock = json.load(open(sys.argv[1]))
g = "$GUEST_COMMIT"
json.dump({"imageId": "demo-" + g[:8], "buildSourceCommit": g, "platform": "$IMAGE_PLATFORM", "architecture": "$ARCH",
           "format": "$IMAGE_FORMAT", "minimumHostVersion": "$MIN_HOST", "minimumAppVersion": "0.1.0",
           "stateCompatibilityId": "engineering-" + g[:8], "transportProtocolMajor": 1, "componentLock": lock},
          open(sys.argv[2], "w"), indent=2)
PY
(cd "$G" && python3 images/package.py --input "$DISK" --metadata "$W/build/metadata.json" \
  --build-receipt "$W/build/os/build.json" --boot-receipt "$W/build/boot-assets/boot-assets.json" \
  --kernel "$W/build/boot-assets/os.kernel" --initrd "$W/build/boot-assets/os.initrd" --out "$W/package" \
  && python3 images/package.py --verify "$W/package/manifest.json")
mkdir -p "$W/receipts"
cp "$W/build/os/build.json" "$W/build/boot-assets/boot-assets.json" "$W/build/metadata.json" "$W/inputs/$ARCH.json" "$W/receipts/"
ls -l "$W/package"; sha256sum "$W/package/manifest.json"
echo "::endgroup::"
