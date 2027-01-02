"""
Zero-dependency LAN Self-Signed TLS Certificate Generator & SHA-256 Fingerprint Manager.
- Windows: uses built-in PowerShell .NET CertificateRequest + pure-Python PKCS#1 DER encoder
  (works inside embedded Python 3.10 with zero third-party packages and zero openssl binary).
- macOS / Linux: falls back to system `openssl` CLI if available.
- Caches cert/key in DATA_DIR and regenerates automatically if missing or LAN IP set changes.
"""

from __future__ import annotations
import logging as _mc_logging
_mc_logger = _mc_logging.getLogger(__name__)

import base64
import hashlib
import ipaddress
import json
import os
import platform
import shutil
import ssl
import subprocess
import threading
import uuid
from typing import Iterable, List, Optional, Tuple

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _windows_system32_dir() -> str:
    """Return authoritative Windows System32 directory via GetSystemDirectoryW with safe fallback."""
    if os.name == "nt":
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(32768)
            n = ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf))
            if 0 < n < len(buf):
                val = buf.value.strip()
                if val:
                    return val
        except Exception as _exc:
            _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
    return os.path.join(os.environ.get("SystemRoot", "").strip() or r"C:\Windows", "System32")


def _windows_powershell_exe() -> str:
    return os.path.join(_windows_system32_dir(), "WindowsPowerShell", "v1.0", "powershell.exe")


