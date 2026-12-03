#!/usr/bin/env python3
"""Repin a Bridge checkout to a new pair of workspace images.

Run from the repository root of a clean checkout:

  python3 -I repin.py --windows NEW/manifest-windows-amd64.json --mac NEW/manifest-macos-arm64.json \
      --tag bridge-images-demo-<c8> --guest-commit <40-hex build commit>
  cargo +1.98.1 fmt --manifest-path app/src-tauri/Cargo.toml     # then commit: the pins
  python3 -I repin.py --rehost robert-cronin                       # only for fork-hosted images;
                                                                    # commit separately so it can be dropped

Pass the current images/release/<platform>.json for a platform that keeps its image; its assets
must then also be uploaded to the new release, since both platforms share one release URL.

It rewrites every pin site the app and its tests read:
  images/release/{macos-arm64,windows-amd64}.json   manifest bytes
  app/src-tauri/src/local_vm_image.rs               digests, release tag
  images/release-set.json                           imageRelease tag/title/sourceCommit, image digests
  app/src-tauri/src/catalog.rs                      FIRST_RUNS rekeyed (previous figures kept), IMAGE_BYTES
  app/src-tauri/src/setup.rs, workspace_fresh_tests.rs   installed OS and boot-file sizes
  app/src-tauri/src/local_vm_native_tests.rs        digests, disk bytes, state id
  images/test_candidate_apps.py                     release tag
  app/src-tauri/src/runtime/client.rs               MODEL_KEY_GUESTS gains the guest build
The previous image stays the predecessor with no target manifests, so a workspace made from it
is offered a fresh workspace, never an in-place OS swap (its journal input identity differs).
"""
import argparse, hashlib, json, re, sys
from pathlib import Path

PLATFORMS = ("macos-arm64", "windows-amd64")
OLD = {"macos-arm64": "f8c2d2b1423aa63b9f9b626eb428c944e5283277303872e47df655ee6064709e",
       "windows-amd64": "be18ce4298a22b28bec2de5776288726bc5bd020c2dc9a62c360fc256a9718e9"}
OLD_TAG = "bridge-images-preview-43e73491-r2"
OLD_STATE = "engineering-43e73491"


def sub_once(text, old, new, path):
    count = text.count(old)
    if count < 1:
        sys.exit(f"{path}: expected text not found: {old[:80]!r}")
    return text.replace(old, new)


