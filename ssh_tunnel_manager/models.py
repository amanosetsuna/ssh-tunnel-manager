"""Data models, validation, SSH config loader, and JSON persistence."""

from __future__ import annotations

import json
import os
import shlex
import tempfile
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .i18n import detect_default_language, normalize_language, tr

VALID_TUNNEL_TYPES = ("local", "remote", "dynamic")


@dataclass(frozen=True)
class HostPreset:
    """Host entry parsed dynamically from the user's ~/.ssh/config."""

    label: str
    ssh_host: str
    ssh_port: int
    ssh_user: str
    key_path: str


def load_ssh_config_hosts(config_path: Path | None = None) -> list[HostPreset]:
    """Parse concrete Host entries from an OpenSSH client config file."""
    path = Path(config_path) if config_path is not None else (Path.home() / ".ssh" / "config")
    if not path.is_file():
        return []

    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []

    presets: list[HostPreset] = []
    current_aliases: list[str] = []
    current_attrs: dict[str, str] = {}

    def _flush() -> None:
        if not current_aliases:
            return
        for alias in current_aliases:
            if not alias or any(ch in alias for ch in ("*", "?", "!")):
                continue
            host = current_attrs.get("hostname", alias)
            port = _to_int(current_attrs.get("port"), 22)
            if not (1 <= port <= 65535):
                port = 22
            user = current_attrs.get("user", "")
            identity = current_attrs.get("identityfile", "")
            if identity:
                identity = os.path.expanduser(identity)
            label = f"{alias} ({host}:{port})" if port != 22 else f"{alias} ({host})"
            presets.append(
                HostPreset(
                    label=label,
                    ssh_host=host,
                    ssh_port=port,
                    ssh_user=user,
                    key_path=identity,
                )
            )

    for raw_line in lines:
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        key = parts[0].strip().lower()
        value = parts[1].strip()
        if key == "match":
            _flush()
            current_aliases = []
            current_attrs = {}
            continue
        if key == "host":
            _flush()
            current_aliases = value.split()
            current_attrs = {}
        elif current_aliases:
            cleaned_val = value.strip('"').strip("'")
            if key not in current_attrs:
                current_attrs[key] = cleaned_val

    _flush()
    return presets


def new_tunnel_id() -> str:
    """Return a short unique identifier for a tunnel configuration."""
    return uuid.uuid4().hex[:12]