def _der_len(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def _der_int(raw: bytes) -> bytes:
    raw = raw.lstrip(b"\x00") or b"\x00"
    if raw[0] & 0x80:
        raw = b"\x00" + raw
    return b"\x02" + _der_len(len(raw)) + raw


def _to_pem(tag: str, der: bytes) -> str:
    b64 = base64.b64encode(der).decode("ascii")
    lines = [b64[i : i + 64] for i in range(0, len(b64), 64)]
    return f"-----BEGIN {tag}-----\n" + "\n".join(lines) + f"\n-----END {tag}-----\n"


def _pem_cert_fingerprint(cert_pem_path: str) -> str:
    with open(cert_pem_path, "r", encoding="utf-8") as f:
        text = f.read()
    lines = [
        ln.strip()
        for ln in text.splitlines()
        if ln.strip() and not ln.strip().startswith("-----")
    ]
    der = base64.b64decode("".join(lines))
    return hashlib.sha256(der).hexdigest().upper()


def _clean_ips(lan_ips: Iterable[str]) -> List[str]:
    out: List[str] = ["127.0.0.1"]
    for raw in lan_ips:
        s = str(raw or "").strip()
        if not s:
            continue
        try:
            ip = ipaddress.ip_address(s)
            if ip.version == 4 and str(ip) not in out:
                out.append(str(ip))
        except ValueError:
            continue
    return sorted(set(out))


def _generate_windows_ps(cert_path: str, key_path: str, ips: List[str]) -> str:
    ip_lines = "\n".join(
        f'$san.AddIpAddress([System.Net.IPAddress]::Parse("{ip}"))' for ip in ips
    )
    ps = f"""
$rsa = [System.Security.Cryptography.RSA]::Create(2048)
$req = New-Object System.Security.Cryptography.X509Certificates.CertificateRequest("CN=MyComputer-LAN", $rsa, [System.Security.Cryptography.HashAlgorithmName]::SHA256, [System.Security.Cryptography.RSASignaturePadding]::Pkcs1)
$san = New-Object System.Security.Cryptography.X509Certificates.SubjectAlternativeNameBuilder
{ip_lines}
$san.AddDnsName("localhost")
$req.CertificateExtensions.Add($san.Build())
$now = [System.DateTimeOffset]::UtcNow
$cert = $req.CreateSelfSigned($now.AddDays(-1), $now.AddDays(3650))
$p = $rsa.ExportParameters($true)
$obj = @{{
  cert = [Convert]::ToBase64String($cert.Export([System.Security.Cryptography.X509Certificates.X509ContentType]::Cert))
  n = [Convert]::ToBase64String($p.Modulus)
  e = [Convert]::ToBase64String($p.Exponent)
  d = [Convert]::ToBase64String($p.D)
  p = [Convert]::ToBase64String($p.P)
  q = [Convert]::ToBase64String($p.Q)
  dp = [Convert]::ToBase64String($p.DP)
  dq = [Convert]::ToBase64String($p.DQ)
  iq = [Convert]::ToBase64String($p.InverseQ)
}}
$obj | ConvertTo-Json -Compress
"""
    ps_exe = _windows_powershell_exe()
    res = subprocess.run(
        [ps_exe, "-NoProfile", "-Command", ps],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        creationflags=_CREATE_NO_WINDOW,
    )
    if res.returncode != 0 or not res.stdout.strip():
        raise RuntimeError(f"PowerShell cert gen failed: {res.stderr.strip()[:200]}")
    data = json.loads(res.stdout.strip())
    cert_der = base64.b64decode(data["cert"])
    seq = b"".join(
        [
            _der_int(b"\x00"),
            _der_int(base64.b64decode(data["n"])),
            _der_int(base64.b64decode(data["e"])),
            _der_int(base64.b64decode(data["d"])),
            _der_int(base64.b64decode(data["p"])),
            _der_int(base64.b64decode(data["q"])),
            _der_int(base64.b64decode(data["dp"])),
            _der_int(base64.b64decode(data["dq"])),
            _der_int(base64.b64decode(data["iq"])),
        ]
    )
    key_der = b"\x30" + _der_len(len(seq)) + seq
    old_cert = None
    try:
        if os.path.isfile(cert_path):
            with open(cert_path, "rb") as _cf:
                old_cert = _cf.read()
    except OSError:
        old_cert = None
    _atomic_write_text(cert_path, _to_pem("CERTIFICATE", cert_der))
    try:
        _atomic_write_text(key_path, _to_pem("RSA PRIVATE KEY", key_der), restrict_acl=True)
    except Exception:
        if old_cert is not None:
            _rb_tmp = f"{cert_path}.rb.{os.getpid()}.tmp"
            try:
                with open(_rb_tmp, "wb") as _rf:
                    _rf.write(old_cert)
                os.replace(_rb_tmp, cert_path)
            except Exception as rb_exc:
                _mc_logger.warning("rollback of %s failed after key write error: %s", cert_path, rb_exc)
                try:
                    if os.path.isfile(_rb_tmp):
                        os.unlink(_rb_tmp)
                except OSError as _tmp_exc:
                    _mc_logger.debug("cleanup of %s failed: %s", _rb_tmp, _tmp_exc)
        else:
            try:
                if os.path.isfile(cert_path):
                    os.unlink(cert_path)
            except Exception as ul_exc:
                _mc_logger.warning("cleanup of orphan %s failed after key write error: %s", cert_path, ul_exc)
        raise
    return hashlib.sha256(cert_der).hexdigest().upper()


def _restrict_private_key_permissions(path: str) -> bool:
    try:
        if os.name == "nt":
            user = os.environ.get("USERNAME", "").strip()
            domain = os.environ.get("USERDOMAIN", "").strip()
            principal = f"{domain}\\{user}" if (domain and user) else user
            if not principal:
                print(f"[tls_cert] error: empty principal, refusing ACL fail-open on {path}", flush=True)
                return False
            icacls_exe = os.path.join(_windows_system32_dir(), "icacls.exe")
            if not os.path.isfile(icacls_exe):
                print(f"[tls_cert] error: missing System32 icacls.exe at {icacls_exe}", flush=True)
                return False
            res = subprocess.run(
                [
                    icacls_exe,
                    path,
                    "/inheritance:r",
                    "/grant:r",
                    f"{principal}:(F)",
                    "*S-1-5-32-544:(F)",
                    "*S-1-5-18:(F)",
                ],
                capture_output=True,
                timeout=5,
                creationflags=_CREATE_NO_WINDOW,
            )
            if res.returncode != 0:
                print(f"[tls_cert] error: failed to restrict ACL on {path} (exit={res.returncode})", flush=True)
                return False
            return True
        else:
            os.chmod(path, 0o600)
            return True
    except Exception as exc:
        print(f"[tls_cert] error: key ACL restriction failed: {exc}", flush=True)
        return False


def _atomic_write_text(path: str, content: str, restrict_acl: bool = False) -> None:
    tmp = f"{path}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    try:
        if restrict_acl and os.name != "nt":
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
        else:
            if restrict_acl and os.name == "nt":
                # Pre-create empty temp file and tighten ACL before writing secret material (fail-closed)
                with open(tmp, "wb"):
                    pass
                if not _restrict_private_key_permissions(tmp):
                    raise PermissionError(f"Failed to restrict private key ACL on {tmp}")
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
            if restrict_acl and not _restrict_private_key_permissions(tmp):
                raise PermissionError(f"Failed to re-verify private key ACL on {tmp}")
        os.replace(tmp, path)
        if restrict_acl and not _restrict_private_key_permissions(path):
            raise PermissionError(f"Failed to enforce private key ACL on {path}")
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)


