#!/usr/bin/env python3
"""GTK3 GUI for connecting to OpenVPN without keeping a terminal open."""

import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Notify", "0.7")
from gi.repository import Gdk, Gio, GLib, Gtk, Notify  # noqa: E402

AppIndicator3 = None
for _ns in ("AyatanaAppIndicator3", "AppIndicator3"):
    try:
        gi.require_version(_ns, "0.1")
        AppIndicator3 = getattr(__import__("gi.repository", fromlist=[_ns]), _ns)
        break
    except (ValueError, ImportError):
        continue

from config_store import load_config, save_config  # noqa: E402
from vpn_manager import OpenVPNManager  # noqa: E402

APP_ICON = Path(__file__).resolve().parent / "assets" / "openvpn-gui.svg"


CSS = b"""
.status-box {
    border-radius: 8px;
    padding: 10px 14px;
    border: 1px solid alpha(@theme_fg_color, 0.15);
}
.status-disconnected {
    background-color: alpha(@theme_fg_color, 0.06);
}
.status-connecting {
    background-color: rgba(245, 158, 11, 0.15);
    border-color: rgba(245, 158, 11, 0.45);
}
.status-connected {
    background-color: rgba(34, 197, 94, 0.16);
    border-color: rgba(34, 197, 94, 0.45);
}
.status-error {
    background-color: rgba(239, 68, 68, 0.16);
    border-color: rgba(239, 68, 68, 0.45);
}
.log-view {
    font-family: monospace;
    font-size: 11px;
}
"""


