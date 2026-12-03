"""Fetch exact public image bytes and write single-platform OCI archives.

Pins come from the
kmx offline profile (six native roles) plus images/guest/lock.py MODEL_IMAGES
(Vekil, model launcher). Registry I/O goes through `crane` with an empty
DOCKER_CONFIG (anonymous). Every manifest/index is checked against its digest and
every blob against its descriptor digest and size before it is used. Blobs that
already exist with the right hash in --seed (the old kit's dl/oci) are hard-linked
instead of re-downloaded; they are re-hashed first.

Usage: python3 -I fetch_oci.py --profile PROFILE.json --metadata FIXTURE_META_DIR
                               --out NEW_DIR [--seed OLD_DL_OCI] [names...]
"""
import argparse
import hashlib
import io
import json
import os
import subprocess
import tarfile
from pathlib import Path

ARCH = os.environ.get("ARCH", "arm64")
ANON = os.environ["ANON_DOCKER_CONFIG"]
REGISTRY = {"docker.io/kindest/node": "index.docker.io/kindest/node",
            "kindest/node": "index.docker.io/kindest/node",
            "docker.io/library/busybox": "index.docker.io/library/busybox"}
# images/guest/lock.py MODEL_IMAGES for kmx 503b3ffcbdcc0a966e3b6de6235a8a98077b989e.
_MODEL = {
    "amd64": {"vekil": "sha256:b885b08ca26abb6362fee830cc683c255ec740da28ffcb48b711232ffebf2040",
              "model-launcher": "sha256:5624bb6777cf469b1fb50ae3f981b15d2715ee2fffaf20b9998cfb7843726835"},
    "arm64": {"vekil": "sha256:9c1788a001e9abac79286d5cb5ccf43cbce67fe9391f68fefc835cfce0947948",
              "model-launcher": "sha256:a4b7bbbb14a7e50bec3f6cbc4e2560c9b6792a7ae7062637bdfc25793817d4ff"},
}
MODEL_IMAGES = {"vekil": ("ghcr.io/sozercan/vekil", _MODEL[ARCH]["vekil"]),
                "model-launcher": ("docker.io/library/busybox", _MODEL[ARCH]["model-launcher"])}
# kmx profile image key -> Bridge lock role (identical names).
ROLES = ("controller", "ai-worker", "general-worker", "publisher", "session-loader")


def crane(*args):
    env = dict(os.environ, DOCKER_CONFIG=ANON)
    return subprocess.run(["crane", *args], check=True, capture_output=True, env=env).stdout


