"""GTK 3 desktop user interface for SSH Tunnel Manager."""

from __future__ import annotations

import argparse
import atexit
import html
import os
import signal
import subprocess
import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

from .command import (  # noqa: E402
    format_mapping_summary,
    format_shell_command,
    format_type_label,
    resolve_browser_url,
)
from .i18n import normalize_language, state_label, tr  # noqa: E402
from .models import (  # noqa: E402
    AppSettings,
    ConfigStore,
    HostPreset,
    TunnelConfig,
    load_ssh_config_hosts,
    new_tunnel_id,
    validate_config,
)
from .runner import TunnelManager, TunnelState  # noqa: E402

STATE_COLORS: dict[TunnelState, str] = {
    TunnelState.STOPPED: "#6b7280",
    TunnelState.STARTING: "#d97706",
    TunnelState.RUNNING: "#16a34a",
    TunnelState.RECONNECTING: "#ea580c",
    TunnelState.ERROR: "#dc2626",
}

APP_CSS = b"""
.tunnel-card {
    border: 1px solid alpha(@borders, 0.9);
    border-radius: 8px;
    padding: 10px 12px;
    background-color: alpha(@theme_base_color, 0.65);
}
.card-title {
    font-weight: 700;
}
.arrow-label {
    font-size: 16pt;
    font-weight: 700;
}
.cmd-preview {
    font-family: monospace;
    font-size: 9.5pt;
}
.log-view {
    font-family: monospace;
    font-size: 9.5pt;
}
.muted-hint {
    opacity: 0.72;
    font-size: 9pt;
}
"""


def _apply_css() -> None:
    screen = Gdk.Screen.get_default()
    if screen is None:
        return
    provider = Gtk.CssProvider()
    provider.load_from_data(APP_CSS)
    Gtk.StyleContext.add_provider_for_screen(
        screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )


def _format_status_markup(state: TunnelState, lang: str, last_error: str = "") -> str:
    color = STATE_COLORS.get(state, "#6b7280")
    label = state_label(state.value, lang)
    markup = f'<span foreground="{color}">●</span> {html.escape(label)}'
    if state == TunnelState.ERROR and last_error:
        markup += f' <span foreground="{color}" size="small">({html.escape(last_error[:32])})</span>'
    return markup


def _format_flags(cfg: TunnelConfig, lang: str) -> str:
    badges: list[str] = []
    if cfg.auto_reconnect:
        badges.append(tr("flag_reconnect", lang))
    if cfg.auto_start:
        badges.append(tr("flag_autostart", lang))
    if cfg.compression:
        badges.append("-C")
    return " / ".join(badges) if badges else "-"


class SettingsDialog(Gtk.Dialog):
    """Preferences dialog for customizable key directory and SSH config file."""

    def __init__(
        self,
        parent: Gtk.Window,
        settings: AppSettings,
        config_file_path: Path,
        lang: str = "en",
    ) -> None:
        self._lang = normalize_language(lang)
        super().__init__(
            title=tr("dlg_settings_title", self._lang),
            transient_for=parent,
            modal=True,
        )
        self.set_default_size(620, 210)
        self.add_button(tr("btn_cancel", self._lang), Gtk.ResponseType.CANCEL)
        save_btn = self.add_button(tr("btn_save", self._lang), Gtk.ResponseType.OK)
        save_btn.get_style_context().add_class("suggested-action")

        content = self.get_content_area()
        content.set_spacing(10)
        content.set_margin_top(14)
        content.set_margin_bottom(12)
        content.set_margin_start(14)
        content.set_margin_end(14)

        grid = Gtk.Grid(column_spacing=8, row_spacing=10)
        content.pack_start(grid, True, True, 0)

        # Default private key folder
        key_lbl = Gtk.Label(label=tr("lbl_default_key_dir", self._lang))
        key_lbl.set_xalign(0)
        self._key_dir_entry = Gtk.Entry()
        self._key_dir_entry.set_hexpand(True)
        self._key_dir_entry.set_placeholder_text(tr("ph_default_key_dir", self._lang))
        self._key_dir_entry.set_text(settings.default_key_dir)
        key_browse_btn = Gtk.Button(label=tr("btn_browse", self._lang))
        key_browse_btn.connect("clicked", self._on_browse_key_dir)
        key_clear_btn = Gtk.Button(label=tr("btn_clear", self._lang))
        key_clear_btn.connect("clicked", lambda _b: self._key_dir_entry.set_text(""))
        grid.attach(key_lbl, 0, 0, 1, 1)
        grid.attach(self._key_dir_entry, 1, 0, 1, 1)
        grid.attach(key_browse_btn, 2, 0, 1, 1)
        grid.attach(key_clear_btn, 3, 0, 1, 1)

        # Custom SSH config file
        cfg_lbl = Gtk.Label(label=tr("lbl_ssh_config_path", self._lang))
        cfg_lbl.set_xalign(0)
        self._ssh_cfg_entry = Gtk.Entry()
        self._ssh_cfg_entry.set_hexpand(True)
        self._ssh_cfg_entry.set_placeholder_text(tr("ph_ssh_config_path", self._lang))
        self._ssh_cfg_entry.set_text(settings.ssh_config_path)
        cfg_browse_btn = Gtk.Button(label=tr("btn_browse", self._lang))
        cfg_browse_btn.connect("clicked", self._on_browse_ssh_config)
        cfg_clear_btn = Gtk.Button(label=tr("btn_clear", self._lang))
        cfg_clear_btn.connect("clicked", lambda _b: self._ssh_cfg_entry.set_text(""))
        grid.attach(cfg_lbl, 0, 1, 1, 1)
        grid.attach(self._ssh_cfg_entry, 1, 1, 1, 1)
        grid.attach(cfg_browse_btn, 2, 1, 1, 1)
        grid.attach(cfg_clear_btn, 3, 1, 1, 1)

        info_lbl = Gtk.Label(
            label=tr("lbl_config_file_info", self._lang, path=str(config_file_path))
        )
        info_lbl.set_xalign(0)
        info_lbl.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        info_lbl.set_selectable(True)
        info_lbl.get_style_context().add_class("muted-hint")
        content.pack_start(info_lbl, False, False, 4)

        self.show_all()

    def build_settings(self) -> AppSettings:
        """Return updated AppSettings from dialog inputs."""
        return AppSettings(
            default_key_dir=self._key_dir_entry.get_text().strip(),
            ssh_config_path=self._ssh_cfg_entry.get_text().strip(),
        )

    def _on_browse_key_dir(self, _button: Gtk.Button) -> None:
        chooser = Gtk.FileChooserDialog(
            title=tr("chooser_key_dir_title", self._lang),
            parent=self,
            action=Gtk.FileChooserAction.SELECT_FOLDER,
        )
        chooser.add_button(tr("btn_cancel", self._lang), Gtk.ResponseType.CANCEL)
        chooser.add_button(tr("btn_select", self._lang), Gtk.ResponseType.OK)
        chooser.set_show_hidden(True)
        current = os.path.expanduser(self._key_dir_entry.get_text().strip())
        if current and os.path.isdir(current):
            chooser.set_current_folder(current)
        elif os.path.isdir(os.path.expanduser("~/.ssh")):
            chooser.set_current_folder(os.path.expanduser("~/.ssh"))
        if chooser.run() == Gtk.ResponseType.OK:
            folder = chooser.get_filename()
            if folder:
                self._key_dir_entry.set_text(folder)
        chooser.destroy()

    def _on_browse_ssh_config(self, _button: Gtk.Button) -> None:
        chooser = Gtk.FileChooserDialog(
            title=tr("chooser_ssh_config_title", self._lang),
            parent=self,
            action=Gtk.FileChooserAction.OPEN,
        )
        chooser.add_button(tr("btn_cancel", self._lang), Gtk.ResponseType.CANCEL)
        chooser.add_button(tr("btn_select", self._lang), Gtk.ResponseType.OK)
        chooser.set_show_hidden(True)
        current = os.path.expanduser(self._ssh_cfg_entry.get_text().strip())
        if current and os.path.isdir(os.path.dirname(current)):
            chooser.set_current_folder(os.path.dirname(current))
        elif os.path.isdir(os.path.expanduser("~/.ssh")):
            chooser.set_current_folder(os.path.expanduser("~/.ssh"))
        if chooser.run() == Gtk.ResponseType.OK:
            filename = chooser.get_filename()
            if filename:
                self._ssh_cfg_entry.set_text(filename)
        chooser.destroy()


