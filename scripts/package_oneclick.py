"""Build the Lambda zips for cloudformation/feishu-sso.yaml and pin them in the template.

  scripts/build.sh && .venv/bin/python scripts/package_oneclick.py [VERSION]

Writes dist/lambda.zip (bridge + setup custom resources + dependencies, arm64) and dist/edge.zip
(Lambda@Edge body hash). Zips are reproducible (sorted entries, fixed timestamps), so rebuilding
unchanged code gives the same SHA-256. The template's Mappings.Artifacts get the new hashes and,
with VERSION (a git tag such as v1.0.1), CodeBaseUrl points at that tag. Commit dist/ and the
template, then tag the commit with VERSION and push the tag.
"""
import hashlib
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build" / "lambda"
DIST = ROOT / "dist"
TEMPLATE = ROOT / "cloudformation" / "feishu-sso.yaml"
SKIP = {"feishu_inbox_mcp", "feishu_idc_sync"}  # not used by this stack
STAMP = (1980, 1, 1, 0, 0, 0)


def _add(z: zipfile.ZipFile, path: Path, arc: str):
    info = zipfile.ZipInfo(arc, STAMP)
    info.external_attr = (0o755 if path.stat().st_mode & 0o111 else 0o644) << 16
    info.compress_type = zipfile.ZIP_DEFLATED
    z.writestr(info, path.read_bytes(), compresslevel=9)


def _files(base: Path):
    for p in sorted(base.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc":
            yield p


def build_zip(out: Path, sources: list[tuple[Path, str]]) -> str:
    out.parent.mkdir(exist_ok=True)
    entries = []
    for base, prefix in sources:
        for p in _files(base):
            rel = p.relative_to(base).as_posix()
            if rel.split("/")[0] in SKIP:
                continue
            entries.append((prefix + rel, p))
    with zipfile.ZipFile(out, "w") as z:
        for arc, p in sorted(entries):
            _add(z, p, arc)
    return hashlib.sha256(out.read_bytes()).hexdigest()


def main():
    if not (BUILD / "lxml").exists():
        sys.exit("run scripts/build.sh first")
    lam = build_zip(DIST / "lambda.zip", [(BUILD, ""), (ROOT / "src" / "deploy_custom", "deploy_custom/")])
    edge = build_zip(DIST / "edge.zip", [(ROOT / "src" / "edge_body_hash", "")])
    t = TEMPLATE.read_text()
    t = re.sub(r"(lambda: \{File: lambda\.zip, Sha256: )[0-9a-f]{64}", rf"\g<1>{lam}", t)
    t = re.sub(r"(edge: \{File: edge\.zip, Sha256: )[0-9a-f]{64}", rf"\g<1>{edge}", t)
    if len(sys.argv) > 1:
        t = re.sub(r"(quick-sso-feishu-aws-iam/)[^/\s]+(/dist)", rf"\g<1>{sys.argv[1]}\g<2>", t)
    TEMPLATE.write_text(t)
    for f in ("lambda.zip", "edge.zip"):
        print(f, (DIST / f).stat().st_size, "bytes")
    print("lambda", lam, "\nedge  ", edge)


if __name__ == "__main__":
    main()