class OpenVPNWindow(Gtk.ApplicationWindow):
    """Main application window."""

    def __init__(self, app: Gtk.Application) -> None:
        super().__init__(application=app, title="OpenVPN")
        self.set_default_size(460, 380)
        self.set_border_width(16)
        self.set_position(Gtk.WindowPosition.CENTER)
        if APP_ICON.exists():
            self.set_icon_from_file(str(APP_ICON))

        self._current_state = "disconnected"
        self._last_notified_state = "disconnected"
        self._indicator = None
        self._tray_status_item = None
        self._tray_disconnect_item = None

        self._apply_css()
        self.vpn = OpenVPNManager(
            on_status=self._on_vpn_status_threadsafe,
            on_log=self._on_vpn_log_threadsafe,
        )

        self._build_ui()
        self._setup_tray_indicator()
        self._load_saved_settings()

        self.connect("delete-event", self._on_delete_event)

        # Reattach if OpenVPN is already running in background
        if self.vpn.is_running():
            self._set_status_ui("connecting", "Reconectando à sessão ativa...")
            self.vpn.start_monitoring()

        GLib.timeout_add_seconds(1, self._update_uptime_tick)

    def _apply_css(self) -> None:
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(),
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

    def _build_ui(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.add(root)

        # Status banner
        self.status_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.status_box.get_style_context().add_class("status-box")
        self.status_box.get_style_context().add_class("status-disconnected")

        self.status_icon = Gtk.Image.new_from_icon_name(
            "network-vpn-offline-symbolic", Gtk.IconSize.LARGE_TOOLBAR
        )
        self.status_label = Gtk.Label(label="Desconectado")
        self.status_label.set_xalign(0)
        self.status_label.set_hexpand(True)

        self.uptime_label = Gtk.Label(label="")
        self.uptime_label.get_style_context().add_class("dim-label")

        self.status_box.pack_start(self.status_icon, False, False, 0)
        self.status_box.pack_start(self.status_label, True, True, 0)
        self.status_box.pack_end(self.uptime_label, False, False, 0)
        root.pack_start(self.status_box, False, False, 0)

        # Form grid
        grid = Gtk.Grid(column_spacing=12, row_spacing=10)
        root.pack_start(grid, False, False, 0)

        # .ovpn file chooser
        lbl_file = Gtk.Label(label="Arquivo .ovpn:", xalign=0)
        self.file_chooser = Gtk.FileChooserButton(
            title="Selecionar arquivo OpenVPN",
            action=Gtk.FileChooserAction.OPEN,
        )
        ovpn_filter = Gtk.FileFilter()
        ovpn_filter.set_name("Arquivos OpenVPN (*.ovpn, *.conf)")
        ovpn_filter.add_pattern("*.ovpn")
        ovpn_filter.add_pattern("*.conf")
        self.file_chooser.add_filter(ovpn_filter)

        all_filter = Gtk.FileFilter()
        all_filter.set_name("Todos os arquivos")
        all_filter.add_pattern("*")
        self.file_chooser.add_filter(all_filter)
        self.file_chooser.set_hexpand(True)

        grid.attach(lbl_file, 0, 0, 1, 1)
        grid.attach(self.file_chooser, 1, 0, 1, 1)

        # Username
        lbl_user = Gtk.Label(label="Usuário:", xalign=0)
        self.entry_user = Gtk.Entry()
        self.entry_user.set_placeholder_text("Seu usuário da VPN")
        self.entry_user.set_hexpand(True)
        grid.attach(lbl_user, 0, 1, 1, 1)
        grid.attach(self.entry_user, 1, 1, 1, 1)

        # Password
        lbl_pass = Gtk.Label(label="Senha:", xalign=0)
        self.entry_pass = Gtk.Entry()
        self.entry_pass.set_visibility(False)
        self.entry_pass.set_placeholder_text("Sua senha da VPN")
        self.entry_pass.set_hexpand(True)
        self.entry_pass.set_icon_from_icon_name(
            Gtk.EntryIconPosition.SECONDARY, "view-reveal-symbolic"
        )
        self.entry_pass.connect("icon-press", self._on_toggle_password_visibility)
        self.entry_pass.connect("activate", lambda *_: self._on_connect_clicked(None))
        grid.attach(lbl_pass, 0, 2, 1, 1)
        grid.attach(self.entry_pass, 1, 2, 1, 1)

        # Remember checkboxes
        opts_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        self.chk_remember_user = Gtk.CheckButton(label="Lembrar usuário")
        self.chk_remember_pass = Gtk.CheckButton(label="Lembrar senha")
        opts_box.pack_start(self.chk_remember_user, False, False, 0)
        opts_box.pack_start(self.chk_remember_pass, False, False, 0)
        root.pack_start(opts_box, False, False, 0)

        # Connect / Disconnect button
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.btn_connect = Gtk.Button(label="Conectar")
        self.btn_connect.get_style_context().add_class("suggested-action")
        self.btn_connect.set_hexpand(True)
        self.btn_connect.connect("clicked", self._on_connect_clicked)
        btn_box.pack_start(self.btn_connect, True, True, 0)
        root.pack_start(btn_box, False, False, 0)

        # Expandable logs
        self.log_expander = Gtk.Expander(label="Logs do OpenVPN")
        self.log_expander.set_vexpand(True)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_min_content_height(140)
        scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)

        self.log_view = Gtk.TextView()
        self.log_view.set_editable(False)
        self.log_view.set_cursor_visible(False)
        self.log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.log_view.get_style_context().add_class("log-view")
        self.log_buffer = self.log_view.get_buffer()

        scrolled.add(self.log_view)
        self.log_expander.add(scrolled)
        root.pack_start(self.log_expander, True, True, 0)

    def _load_saved_settings(self) -> None:
        cfg = load_config()
        ovpn_path = cfg.get("ovpn_path", "")
        if ovpn_path and Path(ovpn_path).exists():
            self.file_chooser.set_filename(ovpn_path)
        self.entry_user.set_text(cfg.get("username", ""))
        self.entry_pass.set_text(cfg.get("password", ""))
        self.chk_remember_user.set_active(bool(cfg.get("remember_username", True)))
        self.chk_remember_pass.set_active(bool(cfg.get("remember_password", False)))

    def _on_toggle_password_visibility(self, entry: Gtk.Entry, *_args) -> None:
        visible = not entry.get_visibility()
        entry.set_visibility(visible)
        icon = "view-conceal-symbolic" if visible else "view-reveal-symbolic"
        entry.set_icon_from_icon_name(Gtk.EntryIconPosition.SECONDARY, icon)

    def _on_connect_clicked(self, _button) -> None:
        if self._current_state in ("connected", "connecting"):
            self.vpn.disconnect()
            return

        ovpn_path = self.file_chooser.get_filename() or ""
        username = self.entry_user.get_text().strip()
        password = self.entry_pass.get_text()

        if not ovpn_path or not Path(ovpn_path).is_file():
            self._show_error_dialog("Selecione um arquivo .ovpn válido.")
            return
        if not username:
            self._show_error_dialog("Informe seu usuário da VPN.")
            self.entry_user.grab_focus()
            return
        if not password:
            self._show_error_dialog("Informe sua senha da VPN.")
            self.entry_pass.grab_focus()
            return

        save_config(
            ovpn_path=ovpn_path,
            username=username,
            password=password,
            remember_username=self.chk_remember_user.get_active(),
            remember_password=self.chk_remember_pass.get_active(),
        )

        # Clear previous log view
        self.log_buffer.set_text("")
        self.vpn.connect(ovpn_path, username, password)

    def _on_vpn_status_threadsafe(self, state: str, message: str) -> None:
        GLib.idle_add(self._set_status_ui, state, message)

    def _on_vpn_log_threadsafe(self, text: str) -> None:
        GLib.idle_add(self._append_log, text)

    def _set_status_ui(self, state: str, message: str) -> bool:
        self._current_state = state
        ctx = self.status_box.get_style_context()
        for cls in (
            "status-disconnected",
            "status-connecting",
            "status-connected",
            "status-error",
        ):
            ctx.remove_class(cls)

        btn_ctx = self.btn_connect.get_style_context()
        btn_ctx.remove_class("suggested-action")
        btn_ctx.remove_class("destructive-action")

        if state == "connected":
            ctx.add_class("status-connected")
            self.status_icon.set_from_icon_name(
                "network-vpn-symbolic", Gtk.IconSize.LARGE_TOOLBAR
            )
            self.btn_connect.set_label("Desconectar")
            btn_ctx.add_class("destructive-action")
            self._set_inputs_sensitive(False)
            self._notify("VPN Conectada", "Conexão OpenVPN estabelecida.")
        elif state in ("connecting", "disconnecting"):
            ctx.add_class("status-connecting")
            self.status_icon.set_from_icon_name(
                "network-vpn-acquiring-symbolic", Gtk.IconSize.LARGE_TOOLBAR
            )
            self.btn_connect.set_label("Cancelar" if state == "connecting" else "Desconectando...")
            btn_ctx.add_class("destructive-action")
            self._set_inputs_sensitive(False)
        elif state == "error":
            ctx.add_class("status-error")
            self.status_icon.set_from_icon_name(
                "dialog-error-symbolic", Gtk.IconSize.LARGE_TOOLBAR
            )
            self.btn_connect.set_label("Conectar")
            btn_ctx.add_class("suggested-action")
            self._set_inputs_sensitive(True)
            self.log_expander.set_expanded(True)
            self._notify("Erro na VPN", message)
        else:
            ctx.add_class("status-disconnected")
            self.status_icon.set_from_icon_name(
                "network-vpn-offline-symbolic", Gtk.IconSize.LARGE_TOOLBAR
            )
            self.btn_connect.set_label("Conectar")
            btn_ctx.add_class("suggested-action")
            self._set_inputs_sensitive(True)
            self.uptime_label.set_text("")
            if self._last_notified_state == "connected":
                self._notify("VPN Desconectada", "A conexão OpenVPN foi encerrada.")

        self._last_notified_state = state
        self.status_label.set_text(message)
        self._update_tray_state(state, message)
        return False

    def _set_inputs_sensitive(self, sensitive: bool) -> None:
        self.file_chooser.set_sensitive(sensitive)
        self.entry_user.set_sensitive(sensitive)
        self.entry_pass.set_sensitive(sensitive)
        self.chk_remember_user.set_sensitive(sensitive)
        self.chk_remember_pass.set_sensitive(sensitive)

    def _append_log(self, text: str) -> bool:
        end_iter = self.log_buffer.get_end_iter()
        self.log_buffer.insert(end_iter, text)
        mark = self.log_buffer.create_mark(None, self.log_buffer.get_end_iter(), False)
        self.log_view.scroll_to_mark(mark, 0.0, True, 0.0, 1.0)
        return False

    def _update_uptime_tick(self) -> bool:
        if self._current_state == "connected":
            self.uptime_label.set_text(self.vpn.get_uptime_str())
        return True

    def _notify(self, title: str, body: str) -> None:
        try:
            n = Notify.Notification.new(title, body, "network-vpn")
            n.show()
        except Exception:
            pass

    def _show_error_dialog(self, message: str) -> None:
        dialog = Gtk.MessageDialog(
            transient_for=self,
            flags=0,
            message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.OK,
            text=message,
        )
        dialog.run()
        dialog.destroy()

    def _setup_tray_indicator(self) -> None:
        if AppIndicator3 is None:
            return
        self._indicator = AppIndicator3.Indicator.new(
            "openvpn-gui",
            "network-vpn-offline-symbolic",
            AppIndicator3.IndicatorCategory.APPLICATION_STATUS,
        )
        self._indicator.set_status(AppIndicator3.IndicatorStatus.ACTIVE)

        menu = Gtk.Menu()

        self._tray_status_item = Gtk.MenuItem(label="Status: Desconectado")
        self._tray_status_item.set_sensitive(False)
        menu.append(self._tray_status_item)

        menu.append(Gtk.SeparatorMenuItem())

        item_open = Gtk.MenuItem(label="Abrir OpenVPN")
        item_open.connect("activate", lambda *_: (self.show_all(), self.present()))
        menu.append(item_open)

        self._tray_disconnect_item = Gtk.MenuItem(label="Desconectar")
        self._tray_disconnect_item.set_sensitive(False)
        self._tray_disconnect_item.connect("activate", lambda *_: self.vpn.disconnect())
        menu.append(self._tray_disconnect_item)

        menu.append(Gtk.SeparatorMenuItem())

        item_quit = Gtk.MenuItem(label="Sair")
        item_quit.connect("activate", self._on_tray_quit)
        menu.append(item_quit)

        menu.show_all()
        self._indicator.set_menu(menu)

    def _update_tray_state(self, state: str, message: str) -> None:
        if self._indicator is None:
            return
        icon = (
            "network-vpn-symbolic"
            if state == "connected"
            else "network-vpn-acquiring-symbolic"
            if state in ("connecting", "disconnecting")
            else "network-vpn-offline-symbolic"
        )
        self._indicator.set_icon_full(icon, message)
        if self._tray_status_item is not None:
            self._tray_status_item.set_label(f"Status: {message}")
        if self._tray_disconnect_item is not None:
            self._tray_disconnect_item.set_sensitive(state in ("connected", "connecting"))

    def _on_tray_quit(self, _item) -> None:
        if self.vpn.is_running():
            self.vpn.disconnect()
        self.vpn.stop_monitoring()
        app = self.get_application()
        if app is not None:
            app.quit()

    def _on_delete_event(self, _widget, _event) -> bool:
        if self._indicator is not None:
            # Minimize to top-bar tray icon like Discord
            self.hide()
            return True

        if not self.vpn.is_running():
            self.vpn.stop_monitoring()
            return False

        dialog = Gtk.MessageDialog(
            transient_for=self,
            flags=0,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.NONE,
            text="A VPN ainda está conectada",
        )
        dialog.format_secondary_text(
            "Você deseja desconectar a VPN antes de fechar ou mantê-la ativa em segundo plano?"
        )
        dialog.add_button("Cancelar", Gtk.ResponseType.CANCEL)
        dialog.add_button("Manter em segundo plano", Gtk.ResponseType.NO)
        dialog.add_button("Desconectar e sair", Gtk.ResponseType.YES)
        response = dialog.run()
        dialog.destroy()

        if response == Gtk.ResponseType.CANCEL:
            return True
        if response == Gtk.ResponseType.YES:
            self.vpn.disconnect()
        self.vpn.stop_monitoring()
        return False


class OpenVPNApp(Gtk.Application):
    """GTK Application wrapper."""

    def __init__(self) -> None:
        super().__init__(
            application_id="br.local.openvpn.gui",
            flags=Gio.ApplicationFlags.FLAGS_NONE,
        )

    def do_activate(self) -> None:
        Notify.init("OpenVPN")
        win = self.props.active_window
        if not win:
            win = OpenVPNWindow(self)
        win.show_all()
        win.present()


def main() -> int:
    app = OpenVPNApp()
    return app.run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