class TunnelEditorDialog(Gtk.Dialog):
    """MobaXterm-inspired modal dialog for creating or editing a tunnel."""

    def __init__(
        self,
        parent: Gtk.Window,
        config: TunnelConfig | None = None,
        lang: str = "en",
        ssh_presets: list[HostPreset] | None = None,
        settings: AppSettings | None = None,
    ) -> None:
        self._lang = normalize_language(lang)
        self._settings = settings or AppSettings()
        is_new = config is None
        title = (
            tr("dlg_new_title", self._lang)
            if is_new
            else tr("dlg_edit_title", self._lang, name=config.name)
        )
        super().__init__(title=title, transient_for=parent, modal=True)
        self.set_default_size(880, 560)
        self._is_new = is_new
        self._editing_id = config.id if config is not None else new_tunnel_id()
        if ssh_presets is not None:
            self._ssh_presets = ssh_presets
        else:
            cfg_path_raw = self._settings.ssh_config_path.strip()
            cfg_path = Path(os.path.expanduser(cfg_path_raw)) if cfg_path_raw else None
            self._ssh_presets = load_ssh_config_hosts(cfg_path)
        self._suppress_update = True

        self.add_button(tr("btn_cancel", self._lang), Gtk.ResponseType.CANCEL)
        save_btn = self.add_button(tr("btn_save", self._lang), Gtk.ResponseType.OK)
        save_btn.get_style_context().add_class("suggested-action")

        content = self.get_content_area()
        content.set_spacing(12)
        content.set_margin_top(12)
        content.set_margin_bottom(12)
        content.set_margin_start(14)
        content.set_margin_end(14)

        self._build_mode_and_preset_bar(content)
        self._build_topology_cards(content)
        self._build_details_section(content)
        self._build_command_preview(content)

        initial = config or TunnelConfig(
            name="",
            ssh_host="",
            ssh_user="",
            tunnel_type="local",
            ssh_port=22,
            local_bind_addr="127.0.0.1",
            local_port=8080,
            remote_host="127.0.0.1",
            remote_port=80,
            auto_reconnect=True,
        )
        self._load_config(initial)
        self._suppress_update = False
        self._refresh_mode_ui()
        self._refresh_command_preview()
        self.show_all()

        if not self._ssh_presets:
            self._preset_box.set_visible(False)

    def _build_mode_and_preset_bar(self, parent: Gtk.Box) -> None:
        top_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        parent.pack_start(top_box, False, False, 0)

        mode_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._rb_local = Gtk.RadioButton.new_with_label_from_widget(
            None, tr("mode_local", self._lang)
        )
        self._rb_remote = Gtk.RadioButton.new_with_label_from_widget(
            self._rb_local, tr("mode_remote", self._lang)
        )
        self._rb_dynamic = Gtk.RadioButton.new_with_label_from_widget(
            self._rb_local, tr("mode_dynamic", self._lang)
        )
        for rb in (self._rb_local, self._rb_remote, self._rb_dynamic):
            rb.connect("toggled", self._on_mode_toggled)
            mode_box.pack_start(rb, False, False, 0)
        top_box.pack_start(mode_box, True, True, 0)

        self._preset_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        preset_lbl = Gtk.Label(label=tr("preset_label", self._lang))
        self._preset_combo = Gtk.ComboBoxText()
        self._preset_combo.append_text(tr("preset_placeholder", self._lang))
        for preset in self._ssh_presets:
            self._preset_combo.append_text(preset.label)
        self._preset_combo.set_active(0)
        self._preset_combo.connect("changed", self._on_preset_changed)
        self._preset_box.pack_start(preset_lbl, False, False, 0)
        self._preset_box.pack_start(self._preset_combo, False, False, 0)
        top_box.pack_end(self._preset_box, False, False, 0)

    def _build_topology_cards(self, parent: Gtk.Box) -> None:
        topo = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        parent.pack_start(topo, False, False, 0)

        # Left card: Local machine
        local_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        local_card.get_style_context().add_class("tunnel-card")
        self._local_title = Gtk.Label(label="")
        self._local_title.set_xalign(0)
        self._local_title.get_style_context().add_class("card-title")
        local_card.pack_start(self._local_title, False, False, 0)

        self._local_bind_label = Gtk.Label(label="")
        self._local_bind_label.set_xalign(0)
        local_card.pack_start(self._local_bind_label, False, False, 0)

        self._local_bind_combo = Gtk.ComboBoxText.new_with_entry()
        for addr in ("127.0.0.1", "0.0.0.0", "::1"):
            self._local_bind_combo.append_text(addr)
        self._local_bind_entry = self._local_bind_combo.get_child()
        self._local_bind_entry.connect("changed", self._on_field_changed)
        local_card.pack_start(self._local_bind_combo, False, False, 0)

        self._local_port_label = Gtk.Label(label="")
        self._local_port_label.set_xalign(0)
        local_card.pack_start(self._local_port_label, False, False, 0)

        self._local_port_spin = Gtk.SpinButton.new_with_range(1, 65535, 1)
        self._local_port_spin.set_numeric(True)
        self._local_port_spin.connect("value-changed", self._on_field_changed)
        local_card.pack_start(self._local_port_spin, False, False, 0)
        topo.pack_start(local_card, True, True, 0)

        # Arrow 1
        self._arrow_left = Gtk.Label(label="──→")
        self._arrow_left.get_style_context().add_class("arrow-label")
        topo.pack_start(self._arrow_left, False, False, 2)

        # Middle card: SSH server
        ssh_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        ssh_card.get_style_context().add_class("tunnel-card")
        ssh_title = Gtk.Label(label=tr("card_ssh_title", self._lang))
        ssh_title.set_xalign(0)
        ssh_title.get_style_context().add_class("card-title")
        ssh_card.pack_start(ssh_title, False, False, 0)

        host_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        host_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        h_lbl = Gtk.Label(label=tr("lbl_ssh_host", self._lang))
        h_lbl.set_xalign(0)
        self._ssh_host_entry = Gtk.Entry()
        self._ssh_host_entry.set_placeholder_text(tr("ph_ssh_host", self._lang))
        self._ssh_host_entry.connect("changed", self._on_field_changed)
        host_col.pack_start(h_lbl, False, False, 0)
        host_col.pack_start(self._ssh_host_entry, False, False, 0)
        host_row.pack_start(host_col, True, True, 0)

        port_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        p_lbl = Gtk.Label(label=tr("lbl_ssh_port", self._lang))
        p_lbl.set_xalign(0)
        self._ssh_port_spin = Gtk.SpinButton.new_with_range(1, 65535, 1)
        self._ssh_port_spin.set_numeric(True)
        self._ssh_port_spin.set_width_chars(6)
        self._ssh_port_spin.connect("value-changed", self._on_field_changed)
        port_col.pack_start(p_lbl, False, False, 0)
        port_col.pack_start(self._ssh_port_spin, False, False, 0)
        host_row.pack_start(port_col, False, False, 0)
        ssh_card.pack_start(host_row, False, False, 0)

        user_lbl = Gtk.Label(label=tr("lbl_ssh_user", self._lang))
        user_lbl.set_xalign(0)
        self._ssh_user_entry = Gtk.Entry()
        self._ssh_user_entry.set_placeholder_text(tr("ph_ssh_user", self._lang))
        self._ssh_user_entry.connect("changed", self._on_field_changed)
        ssh_card.pack_start(user_lbl, False, False, 0)
        ssh_card.pack_start(self._ssh_user_entry, False, False, 0)

        key_lbl = Gtk.Label(label=tr("lbl_key_path", self._lang))
        key_lbl.set_xalign(0)
        ssh_card.pack_start(key_lbl, False, False, 0)

        key_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self._key_entry = Gtk.Entry()
        self._key_entry.set_placeholder_text(tr("ph_key_path", self._lang))
        self._key_entry.connect("changed", self._on_field_changed)
        browse_btn = Gtk.Button(label=tr("btn_browse", self._lang))
        browse_btn.connect("clicked", self._on_browse_key)
        key_row.pack_start(self._key_entry, True, True, 0)
        key_row.pack_start(browse_btn, False, False, 0)
        ssh_card.pack_start(key_row, False, False, 0)
        topo.pack_start(ssh_card, True, True, 0)

        # Arrow 2
        self._arrow_right = Gtk.Label(label="──→")
        self._arrow_right.get_style_context().add_class("arrow-label")
        topo.pack_start(self._arrow_right, False, False, 2)

        # Right card: Remote target
        self._remote_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self._remote_card.get_style_context().add_class("tunnel-card")
        self._remote_title = Gtk.Label(label="")
        self._remote_title.set_xalign(0)
        self._remote_title.get_style_context().add_class("card-title")
        self._remote_card.pack_start(self._remote_title, False, False, 0)

        self._remote_host_label = Gtk.Label(label="")
        self._remote_host_label.set_xalign(0)
        self._remote_card.pack_start(self._remote_host_label, False, False, 0)

        self._remote_host_entry = Gtk.Entry()
        self._remote_host_entry.set_placeholder_text(tr("ph_remote_host", self._lang))
        self._remote_host_entry.connect("changed", self._on_field_changed)
        self._remote_card.pack_start(self._remote_host_entry, False, False, 0)

        self._remote_port_label = Gtk.Label(label="")
        self._remote_port_label.set_xalign(0)
        self._remote_card.pack_start(self._remote_port_label, False, False, 0)

        self._remote_port_spin = Gtk.SpinButton.new_with_range(1, 65535, 1)
        self._remote_port_spin.set_numeric(True)
        self._remote_port_spin.connect("value-changed", self._on_field_changed)
        self._remote_card.pack_start(self._remote_port_spin, False, False, 0)

        self._dynamic_hint = Gtk.Label(label=tr("dynamic_hint", self._lang))
        self._dynamic_hint.set_line_wrap(True)
        self._dynamic_hint.set_xalign(0)
        self._dynamic_hint.get_style_context().add_class("muted-hint")
        self._remote_card.pack_start(self._dynamic_hint, False, False, 4)

        topo.pack_start(self._remote_card, True, True, 0)

    def _build_details_section(self, parent: Gtk.Box) -> None:
        grid = Gtk.Grid(column_spacing=12, row_spacing=8)
        parent.pack_start(grid, False, False, 0)

        name_lbl = Gtk.Label(label=tr("lbl_name", self._lang))
        name_lbl.set_xalign(0)
        self._name_entry = Gtk.Entry()
        self._name_entry.set_hexpand(True)
        self._name_entry.set_placeholder_text(tr("ph_name", self._lang))
        grid.attach(name_lbl, 0, 0, 1, 1)
        grid.attach(self._name_entry, 1, 0, 1, 1)

        url_lbl = Gtk.Label(label=tr("lbl_open_url", self._lang))
        url_lbl.set_xalign(0)
        self._url_entry = Gtk.Entry()
        self._url_entry.set_hexpand(True)
        self._url_entry.set_placeholder_text(tr("ph_open_url", self._lang))
        grid.attach(url_lbl, 2, 0, 1, 1)
        grid.attach(self._url_entry, 3, 0, 1, 1)

        extra_lbl = Gtk.Label(label=tr("lbl_extra_args", self._lang))
        extra_lbl.set_xalign(0)
        self._extra_entry = Gtk.Entry()
        self._extra_entry.set_hexpand(True)
        self._extra_entry.set_placeholder_text(tr("ph_extra_args", self._lang))
        self._extra_entry.connect("changed", self._on_field_changed)
        grid.attach(extra_lbl, 0, 1, 1, 1)
        grid.attach(self._extra_entry, 1, 1, 3, 1)

        opts_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=18)
        self._cb_reconnect = Gtk.CheckButton.new_with_label(tr("cb_reconnect", self._lang))
        self._cb_autostart = Gtk.CheckButton.new_with_label(tr("cb_autostart", self._lang))
        self._cb_compression = Gtk.CheckButton.new_with_label(tr("cb_compression", self._lang))
        self._cb_compression.connect("toggled", self._on_field_changed)
        for cb in (self._cb_reconnect, self._cb_autostart, self._cb_compression):
            opts_box.pack_start(cb, False, False, 0)
        parent.pack_start(opts_box, False, False, 0)

    def _build_command_preview(self, parent: Gtk.Box) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        lbl = Gtk.Label(label=tr("lbl_cmd_preview", self._lang))
        lbl.set_xalign(0)
        box.pack_start(lbl, False, False, 0)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._cmd_preview = Gtk.Entry()
        self._cmd_preview.set_editable(False)
        self._cmd_preview.get_style_context().add_class("cmd-preview")
        copy_btn = Gtk.Button(label=tr("btn_copy", self._lang))
        copy_btn.connect("clicked", self._on_copy_preview)
        row.pack_start(self._cmd_preview, True, True, 0)
        row.pack_start(copy_btn, False, False, 0)
        box.pack_start(row, False, False, 0)
        parent.pack_start(box, False, False, 0)

    def _load_config(self, cfg: TunnelConfig) -> None:
        if cfg.tunnel_type == "remote":
            self._rb_remote.set_active(True)
        elif cfg.tunnel_type == "dynamic":
            self._rb_dynamic.set_active(True)
        else:
            self._rb_local.set_active(True)

        self._local_bind_entry.set_text(cfg.local_bind_addr)
        self._local_port_spin.set_value(cfg.local_port)
        self._ssh_host_entry.set_text(cfg.ssh_host)
        self._ssh_port_spin.set_value(cfg.ssh_port)
        self._ssh_user_entry.set_text(cfg.ssh_user)
        self._key_entry.set_text(cfg.key_path)
        self._remote_host_entry.set_text(cfg.remote_host)
        self._remote_port_spin.set_value(cfg.remote_port)
        self._name_entry.set_text(cfg.name)
        self._url_entry.set_text(cfg.open_url)
        self._extra_entry.set_text(cfg.extra_args)
        self._cb_reconnect.set_active(cfg.auto_reconnect)
        self._cb_autostart.set_active(cfg.auto_start)
        self._cb_compression.set_active(cfg.compression)

    def _selected_mode(self) -> str:
        if self._rb_remote.get_active():
            return "remote"
        if self._rb_dynamic.get_active():
            return "dynamic"
        return "local"

    def build_config(self) -> TunnelConfig:
        """Read current widget values into a TunnelConfig."""
        return TunnelConfig(
            id=self._editing_id,
            name=self._name_entry.get_text().strip(),
            tunnel_type=self._selected_mode(),
            ssh_host=self._ssh_host_entry.get_text().strip(),
            ssh_port=self._ssh_port_spin.get_value_as_int(),
            ssh_user=self._ssh_user_entry.get_text().strip(),
            key_path=self._key_entry.get_text().strip(),
            local_bind_addr=self._local_bind_entry.get_text().strip() or "127.0.0.1",
            local_port=self._local_port_spin.get_value_as_int(),
            remote_host=self._remote_host_entry.get_text().strip() or "127.0.0.1",
            remote_port=self._remote_port_spin.get_value_as_int(),
            auto_reconnect=self._cb_reconnect.get_active(),
            auto_start=self._cb_autostart.get_active(),
            compression=self._cb_compression.get_active(),
            open_url=self._url_entry.get_text().strip(),
            extra_args=self._extra_entry.get_text().strip(),
        )

    def _refresh_mode_ui(self) -> None:
        mode = self._selected_mode()
        self._local_title.set_text(tr(f"card_local_title_{mode}", self._lang))
        self._local_bind_label.set_text(tr(f"lbl_local_bind_{mode}", self._lang))
        self._local_port_label.set_text(tr(f"lbl_local_port_{mode}", self._lang))
        self._remote_title.set_text(tr(f"card_remote_title_{mode}", self._lang))

        if mode == "local":
            self._arrow_left.set_text("──→")
            self._arrow_right.set_text("──→")
            self._arrow_right.set_visible(True)
            self._remote_host_label.set_text(tr("lbl_remote_host_local", self._lang))
            self._remote_port_label.set_text(tr("lbl_remote_port_local", self._lang))
            self._remote_host_entry.set_sensitive(True)
            self._remote_port_spin.set_sensitive(True)
            self._dynamic_hint.set_visible(False)
            self._url_entry.set_sensitive(True)
        elif mode == "remote":
            self._arrow_left.set_text("←──")
            self._arrow_right.set_text("←──")
            self._arrow_right.set_visible(True)
            self._remote_host_label.set_text(tr("lbl_remote_host_remote", self._lang))
            self._remote_port_label.set_text(tr("lbl_remote_port_remote", self._lang))
            self._remote_host_entry.set_sensitive(True)
            self._remote_port_spin.set_sensitive(True)
            self._dynamic_hint.set_visible(False)
            self._url_entry.set_sensitive(False)
        else:
            self._arrow_left.set_text("──→")
            self._arrow_right.set_visible(False)
            self._remote_host_entry.set_sensitive(False)
            self._remote_port_spin.set_sensitive(False)
            self._dynamic_hint.set_visible(True)
            self._url_entry.set_sensitive(False)

    def _refresh_command_preview(self) -> None:
        cfg = self.build_config()
        if not cfg.ssh_host:
            cfg.ssh_host = "<SSH_HOST>"
        if not cfg.ssh_user:
            cfg.ssh_user = "<USER>"
        try:
            self._cmd_preview.set_text(format_shell_command(cfg))
        except ValueError as exc:
            self._cmd_preview.set_text(tr("cmd_error", self._lang, err=exc))

    def _on_mode_toggled(self, _widget: Gtk.Widget) -> None:
        if self._suppress_update:
            return
        self._refresh_mode_ui()
        self._refresh_command_preview()

    def _on_field_changed(self, _widget: Gtk.Widget) -> None:
        if self._suppress_update:
            return
        self._refresh_command_preview()

    def _on_preset_changed(self, combo: Gtk.ComboBoxText) -> None:
        if self._suppress_update:
            return
        idx = combo.get_active()
        if idx <= 0 or idx - 1 >= len(self._ssh_presets):
            return
        preset = self._ssh_presets[idx - 1]
        self._suppress_update = True
        self._ssh_host_entry.set_text(preset.ssh_host)
        self._ssh_port_spin.set_value(preset.ssh_port)
        if preset.ssh_user:
            self._ssh_user_entry.set_text(preset.ssh_user)
        if preset.key_path:
            self._key_entry.set_text(preset.key_path)
        if self._is_new and not self._name_entry.get_text().strip():
            short_host = preset.label.split(" ", 1)[0]
            self._name_entry.set_text(
                tr(
                    "preset_tunnel_name",
                    self._lang,
                    host=short_host,
                    port=self._local_port_spin.get_value_as_int(),
                )
            )
        self._suppress_update = False
        self._refresh_command_preview()

    def _on_browse_key(self, _button: Gtk.Button) -> None:
        chooser = Gtk.FileChooserDialog(
            title=tr("key_chooser_title", self._lang),
            parent=self,
            action=Gtk.FileChooserAction.OPEN,
        )
        chooser.add_button(tr("btn_cancel", self._lang), Gtk.ResponseType.CANCEL)
        chooser.add_button(tr("btn_select", self._lang), Gtk.ResponseType.OK)
        chooser.set_show_hidden(True)
        custom_dir = os.path.expanduser(self._settings.default_key_dir.strip())
        ssh_dir = os.path.expanduser("~/.ssh")
        if custom_dir and os.path.isdir(custom_dir):
            chooser.set_current_folder(custom_dir)
        elif os.path.isdir(ssh_dir):
            chooser.set_current_folder(ssh_dir)
        if chooser.run() == Gtk.ResponseType.OK:
            filename = chooser.get_filename()
            if filename:
                self._key_entry.set_text(filename)
        chooser.destroy()

    def _on_copy_preview(self, _button: Gtk.Button) -> None:
        clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        clipboard.set_text(self._cmd_preview.get_text(), -1)