def sha(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def file_sha(path):
    with open(path, "rb") as stream:
        return "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()


def components(profile):
    node = profile["node"]
    rows = [("kind-node", "docker.io/kindest/node", node["indexDigest"],
             node["platforms"][ARCH]["manifestDigest"], node["platforms"][ARCH]["configDigest"])]
    for role in ROLES:
        image = profile["install"]["images"][role]
        rows.append((role, image["repository"], image["indexDigest"],
                     image["platforms"][ARCH]["manifestDigest"], image["platforms"][ARCH]["configDigest"]))
    for role, (repository, manifest) in MODEL_IMAGES.items():
        rows.append((role, repository, None, manifest, None))
    return rows


def fetch_blob(ref, descriptor, target, seed_dirs, stats):
    digest, size = descriptor["digest"], descriptor["size"]
    if target.exists() and target.stat().st_size == size and file_sha(target) == digest:
        return
    for seed in seed_dirs:
        candidate = seed / digest[7:]
        if candidate.is_file() and not candidate.is_symlink() and candidate.stat().st_size == size and file_sha(candidate) == digest:
            if target.exists():
                target.unlink()
            os.link(candidate, target)
            stats["linked"] += size
            return
    partial = target.with_suffix(".partial")
    env = dict(os.environ, DOCKER_CONFIG=ANON)
    with partial.open("wb") as stream:
        subprocess.run(["crane", "blob", ref + "@" + digest], check=True, stdout=stream, env=env)
    if file_sha(partial) != digest or partial.stat().st_size != size:
        raise SystemExit("blob mismatch " + ref + " " + digest)
    partial.replace(target)
    stats["downloaded"] += size


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--metadata", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--seed", type=Path)
    parser.add_argument("names", nargs="*")
    args = parser.parse_args()
    profile = json.loads(args.profile.read_bytes())
    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    records = {}
    stats = {"downloaded": 0, "linked": 0}
    only = set(args.names)
    for name, repository, index_digest, manifest_digest, config_digest in components(profile):
        if only and name not in only:
            continue
        ref = REGISTRY.get(repository, repository)
        work = out / name
        blobs = work / "blobs"
        blobs.mkdir(parents=True, exist_ok=True)
        seeds = [args.seed / name / "blobs"] if args.seed else []
        record = {"name": name, "repository": repository, "manifestDigest": manifest_digest}
        meta = args.metadata / (name + "-" + ARCH + "-")
        if index_digest:
            index_bytes = crane("manifest", ref + "@" + index_digest)
            assert sha(index_bytes) == index_digest, name + " index digest"
            index = json.loads(index_bytes)
            hits = [d for d in index["manifests"] if d["digest"] == manifest_digest
                    and d.get("platform", {}).get("os") == "linux" and d["platform"].get("architecture") == ARCH
                    and d["platform"].get("variant", "") in ("", "v8" if ARCH == "arm64" else "")]
            assert len(hits) == 1, name + " index membership"
            if Path(str(meta) + "index.json").exists():
                assert Path(str(meta) + "index.json").read_bytes() == index_bytes, name + " index differs from kmx fixture"
                record["fixtureChecked"] = True
            (work / (name + "-index.json")).write_bytes(index_bytes)
            record.update(indexDigest=index_digest, indexPath=name + "/" + name + "-index.json")
        manifest_bytes = crane("manifest", ref + "@" + manifest_digest)
        assert sha(manifest_bytes) == manifest_digest, name + " manifest digest"
        if Path(str(meta) + "manifest.json").exists():
            assert Path(str(meta) + "manifest.json").read_bytes() == manifest_bytes, name + " manifest differs from kmx fixture"
        manifest = json.loads(manifest_bytes)
        media = manifest.get("mediaType") or "application/vnd.oci.image.manifest.v1+json"
        if config_digest:
            assert manifest["config"]["digest"] == config_digest, name + " config pin"
        record["configDigest"] = manifest["config"]["digest"]
        for descriptor in [manifest["config"], *manifest["layers"]]:
            fetch_blob(ref, descriptor, blobs / descriptor["digest"][7:], seeds, stats)
        config_bytes = (blobs / manifest["config"]["digest"][7:]).read_bytes()
        if Path(str(meta) + "config.json").exists():
            assert Path(str(meta) + "config.json").read_bytes() == config_bytes, name + " config differs from kmx fixture"
        config = json.loads(config_bytes)
        assert config["architecture"] == ARCH and config["os"] == "linux", name + " platform"
        archive = work / (name + ".oci.tar")
        root = {"mediaType": media, "digest": manifest_digest, "size": len(manifest_bytes)}
        entries = [("oci-layout", json.dumps({"imageLayoutVersion": "1.0.0"}).encode()),
                   ("index.json", json.dumps({"schemaVersion": 2, "manifests": [root]}).encode()),
                   ("blobs/sha256/" + manifest_digest[7:], manifest_bytes)]
        with tarfile.open(archive, "w", format=tarfile.PAX_FORMAT) as tar:
            for entry, data in entries:
                info = tarfile.TarInfo(entry)
                info.size, info.mode = len(data), 0o644
                tar.addfile(info, io.BytesIO(data))
            seen = set()
            for descriptor in [manifest["config"], *manifest["layers"]]:
                if descriptor["digest"] in seen:
                    continue
                seen.add(descriptor["digest"])
                path = blobs / descriptor["digest"][7:]
                info = tarfile.TarInfo("blobs/sha256/" + descriptor["digest"][7:])
                info.size, info.mode = path.stat().st_size, 0o644
                with path.open("rb") as stream:
                    tar.addfile(info, stream)
        record["archiveSha256"] = file_sha(archive)[7:]
        record["archive"] = name + "/" + archive.name
        record["layers"] = len(manifest["layers"])
        record["blobBytes"] = sum(d["size"] for d in [manifest["config"], *manifest["layers"]])
        records[name] = record
        print(json.dumps(record), flush=True)
    existing = out / "components.json"
    merged = json.loads(existing.read_text()) if existing.exists() else {}
    merged.update(records)
    existing.write_text(json.dumps(merged, indent=2, sort_keys=True) + "\n")
    print(json.dumps(stats))


if __name__ == "__main__":
    main()
