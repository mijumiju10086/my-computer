import json
import os
import pathlib
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
SERVER_PY = ROOT / "desktop" / "server.py"


def _read_version() -> str:
    if len(sys.argv) > 1 and sys.argv[1].strip():
        return sys.argv[1].strip().lstrip("v")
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


def main() -> None:
    ver = _read_version()
    tok = _get_token()

    def req(url: str, data: bytes | None = None, method: str = "GET", ctype: str = "application/json"):
        r = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers={
                "Authorization": "Bearer " + tok,
                "Accept": "application/vnd.github+json",
                "Content-Type": ctype,
            },
        )
        try:
            with urllib.request.urlopen(r, timeout=60) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"GitHub API request failed ({method} HTTP {exc.code})") from None

    rel = req(f"https://api.github.com/repos/mijumiju10086/my-computer/releases/tags/v{ver}")
    print("release", rel["id"], [a["name"] for a in rel["assets"]])
    dist_dir = ROOT / "dist"
    assets = [
        (f"MyComputer-v{ver}-win64.zip", dist_dir / f"MyComputer-v{ver}-win64.zip"),
        (f"MyComputer-Setup-v{ver}-win64.exe", dist_dir / f"MyComputer-Setup-v{ver}-win64.exe"),
        (f"MyComputer-v{ver}-android.apk", dist_dir / f"MyComputer-v{ver}-android.apk"),
        (f"MyComputer-v{ver}-harmony-release.zip", dist_dir / f"MyComputer-v{ver}-harmony-release.zip"),
        ("SHA256SUMS.txt", dist_dir / "SHA256SUMS.txt"),
    ]
    missing = [name for name, path in assets if not any(a["name"] == name for a in rel["assets"]) and not path.is_file()]
    if missing:
        print("ERROR: missing required release asset(s) locally:", ", ".join(missing), file=sys.stderr)
        sys.exit(1)
    for name, path in assets:
        if any(a["name"] == name for a in rel["assets"]):
            print(name, "exists")
            continue
        with open(path, "rb") as fh:
            data = fh.read()
        up = rel["upload_url"].split("{")[0] + "?name=" + urllib.parse.quote(name, safe="")
        a = req(up, data, "POST", "application/octet-stream")
        print(name, "uploaded", a["size"])


if __name__ == "__main__":
    main()