class TunnelManagerWindow(Gtk.Window):
    """Main desktop window displaying saved SSH tunnels, actions, and logs."""

    COL_ID = 0
    COL_STATUS = 1
    COL_NAME = 2
    COL_TYPE = 3
    COL_MAPPING = 4
    COL_SERVER = 5
    COL_FLAGS = 6
    COL_PID = 7

    def __init__(self, store: ConfigStore | None = None, lang: str | None = None) -> None:
        self._store = store or ConfigStore()
        self._tunnels, saved_lang, self._settings = self._store.load_state()
        self._lang = normalize_language(lang) if lang is not None else saved_lang

        super().__init__(title=tr("app_title", self._lang))
        self.set_default_size(1000, 620)
        self.set_position(Gtk.WindowPosition.CENTER)

        self._row_iters: dict[str, Gtk.TreeIter] = {}
        self._manager = TunnelManager(
            on_state_change=self._handle_state_change,
            on_log=self._handle_log,
            lang_getter=lambda: self._lang,
        )
        atexit.register(self._manager.stop_all)

        self._build_header_bar()
        self._build_body()
        self._reload_model()
        self._update_action_sensitivity()

        self.connect("delete-event", self._on_delete_event)
        GLib.idle_add(self._auto_start_tunnels)

    def _build_header_bar(self) -> None:
        self._header = Gtk.HeaderBar()
        self._header.set_show_close_button(True)
        self._header.set_title(tr("app_title", self._lang))
        self._header.set_subtitle(tr("app_subtitle", self._lang))
        self.set_titlebar(self._header)

        self._btn_new = Gtk.Button(label=tr("btn_new", self._lang))
        self._btn_new.get_style_context().add_class("suggested-action")
        self._btn_new.connect("clicked", self._on_new_clicked)
        self._header.pack_start(self._btn_new)

        self._btn_start_all = Gtk.Button(label=tr("btn_start_all", self._lang))
        self._btn_start_all.connect("clicked", self._on_start_all)
        self._header.pack_start(self._btn_start_all)

        self._btn_stop_all = Gtk.Button(label=tr("btn_stop_all", self._lang))
        self._btn_stop_all.connect("clicked", self._on_stop_all)
        self._header.pack_start(self._btn_stop_all)

        self._log_toggle_btn = Gtk.ToggleButton(label=tr("btn_logs", self._lang))
        self._log_toggle_btn.set_active(True)
        self._log_toggle_btn.connect("toggled", self._on_toggle_logs)
        self._header.pack_end(self._log_toggle_btn)

        self._btn_lang = Gtk.Button(label=tr("btn_lang_toggle", self._lang))
        self._btn_lang.connect("clicked", self._on_toggle_language)
        self._header.pack_end(self._btn_lang)

        self._btn_settings = Gtk.Button(label=tr("btn_settings", self._lang))
        self._btn_settings.connect("clicked", self._on_settings_clicked)
        self._header.pack_end(self._btn_settings)

    def _build_body(self) -> None:
        root_vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add(root_vbox)

        self._paned = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL)
        self._paned.set_position(370)
        root_vbox.pack_start(self._paned, True, True, 0)

        # Top pane: TreeView + Action bar
        top_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        top_box.set_margin_top(8)
        top_box.set_margin_bottom(6)
        top_box.set_margin_start(10)
        top_box.set_margin_end(10)
        self._paned.pack1(top_box, True, False)

        self._model = Gtk.ListStore(str, str, str, str, str, str, str, str)
        self._tree = Gtk.TreeView(model=self._model)
        self._tree.set_rules_hint(True)
        self._tree.get_selection().set_mode(Gtk.SelectionMode.SINGLE)
        self._tree.get_selection().connect("changed", self._on_selection_changed)
        self._tree.connect("row-activated", self._on_row_activated)
        self._tree.connect("button-press-event", self._on_tree_button_press)

        self._columns: dict[str, Gtk.TreeViewColumn] = {
            "col_status": self._add_column(tr("col_status", self._lang), self.COL_STATUS, markup=True, min_width=105),
            "col_name": self._add_column(tr("col_name", self._lang), self.COL_NAME, expand=True, min_width=180),
            "col_type": self._add_column(tr("col_type", self._lang), self.COL_TYPE, min_width=105),
            "col_mapping": self._add_column(tr("col_mapping", self._lang), self.COL_MAPPING, expand=True, min_width=220),
            "col_server": self._add_column(tr("col_server", self._lang), self.COL_SERVER, min_width=180),
            "col_flags": self._add_column(tr("col_flags", self._lang), self.COL_FLAGS, min_width=110),
            "col_pid": self._add_column(tr("col_pid", self._lang), self.COL_PID, min_width=70),
        }

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.set_shadow_type(Gtk.ShadowType.IN)
        scroll.add(self._tree)
        top_box.pack_start(scroll, True, True, 0)

        action_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._btn_toggle = Gtk.Button(label=tr("btn_start", self._lang))
        self._btn_toggle.connect("clicked", self._on_toggle_selected)
        self._btn_open = Gtk.Button(label=tr("btn_open_browser", self._lang))
        self._btn_open.connect("clicked", self._on_open_browser)
        self._btn_copy = Gtk.Button(label=tr("btn_copy_cmd", self._lang))
        self._btn_copy.connect("clicked", self._on_copy_command)
        self._btn_edit = Gtk.Button(label=tr("btn_edit", self._lang))
        self._btn_edit.connect("clicked", self._on_edit_selected)
        self._btn_clone = Gtk.Button(label=tr("btn_clone", self._lang))
        self._btn_clone.connect("clicked", self._on_clone_selected)
        self._btn_delete = Gtk.Button(label=tr("btn_delete", self._lang))
        self._btn_delete.connect("clicked", self._on_delete_selected)

        for btn in (
            self._btn_toggle,
            self._btn_open,
            self._btn_copy,
            self._btn_edit,
            self._btn_clone,
            self._btn_delete,
        ):
            action_bar.pack_start(btn, False, False, 0)

        self._status_summary = Gtk.Label(label="")
        self._status_summary.set_xalign(1)
        self._status_summary.get_style_context().add_class("muted-hint")
        action_bar.pack_end(self._status_summary, True, True, 4)
        top_box.pack_start(action_bar, False, False, 0)

        # Bottom pane: Logs
        self._log_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._log_box.set_margin_top(6)
        self._log_box.set_margin_bottom(8)
        self._log_box.set_margin_start(10)
        self._log_box.set_margin_end(10)
        self._paned.pack2(self._log_box, False, False)

        log_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._log_title = Gtk.Label(label=tr("log_none", self._lang))
        self._log_title.set_xalign(0)
        self._log_title.set_ellipsize(Pango.EllipsizeMode.END)
        self._btn_clear_logs = Gtk.Button(label=tr("btn_clear_logs", self._lang))
        self._btn_clear_logs.connect("clicked", self._on_clear_logs)
        log_hdr.pack_start(self._log_title, True, True, 0)
        log_hdr.pack_end(self._btn_clear_logs, False, False, 0)
        self._log_box.pack_start(log_hdr, False, False, 0)

        self._log_view = Gtk.TextView()
        self._log_view.set_editable(False)
        self._log_view.set_cursor_visible(False)
        self._log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self._log_view.get_style_context().add_class("log-view")
        self._log_buffer = self._log_view.get_buffer()

        log_scroll = Gtk.ScrolledWindow()
        log_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        log_scroll.set_shadow_type(Gtk.ShadowType.IN)
        log_scroll.add(self._log_view)
        self._log_box.pack_start(log_scroll, True, True, 0)

        self._build_context_menu()

    def _add_column(
        self,
        title: str,
        col_idx: int,
        markup: bool = False,
        expand: bool = False,
        min_width: int = 80,
    ) -> Gtk.TreeViewColumn:
        renderer = Gtk.CellRendererText()
        if expand:
            renderer.set_property("ellipsize", Pango.EllipsizeMode.END)
        if markup:
            col = Gtk.TreeViewColumn(title, renderer, markup=col_idx)
        else:
            col = Gtk.TreeViewColumn(title, renderer, text=col_idx)
        col.set_resizable(True)
        col.set_expand(expand)
        col.set_min_width(min_width)
        self._tree.append_column(col)
        return col

    def _build_context_menu(self) -> None:
        self._ctx_menu = Gtk.Menu()
        self._ctx_items: dict[str, Gtk.MenuItem] = {}
        items = [
            ("btn_toggle", self._on_toggle_selected),
            ("btn_open_browser", self._on_open_browser),
            ("btn_copy_cmd", self._on_copy_command),
            ("btn_edit", self._on_edit_selected),
            ("btn_clone", self._on_clone_selected),
            ("btn_delete", self._on_delete_selected),
        ]
        for key, cb in items:
            mi = Gtk.MenuItem(label=tr(key, self._lang))
            mi.connect("activate", cb)
            self._ctx_menu.append(mi)
            self._ctx_items[key] = mi
        self._ctx_menu.show_all()

    def _apply_language(self, lang: str) -> None:
        self._lang = normalize_language(lang)
        self.set_title(tr("app_title", self._lang))
        self._header.set_title(tr("app_title", self._lang))
        self._header.set_subtitle(tr("app_subtitle", self._lang))
        self._btn_new.set_label(tr("btn_new", self._lang))
        self._btn_start_all.set_label(tr("btn_start_all", self._lang))
        self._btn_stop_all.set_label(tr("btn_stop_all", self._lang))
        self._log_toggle_btn.set_label(tr("btn_logs", self._lang))
        self._btn_lang.set_label(tr("btn_lang_toggle", self._lang))
        self._btn_settings.set_label(tr("btn_settings", self._lang))
        self._btn_open.set_label(tr("btn_open_browser", self._lang))
        self._btn_copy.set_label(tr("btn_copy_cmd", self._lang))
        self._btn_edit.set_label(tr("btn_edit", self._lang))
        self._btn_clone.set_label(tr("btn_clone", self._lang))
        self._btn_delete.set_label(tr("btn_delete", self._lang))
        self._btn_clear_logs.set_label(tr("btn_clear_logs", self._lang))

        for key, col in self._columns.items():
            col.set_title(tr(key, self._lang))
        for key, mi in self._ctx_items.items():
            mi.set_label(tr(key, self._lang))

        sel = self._get_selected_config()
        sel_id = sel.id if sel is not None else None
        self._reload_model(select_id=sel_id)
        self._update_action_sensitivity()

    def _on_toggle_language(self, _widget: Gtk.Widget) -> None:
        next_lang = "en" if self._lang == "zh" else "zh"
        self._apply_language(next_lang)
        self._store.save_state(self._tunnels, self._lang, self._settings)

    def _on_settings_clicked(self, _widget: Gtk.Widget) -> None:
        dlg = SettingsDialog(
            self,
            self._settings,
            self._store.path,
            lang=self._lang,
        )
        try:
            if dlg.run() == Gtk.ResponseType.OK:
                self._settings = dlg.build_settings()
                self._store.save_state(self._tunnels, self._lang, self._settings)
                self._refresh_summary(tr("note_settings_saved", self._lang))
        finally:
            dlg.destroy()

    def _reload_model(self, select_id: str | None = None) -> None:
        self._model.clear()
        self._row_iters.clear()
        for cfg in self._tunnels:
            rt = self._manager.get_runtime(cfg.id)
            server = f"{cfg.ssh_user}@{cfg.ssh_host}:{cfg.ssh_port}"
            pid_str = str(rt.pid) if rt.pid else "-"
            it = self._model.append(
                [
                    cfg.id,
                    _format_status_markup(rt.state, self._lang, rt.last_error),
                    cfg.name,
                    format_type_label(cfg.tunnel_type, self._lang),
                    format_mapping_summary(cfg, self._lang),
                    server,
                    _format_flags(cfg, self._lang),
                    pid_str,
                ]
            )
            self._row_iters[cfg.id] = it

        target_id = select_id or (self._tunnels[0].id if self._tunnels else None)
        if target_id and target_id in self._row_iters:
            self._tree.get_selection().select_iter(self._row_iters[target_id])
        self._refresh_summary()

    def _get_selected_config(self) -> TunnelConfig | None:
        _model, it = self._tree.get_selection().get_selected()
        if it is None:
            return None
        tid = self._model.get_value(it, self.COL_ID)
        for cfg in self._tunnels:
            if cfg.id == tid:
                return cfg
        return None

    def _update_action_sensitivity(self) -> None:
        cfg = self._get_selected_config()
        has_sel = cfg is not None
        for btn in (
            self._btn_toggle,
            self._btn_copy,
            self._btn_edit,
            self._btn_clone,
            self._btn_delete,
        ):
            btn.set_sensitive(has_sel)

        if cfg is None:
            self._btn_toggle.set_label(tr("btn_start", self._lang))
            self._btn_open.set_sensitive(False)
            self._log_title.set_text(tr("log_none", self._lang))
            self._log_buffer.set_text("")
            return

        active = self._manager.is_active(cfg.id)
        self._btn_toggle.set_label(tr("btn_stop" if active else "btn_start", self._lang))
        self._btn_open.set_sensitive(resolve_browser_url(cfg) is not None)
        self._refresh_log_view(cfg)

    def _refresh_log_view(self, cfg: TunnelConfig) -> None:
        self._log_title.set_text(
            tr("log_header", self._lang, name=cfg.name, cmd=format_shell_command(cfg))
        )
        lines = self._manager.get_logs(cfg.id)
        self._log_buffer.set_text("\n".join(lines) + ("\n" if lines else ""))
        end_iter = self._log_buffer.get_end_iter()
        self._log_view.scroll_to_iter(end_iter, 0.0, False, 0.0, 1.0)

    def _refresh_summary(self, note: str | None = None) -> None:
        total = len(self._tunnels)
        running = sum(
            1
            for cfg in self._tunnels
            if self._manager.get_runtime(cfg.id).state == TunnelState.RUNNING
        )
        base = tr("summary", self._lang, total=total, running=running)
        if note:
            base = f"{note}  |  {base}"
        self._status_summary.set_text(base)

    def _auto_start_tunnels(self) -> bool:
        for cfg in self._tunnels:
            if cfg.auto_start:
                self._manager.start(cfg)
        return False

    def _handle_state_change(
        self,
        tunnel_id: str,
        state: TunnelState,
        pid: int | None,
        last_error: str,
    ) -> None:
        GLib.idle_add(self._apply_state_change_ui, tunnel_id, state, pid, last_error)

    def _apply_state_change_ui(
        self,
        tunnel_id: str,
        state: TunnelState,
        pid: int | None,
        last_error: str,
    ) -> bool:
        it = self._row_iters.get(tunnel_id)
        if it is not None:
            self._model.set_value(
                it, self.COL_STATUS, _format_status_markup(state, self._lang, last_error)
            )
            self._model.set_value(it, self.COL_PID, str(pid) if pid else "-")
        sel = self._get_selected_config()
        if sel is not None and sel.id == tunnel_id:
            active = self._manager.is_active(tunnel_id)
            self._btn_toggle.set_label(tr("btn_stop" if active else "btn_start", self._lang))
        self._refresh_summary()
        return False

    def _handle_log(self, tunnel_id: str, line: str) -> None:
        GLib.idle_add(self._apply_log_ui, tunnel_id, line)

    def _apply_log_ui(self, tunnel_id: str, line: str) -> bool:
        sel = self._get_selected_config()
        if sel is not None and sel.id == tunnel_id:
            end_iter = self._log_buffer.get_end_iter()
            self._log_buffer.insert(end_iter, line + "\n")
            end_iter = self._log_buffer.get_end_iter()
            self._log_view.scroll_to_iter(end_iter, 0.0, False, 0.0, 1.0)
        return False

    def _run_editor(self, initial: TunnelConfig | None) -> TunnelConfig | None:
        dlg = TunnelEditorDialog(self, initial, lang=self._lang, settings=self._settings)
        try:
            while True:
                resp = dlg.run()
                if resp != Gtk.ResponseType.OK:
                    return None
                candidate = dlg.build_config()
                errors = validate_config(candidate, lang=self._lang)
                if not errors:
                    return candidate
                err_dlg = Gtk.MessageDialog(
                    transient_for=dlg,
                    modal=True,
                    message_type=Gtk.MessageType.ERROR,
                    buttons=Gtk.Buttons.OK,
                    text=tr("err_validation_title", self._lang),
                )
                err_dlg.format_secondary_text("\n".join(errors))
                err_dlg.run()
                err_dlg.destroy()
        finally:
            dlg.destroy()

    def _on_selection_changed(self, _sel: Gtk.TreeSelection) -> None:
        self._update_action_sensitivity()

    def _on_row_activated(
        self, _tree: Gtk.TreeView, _path: Gtk.TreePath, _col: Gtk.TreeViewColumn
    ) -> None:
        self._on_toggle_selected(None)

    def _on_tree_button_press(self, tree: Gtk.TreeView, event: Gdk.EventButton) -> bool:
        if event.type == Gdk.EventType.BUTTON_PRESS and event.button == 3:
            hit = tree.get_path_at_pos(int(event.x), int(event.y))
            if hit is not None:
                path, _col, _x, _y = hit
                tree.get_selection().select_path(path)
                self._ctx_menu.popup_at_pointer(event)
                return True
        return False

    def _on_toggle_selected(self, _widget: Gtk.Widget | None) -> None:
        cfg = self._get_selected_config()
        if cfg is None:
            return
        if self._manager.is_active(cfg.id):
            self._manager.stop(cfg.id)
        else:
            self._manager.start(cfg)

    def _on_start_all(self, _widget: Gtk.Widget) -> None:
        for cfg in self._tunnels:
            if not self._manager.is_active(cfg.id):
                self._manager.start(cfg)

    def _on_stop_all(self, _widget: Gtk.Widget) -> None:
        self._manager.stop_all()

    def _on_new_clicked(self, _widget: Gtk.Widget) -> None:
        created = self._run_editor(None)
        if created is None:
            return
        self._tunnels.append(created)
        self._store.save_state(self._tunnels, self._lang, self._settings)
        self._reload_model(select_id=created.id)

    def _on_edit_selected(self, _widget: Gtk.Widget | None) -> None:
        cfg = self._get_selected_config()
        if cfg is None:
            return
        was_active = self._manager.is_active(cfg.id)
        updated = self._run_editor(cfg)
        if updated is None:
            return
        for idx, item in enumerate(self._tunnels):
            if item.id == cfg.id:
                self._tunnels[idx] = updated
                break
        self._store.save_state(self._tunnels, self._lang, self._settings)
        self._reload_model(select_id=updated.id)
        if was_active:
            self._manager.stop(updated.id)
            self._manager.start(updated)

    def _on_clone_selected(self, _widget: Gtk.Widget | None) -> None:
        cfg = self._get_selected_config()
        if cfg is None:
            return
        cloned = TunnelConfig.from_dict(cfg.to_dict())
        cloned.id = new_tunnel_id()
        cloned.name = f"{cfg.name}{tr('copy_suffix', self._lang)}"
        edited = self._run_editor(cloned)
        if edited is None:
            return
        self._tunnels.append(edited)
        self._store.save_state(self._tunnels, self._lang, self._settings)
        self._reload_model(select_id=edited.id)

    def _on_delete_selected(self, _widget: Gtk.Widget | None) -> None:
        cfg = self._get_selected_config()
        if cfg is None:
            return
        confirm = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.Buttons.YES_NO,
            text=tr("confirm_delete_title", self._lang, name=cfg.name),
        )
        confirm.format_secondary_text(tr("confirm_delete_body", self._lang))
        resp = confirm.run()
        confirm.destroy()
        if resp != Gtk.ResponseType.YES:
            return

        if self._manager.is_active(cfg.id):
            self._manager.stop(cfg.id)
        self._tunnels = [item for item in self._tunnels if item.id != cfg.id]
        self._store.save_state(self._tunnels, self._lang, self._settings)
        self._reload_model()
        self._update_action_sensitivity()

    def _on_open_browser(self, _widget: Gtk.Widget | None) -> None:
        cfg = self._get_selected_config()
        if cfg is None:
            return
        url = resolve_browser_url(cfg)
        if not url:
            return
        if not self._manager.is_active(cfg.id):
            self._manager.start(cfg)
            GLib.timeout_add(900, self._launch_url, url)
            self._refresh_summary(tr("note_starting_browser", self._lang))
            return
        self._launch_url(url)

    def _launch_url(self, url: str) -> bool:
        try:
            subprocess.Popen(
                ["xdg-open", url],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self._refresh_summary(tr("note_opened_url", self._lang, url=url))
        except OSError as exc:
            self._refresh_summary(tr("note_open_failed", self._lang, err=exc))
        return False

    def _on_copy_command(self, _widget: Gtk.Widget | None) -> None:
        cfg = self._get_selected_config()
        if cfg is None:
            return
        cmd = format_shell_command(cfg)
        clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        clipboard.set_text(cmd, -1)
        self._refresh_summary(tr("note_copied", self._lang))

    def _on_clear_logs(self, _widget: Gtk.Widget) -> None:
        cfg = self._get_selected_config()
        if cfg is None:
            return
        self._manager.clear_logs(cfg.id)
        self._log_buffer.set_text("")

    def _on_toggle_logs(self, btn: Gtk.ToggleButton) -> None:
        self._log_box.set_visible(btn.get_active())

    def _on_delete_event(self, _widget: Gtk.Widget, _event: Gdk.Event) -> bool:
        active = self._manager.active_count()
        if active > 0:
            confirm = Gtk.MessageDialog(
                transient_for=self,
                modal=True,
                message_type=Gtk.MessageType.WARNING,
                buttons=Gtk.Buttons.YES_NO,
                text=tr("confirm_quit_title", self._lang, count=active),
            )
            resp = confirm.run()
            confirm.destroy()
            if resp != Gtk.ResponseType.YES:
                return True
        self._manager.stop_all()
        Gtk.main_quit()
        return False


def main(argv: list[str] | None = None) -> int:
    """Launch the GTK 3 SSH Tunnel Manager application."""
    parser = argparse.ArgumentParser(description="SSH Tunnel Manager")
    parser.add_argument(
        "--config",
        type=str,
        default=None,
        help="Path to a custom tunnels JSON file (overrides SSH_TUNNEL_MANAGER_CONFIG).",
    )
    args = parser.parse_args(argv)
    store = ConfigStore(Path(os.path.expanduser(args.config))) if args.config else ConfigStore()

    GLib.set_prgname("ssh-tunnel-manager")
    _apply_css()
    win = TunnelManagerWindow(store=store)
    win.show_all()

    def _handle_signal(_signum: int, _frame: object) -> None:
        win._manager.stop_all()
        GLib.idle_add(Gtk.main_quit)

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    try:
        Gtk.main()
    finally:
        win._manager.stop_all()
    return 0


if __name__ == "__main__":
    sys.exit(main())
