"""Write a fresh bridge-guest-inputs/v2 lock directory for the next-guest image.

For the current versions.json pins (Orka 3cb1f0df, profile orka-3cb1f0df-native/v1, kmx 503b3ffc).
Every input file is hard-linked (never symlinked) from a verified download/build
into the new lock directory, or copied for host builder tools. Hashes are computed
from the actual bytes. Telegram and Teams get tiny placeholder OCI archives
(lock.py requires the roles; nothing stages them; FINDINGS.md #4).

Usage:
  python3 -I make_lock.py --guest-dir $W/build/bridge-guest-<c12> --guest-commit <full sha> --out $W/inputs-<label>
"""
import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
from pathlib import Path

W = Path(os.environ["W"])
ARCH = os.environ.get("ARCH", "arm64")
ORKA = "3cb1f0df36705af9ff81cb8b4e8a0f8d36ee6eea"
KMX_REVISION = "503b3ffcbdcc0a966e3b6de6235a8a98077b989e"
PROFILE = W / "src/kaimahi/internal/kmx/app/offline_profiles/orka-3cb1f0df-native-v1.json"
PROFILE_SHA = "20647cab1e653394fe7466608a08dd816f05d1a44bc8a8598fa478f7e20fc8f5"
CHART_SHA = "11cc020b923dd5bc810a6f3b97f236a6e3123ce8ad80791d912c0af760abcca8"
ARTIFACTS_SHA = "6f620c97411465b1f1559b57f6d279313894dcf0006ae25f8121e35afbb66080"
DEBIAN_BASE = "20261026-2643"
BASE_FILE = "debian-12-genericcloud-" + ARCH + "-20261026-2643.qcow2"
INPUTS = None