def _generate_openssl(cert_path: str, key_path: str, ips: List[str]) -> str:
    import secrets

    openssl_bin = shutil.which("openssl")
    if not openssl_bin:
        raise RuntimeError("openssl binary not found")
    san = ",".join([f"IP:{ip}" for ip in ips] + ["DNS:localhost"])
    tag = f".{os.getpid()}.{secrets.token_hex(6)}.tmp"
    key_tmp = key_path + tag
    cert_tmp = cert_path + tag
    key_bak = key_path + tag + ".bak"
    run_kwargs: dict = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 20,
    }
    if os.name != "nt":
        run_kwargs["preexec_fn"] = lambda: os.umask(0o077)
    try:
        res = subprocess.run(
            [
                openssl_bin,
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-keyout",
                key_tmp,
                "-out",
                cert_tmp,
                "-days",
                "3650",
                "-subj",
                "/CN=MyComputer-LAN",
                "-addext",
                f"subjectAltName={san}",
            ],
            **run_kwargs,
        )
        if res.returncode != 0:
            raise RuntimeError(f"openssl cert gen failed: {res.stderr.strip()[:200]}")
        if not _restrict_private_key_permissions(key_tmp):
            raise PermissionError("failed to restrict TLS private key permissions (fail-closed)")
        fp = _pem_cert_fingerprint(cert_tmp)
        had_prev_key = os.path.exists(key_path)
        if had_prev_key:
            fd_bak = os.open(key_bak, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd_bak)
            if not _restrict_private_key_permissions(key_bak):
                raise PermissionError("failed to restrict TLS private key backup permissions (fail-closed)")
            with open(key_path, "rb") as f_src, open(key_bak, "wb") as f_dst:
                shutil.copyfileobj(f_src, f_dst)
        os.replace(key_tmp, key_path)
        try:
            os.replace(cert_tmp, cert_path)
        except Exception:
            if had_prev_key and os.path.exists(key_bak):
                try:
                    os.replace(key_bak, key_path)
                except OSError as _exc:
                    _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
            elif os.path.exists(key_path):
                try:
                    os.unlink(key_path)
                except OSError as _exc:
                    _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
            raise
        return fp
    finally:
        for p_clean in (key_tmp, cert_tmp, key_bak):
            try:
                if os.path.exists(p_clean):
                    os.unlink(p_clean)
            except OSError as _exc:
                _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)


def ensure_lan_tls_cert(
    data_dir: str, lan_ips: Iterable[str]
) -> Tuple[Optional[str], Optional[str], str]:
    """Ensure a valid LAN self-signed cert/key exists in data_dir. Returns (cert_path, key_path, sha256_fp)."""
    ips = _clean_ips(lan_ips)
    cert_path = os.path.join(data_dir, "lan_server.crt")
    key_path = os.path.join(data_dir, "lan_server.key")
    meta_path = os.path.join(data_dir, "lan_cert_meta.json")

    if os.path.isfile(cert_path) and os.path.isfile(key_path):
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                meta = json.load(f)
            now_ts = __import__("time").time()
            expires_at = float(meta.get("expiresAt", 0) or 0) if isinstance(meta, dict) else 0
            not_expiring = (expires_at == 0) or (expires_at - now_ts > 30 * 86400)
            if isinstance(meta, dict) and not_expiring and set(ips).issubset(set(meta.get("ips") or [])):
                fp = _pem_cert_fingerprint(cert_path)
                # Verify loadable before returning
                ctx = build_tls_server_context(cert_path, key_path)
                if ctx is not None:
                    return cert_path, key_path, fp
        except Exception as _exc:
            _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)

    try:
        os.makedirs(data_dir, exist_ok=True)
        if platform.system() == "Windows":
            fp = _generate_windows_ps(cert_path, key_path, ips)
        else:
            fp = _generate_openssl(cert_path, key_path, ips)
        try:
            now_ts = __import__("time").time()
            _atomic_write_text(
                meta_path,
                json.dumps(
                    {"ips": ips, "sha256": fp, "createdAt": int(now_ts), "expiresAt": int(now_ts + 3650 * 86400)},
                    indent=2,
                ),
            )
        except Exception as _exc:
            _mc_logger.debug("suppressed %s: %s", type(_exc).__name__, _exc)
        return cert_path, key_path, fp
    except Exception as _exc:
        _mc_logger.warning("ensure_lan_tls_cert failed: %s: %s", type(_exc).__name__, _exc)
        return None, None, ""


def build_tls_server_context(cert_path: str, key_path: str) -> Optional[ssl.SSLContext]:
    try:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        if hasattr(ssl, "TLSVersion"):
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(certfile=cert_path, keyfile=key_path)
        return ctx
    except Exception as _exc:
        _mc_logger.warning("build_tls_server_context failed: %s: %s", type(_exc).__name__, _exc)
        return None
