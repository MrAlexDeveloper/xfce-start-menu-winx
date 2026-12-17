# start-menu-sys.py
import ctypes
import ctypes.util
import json
import os
import subprocess
import sys
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
gi.require_version("Wnck", "3.0")
gi.require_version("Libxfce4panel", "2.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Libxfce4panel, Wnck

from sys_actions import execute_winx_key
from sys_i18n import APP_VERSION, _
from sys_shortcuts import ensure_plugin_shortcuts
from sys_winx_menu import show_winx_popup


class SuperKeyWatcher:
    """
    Отслеживает одиночное нажатие Super_L / Super_R через XQueryKeymap (libX11)
    без захвата клавиатуры, не мешая комбинациям Win+Up/Down, Win+D, Win+X и др.
    """

    XK_SUPER_L = 0xFFEB
    XK_SUPER_R = 0xFFEC
    XK_X = 0x0078
    MAX_TAP_DURATION = 0.6

    def __init__(self, on_trigger_cb, on_winx_cb=None):
        self.on_trigger_cb = on_trigger_cb
        self.on_winx_cb = on_winx_cb
        self._x11 = None
        self._display = None
        self._timer_id = None
        self._keymap_buf = (ctypes.c_char * 32)()

        self._super_down = False
        self._other_key_pressed = False
        self._winx_triggered = False
        self._press_time = 0.0

        self._init_x11()

    def _init_x11(self):
        lib_name = ctypes.util.find_library("X11") or "libX11.so.6"
        try:
            x11 = ctypes.cdll.LoadLibrary(lib_name)
            x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
            x11.XOpenDisplay.restype = ctypes.c_void_p

            x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
            x11.XCloseDisplay.restype = ctypes.c_int

            x11.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
            x11.XKeysymToKeycode.restype = ctypes.c_ubyte

            x11.XQueryKeymap.argtypes = [ctypes.c_void_p, ctypes.c_char * 32]
            x11.XQueryKeymap.restype = ctypes.c_int

            display = x11.XOpenDisplay(None)
            if not display:
                return

            self._x11 = x11
            self._display = display
        except Exception as e:
            print(f"[xfce-start-menu] SuperKeyWatcher X11 init failed: {e}")

    def start(self, interval_ms=20):
        if self._display and self._timer_id is None:
            self._timer_id = GLib.timeout_add(interval_ms, self._poll)

    def stop(self):
        if self._timer_id is not None:
            GLib.source_remove(self._timer_id)
            self._timer_id = None
        if self._x11 and self._display:
            self._x11.XCloseDisplay(self._display)
            self._display = None

    def _is_pointer_button_pressed(self):
        display = Gdk.Display.get_default()
        if not display:
            return False
        seat = display.get_default_seat()
        if not seat:
            return False
        pointer = seat.get_pointer()
        if not pointer:
            return False
        root_win = display.get_default_screen().get_root_window()
        _, _, _, state = root_win.get_device_position(pointer)
        mouse_mask = (
            Gdk.ModifierType.BUTTON1_MASK
            | Gdk.ModifierType.BUTTON2_MASK
            | Gdk.ModifierType.BUTTON3_MASK
            | Gdk.ModifierType.BUTTON4_MASK
            | Gdk.ModifierType.BUTTON5_MASK
        )
        return bool(state & mouse_mask)

    def _poll(self):
        if not self._display:
            return False

        self._x11.XQueryKeymap(self._display, self._keymap_buf)

        kc_l = self._x11.XKeysymToKeycode(self._display, self.XK_SUPER_L)
        kc_r = self._x11.XKeysymToKeycode(self._display, self.XK_SUPER_R)
        kc_x = self._x11.XKeysymToKeycode(self._display, self.XK_X)

        super_codes = {c for c in (kc_l, kc_r) if c}
        if not super_codes:
            return True

        super_now = False
        other_now = False
        x_now = False

        for byte_idx in range(32):
            byte_val = self._keymap_buf[byte_idx][0]
            if byte_val == 0:
                continue
            for bit_idx in range(8):
                if byte_val & (1 << bit_idx):
                    keycode = byte_idx * 8 + bit_idx
                    if keycode in super_codes:
                        super_now = True
                    else:
                        other_now = True
                        if kc_x and keycode == kc_x:
                            x_now = True

        if super_now:
            if not self._super_down:
                self._super_down = True
                self._press_time = time.monotonic()
                self._other_key_pressed = other_now or self._is_pointer_button_pressed()
                self._winx_triggered = False
            else:
                if other_now or self._is_pointer_button_pressed():
                    self._other_key_pressed = True

            if x_now and not self._winx_triggered and self.on_winx_cb:
                self._winx_triggered = True
                self._other_key_pressed = True
                GLib.idle_add(lambda: (self.on_winx_cb(), False)[-1])
        else:
            if self._super_down:
                elapsed = time.monotonic() - self._press_time
                was_clean_tap = (
                    (not self._other_key_pressed)
                    and (not self._winx_triggered)
                    and (elapsed <= self.MAX_TAP_DURATION)
                )
                self._super_down = False
                self._other_key_pressed = False
                self._winx_triggered = False

                if was_clean_tap:
                    GLib.idle_add(lambda: (self.on_trigger_cb(), False)[-1])

        return True

def setup_plugin(plugin):
    Wnck.Screen.get_default()

    GLib.idle_add(lambda: ensure_plugin_shortcuts(interactive=True) and False)
    button = Libxfce4panel.panel_create_toggle_button()

    tooltip_text = (
        "<tt>"
        f"<span alpha='35%'>Start Menu Ver. {APP_VERSION}</span>\n"
        f"{_('Left-click')}        - <b>{_('Applications Menu')}</b> [Win]\n"
        f"{_('Right-click')}       - <b>{_('System Menu')}</b>  [Win+X]\n"
        f"Shift+{_('Right-click')} - <b>{_('Panel Preferences')}</b>"
        "</tt>"
    )
    button.set_tooltip_markup(tooltip_text)

    icon_theme = Gtk.IconTheme.get_default()
    for name in [
        "xfce4-panel-menu",
        "start-here",
        "applications-system",
        "emblem-system",
    ]:
        if icon_theme.has_icon(name):
            icon = Gtk.Image.new_from_icon_name(name, Gtk.IconSize.LARGE_TOOLBAR)
            break
    else:
        icon = Gtk.Label(label="MENU")
    button.add(icon)

    def on_size_changed(plg, size):
        nrows = plg.get_nrows()
        row_size = size // nrows
        icon_size = max(16, row_size - 8)
        if isinstance(icon, Gtk.Image):
            icon.set_pixel_size(icon_size)
        plg.set_size_request(row_size, row_size)
        return True

    def get_button_anchor():
        win = button.get_window()
        if not win:
            return None
        _, win_x, win_y = win.get_origin()
        alloc = button.get_allocation()
        pos_name = plugin.get_screen_position().value_nick
        return (win_x + alloc.x, win_y + alloc.y, alloc.width, alloc.height, pos_name)

    def _wait_super_release_and_popup():
        display = Gdk.Display.get_default()
        seat = display.get_default_seat()
        pointer = seat.get_pointer()
        root_win = display.get_default_screen().get_root_window()
        _, _, _, state = root_win.get_device_position(pointer)

        if state & Gdk.ModifierType.MOD4_MASK:
            return True

        # Даём xfsettingsd 80 мс на освобождение пассивного X11 Grab от <Super>x
        GLib.timeout_add(80, lambda: (show_winx_popup(plugin, button, anchor=get_button_anchor()), False)[-1])
        return False

    def trigger_start_menu():
        anchor = get_button_anchor()
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            if anchor:
                param = GLib.Variant("(iiiis)", anchor)
                bus.call_sync(
                    "org.custom.xfce.startmenu",
                    "/org/custom/xfce/startmenu",
                    "org.freedesktop.Application",
                    "ActivateAction",
                    GLib.Variant("(sava{sv})", ("open-at", [param], {})),
                    None,
                    Gio.DBusCallFlags.NONE,
                    200,
                    None,
                )
            else:
                bus.call_sync(
                    "org.custom.xfce.startmenu",
                    "/org/custom/xfce/startmenu",
                    "org.freedesktop.Application",
                    "Activate",
                    GLib.Variant("(a{sv})", ({},)),
                    None,
                    Gio.DBusCallFlags.NONE,
                    200,
                    None,
                )
        except Exception:
            env = os.environ.copy()
            if anchor:
                env["START_MENU_ANCHOR"] = json.dumps(anchor)
            app_script = os.path.join(BASE_DIR, "start-menu-app.py")
            subprocess.Popen(["python3", app_script], env=env)

    _last_winx_ts = [0.0]

    def trigger_winx():
        now = time.monotonic()
        if now - _last_winx_ts[0] < 0.35:
            return
        _last_winx_ts[0] = now
        GLib.timeout_add(10, _wait_super_release_and_popup)

    super_watcher = SuperKeyWatcher(trigger_start_menu, on_winx_cb=trigger_winx)

    super_watcher.start(interval_ms=10)
    plugin.connect("destroy", lambda plg: super_watcher.stop())

    def on_left_click(btn):
        if btn.get_active():
            trigger_start_menu()
            btn.set_active(False)

    def on_remote_event(plg, name, value):
        if name == "winx":
            trigger_winx()
            return True
        elif name == "start":
            trigger_start_menu()
            return True
        return execute_winx_key(name, get_button_anchor())

    def on_panel_button_press(btn, event):
        if event.button == 3 and not (event.state & Gdk.ModifierType.SHIFT_MASK):
            show_winx_popup(plugin, button, event, anchor=get_button_anchor())
            return True
        return False

    plugin.connect("remote-event", on_remote_event)
    plugin.connect("size-changed", on_size_changed)
    on_size_changed(plugin, plugin.get_size())

    button.connect("button-press-event", on_panel_button_press)
    button.connect("clicked", on_left_click)
    plugin.add(button)
    plugin.add_action_widget(button)
    button.show_all()