@dataclass
class TunnelConfig:
    """Configuration for a single SSH port-forwarding tunnel."""

    name: str
    ssh_host: str
    ssh_user: str
    tunnel_type: str = "local"
    ssh_port: int = 22
    key_path: str = ""
    local_bind_addr: str = "127.0.0.1"
    local_port: int = 8080
    remote_host: str = "127.0.0.1"
    remote_port: int = 80
    auto_reconnect: bool = True
    auto_start: bool = False
    compression: bool = False
    open_url: str = ""
    extra_args: str = ""
    id: str = field(default_factory=new_tunnel_id)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> TunnelConfig:
        """Create a TunnelConfig from a JSON dictionary, applying safe defaults."""
        tunnel_type = str(raw.get("tunnel_type", "local")).strip().lower()
        if tunnel_type not in VALID_TUNNEL_TYPES:
            tunnel_type = "local"
        return cls(
            id=str(raw.get("id") or new_tunnel_id()),
            name=str(raw.get("name", "")),
            tunnel_type=tunnel_type,
            ssh_host=str(raw.get("ssh_host", "")),
            ssh_port=_to_int(raw.get("ssh_port"), 22),
            ssh_user=str(raw.get("ssh_user", "")),
            key_path=str(raw.get("key_path", "")),
            local_bind_addr=str(raw.get("local_bind_addr", "127.0.0.1") or "127.0.0.1"),
            local_port=_to_int(raw.get("local_port"), 8080),
            remote_host=str(raw.get("remote_host", "127.0.0.1") or "127.0.0.1"),
            remote_port=_to_int(raw.get("remote_port"), 80),
            auto_reconnect=bool(raw.get("auto_reconnect", True)),
            auto_start=bool(raw.get("auto_start", False)),
            compression=bool(raw.get("compression", False)),
            open_url=str(raw.get("open_url", "")),
            extra_args=str(raw.get("extra_args", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize configuration to a JSON-compatible dictionary."""
        return asdict(self)


def _to_int(value: Any, fallback: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def validate_config(cfg: TunnelConfig, lang: str = "en") -> list[str]:
    """Validate a TunnelConfig and return localized error messages."""
    errors: list[str] = []
    if not cfg.name.strip():
        errors.append(tr("err_name_empty", lang))
    if cfg.tunnel_type not in VALID_TUNNEL_TYPES:
        errors.append(tr("err_unsupported_type", lang, tunnel_type=cfg.tunnel_type))
    if not cfg.ssh_host.strip():
        errors.append(tr("err_host_empty", lang))
    if not cfg.ssh_user.strip():
        errors.append(tr("err_user_empty", lang))
    if not (1 <= cfg.ssh_port <= 65535):
        errors.append(tr("err_ssh_port", lang))
    if not (1 <= cfg.local_port <= 65535):
        errors.append(tr("err_local_port", lang))
    if cfg.tunnel_type in ("local", "remote"):
        if not cfg.remote_host.strip():
            errors.append(tr("err_remote_host_empty", lang))
        if not (1 <= cfg.remote_port <= 65535):
            errors.append(tr("err_remote_port", lang))
    if cfg.extra_args.strip():
        try:
            shlex.split(cfg.extra_args)
        except ValueError as exc:
            errors.append(tr("err_extra_args", lang, err=exc))
    return errors


@dataclass
class AppSettings:
    """User-configurable directory and file path preferences."""

    default_key_dir: str = ""
    ssh_config_path: str = ""

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> AppSettings:
        """Create AppSettings from a JSON dictionary."""
        if not isinstance(raw, dict):
            return cls()
        return cls(
            default_key_dir=str(raw.get("default_key_dir", "") or "").strip(),
            ssh_config_path=str(raw.get("ssh_config_path", "") or "").strip(),
        )

    def to_dict(self) -> dict[str, str]:
        """Serialize settings to a JSON-compatible dictionary."""
        return asdict(self)


class ConfigStore:
    """Atomic JSON storage for tunnel configurations and UI preferences."""

    def __init__(self, path: Path | None = None) -> None:
        if path is None:
            env_path = os.environ.get("SSH_TUNNEL_MANAGER_CONFIG", "").strip()
            if env_path:
                path = Path(os.path.expanduser(env_path))
            else:
                config_home = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
                path = config_home / "ssh-tunnel-manager" / "tunnels.json"
        self.path = Path(path)

    def load_state(self) -> tuple[list[TunnelConfig], str, AppSettings]:
        """Load saved tunnels, UI language, and settings; starts empty if missing."""
        default_lang = detect_default_language()
        if not self.path.exists():
            return [], default_lang, AppSettings()

        raw = json.loads(self.path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            items = raw.get("tunnels", [])
            raw_lang = raw.get("language")
            language = normalize_language(raw_lang) if raw_lang else default_lang
            settings = AppSettings.from_dict(raw.get("settings"))
        else:
            items = raw
            language = default_lang
            settings = AppSettings()

        if not isinstance(items, list):
            return [], language, settings
        tunnels = [TunnelConfig.from_dict(item) for item in items if isinstance(item, dict)]
        return tunnels, language, settings

    def save_state(
        self,
        tunnels: list[TunnelConfig],
        language: str,
        settings: AppSettings,
    ) -> None:
        """Atomically persist tunnels, UI language, and settings with 0600 permissions."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.path.parent, 0o700)
        except OSError:
            pass

        payload = {
            "version": 1,
            "language": normalize_language(language),
            "settings": settings.to_dict(),
            "tunnels": [t.to_dict() for t in tunnels],
        }
        fd, tmp_name = tempfile.mkstemp(
            prefix=".tunnels-", suffix=".tmp", dir=str(self.path.parent)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
            os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, self.path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def load_data(self) -> tuple[list[TunnelConfig], str]:
        """Load saved tunnels and UI language."""
        tunnels, language, _settings = self.load_state()
        return tunnels, language

    def save_data(self, tunnels: list[TunnelConfig], language: str) -> None:
        """Persist tunnels and UI language while preserving existing settings."""
        _existing, _lang, settings = self.load_state()
        self.save_state(tunnels, language, settings)

    def load(self) -> list[TunnelConfig]:
        """Load saved tunnel configurations."""
        tunnels, _lang, _settings = self.load_state()
        return tunnels

    def save(self, tunnels: list[TunnelConfig], language: str | None = None) -> None:
        """Persist tunnel configurations, keeping existing language and settings if omitted."""
        _existing, existing_lang, settings = self.load_state()
        self.save_state(tunnels, language if language is not None else existing_lang, settings)
