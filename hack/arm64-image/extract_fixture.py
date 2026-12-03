"""Restore the retained chart and published images.json for a kmx source profile.

Follows kaimahi docs/kmx.md "Source-packaged restricted profile": decode the
base64 chart chunks from the retained install fixture without repackaging, and
copy the byte-for-byte published descriptor. Also writes the fixture's retained
OCI index/manifest/config metadata (used later to cross-check registry bytes).

Usage: python3 -I extract_fixture.py KAIMAHI_CHECKOUT KEY OUT_DIR
"""
import base64
import hashlib
import json
import sys
from pathlib import Path

VERSIONS_PINS = {
    "3cb1f0df": {
        "profileSha256": "20647cab1e653394fe7466608a08dd816f05d1a44bc8a8598fa478f7e20fc8f5",
        "chartSha256": "11cc020b923dd5bc810a6f3b97f236a6e3123ce8ad80791d912c0af760abcca8",
        "artifactsSha256": "6f620c97411465b1f1559b57f6d279313894dcf0006ae25f8121e35afbb66080",
        "orkaSource": "3cb1f0df36705af9ff81cb8b4e8a0f8d36ee6eea",
    },
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def main():
    src, key, out = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
    pins = VERSIONS_PINS[key]
    app = src / "internal/kmx/app"
    profile_bytes = (app / f"offline_profiles/orka-{key}-native-v1.json").read_bytes()
    assert sha(profile_bytes) == pins["profileSha256"], "profile hash"
    profile = json.loads(profile_bytes)
    fixture = json.loads((app / f"testdata/offline-{key[:4]}-install.json").read_text())
    chart = b"".join(base64.b64decode(chunk, validate=True) for chunk in fixture["chartChunks"])
    assert sha(chart) == profile["install"]["chart"]["sha256"] == pins["chartSha256"], "chart hash"
    images = (app / f"testdata/offline-{key[:4]}-images.json").read_bytes()
    assert sha(images) == profile["install"]["artifacts"]["sha256"] == pins["artifactsSha256"], "images.json hash"
    assert fixture["files"]["images.json"].encode() == images, "fixture images.json differs from testdata copy"
    descriptor = json.loads(images)
    assert descriptor.get("sourceSHA") == pins["orkaSource"], "descriptor sourceSHA"
    out.mkdir(parents=True)
    with (out / "chart.tgz").open("xb") as stream:
        stream.write(chart)
    with (out / "images.json").open("xb") as stream:
        stream.write(images)
    meta = out / "metadata"
    meta.mkdir()
    for name, text in fixture["files"].items():
        if name == "images.json":
            continue
        with (meta / name).open("xb") as stream:
            stream.write(text.encode())
    print(json.dumps({"profileSha256": sha(profile_bytes), "chartSha256": sha(chart), "chartBytes": len(chart),
                      "artifactsSha256": sha(images), "sourceSHA": descriptor["sourceSHA"],
                      "metadataFiles": len(fixture["files"]) - 1}, indent=2))


if __name__ == "__main__":
    main()
