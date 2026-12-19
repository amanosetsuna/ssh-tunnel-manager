"""SSH command construction and human-readable formatting helpers."""

from __future__ import annotations

import ipaddress
import shlex

from .i18n import tr, type_label
from .models import TunnelConfig


def format_bind_addr(addr: str) -> str:
    """Wrap bare IPv6 literals in brackets for SSH -L/-R/-D syntax."""
    cleaned = (addr or "").strip() or "127.0.0.1"
    if cleaned.startswith("[") and cleaned.endswith("]"):
        return cleaned
    try:
        ip_obj = ipaddress.ip_address(cleaned)
        if ip_obj.version == 6:
            return f"[{cleaned}]"
    except ValueError:
        pass
    return cleaned


def build_ssh_argv(cfg: TunnelConfig) -> list[str]:
    """Build the argv list used to launch an OpenSSH tunnel process."""
    argv: list[str] = [
        "ssh",
        "-N",
        "-T",
        "-o",
        "ExitOnForwardFailure=yes",
        "-o",
        "ServerAliveInterval=30",
        "-o",
        "ServerAliveCountMax=3",
        "-o",
        "StrictHostKeyChecking=accept-new",
    ]
    if cfg.compression:
        argv.append("-C")
    if cfg.ssh_port != 22:
        argv.extend(["-p", str(cfg.ssh_port)])

    key_path = cfg.key_path.strip()
    if key_path:
        argv.extend(["-i", key_path, "-o", "IdentitiesOnly=yes"])

    local_bind = format_bind_addr(cfg.local_bind_addr)
    remote_host = format_bind_addr(cfg.remote_host)

    if cfg.tunnel_type == "local":
        argv.extend(["-L", f"{local_bind}:{cfg.local_port}:{remote_host}:{cfg.remote_port}"])
    elif cfg.tunnel_type == "remote":
        # Remote listener (remote_host:remote_port) forwards to local target (local_bind:local_port)
        argv.extend(["-R", f"{remote_host}:{cfg.remote_port}:{local_bind}:{cfg.local_port}"])
    elif cfg.tunnel_type == "dynamic":
        argv.extend(["-D", f"{local_bind}:{cfg.local_port}"])
    else:
        raise ValueError(f"Unsupported tunnel_type: {cfg.tunnel_type}")

    if cfg.extra_args.strip():
        argv.extend(shlex.split(cfg.extra_args))

    argv.append(f"{cfg.ssh_user.strip()}@{cfg.ssh_host.strip()}")
    return argv


def format_shell_command(cfg: TunnelConfig) -> str:
    """Return a copy-pasteable POSIX shell command string for the tunnel."""
    return shlex.join(build_ssh_argv(cfg))


def format_mapping_summary(cfg: TunnelConfig, lang: str = "en") -> str:
    """Return a localized forwarding summary suitable for the main table."""
    local_bind = (cfg.local_bind_addr or "127.0.0.1").strip()
    remote_host = (cfg.remote_host or "127.0.0.1").strip()
    if cfg.tunnel_type == "local":
        return tr(
            "mapping_local",
            lang,
            local_bind=local_bind,
            local_port=cfg.local_port,
            remote_host=remote_host,
            remote_port=cfg.remote_port,
        )
    if cfg.tunnel_type == "remote":
        return tr(
            "mapping_remote",
            lang,
            local_bind=local_bind,
            local_port=cfg.local_port,
            remote_host=remote_host,
            remote_port=cfg.remote_port,
        )
    return tr(
        "mapping_dynamic",
        lang,
        local_bind=local_bind,
        local_port=cfg.local_port,
    )


def format_type_label(tunnel_type: str, lang: str = "en") -> str:
    """Return localized display name for tunnel type."""
    return type_label(tunnel_type, lang)


def resolve_browser_url(cfg: TunnelConfig) -> str | None:
    """Return the URL to open in a browser for local tunnels, or None if unavailable."""
    explicit = cfg.open_url.strip()
    if explicit:
        return explicit
    if cfg.tunnel_type != "local":
        return None
    host = (cfg.local_bind_addr or "127.0.0.1").strip()
    if host in ("0.0.0.0", "::", "[::]"):
        host = "127.0.0.1"
    elif ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{cfg.local_port}"
