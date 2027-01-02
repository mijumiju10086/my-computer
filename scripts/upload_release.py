import argparse
import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
SERVER_PY = ROOT / "desktop" / "server.py"


def _read_version(version_arg: str = "") -> str:
    if version_arg.strip():
        return version_arg.strip().lstrip("v")
    head = SERVER_PY.read_text(encoding="utf-8", errors="ignore")[:8192]
    m = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', head)
    if not m:
        raise RuntimeError("Could not parse APP_VERSION from desktop/server.py")
    return m.group(1)


def _get_token() -> str:
    env_tok = os.environ.get("GITHUB_TOKEN", "").strip()
    if env_tok:
        return env_tok
    cred = subprocess.check_output(
        ["git", "credential", "fill"],
        input=b"protocol=https\nhost=github.com\n\n",
        timeout=15,
    ).decode("utf-8", errors="replace")
    pw_lines = [l.split("=", 1)[1].strip() for l in cred.splitlines() if l.startswith("password=")]
    if not pw_lines or not pw_lines[0]:
        raise RuntimeError("GitHub token not found in GITHUB_TOKEN or git credential helper")
    return pw_lines[0]


def verify_checksums_file(dist_dir: pathlib.Path, asset_names: list[str]) -> None:
    sums_path = dist_dir / "SHA256SUMS.txt"
    if not sums_path.is_file():
        raise RuntimeError(f"Missing checksum file: {sums_path}")
    entries: dict[str, str] = {}
    for raw_line in sums_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            raise RuntimeError(f"Malformed SHA256SUMS line: {raw_line}")
        digest, name = parts[0].upper(), parts[1].strip().lstrip("*")
        if not re.fullmatch(r"[0-9A-F]{64}", digest):
            raise RuntimeError(f"Invalid SHA256 digest in SHA256SUMS.txt for {name}: {digest}")
        if "/" in name or "\\" in name or ".." in name or pathlib.Path(name).name != name:
            raise RuntimeError(f"Invalid asset name in SHA256SUMS.txt: {name}")
        if name in entries:
            raise RuntimeError(f"Duplicate entry in SHA256SUMS.txt: {name}")
        entries[name] = digest
    expected_non_sum = [n for n in asset_names if n != "SHA256SUMS.txt"]
    missing = [n for n in expected_non_sum if n not in entries]
    if missing:
        raise RuntimeError(f"SHA256SUMS.txt missing entries: {', '.join(missing)}")
    extra = [n for n in entries if n not in expected_non_sum]
    if extra:
        raise RuntimeError(f"SHA256SUMS.txt contains unwhitelisted entries: {', '.join(sorted(extra))}")
    for name in expected_non_sum:
        fp = dist_dir / name
        if not fp.is_file():
            raise RuntimeError(f"Missing local release asset: {fp}")
        h = hashlib.sha256()
        with open(fp, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        actual = h.hexdigest().upper()
        if actual != entries[name]:
            raise RuntimeError(f"SHA256 mismatch for {name}: expected {entries[name]}, got {actual}")


def verify_dist_hygiene(dist_dir: pathlib.Path, allowed_names: list[str]) -> None:
    if not dist_dir.is_dir():
        raise RuntimeError(f"Missing dist directory: {dist_dir}")
    allowed_set = set(allowed_names)
    stray = sorted(p.name for p in dist_dir.iterdir() if p.is_file() and p.name not in allowed_set)
    if stray:
        raise RuntimeError(
            "dist/ contains stray or legacy files outside the release whitelist "
            f"(move them to dist/archive/): {', '.join(stray)}"
        )


def verify_git_release_state(root: pathlib.Path, ver: str) -> None:
    status = subprocess.check_output(
        ["git", "status", "--porcelain"],
        cwd=str(root),
        text=True,
        encoding="utf-8",
        errors="replace",
    ).strip()
    if status:
        raise RuntimeError(f"Working tree is not clean:\n{status}")
    head = subprocess.check_output(
        ["git", "rev-parse", "HEAD"],
        cwd=str(root),
        text=True,
        encoding="utf-8",
        errors="replace",
    ).strip()
    try:
        tag_commit = subprocess.check_output(
            ["git", "rev-list", "-n", "1", f"v{ver}"],
            cwd=str(root),
            text=True,
            encoding="utf-8",
            errors="replace",
        ).strip()
    except subprocess.CalledProcessError:
        raise RuntimeError(f"Git tag v{ver} does not exist") from None
    if head != tag_commit:
        raise RuntimeError(f"HEAD ({head}) does not match tag v{ver} ({tag_commit})")


def main() -> None:
    ap = argparse.ArgumentParser(description="Upload verified release assets to GitHub Releases")
    ap.add_argument("version", nargs="?", default="", help="Version (default: APP_VERSION from desktop/server.py)")
    ap.add_argument("--replace", action="store_true", help="Delete and replace existing assets of the same name")
    ap.add_argument("--skip-git-check", action="store_true", help="Skip clean-tree and HEAD==tag verification")
    args = ap.parse_args()

    ver = _read_version(args.version)
    dist_dir = ROOT / "dist"
    assets = [
        (f"MyComputer-v{ver}-win64.zip", dist_dir / f"MyComputer-v{ver}-win64.zip"),
        (f"MyComputer-Setup-v{ver}-win64.exe", dist_dir / f"MyComputer-Setup-v{ver}-win64.exe"),
        (f"MyComputer-v{ver}-android.apk", dist_dir / f"MyComputer-v{ver}-android.apk"),
        (f"MyComputer-v{ver}-harmony-release.zip", dist_dir / f"MyComputer-v{ver}-harmony-release.zip"),
        ("SHA256SUMS.txt", dist_dir / "SHA256SUMS.txt"),
    ]
    if not args.skip_git_check:
        verify_git_release_state(ROOT, ver)
    asset_names = [name for name, _ in assets]
    verify_dist_hygiene(dist_dir, asset_names)
    verify_checksums_file(dist_dir, asset_names)

    tok = _get_token()

    def req(
        url: str,
        data: bytes | None = None,
        method: str = "GET",
        ctype: str = "application/json",
        timeout: int = 60,
        retry_on_ambiguous_timeout: bool = True,
    ):
        last_err: Exception | None = None
        retry_codes = (429, 502, 503, 504) if retry_on_ambiguous_timeout else (429, 503)
        for attempt in range(3):
            r = urllib.request.Request(
                url,
                data=data,
                method=method,
                headers={
                    "Authorization": "Bearer " + tok,
                    "Accept": "application/vnd.github+json",
                    "Content-Type": ctype,
                    "User-Agent": "MyComputer-Release-Uploader",
                },
            )
            try:
                with urllib.request.urlopen(r, timeout=timeout) as resp:
                    raw = resp.read()
                    return json.loads(raw.decode("utf-8")) if raw else {}
            except urllib.error.HTTPError as exc:
                body = ""
                try:
                    body = exc.read(512).decode("utf-8", errors="replace").strip()
                except Exception:
                    pass
                if exc.code in retry_codes and attempt < 2:
                    time.sleep(2.0 * (attempt + 1))
                    last_err = exc
                    continue
                detail = f": {body}" if body else ""
                raise RuntimeError(f"GitHub API request failed ({method} HTTP {exc.code}){detail}") from None
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if retry_on_ambiguous_timeout and attempt < 2:
                    time.sleep(2.0 * (attempt + 1))
                    last_err = exc
                    continue
                raise RuntimeError(f"GitHub API network error ({method}): {exc}") from None
        raise RuntimeError(f"GitHub API request failed ({method}): {last_err}")

    rel = req(f"https://api.github.com/repos/mijumiju10086/my-computer/releases/tags/v{ver}")
    existing_by_name = {a["name"]: a for a in rel.get("assets", [])}
    print("release", rel["id"], list(existing_by_name.keys()))

    conflicts = [name for name, _ in assets if name in existing_by_name]
    if conflicts and not args.replace:
        print(
            "ERROR: release already contains asset(s): "
            + ", ".join(conflicts)
            + " (re-run with --replace to overwrite)",
            file=sys.stderr,
        )
        sys.exit(1)

    for name, path in assets:
        if name in existing_by_name and args.replace:
            asset_id = existing_by_name[name]["id"]
            req(
                f"https://api.github.com/repos/mijumiju10086/my-computer/releases/assets/{asset_id}",
                method="DELETE",
            )
            print(name, "deleted old asset", asset_id)
        with open(path, "rb") as fh:
            data = fh.read()
        up = rel["upload_url"].split("{")[0] + "?name=" + urllib.parse.quote(name, safe="")
        a = req(up, data, "POST", "application/octet-stream", timeout=300, retry_on_ambiguous_timeout=False)
        print(name, "uploaded", a["size"])


if __name__ == "__main__":
    main()
