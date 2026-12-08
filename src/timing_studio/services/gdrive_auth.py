"""Google Drive OAuth 2.0 Desktop (PKCE) authentication with Windows DPAPI token protection."""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import sys
import threading
import time
from urllib.parse import parse_qs, urlencode, urlparse
import webbrowser
import requests

DRIVE_FILE_SCOPE = "https://www.googleapis.com/auth/drive.file"
DEFAULT_AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"
REVOKE_URI = "https://oauth2.googleapis.com/revoke"
DRIVE_ABOUT_URI = "https://www.googleapis.com/drive/v3/about"

_DPAPI_PREFIX = b"DPAPI1:"
_PLAIN_PREFIX = b"PLAIN1:"


class GDriveAuthError(RuntimeError):
    """Raised when Google Drive OAuth credentials are missing, invalid, or expired."""


@dataclass(slots=True)
class OAuthClientConfig:
    """Parsed Google OAuth 2.0 Desktop client credentials."""

    client_id: str
    client_secret: str
    auth_uri: str = DEFAULT_AUTH_URI
    token_uri: str = DEFAULT_TOKEN_URI


@dataclass(slots=True)
class OAuthTokenData:
    """Persisted OAuth token bundle (stored encrypted outside SQLite)."""

    access_token: str
    refresh_token: str = ""
    expires_at: float = 0.0
    scope: str = DRIVE_FILE_SCOPE
    token_type: str = "Bearer"
    account_email: str = ""
    account_name: str = ""


def parse_drive_folder_id(raw_value: str) -> str:
    """Extract a Google Drive folder ID from a raw ID or full Drive share URL."""
    text = (raw_value or "").strip()
    if not text:
        return ""
    if "://" not in text and "/" not in text and "?" not in text:
        return text
    match = re.search(r"/folders/([A-Za-z0-9_-]{10,})", text)
    if match:
        return match.group(1)
    parsed = urlparse(text)
    qs = parse_qs(parsed.query)
    if "id" in qs and qs["id"]:
        return qs["id"][0].strip()
    return text


def load_client_secret(path: str | Path) -> OAuthClientConfig:
    """Load and validate Google OAuth client_secret.json (installed/desktop format)."""
    file_path = Path(path)
    if not file_path.is_file():
        raise GDriveAuthError(f"File client_secret.json tidak ditemukan: {file_path}")
    try:
        raw = json.loads(file_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise GDriveAuthError(f"Format client_secret.json tidak valid: {exc}") from exc

    section = raw.get("installed") or raw.get("web") or raw
    if not isinstance(section, dict):
        raise GDriveAuthError("Struktur client_secret.json tidak memiliki objek 'installed'.")
    client_id = str(section.get("client_id", "")).strip()
    client_secret = str(section.get("client_secret", "")).strip()
    if not client_id:
        raise GDriveAuthError("Field 'client_id' kosong pada client_secret.json.")
    return OAuthClientConfig(
        client_id=client_id,
        client_secret=client_secret,
        auth_uri=str(section.get("auth_uri", DEFAULT_AUTH_URI)).strip() or DEFAULT_AUTH_URI,
        token_uri=str(section.get("token_uri", DEFAULT_TOKEN_URI)).strip() or DEFAULT_TOKEN_URI,
    )


def _b64url_nopad(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def generate_pkce_pair() -> tuple[str, str]:
    """Generate RFC 7636 PKCE (code_verifier, S256 code_challenge)."""
    verifier = _b64url_nopad(secrets.token_bytes(48))
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = _b64url_nopad(digest)
    return verifier, challenge


# --- Windows DPAPI token encryption (current user scope, zero extra deps) ---
class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_byte)),
    ]