def sha(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def place(source, relative):
    target = INPUTS / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    os.link(source, target)
    return relative, sha(target)


def run(*argv):
    return subprocess.run(argv, check=True, capture_output=True, text=True).stdout.strip()


def placeholder(name):
    """Tiny valid OCI archive for a role the lock requires but nothing stages."""
    layer = ("bridge dev image placeholder for " + name + "; not an adapter image\n").encode()
    config = json.dumps({"architecture": ARCH, "os": "linux", "config": {"Labels": {
        "org.opencontainers.image.description": "placeholder: lock-only role, never staged"}},
        "rootfs": {"type": "layers", "diff_ids": ["sha256:" + hashlib.sha256(layer).hexdigest()]}},
        sort_keys=True, separators=(",", ":")).encode()
    manifest = json.dumps({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
        "config": {"mediaType": "application/vnd.oci.image.config.v1+json", "digest": "sha256:" + hashlib.sha256(config).hexdigest(), "size": len(config)},
        "layers": [{"mediaType": "application/vnd.oci.image.layer.v1.tar", "digest": "sha256:" + hashlib.sha256(layer).hexdigest(), "size": len(layer)}]},
        sort_keys=True, separators=(",", ":")).encode()
    digest = "sha256:" + hashlib.sha256(manifest).hexdigest()
    index = json.dumps({"schemaVersion": 2, "manifests": [{"mediaType": "application/vnd.oci.image.manifest.v1+json", "digest": digest, "size": len(manifest)}]}).encode()
    path = INPUTS / "components" / (name + ".placeholder.oci.tar")
    path.parent.mkdir(parents=True, exist_ok=True)
    entries = {"oci-layout": b'{"imageLayoutVersion":"1.0.0"}', "index.json": index}
    for blob in (manifest, config, layer):
        entries["blobs/sha256/" + hashlib.sha256(blob).hexdigest()] = blob
    with tarfile.open(path, "w", format=tarfile.PAX_FORMAT) as tar:
        for entry, data in entries.items():
            info = tarfile.TarInfo(entry)
            info.size, info.mode, info.mtime = len(data), 0o644, 0
            tar.addfile(info, io.BytesIO(data))
    return {"name": name, "repository": "localhost/bridge-dev-placeholder/" + name, "manifestDigest": digest,
            "configDigest": "sha256:" + hashlib.sha256(config).hexdigest(),
            "archive": "components/" + path.name, "archiveSha256": sha(path)}


def main():
    global INPUTS
    parser = argparse.ArgumentParser()
    parser.add_argument("--guest-dir", type=Path, required=True, help="directory holding bridge-guest and provenance.json")
    parser.add_argument("--guest-commit", required=True)
    parser.add_argument("--out", type=Path, required=True, help="new lock directory (must not exist)")
    parser.add_argument("--kmx", type=Path, default=W / "build/kmx/kmx")
    parser.add_argument("--oci", type=Path, default=W / "dl/oci")
    parser.add_argument("--fixture", type=Path, default=W / "build/kmx-fixture")
    args = parser.parse_args()
    INPUTS = args.out
    assert len(args.guest_commit) == 40, "full guest commit required"
    provenance = json.loads((args.guest_dir / "provenance.json").read_bytes())
    assert provenance["sourceCommit"] == args.guest_commit, "provenance sourceCommit differs from --guest-commit"
    assert provenance["binarySha256"] == sha(args.guest_dir / "bridge-guest"), "provenance binary hash mismatch"
    INPUTS.mkdir()

    profile = json.loads(PROFILE.read_bytes())
    assert sha(PROFILE) == PROFILE_SHA
    fetched = json.loads((args.oci / "components.json").read_text())
    components = []
    for name, record in sorted(fetched.items()):
        row = {k: v for k, v in record.items() if k in ("name", "repository", "manifestDigest", "configDigest", "indexDigest")}
        row["archive"], row["archiveSha256"] = place(args.oci / record["archive"], "components/" + name + ".oci.tar")
        assert row["archiveSha256"] == record["archiveSha256"]
        if "indexPath" in record:
            row["indexPath"], digest = place(args.oci / record["indexPath"], "components/" + name + "-index.json")
            assert "sha256:" + digest == record["indexDigest"]
        components.append(row)
    components += [placeholder("telegram"), placeholder("teams")]
    by_name = {c["name"]: c for c in components}
    node = by_name["kind-node"]
    node_ref = "kindest/node:bridge-" + node["manifestDigest"][7:23] + "-" + ARCH

    chart_path, chart_sha = place(args.fixture / "chart.tgz", "orka/chart.tgz")
    images_path, images_sha = place(args.fixture / "images.json", "orka/images.json")
    assert chart_sha == CHART_SHA and images_sha == ARTIFACTS_SHA

    kmx = args.kmx
    kmx_version = run(str(kmx), "version").splitlines()[0].split()[1]
    assert kmx_version.endswith("-" + KMX_REVISION[:12]), kmx_version
    install_rows = []
    oci_rows = {}
    for name in ("kind-node", "controller", "ai-worker", "general-worker", "publisher", "session-loader"):
        c = by_name[name]
        oci_rows[name] = {"indexPath": "oci/" + name + "-index.json", "indexDigest": c["indexDigest"],
                          "manifestPath": "oci/" + name + "-manifest.json", "manifestDigest": c["manifestDigest"],
                          "configPath": "oci/" + name + "-config.json", "configDigest": c["configDigest"]}
        if name != "kind-node":
            pin = profile["install"]["images"][name]
            assert pin["repository"] == c["repository"] and pin["indexDigest"] == c["indexDigest"]
            assert pin["platforms"][ARCH] == {"manifestDigest": c["manifestDigest"], "configDigest": c["configDigest"]}
            install_rows.append({"component": name, "repository": c["repository"], **oci_rows[name], "pullPolicy": "IfNotPresent"})
    assert profile["node"]["indexDigest"] == node["indexDigest"]
    assert profile["node"]["platforms"][ARCH] == {"manifestDigest": node["manifestDigest"], "configDigest": node["configDigest"]}
    enabled = "controller ai-worker general-worker publisher session-loader scm-egress-proxy store".split()
    disabled = ("acp-codex-runtime acp-claude-runtime acp-copilot-runtime acp-opencode-runtime provider-proxy toolboxes "
                "execution-workspace-dispatch substrate-mcp-tools connectors dashboard agent-hosts ingress").split()
    install = {"schemaVersion": "kmx-offline/v1", "profile": profile["profile"], "profileSha256": PROFILE_SHA,
               "platform": {"os": "linux", "architecture": ARCH},
               "kmx": {"version": kmx_version, "revision": KMX_REVISION, "sha256": sha(kmx)},
               "orka": {"mode": "source", "identity": ORKA},
               "chart": {"path": "chart.tgz", "sha256": chart_sha},
               "artifacts": {"path": "images.json", "sha256": images_sha},
               "node": {"localRef": node_ref, "repository": "kindest/node", **oci_rows["kind-node"]},
               "components": {**{n: True for n in enabled}, **{n: False for n in disabled}},
               "images": install_rows}
    (INPUTS / "orka").mkdir(exist_ok=True)
    (INPUTS / "orka/install.json").write_text(json.dumps(install, indent=2, sort_keys=True) + "\n")

    tools = []

    def tool(name, version, source, relative=None):
        path, digest = place(source, relative or ("tools/" + name))
        tools.append({"name": name, "version": version, "path": path, "sha256": digest})

    tool("kind", "v0.33.0", W / ("dl/kind/kind-linux-" + ARCH))
    tool("kubectl", "v1.35.1", W / "dl/kubectl/kubectl")
    tool("helm", "v3.20.0", W / "dl/helm/helm")
    tool("kmx", kmx_version, kmx)
    tools.append({"name": "kmx-offline-manifest", "version": "kmx-offline/v1", "path": "orka/install.json", "sha256": sha(INPUTS / "orka/install.json")})
    tools.append({"name": "orka-images", "version": ORKA, "path": images_path, "sha256": images_sha})
    tool("bridge-guest", args.guest_commit, args.guest_dir / "bridge-guest")
    tool("bridge-guest-provenance", args.guest_commit, args.guest_dir / "provenance.json")
    # Host builder and extraction tools: retained copies, installed-executable hashes.
    host = INPUTS / "builder"
    host.mkdir()
    for name in ("qemu-img", "guestfish", "virt-resize", "virt-customize", "readelf", "dpkg-query", "unmkinitramfs"):
        found = Path(shutil.which(name)).resolve()
        shutil.copyfile(found, host / name)
        version = run("dpkg-query", "-W", "-f=${Version}", "initramfs-tools-core") if name == "unmkinitramfs" else run(name, "--version")
        digest = sha(host / name)
        assert digest == sha(shutil.which(name)), name
        tools.append({"name": name, "version": version, "path": "builder/" + name, "sha256": digest})

    packages = [{"name": "debian-base", "version": DEBIAN_BASE}]
    base_path, base_sha = place(W / "dl/debian-base" / BASE_FILE, "debian/" + BASE_FILE)
    packages[0].update(path=base_path, sha256=base_sha)
    for deb in sorted((W / "dl/debs").glob("*.deb")):
        name, version, _ = deb.name.split("_")
        version = version.replace("%3a", ":")
        path, digest = place(deb, "debian/" + deb.name)
        packages.append({"name": name, "version": version, "path": path, "sha256": digest})

    lock = {"schemaVersion": "bridge-guest-inputs/v2", "architecture": ARCH, "sourceCommit": ORKA,
            "orka": {"mode": "source", "identity": ORKA, "chartPath": chart_path, "chartSha256": chart_sha},
            "components": components, "packages": packages, "tools": tools,
            "nodeLocalRef": node_ref, "kmxProfileSha256": PROFILE_SHA}
    (INPUTS / (ARCH + ".json")).write_text(json.dumps(lock, indent=2) + "\n")
    print(json.dumps({"lock": str(INPUTS / (ARCH + ".json")), "lockSha256": sha(INPUTS / (ARCH + ".json")),
                      "installJsonSha256": sha(INPUTS / "orka/install.json"), "components": len(components),
                      "packages": len(packages), "tools": len(tools), "nodeLocalRef": node_ref, "kmx": kmx_version,
                      "bridgeGuest": provenance["binarySha256"]}, indent=2))


if __name__ == "__main__":
    main()
