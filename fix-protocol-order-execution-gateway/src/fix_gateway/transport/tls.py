"""TLS 1.2+ configuration and SSLContext helpers for FIX over TLS."""

from __future__ import annotations

from dataclasses import dataclass
import os
import ssl
from typing import Any, Dict, Optional


@dataclass(frozen=True)
class TlsConfig:
    enabled: bool = False
    ca_cert_path: Optional[str] = None
    server_cert_path: Optional[str] = None
    server_key_path: Optional[str] = None
    client_cert_path: Optional[str] = None
    client_key_path: Optional[str] = None
    require_client_cert: bool = False
    check_hostname: bool = False
    server_hostname: str = "localhost"

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TlsConfig":
        if not data or not data.get("enabled", False):
            return cls(enabled=False)

        def resolve(env_key: str, default_key: str) -> Optional[str]:
            env_name = data.get(env_key)
            if env_name and os.environ.get(env_name):
                return os.environ[env_name]
            return data.get(default_key)

        return cls(
            enabled=True,
            ca_cert_path=resolve("ca_cert_env", "ca_cert_default"),
            server_cert_path=resolve("server_cert_env", "server_cert_default"),
            server_key_path=resolve("server_key_env", "server_key_default"),
            client_cert_path=resolve("client_cert_env", "client_cert_default"),
            client_key_path=resolve("client_key_env", "client_key_default"),
            require_client_cert=bool(data.get("require_client_cert", False)),
            check_hostname=bool(data.get("check_hostname", False)),
            server_hostname=str(data.get("server_hostname", "localhost")),
        )


def build_server_ssl_context(cfg: TlsConfig) -> ssl.SSLContext:
    if not cfg.server_cert_path or not cfg.server_key_path:
        raise ValueError("TLS server requires server_cert_path and server_key_path")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(certfile=cfg.server_cert_path, keyfile=cfg.server_key_path)
    if cfg.ca_cert_path:
        ctx.load_verify_locations(cafile=cfg.ca_cert_path)
    if cfg.require_client_cert:
        ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


def build_client_ssl_context(cfg: TlsConfig) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = cfg.check_hostname
    if cfg.ca_cert_path:
        ctx.load_verify_locations(cafile=cfg.ca_cert_path)
        ctx.verify_mode = ssl.CERT_REQUIRED
    else:
        ctx.verify_mode = ssl.CERT_NONE
    if cfg.client_cert_path and cfg.client_key_path:
        ctx.load_cert_chain(certfile=cfg.client_cert_path, keyfile=cfg.client_key_path)
    return ctx