def _dpapi_protect(plaintext: bytes) -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(plaintext, len(plaintext))
    in_blob = _DataBlob(
        cbData=len(plaintext),
        pbData=ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)),
    )
    out_blob = _DataBlob()
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "RoutimesVisionIdGDrive",
        None,
        None,
        None,
        0x01,  # CRYPTPROTECT_UI_FORBIDDEN
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError("Windows DPAPI CryptProtectData failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(ciphertext: bytes) -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(ciphertext, len(ciphertext))
    in_blob = _DataBlob(
        cbData=len(ciphertext),
        pbData=ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)),
    )
    out_blob = _DataBlob()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        0x01,  # CRYPTPROTECT_UI_FORBIDDEN
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError("Windows DPAPI CryptUnprotectData failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def protect_token_bytes(plaintext: bytes) -> bytes:
    """Encrypt token JSON bytes using Windows DPAPI (or fallback header on non-Windows)."""
    if sys.platform == "win32":
        return _DPAPI_PREFIX + _dpapi_protect(plaintext)
    return _PLAIN_PREFIX + plaintext


def unprotect_token_bytes(blob: bytes) -> bytes:
    """Decrypt protected token bytes back into UTF-8 JSON bytes."""
    if blob.startswith(_DPAPI_PREFIX):
        if sys.platform != "win32":
            raise GDriveAuthError("Token DPAPI hanya bisa dibaca pada akun Windows yang sama.")
        return _dpapi_unprotect(blob[len(_DPAPI_PREFIX) :])
    if blob.startswith(_PLAIN_PREFIX):
        return blob[len(_PLAIN_PREFIX) :]
    return blob


def default_token_path(db_path: str | Path) -> Path:
    """Place encrypted token next to DB inside a dedicated .secrets folder (never inside SQLite)."""
    return Path(db_path).resolve().parent / ".secrets" / "gdrive_token.bin"


class GDriveAuthManager:
    """Manages Google Drive OAuth 2.0 interactive login, refresh, and secure token persistence."""

    def __init__(
        self,
        token_path: str | Path,
        session: requests.Session | None = None,
    ) -> None:
        self.token_path = Path(token_path)
        self._http = session or requests.Session()
        self._lock = threading.RLock()

    def has_token(self) -> bool:
        return self.token_path.is_file() and self.token_path.stat().st_size > 0

    def save_token(self, token: OAuthTokenData) -> None:
        payload = json.dumps(
            {
                "access_token": token.access_token,
                "refresh_token": token.refresh_token,
                "expires_at": float(token.expires_at),
                "scope": token.scope,
                "token_type": token.token_type,
                "account_email": token.account_email,
                "account_name": token.account_name,
            },
            ensure_ascii=False,
        ).encode("utf-8")
        encrypted = protect_token_bytes(payload)
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.token_path.with_suffix(".tmp")
        tmp.write_bytes(encrypted)
        if sys.platform != "win32":
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
        tmp.replace(self.token_path)

    def load_token(self) -> OAuthTokenData | None:
        if not self.has_token():
            return None
        try:
            raw = unprotect_token_bytes(self.token_path.read_bytes())
            data = json.loads(raw.decode("utf-8"))
            return OAuthTokenData(
                access_token=str(data.get("access_token", "")),
                refresh_token=str(data.get("refresh_token", "")),
                expires_at=float(data.get("expires_at", 0.0)),
                scope=str(data.get("scope", DRIVE_FILE_SCOPE)),
                token_type=str(data.get("token_type", "Bearer")),
                account_email=str(data.get("account_email", "")),
                account_name=str(data.get("account_name", "")),
            )
        except Exception:
            return None

    def clear_token(self) -> None:
        with self._lock:
            if self.token_path.exists():
                try:
                    self.token_path.unlink()
                except OSError:
                    pass

    def sign_out(self) -> None:
        """Best-effort token revocation with Google, then remove local encrypted token."""
        with self._lock:
            tok = self.load_token()
            if tok is not None:
                revoke_target = tok.refresh_token or tok.access_token
                if revoke_target:
                    try:
                        self._http.post(
                            REVOKE_URI,
                            params={"token": revoke_target},
                            timeout=8.0,
                        )
                    except Exception:
                        pass
            self.clear_token()

    def fetch_account_info(self, access_token: str) -> dict[str, object]:
        """Fetch Drive user email, display name, and storage quota using drive.file scope."""
        resp = self._http.get(
            DRIVE_ABOUT_URI,
            params={"fields": "user(emailAddress,displayName),storageQuota(limit,usage)"},
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=15.0,
        )
        if resp.status_code != 200:
            raise GDriveAuthError(
                f"Gagal mengambil info akun Google Drive (HTTP {resp.status_code}): {resp.text[:200]}"
            )
        return resp.json()

    def authorize_interactive(
        self,
        client_secret_path: str | Path,
        timeout_sec: float = 180.0,
        cancel_event: threading.Event | None = None,
        open_browser: bool = True,
    ) -> OAuthTokenData:
        """Run loopback OAuth 2.0 PKCE flow on 127.0.0.1 and save encrypted token."""
        cfg = load_client_secret(client_secret_path)
        state = secrets.token_urlsafe(24)
        verifier, challenge = generate_pkce_pair()

        callback_result: dict[str, str] = {}
        callback_ready = threading.Event()

        class _OAuthCallbackHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                params = parse_qs(parsed.query)
                callback_result["code"] = (params.get("code") or [""])[0]
                callback_result["state"] = (params.get("state") or [""])[0]
                callback_result["error"] = (params.get("error") or [""])[0]
                ok = bool(callback_result["code"]) and not callback_result["error"]
                body = (
                    "<html><body style='font-family:Segoe UI,sans-serif;padding:32px;'>"
                    + (
                        "<h2>Login Google Drive Berhasil</h2>"
                        "<p>Anda dapat menutup tab browser ini dan kembali ke "
                        "<b>ROUTIMES VISION ID</b>.</p>"
                        if ok
                        else "<h2>Login Dibatalkan / Gagal</h2>"
                        f"<p>Error: {callback_result['error'] or 'unknown'}</p>"
                    )
                    + "</body></html>"
                ).encode("utf-8")
                self.send_response(200 if ok else 400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                callback_ready.set()

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                return

        server = HTTPServer(("127.0.0.1", 0), _OAuthCallbackHandler)
        server.timeout = 0.4
        port = int(server.server_address[1])
        redirect_uri = f"http://127.0.0.1:{port}"

        auth_url = f"{cfg.auth_uri}?" + urlencode(
            {
                "client_id": cfg.client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": DRIVE_FILE_SCOPE,
                "access_type": "offline",
                "prompt": "consent",
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )

        if open_browser:
            webbrowser.open(auth_url, new=1, autoraise=True)

        deadline = time.monotonic() + max(15.0, float(timeout_sec))
        try:
            while not callback_ready.is_set():
                if cancel_event is not None and cancel_event.is_set():
                    raise GDriveAuthError("Login Google Drive dibatalkan oleh pengguna.")
                if time.monotonic() > deadline:
                    raise GDriveAuthError("Waktu tunggu login Google Drive habis (timeout).")
                server.handle_request()
        finally:
            server.server_close()

        if callback_result.get("error"):
            raise GDriveAuthError(f"OAuth ditolak Google: {callback_result['error']}")
        if callback_result.get("state") != state:
            raise GDriveAuthError("OAuth state mismatch (keamanan callback gagal).")
        code = callback_result.get("code", "")
        if not code:
            raise GDriveAuthError("Authorization code tidak diterima dari Google.")

        form = {
            "client_id": cfg.client_id,
            "code": code,
            "code_verifier": verifier,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
        }
        if cfg.client_secret:
            form["client_secret"] = cfg.client_secret

        resp = self._http.post(cfg.token_uri, data=form, timeout=20.0)
        if resp.status_code != 200:
            raise GDriveAuthError(
                f"Penukaran token Google gagal (HTTP {resp.status_code}): {resp.text[:250]}"
            )
        tdata = resp.json()
        access_token = str(tdata.get("access_token", ""))
        if not access_token:
            raise GDriveAuthError("Google tidak mengembalikan access_token.")

        expires_in = float(tdata.get("expires_in", 3600))
        token = OAuthTokenData(
            access_token=access_token,
            refresh_token=str(tdata.get("refresh_token", "")),
            expires_at=time.time() + expires_in,
            scope=str(tdata.get("scope", DRIVE_FILE_SCOPE)),
            token_type=str(tdata.get("token_type", "Bearer")),
        )
        try:
            about = self.fetch_account_info(token.access_token)
            user = about.get("user") or {}
            if isinstance(user, dict):
                token.account_email = str(user.get("emailAddress", ""))
                token.account_name = str(user.get("displayName", ""))
        except Exception:
            pass

        with self._lock:
            self.save_token(token)
        return token

    def get_valid_access_token(self, client_secret_path: str | Path) -> str:
        """Return a valid access token, automatically refreshing when near expiry."""
        with self._lock:
            tok = self.load_token()
            if tok is None:
                raise GDriveAuthError(
                    "Belum login ke Google Drive. Hubungkan akun di Settings -> Google Drive."
                )
            if tok.access_token and time.time() < tok.expires_at - 90.0:
                return tok.access_token
            if not tok.refresh_token:
                raise GDriveAuthError(
                    "Sesi Google Drive sudah kadaluwarsa dan tidak memiliki refresh_token. Silakan login ulang."
                )

            cfg = load_client_secret(client_secret_path)
            form = {
                "client_id": cfg.client_id,
                "refresh_token": tok.refresh_token,
                "grant_type": "refresh_token",
            }
            if cfg.client_secret:
                form["client_secret"] = cfg.client_secret

            resp = self._http.post(cfg.token_uri, data=form, timeout=20.0)
            if resp.status_code != 200:
                raise GDriveAuthError(
                    f"Gagal refresh token Google Drive (HTTP {resp.status_code}): {resp.text[:250]}"
                )
            tdata = resp.json()
            new_access = str(tdata.get("access_token", ""))
            if not new_access:
                raise GDriveAuthError("Respon refresh token tidak berisi access_token.")
            tok.access_token = new_access
            tok.expires_at = time.time() + float(tdata.get("expires_in", 3600))
            if tdata.get("refresh_token"):
                tok.refresh_token = str(tdata["refresh_token"])
            self.save_token(tok)
            return tok.access_token