def rehost(owner):
    """Point the download base (and its test) at OWNER/orka-bridge: a separate, droppable commit."""
    if not re.fullmatch(r"[A-Za-z0-9-]{1,39}", owner):
        sys.exit("invalid owner")
    root = Path.cwd()
    for name, old, new in (
            ("app/src-tauri/src/local_vm_image.rs",
             'format!("https://github.com/orka-agents/orka-bridge/releases/download/{release}/")',
             f'format!("https://github.com/{owner}/orka-bridge/releases/download/{{release}}/")'),
            ("app/src-tauri/src/local_vm_native_tests.rs",
             'format!("https://github.com/orka-agents/orka-bridge/releases/download/{tag}/");',
             f'format!("https://github.com/{owner}/orka-bridge/releases/download/{{tag}}/");')):
        f = root / name
        f.write_text(sub_once(f.read_text(), old, new, f))
    print(json.dumps({"downloadOwner": owner}))


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--rehost":
        return rehost(sys.argv[2])
    a = argparse.ArgumentParser()
    a.add_argument("--mac", type=Path, required=True)
    a.add_argument("--windows", type=Path, required=True)
    a.add_argument("--tag", required=True)
    a.add_argument("--guest-commit", required=True)
    o = a.parse_args()
    o.owner = "orka-agents"
    if not re.fullmatch(r"[0-9a-f]{40}", o.guest_commit):
        sys.exit("--guest-commit must be a full commit")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", o.tag) or not re.fullmatch(r"[A-Za-z0-9-]{1,39}", o.owner):
        sys.exit("invalid tag or owner")
    root = Path.cwd()
    raw = {"macos-arm64": o.mac.read_bytes(), "windows-amd64": o.windows.read_bytes()}
    man = {k: json.loads(v) for k, v in raw.items()}
    new = {k: hashlib.sha256(v).hexdigest() for k, v in raw.items()}
    states = {m["stateCompatibilityId"] for m in man.values()}
    sources = {m["buildSourceCommit"] for m in man.values()}
    for k, m in man.items():
        want = {"macos-arm64": ("macos", "arm64"), "windows-amd64": ("windows", "amd64")}[k]
        if (m["target"]["platform"], m["target"]["architecture"]) != want:
            sys.exit(f"{k}: manifest is for another target")
    changed = [k for k in PLATFORMS if new[k] != OLD[k]]
    if not changed:
        sys.exit("both manifests are the current pins; nothing to repin")
    for k in changed:
        if man[k]["buildSourceCommit"] != o.guest_commit:
            sys.exit(f"{k}: manifest buildSourceCommit {man[k]['buildSourceCommit']} is not --guest-commit")
        if man[k]["stateCompatibilityId"] == OLD_STATE:
            sys.exit(f"{k}: a new guest needs a new stateCompatibilityId")

    old_man = {k: json.loads((root / "images/release" / (k + ".json")).read_bytes()) for k in PLATFORMS}
    for k in PLATFORMS:
        if hashlib.sha256((root / "images/release" / (k + ".json")).read_bytes()).hexdigest() != OLD[k]:
            sys.exit(f"{k}: checkout is not at the expected current pins")
    for k in PLATFORMS:
        (root / "images/release" / (k + ".json")).write_bytes(raw[k])

    p = root / "app/src-tauri/src/local_vm_image.rs"
    t = p.read_text()
    head, sep, tail = t.partition("    let source = match target {")
    if not sep:
        sys.exit(f"{p}: shipping_image layout changed")
    for k in PLATFORMS:
        head = sub_once(head, f'"{OLD[k]}"', f'"{new[k]}"', p)
    head = sub_once(head, f'"{OLD_TAG}",\n    )?;', f'"{o.tag}",\n    )?;', p)
    t = head + sep + tail
    p.write_text(t)

    p = root / "images/release-set.json"
    rs = json.loads(p.read_text())
    commit = o.guest_commit
    rs["imageRelease"] = {"tag": o.tag, "title": "Bridge VM images — " + o.tag.removeprefix("bridge-images-"),
                          "sourceCommit": commit}
    for k in PLATFORMS:
        rs["images"][k]["manifestSha256"] = new[k]
    p.write_text(json.dumps(rs, indent=2, ensure_ascii=False) + "\n")

    p = root / "app/src-tauri/src/catalog.rs"
    t = p.read_text()
    start = t.index("const FIRST_RUNS")
    end = t.index("];", start) + 2
    rows = []
    for k in PLATFORMS:
        m = re.search(r'\(\s*"' + OLD[k] + r'",\s*([0-9_]+),\s*(Some\(\d+\)|None),?\s*\)', t[start:end])
        if m:
            # A new image keeps the previous image's figures until it is measured itself.
            rows.append(f'    (\n        "{new[k]}",\n        {m.group(1)},\n        {m.group(2)},\n    ),\n')
    count = len(rows)
    body = f"const FIRST_RUNS: [(&str, u64, Option<u64>); {count}] = [\n" + "".join(rows) + "];"
    t = t[:start] + body + t[end:]
    p.write_text(t)

    def us(n):
        return f"{n:,}".replace(",", "_")

    def boot(m):
        return m["directBoot"]["kernel"]["bytes"] + m["directBoot"]["initrd"]["bytes"]

    for k in changed:
        old_os, new_os = old_man[k]["artifact"]["uncompressedBytes"], man[k]["artifact"]["uncompressedBytes"]
        old_boot, new_boot = boot(old_man[k]), boot(man[k])
        for name, pairs in (("app/src-tauri/src/catalog.rs", [(f"Some({old_os})", f"Some({new_os})")]),
                            ("app/src-tauri/src/setup.rs", [(f"+ {us(old_os)} + {us(old_boot)}", f"+ {us(new_os)} + {us(new_boot)}"),
                                                            (f"{us(old_os)}),", f"{us(new_os)}),"),
                                                            (f"Some({us(old_man[k]['artifact']['compressedBytes'] + old_boot)})",
                                                             f"Some({us(man[k]['artifact']['compressedBytes'] + new_boot)})")]),
                            ("app/src-tauri/src/workspace_fresh_tests.rs", [(f"{us(old_os)},", f"{us(new_os)},")])):
            f = root / name
            s = f.read_text()
            for a, b in pairs:
                if old_os != new_os or old_boot != new_boot:
                    s = sub_once(s, a, b, f)
            f.write_text(s)

    p = root / "app/src-tauri/src/local_vm_native_tests.rs"
    t = p.read_text()
    disk = {"macos-arm64": 17179869184, "windows-amd64": 3765960704}
    for k in PLATFORMS:
        if new[k] != OLD[k]:
            old_row = f'"{OLD[k]}",\n                {disk[k]},'
            new_row = f'"{new[k]}",\n                {man[k]["artifact"]["uncompressedBytes"]},'
            t = sub_once(t, old_row, new_row, p)
    # The predecessor is still the published image; the profile is the new one.
    t = sub_once(t, "assert_eq!(predecessor.source.pin.manifest_sha256, digest);",
                 "assert_eq!(predecessor.source.pin.manifest_sha256, old_digest);", p)
    t = sub_once(t, "                format!(\"{:x}\", Sha256::digest(&predecessor.source.manifest)),\n                digest\n",
                 "                format!(\"{:x}\", Sha256::digest(&predecessor.source.manifest)),\n                old_digest\n", p)
    t = sub_once(t, "            let profile = shipping_image(target).expect(\"approved platform image\");",
                 "            let profile = shipping_image(target).expect(\"approved platform image\");\n"
                 "            let old_digest = match target {\n"
                 f"                ImageTarget::MacosArm64 => \"{OLD['macos-arm64']}\",\n"
                 f"                ImageTarget::WindowsAmd64 => \"{OLD['windows-amd64']}\",\n"
                 "            };", p)
    if len(states) == 1:
        expected_state = f'"{states.pop()}"'
    else:
        expected_state = ("match target {\n"
                          f'                    ImageTarget::MacosArm64 => "{man["macos-arm64"]["stateCompatibilityId"]}",\n'
                          f'                    ImageTarget::WindowsAmd64 => "{man["windows-amd64"]["stateCompatibilityId"]}",\n'
                          "                }")
    t = sub_once(t, f'resolved.identity().state_compatibility_id,\n                "{OLD_STATE}"',
                 f'resolved.identity().state_compatibility_id,\n                {expected_state}', p)
    p.write_text(t)

    p = root / "images/test_candidate_apps.py"
    p.write_text(sub_once(p.read_text(), f'"/{OLD_TAG}/"', f'"/{o.tag}/"', p))

    p = root / "app/src-tauri/src/runtime/client.rs"
    t = p.read_text()
    t = sub_once(t, "const MODEL_KEY_GUESTS: &[&str] = &[];",
                 f'const MODEL_KEY_GUESTS: &[&str] = &["{commit}"];', p)
    t = sub_once(t, "here once its guest handles keys; none of the pinned images does yet.",
                 "here once its guest handles keys.", p)
    p.write_text(t)
    print("now run: cargo +1.98.1 fmt --manifest-path app/src-tauri/Cargo.toml", file=sys.stderr)
    print(json.dumps({"digests": new, "tag": o.tag, "guest": commit,
                      "sources": sorted(sources), "unchanged": [k for k in PLATFORMS if k not in changed]}, indent=2))


if __name__ == "__main__":
    main()
