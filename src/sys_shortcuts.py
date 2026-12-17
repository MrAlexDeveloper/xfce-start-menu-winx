# sys_shortcuts.py

import shutil
import subprocess
import subprocess

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk
from sys_i18n import _

# Клавиши-модификаторы, которые НЕ должны быть привязаны в xfconf,
# иначе xfsettingsd перехватывает их на KeyPress и ломает Win+Up/Down и др.
RELEASED_KEYS = ("Super_L", "Super_R")

# Единый эталонный реестр глобальных хоткеев плагина (Single Source of Truth):
# event_name: (xfce_accel, conflicting_xfconf_paths)
# fmt: off
DEFAULT_SHORTCUTS = {
    "winx":          ("<Super>x", []),
    "settings":      ("<Super>i", ["/commands/default/<Super>i", "/commands/custom/<Super>I"]),
    "file_explorer": ("<Super>e", ["/commands/default/<Super>e"]),
    "search":        ("<Super>s", ["/commands/default/<Super>s"]),
    "run":           ("<Super>r", ["/commands/default/<Super>r"]),
    "task_manager":  ("<Primary><Shift>Escape", ["/commands/default/<Primary><Shift>Escape"]),
    "desktop":       ("<Super>d", ["/commands/default/<Super>d"]),
    "calculator":    ("<Super>c", ["/commands/default/<Super>c"]),
}

LOCK_CANDIDATES = (
    ("xfce4-screensaver-command", "xfce4-screensaver-command --lock"),
    ("light-locker-command",      "light-locker-command --lock"),
    ("mate-screensaver-command",  "mate-screensaver-command --lock"),
    ("gnome-screensaver-command", "gnome-screensaver-command --lock"),
    ("xscreensaver-command",      "xscreensaver-command -lock"),
)
# fmt: on


def _detect_lock_command():
    """Возвращает команду блокировки для установленного в системе скринсейвера."""
    for binary, full_cmd in LOCK_CANDIDATES:
        if shutil.which(binary):
            return full_cmd
    return None


_user_dismissed_drift = False


def _xfconf_get(channel, prop_path):
    try:
        res = subprocess.run(
            ["xfconf-query", "-c", channel, "-p", prop_path],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
        )
        if res.returncode == 0:
            return res.stdout.strip()
    except OSError:
        pass
    return None


