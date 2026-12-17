#!/usr/bin/env python3
# src/user_manager/user_manager.py

import grp
import os
import pwd
import shutil
import subprocess
import sys
import grp
import json

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
SRC_DIR = os.path.dirname(CURRENT_DIR)
for p in (CURRENT_DIR, SRC_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

try:
    from sys_i18n import _
except ImportError:
    _ = lambda s: s

import gettext
import locale

APP_DOMAIN = "user-manager"
CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
LOCAL_LOCALE_DIR = os.path.join(CURRENT_DIR, "locale")
SYS_LOCALE_DIR = "/usr/share/locale"

LOCALE_DIR = LOCAL_LOCALE_DIR if os.path.isdir(LOCAL_LOCALE_DIR) else SYS_LOCALE_DIR

try:
    locale.setlocale(locale.LC_ALL, "")
except locale.Error:
    pass

_translation = gettext.translation(APP_DOMAIN, localedir=LOCALE_DIR, fallback=True)
_ = _translation.gettext


COMMON_GROUPS = [
    ("sudo", "Administrator privileges (Debian/Ubuntu)"),
    ("wheel", "Administrator privileges (Arch/Fedora)"),
    ("adm", "Read system logs"),
    ("docker", "Manage Docker containers"),
    ("libvirt", "Manage virtual machines"),
    ("video", "Video devices & GPU acceleration"),
    ("audio", "Audio devices"),
    ("plugdev", "Removable storage & USB devices"),
    ("netdev", "Network configuration"),
    ("lpadmin", "Printer administration"),
]

VALID_SHELLS = [
    "/bin/bash",
    "/bin/zsh",
    "/usr/bin/fish",
    "/bin/sh",
    "/usr/sbin/nologin",
]


def _run_privileged(cmd_list, stdin_text=None):
    """Выполняет системную команду через pkexec (или напрямую, если уже root)."""
    full_cmd = cmd_list if os.geteuid() == 0 else ["pkexec"] + cmd_list
    try:
        res = subprocess.run(
            full_cmd,
            input=stdin_text,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if res.returncode == 0:
            return True, ""
        if res.returncode in (126, 127) and "dismissed" in res.stderr.lower():
            return False, ""
        err = res.stderr.strip() or res.stdout.strip() or f"Exit code {res.returncode}"
        return False, err
    except OSError as e:
        return False, str(e)


def _get_real_users():
    """Возвращает список реальных пользователей системы (UID >= 1000, кроме nobody)."""
    users = []
    current_user = os.environ.get("USER")
    for pw in pwd.getpwall():
        if pw.pw_uid >= 1000 and pw.pw_name not in ("nobody", "nfsnobody"):
            gecos = pw.pw_gecos.split(",")[0].strip()
            users.append(
                {
                    "name": pw.pw_name,
                    "uid": pw.pw_uid,
                    "gid": pw.pw_gid,
                    "full_name": gecos,
                    "home": pw.pw_dir,
                    "shell": pw.pw_shell,
                }
            )
    users.sort(key=lambda u: (u["name"] != current_user, u["uid"]))
    return users


def _get_user_groups(username, primary_gid):
    """Возвращает множество всех групп, в которых состоит пользователь."""
    result = set()
    try:
        primary_grp = grp.getgrgid(primary_gid).gr_name
        result.add(primary_grp)
    except KeyError:
        pass

    for g in grp.getgrall():
        if username in g.gr_mem:
            result.add(g.gr_name)
    return result


def _is_account_locked(username):
    """Проверяет статус блокировки через passwd -S."""
    try:
        res = subprocess.run(
            ["passwd", "-S", username],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
        )
        if res.returncode == 0:
            parts = res.stdout.split()
            if len(parts) >= 2:
                return parts[1].startswith("L")
    except OSError:
        pass
    return False


class UserManagerWindow(Gtk.Window):
    def __init__(self, parent=None, initial_user=None):
        super().__init__(title=_("User Accounts"))
        self._config_dir = os.path.join(GLib.get_user_config_dir(), "user-manager")
        self._geometry_file = os.path.join(self._config_dir, "geometry.json")
        self._geom = self._load_geometry()

        self.set_default_size(self._geom.get("width", 720), self._geom.get("height", 480))
        if "x" in self._geom and "y" in self._geom:
            self.set_position(Gtk.WindowPosition.NONE)
            self.move(int(self._geom["x"]), int(self._geom["y"]))
        else:
            self.set_position(Gtk.WindowPosition.CENTER)

        self.set_icon_name("system-users")
        if parent is not None:
            self.set_transient_for(parent)

        self.current_login = pwd.getpwuid(os.getuid()).pw_name
        self.selected_username = initial_user or self.current_login
        self._users_map = {}
        self._group_checks = {}
        self._is_loading_ui = False

        self.connect("configure-event", self._on_configure_event)
        self.connect("delete-event", self._on_delete_event)

        self._build_ui()
        self._reload_users()

    def _load_geometry(self):
        try:
            if os.path.isfile(self._geometry_file):
                with open(self._geometry_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        return data
        except Exception:
            pass
        return {"width": 720, "height": 480}

    def _save_geometry(self):
        try:
            os.makedirs(self._config_dir, exist_ok=True)
            with open(self._geometry_file, "w", encoding="utf-8") as f:
                json.dump(self._geom, f, indent=2)
                f.write("\n")
        except Exception:
            pass

    def _on_configure_event(self, widget, event):
        if self.get_visible():
            x, y = self.get_position()
            w, h = self.get_size()
            self._geom["x"] = x
            self._geom["y"] = y
            self._geom["width"] = w
            self._geom["height"] = h
        return False

    def _on_delete_event(self, widget, event):
        self._save_geometry()
        return False

    def _build_ui(self):
        root_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self.add(root_box)

        # --- Левая колонка: список пользователей + кнопки +/- ---
        left_panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        left_panel.set_size_request(220, -1)

        scroll_users = Gtk.ScrolledWindow()
        scroll_users.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        self.user_listbox = Gtk.ListBox()
        self.user_listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.user_listbox.connect("row-selected", self._on_user_row_selected)
        scroll_users.add(self.user_listbox)
        left_panel.pack_start(scroll_users, True, True, 0)

        toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        toolbar.set_border_width(6)

        add_btn = Gtk.Button.new_from_icon_name("list-add-symbolic", Gtk.IconSize.BUTTON)
        add_btn.set_tooltip_text(_("Add new user..."))
        add_btn.connect("clicked", self._on_add_user_clicked)

        self.del_btn = Gtk.Button.new_from_icon_name("list-remove-symbolic", Gtk.IconSize.BUTTON)
        self.del_btn.set_tooltip_text(_("Delete selected user..."))
        self.del_btn.connect("clicked", self._on_delete_user_clicked)

        toolbar.pack_start(add_btn, False, False, 0)
        toolbar.pack_start(self.del_btn, False, False, 0)
        left_panel.pack_end(toolbar, False, False, 0)

        root_box.pack_start(left_panel, False, False, 0)
        root_box.pack_start(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL), False, False, 0)

        # --- Правая колонка: детали выбранного пользователя ---
        right_scroll = Gtk.ScrolledWindow()
        right_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        root_box.pack_start(right_scroll, True, True, 0)

        right_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        right_box.set_border_width(18)
        right_scroll.add(right_box)

        # Шапка профиля (Аватар + Имя + Логин/UID)
        header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)

        avatar_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.avatar_image = Gtk.Image()
        self.avatar_image.set_size_request(72, 72)
        avatar_box.pack_start(self.avatar_image, False, False, 0)

        self.avatar_btn = Gtk.Button(label=_("Change Avatar..."))
        self.avatar_btn.connect("clicked", self._on_change_avatar_clicked)
        avatar_box.pack_start(self.avatar_btn, False, False, 0)
        header_box.pack_start(avatar_box, False, False, 0)

        info_grid = Gtk.Grid()
        info_grid.set_row_spacing(8)
        info_grid.set_column_spacing(12)
        info_grid.set_valign(Gtk.Align.CENTER)

        info_grid.attach(Gtk.Label(label=_("Full Name:"), xalign=0), 0, 0, 1, 1)
        self.fullname_entry = Gtk.Entry()
        self.fullname_entry.set_hexpand(True)
        self.fullname_entry.connect("activate", self._on_save_profile_clicked)
        info_grid.attach(self.fullname_entry, 1, 0, 1, 1)

        info_grid.attach(Gtk.Label(label=_("Username:"), xalign=0), 0, 1, 1, 1)
        self.username_val_lbl = Gtk.Label(xalign=0)
        info_grid.attach(self.username_val_lbl, 1, 1, 1, 1)

        info_grid.attach(Gtk.Label(label=_("Login Shell:"), xalign=0), 0, 2, 1, 1)
        self.shell_combo = Gtk.ComboBoxText.new_with_entry()
        for sh in VALID_SHELLS:
            if os.path.exists(sh):
                self.shell_combo.append_text(sh)
        info_grid.attach(self.shell_combo, 1, 2, 1, 1)

        header_box.pack_start(info_grid, True, True, 0)
        right_box.pack_start(header_box, False, False, 0)

        # Кнопки действий (Сохранить имя/шелл, Сменить пароль, Блокировать)
        actions_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)

        save_profile_btn = Gtk.Button(label=_("Save Profile"))
        save_profile_btn.get_style_context().add_class("suggested-action")
        save_profile_btn.connect("clicked", self._on_save_profile_clicked)
        actions_box.pack_start(save_profile_btn, False, False, 0)

        passwd_btn = Gtk.Button(label=_("Change Password..."))
        passwd_btn.connect("clicked", self._on_change_password_clicked)
        actions_box.pack_start(passwd_btn, False, False, 0)

        self.lock_btn = Gtk.Button(label=_("Lock Account"))
        self.lock_btn.connect("clicked", self._on_toggle_lock_clicked)
        actions_box.pack_end(self.lock_btn, False, False, 0)

        right_box.pack_start(actions_box, False, False, 0)
        right_box.pack_start(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL), False, False, 0)

        # Секция групп пользователя
        grp_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        grp_title = Gtk.Label(xalign=0)
        grp_title.set_markup(
            f"<b>{GLib.markup_escape_text(_('System Groups & Privileges'))}</b>"
        )
        grp_header.pack_start(grp_title, True, True, 0)

        apply_grp_btn = Gtk.Button(label=_("Apply Groups"))
        apply_grp_btn.connect("clicked", self._on_apply_groups_clicked)
        grp_header.pack_end(apply_grp_btn, False, False, 0)
        right_box.pack_start(grp_header, False, False, 0)

        grp_grid = Gtk.Grid()
        grp_grid.set_row_spacing(6)
        grp_grid.set_column_spacing(16)

        all_system_groups = {g.gr_name for g in grp.getgrall()}
        row_idx = 0
        for grp_name, desc in COMMON_GROUPS:
            if grp_name not in all_system_groups:
                continue
            chk = Gtk.CheckButton(label=grp_name)
            chk.set_tooltip_text(_(desc))
            desc_lbl = Gtk.Label(xalign=0)
            desc_lbl.set_markup(
                f"<span alpha='70%'>{GLib.markup_escape_text(_(desc))}</span>"
            )
            desc_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            grp_grid.attach(chk, 0, row_idx, 1, 1)
            grp_grid.attach(desc_lbl, 1, row_idx, 1, 1)
            self._group_checks[grp_name] = chk
            row_idx += 1

        right_box.pack_start(grp_grid, False, False, 0)

    def _load_avatar_for_user(self, home_dir, pixel_size=72):
        face_path = os.path.join(home_dir, ".face")
        if os.path.isfile(face_path):
            try:
                pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                    face_path, pixel_size, pixel_size, True
                )
                self.avatar_image.set_from_pixbuf(pb)
                return
            except Exception:
                pass
        self.avatar_image.set_from_icon_name(
            "avatar-default-symbolic", Gtk.IconSize.DIALOG
        )
        self.avatar_image.set_pixel_size(pixel_size)

    def _reload_users(self):
        self._is_loading_ui = True
        for child in self.user_listbox.get_children():
            self.user_listbox.remove(child)

        users = _get_real_users()
        self._users_map = {u["name"]: u for u in users}

        target_row = None
        for u in users:
            row = Gtk.ListBoxRow()
            row.username = u["name"]
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            box.set_border_width(8)

            icon = Gtk.Image.new_from_icon_name(
                "avatar-default-symbolic", Gtk.IconSize.MENU
            )
            icon.set_pixel_size(24)

            vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            title = u["full_name"] or u["name"]
            lbl_name = Gtk.Label(xalign=0)
            lbl_name.set_markup(f"<b>{GLib.markup_escape_text(title)}</b>")
            lbl_sub = Gtk.Label(xalign=0)
            badge = f" ({_('you')})" if u["name"] == self.current_login else ""
            lbl_sub.set_markup(
                f"<small><span alpha='65%'>{GLib.markup_escape_text(u['name'])}{badge}</span></small>"
            )
            vbox.pack_start(lbl_name, False, False, 0)
            vbox.pack_start(lbl_sub, False, False, 0)

            box.pack_start(icon, False, False, 0)
            box.pack_start(vbox, True, True, 0)
            row.add(box)
            self.user_listbox.add(row)

            if u["name"] == self.selected_username:
                target_row = row

        self.user_listbox.show_all()
        self._is_loading_ui = False

        children = self.user_listbox.get_children()
        if target_row is None and children:
            target_row = children[0]
        if target_row is not None:
            self.user_listbox.select_row(target_row)

    def _on_user_row_selected(self, listbox, row):
        if self._is_loading_ui or row is None:
            return
        username = getattr(row, "username", None)
        u = self._users_map.get(username)
        if not u:
            return

        self.selected_username = username
        self.fullname_entry.set_text(u["full_name"])
        self.username_val_lbl.set_markup(
            f"<b>{GLib.markup_escape_text(u['name'])}</b>  "
            f"<span alpha='65%'>(UID: {u['uid']}, Home: {GLib.markup_escape_text(u['home'])})</span>"
        )
        self.shell_combo.get_child().set_text(u["shell"])
        self._load_avatar_for_user(u["home"])

        is_self = username == self.current_login
        self.del_btn.set_sensitive(not is_self)
        self.lock_btn.set_sensitive(not is_self)
        self.avatar_btn.set_sensitive(is_self or os.geteuid() == 0)

        locked = _is_account_locked(username)
        self.lock_btn.set_label(
            _("Unlock Account") if locked else _("Lock Account")
        )

        user_groups = _get_user_groups(username, u["gid"])
        for grp_name, chk in self._group_checks.items():
            chk.set_active(grp_name in user_groups)

    def _show_error(self, msg):
        if not msg:
            return
        dlg = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            message_type=Gtk.MessageType.ERROR,
            buttons=Gtk.ButtonsType.OK,
            text=_("Operation Failed"),
        )
        dlg.format_secondary_text(msg)
        dlg.run()
        dlg.destroy()

    def _on_change_avatar_clicked(self, button):
        u = self._users_map.get(self.selected_username)
        if not u:
            return

        dlg = Gtk.FileChooserDialog(
            title=_("Select Avatar Image"),
            parent=self,
            action=Gtk.FileChooserAction.OPEN,
        )
        dlg.add_buttons(
            _("Cancel"), Gtk.ResponseType.CANCEL,
            _("Select"), Gtk.ResponseType.OK,
        )
        flt = Gtk.FileFilter()
        flt.set_name(_("Images (PNG, JPEG)"))
        flt.add_mime_type("image/png")
        flt.add_mime_type("image/jpeg")
        dlg.add_filter(flt)

        if dlg.run() == Gtk.ResponseType.OK:
            src_path = dlg.get_filename()
            dst_path = os.path.join(u["home"], ".face")
            try:
                pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                    src_path, 256, 256, True
                )
                pb.savev(dst_path, "png", [], [])
                self._load_avatar_for_user(u["home"])
            except Exception as e:
                self._show_error(str(e))
        dlg.destroy()

    def _on_save_profile_clicked(self, widget):
        u = self._users_map.get(self.selected_username)
        if not u:
            return

        new_name = self.fullname_entry.get_text().strip()
        new_shell = self.shell_combo.get_child().get_text().strip()
        is_self = u["name"] == self.current_login

        if new_name != u["full_name"]:
            if is_self and shutil.which("chfn"):
                res = subprocess.run(
                    ["chfn", "-f", new_name], capture_output=True, text=True
                )
                if res.returncode != 0:
                    ok, err = _run_privileged(["chfn", "-f", new_name, u["name"]])
                    if not ok:
                        self._show_error(err)
                        return
            else:
                ok, err = _run_privileged(["chfn", "-f", new_name, u["name"]])
                if not ok:
                    self._show_error(err)
                    return

        if new_shell and new_shell != u["shell"]:
            ok, err = _run_privileged(["usermod", "-s", new_shell, u["name"]])
            if not ok:
                self._show_error(err)
                return

        self._reload_users()

    def _on_change_password_clicked(self, button):
        u = self._users_map.get(self.selected_username)
        if not u:
            return

        dlg = Gtk.Dialog(
            title=_("Change Password"), transient_for=self, modal=True
        )
        dlg.add_buttons(
            _("Cancel"), Gtk.ResponseType.CANCEL,
            _("Change"), Gtk.ResponseType.OK,
        )
        dlg.set_default_response(Gtk.ResponseType.OK)

        box = dlg.get_content_area()
        box.set_border_width(14)
        box.set_spacing(8)

        lbl = Gtk.Label(
            label=_("Enter new password for '{user}':").format(user=u["name"]),
            xalign=0,
        )
        p1 = Gtk.Entry()
        p1.set_visibility(False)
        p1.set_placeholder_text(_("New password"))
        p2 = Gtk.Entry()
        p2.set_visibility(False)
        p2.set_placeholder_text(_("Confirm password"))
        p2.set_activates_default(True)

        box.pack_start(lbl, False, False, 0)
        box.pack_start(p1, False, False, 0)
        box.pack_start(p2, False, False, 0)
        dlg.show_all()

        if dlg.run() == Gtk.ResponseType.OK:
            pw1, pw2 = p1.get_text(), p2.get_text()
            if not pw1 or pw1 != pw2:
                dlg.destroy()
                self._show_error(_("Passwords do not match or are empty."))
                return
            ok, err = _run_privileged(
                ["chpasswd"], stdin_text=f"{u['name']}:{pw1}\n"
            )
            if not ok:
                self._show_error(err)
        dlg.destroy()

    def _on_toggle_lock_clicked(self, button):
        u = self._users_map.get(self.selected_username)
        if not u or u["name"] == self.current_login:
            return
        locked = _is_account_locked(u["name"])
        flag = "-U" if locked else "-L"
        ok, err = _run_privileged(["usermod", flag, u["name"]])
        if not ok:
            self._show_error(err)
            return
        self._reload_users()

    def _on_apply_groups_clicked(self, button):
        u = self._users_map.get(self.selected_username)
        if not u:
            return

        current_groups = _get_user_groups(u["name"], u["gid"])
        to_add = []
        to_remove = []

        for grp_name, chk in self._group_checks.items():
            wanted = chk.get_active()
            has = grp_name in current_groups
            if wanted and not has:
                to_add.append(grp_name)
            elif not wanted and has:
                to_remove.append(grp_name)

        if to_add:
            ok, err = _run_privileged(
                ["usermod", "-aG", ",".join(to_add), u["name"]]
            )
            if not ok:
                self._show_error(err)
                return

        for g in to_remove:
            ok, err = _run_privileged(["gpasswd", "-d", u["name"], g])
            if not ok:
                self._show_error(err)
                return

        self._reload_users()

    def _on_add_user_clicked(self, button):
        dlg = Gtk.Dialog(
            title=_("Add New User"), transient_for=self, modal=True
        )
        dlg.add_buttons(
            _("Cancel"), Gtk.ResponseType.CANCEL,
            _("Create"), Gtk.ResponseType.OK,
        )
        dlg.set_default_response(Gtk.ResponseType.OK)

        box = dlg.get_content_area()
        box.set_border_width(14)
        box.set_spacing(8)

        user_entry = Gtk.Entry()
        user_entry.set_placeholder_text(_("Username (e.g. alex)"))
        full_entry = Gtk.Entry()
        full_entry.set_placeholder_text(_("Full Name (optional)"))
        pw_entry = Gtk.Entry()
        pw_entry.set_visibility(False)
        pw_entry.set_placeholder_text(_("Initial password"))
        admin_chk = Gtk.CheckButton(
            label=_("Grant administrator privileges (sudo)")
        )

        for w in (user_entry, full_entry, pw_entry, admin_chk):
            box.pack_start(w, False, False, 0)
        dlg.show_all()

        if dlg.run() == Gtk.ResponseType.OK:
            uname = user_entry.get_text().strip()
            fname = full_entry.get_text().strip()
            pw = pw_entry.get_text()
            if not uname or not uname.isidentifier():
                dlg.destroy()
                self._show_error(_("Invalid username."))
                return

            cmd = ["useradd", "-m", "-s", "/bin/bash"]
            if fname:
                cmd += ["-c", fname]
            if admin_chk.get_active():
                all_grps = {g.gr_name for g in grp.getgrall()}
                adm_grp = (
                    "sudo"
                    if "sudo" in all_grps
                    else ("wheel" if "wheel" in all_grps else None)
                )
                if adm_grp:
                    cmd += ["-G", adm_grp]
            cmd.append(uname)

            ok, err = _run_privileged(cmd)
            if not ok:
                dlg.destroy()
                self._show_error(err)
                return

            if pw:
                _run_privileged(["chpasswd"], stdin_text=f"{uname}:{pw}\n")

            self.selected_username = uname
            self._reload_users()
        dlg.destroy()

    def _on_delete_user_clicked(self, button):
        u = self._users_map.get(self.selected_username)
        if not u or u["name"] == self.current_login:
            return

        dlg = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.NONE,
            text=_("Delete user '{user}'?").format(user=u["name"]),
        )
        dlg.format_secondary_text(
            _(
                "This will permanently remove the account and its home directory ({home})."
            ).format(home=u["home"])
        )
        dlg.add_button(_("Cancel"), Gtk.ResponseType.CANCEL)
        del_btn = dlg.add_button(_("Delete"), Gtk.ResponseType.OK)
        del_btn.get_style_context().add_class("destructive-action")

        if dlg.run() == Gtk.ResponseType.OK:
            ok, err = _run_privileged(["userdel", "-r", u["name"]])
            if not ok:
                self._show_error(err)
            else:
                self.selected_username = self.current_login
                self._reload_users()
        dlg.destroy()


_active_win = None

def show_user_manager(parent=None, initial_user=None):
    """Публичная точка входа для импорта в меню «Пуск»."""
    global _active_win
    if _active_win is not None and _active_win.get_visible():
        _active_win.present()
        return _active_win

    win = UserManagerWindow(parent=parent, initial_user=initial_user)
    win.connect("destroy", lambda w: globals().update(_active_win=None))
    _active_win = win
    win.show_all()
    if "x" in win._geom and "y" in win._geom:
        win.move(int(win._geom["x"]), int(win._geom["y"]))
    return win



if __name__ == "__main__":
    win = show_user_manager()
    win.connect("destroy", Gtk.main_quit)
    Gtk.main()