def _xfconf_reset(channel, prop_path):
    try:
        subprocess.run(
            ["xfconf-query", "-c", channel, "-p", prop_path, "-r"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except OSError:
        pass


def _xfconf_set(channel, prop_path, value):
    _xfconf_reset(channel, prop_path)
    try:
        subprocess.run(
            [
                "xfconf-query",
                "-c",
                channel,
                "-p",
                prop_path,
                "-n",
                "-t",
                "string",
                "-s",
                value,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except OSError:
        pass


def _humanize_accel(accel):
    """Преобразует XFCE-строку вида '<Super>i' в читаемый вид 'Win+I'."""
    if not accel:
        return ""
    formatted = (
        accel.replace("<Super>", "Win+")
        .replace("<Primary>", "Ctrl+")
        .replace("<Control>", "Ctrl+")
        .replace("<Alt>", "Alt+")
        .replace("<Shift>", "Shift+")
        .replace("Super_L", "Win")
        .replace("Super_R", "Win (Right)")
        .replace("Escape", "Esc")
    )
    if "+" in formatted:
        prefix, key = formatted.rsplit("+", 1)
        if len(key) == 1:
            formatted = f"{prefix}+{key.upper()}"
    return formatted

def check_shortcuts_drift(plugin_name="start-menu", shortcuts_map=None):
    """Возвращает список несоответствий между эталоном и реальным xfconf."""
    if shortcuts_map is None:
        shortcuts_map = DEFAULT_SHORTCUTS

    issues = []

    # Проверяем, что Super_L и Super_R не захвачены xfsettingsd
    for key in RELEASED_KEYS:
        for base in ("/commands/custom", "/xfwm4/custom"):
            path = f"{base}/{key}"
            val = _xfconf_get("xfce4-keyboard-shortcuts", path)
            if val is not None:
                issues.append(f"• {_humanize_accel(key)}: '{val}' → must be unbound")

    for event_name, (accel, conflicts) in shortcuts_map.items():
        if not accel:
            continue
        human_accel = _humanize_accel(accel)
        expected_cmd = f"xfce4-panel --plugin-event={plugin_name}:{event_name}:bool:true"
        actual_cmd = _xfconf_get("xfce4-keyboard-shortcuts", f"/commands/custom/{accel}")
        if actual_cmd != expected_cmd:
            issues.append(f"• {human_accel}: '{actual_cmd or 'None'}' → '{event_name}'")

        custom_conflicts = [p for p in conflicts if "/custom/" in p] + [f"/xfwm4/custom/{accel}"]
        for path in custom_conflicts:
            if _xfconf_get("xfce4-keyboard-shortcuts", path) is not None:
                issues.append(f"• {human_accel}: conflict at {path}")

    # Проверяем работоспособность xflock4 и привязку Win+L
    detected_lock = _detect_lock_command()
    if detected_lock and shutil.which("xflock4"):
        cur_lock_cmd = _xfconf_get("xfce4-session", "/general/LockCommand")
        if (not cur_lock_cmd or
            cur_lock_cmd in ("true", "false") or
            not shutil.which(cur_lock_cmd.split()[0])):
            issues.append(f"• xflock4 LockCommand: '{cur_lock_cmd or 'None'}' → '{detected_lock}'")

        win_l_custom = _xfconf_get("xfce4-keyboard-shortcuts", "/commands/custom/<Super>l")
        if win_l_custom != "xflock4":
            win_l_default = _xfconf_get("xfce4-keyboard-shortcuts", "/commands/default/<Super>l")
            actual_l = win_l_custom or win_l_default or "None"
            issues.append(f"• Win+L: '{actual_l}' → 'xflock4'")

    return issues


def sync_plugin_shortcuts(plugin_name="start-menu", shortcuts_map=None):
    """Принудительно записывает эталонные хоткеи плагина и освобождает Super_L/Super_R."""
    if shortcuts_map is None:
        shortcuts_map = DEFAULT_SHORTCUTS

    # Освобождаем Super_L / Super_R для нативной работы Win+Up/Down и одиночного нажатия
    for key in RELEASED_KEYS:
        _xfconf_reset("xfce4-keyboard-shortcuts", f"/commands/custom/{key}")
        _xfconf_reset("xfce4-keyboard-shortcuts", f"/xfwm4/custom/{key}")

    for event_name, (accel, conflicts) in shortcuts_map.items():
        if not accel:
            continue
        custom_conflicts = [p for p in conflicts if "/custom/" in p] + [f"/xfwm4/custom/{accel}"]
        for path in custom_conflicts:
            _xfconf_reset("xfce4-keyboard-shortcuts", path)
        cmd = f"xfce4-panel --plugin-event={plugin_name}:{event_name}:bool:true"
        _xfconf_set("xfce4-keyboard-shortcuts", f"/commands/custom/{accel}", cmd)

    # Настраиваем xflock4 и переводим Win+L на xflock4
    detected_lock = _detect_lock_command()
    if detected_lock and shutil.which("xflock4"):
        cur_lock_cmd = _xfconf_get("xfce4-session", "/general/LockCommand")
        if (
            not cur_lock_cmd
            or cur_lock_cmd in ("true", "false")
            or not shutil.which(cur_lock_cmd.split()[0])
        ):
            _xfconf_reset("xfce4-session", "/general/LockCommand")
            _xfconf_set("xfce4-session", "/general/LockCommand", detected_lock)
        _xfconf_reset("xfce4-keyboard-shortcuts", "/xfwm4/custom/<Super>l")
        _xfconf_set("xfce4-keyboard-shortcuts", "/commands/custom/<Super>l", "xflock4")

def ensure_plugin_shortcuts(plugin_name="start-menu", interactive=True):
    """Проверяет хоткеи и при расхождении предлагает пользователю исправить их."""
    global _user_dismissed_drift
    if _user_dismissed_drift:
        return True

    issues = check_shortcuts_drift(plugin_name)
    if not issues:
        return True

    if not interactive:
        sync_plugin_shortcuts(plugin_name)
        return True

    from sys_actions import _build_xfce_dialog

    dialog = _build_xfce_dialog(
        win_title=_("System Menu"),
        primary_text=_("Keyboard shortcuts mismatch detected for Xfce Start Menu."),
        secondary_text=(
            _(
                "Fix incompatible shortcuts now?\n\n"
                "If left as is, system menu hotkeys may work unstably.\n\n"
                "You can also review them manually in: \nSettings → Keyboard → Application Shortcuts.\n\n"
            )
            + "\n".join(issues[:10])
        ),
        icon_name="dialog-warning",
        buttons=[
            (_("Leave as is"), Gtk.ResponseType.CANCEL, None),
            (_("Open Keyboard..."), Gtk.ResponseType.HELP, None),
            (_("Fix now"), Gtk.ResponseType.OK, "suggested-action"),
        ],
        default_response=Gtk.ResponseType.OK,
    )
    response = dialog.run()
    dialog.destroy()

    if response == Gtk.ResponseType.OK:
        sync_plugin_shortcuts(plugin_name)
        return True

    if response == Gtk.ResponseType.HELP:
        try:
            subprocess.Popen(["xfce4-keyboard-settings"], start_new_session=True)
        except OSError:
            pass
        return False

    if response == Gtk.ResponseType.CANCEL:
        _user_dismissed_drift = True

    return False

