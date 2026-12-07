#!/usr/bin/python3
"""GTK settings for monitors connected to the current desktop."""

from __future__ import annotations

import math
from pathlib import Path

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_foreign("cairo")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango

from backend import (
    Display,
    DisplayError,
    Mode,
    apply_mode,
    diagnostics,
    get_displays,
    get_settings,
    recommended_mode,
    restore_mode,
    save_profile,
    set_autostart,
)


APP_ID = "org.msdisplay.PantallasUSB"
TITLE = "Display Relay"
PREVIEW_SECONDS = 15


def label(text="", style=None):
    widget = Gtk.Label(label=text, xalign=0)
    if style:
        widget.add_css_class(style)
    return widget


def column(spacing=0):
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing)


def row(spacing=0):
    return Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=spacing)


def icon(name, size=18):
    image = Gtk.Image.new_from_icon_name(name)
    image.set_pixel_size(size)
    return image


def dims(width, height):
    return f"{width} × {height}"


def hz(rate):
    number = f"{rate:.2f}".rstrip("0").rstrip(".")
    return f"{number} Hz"


def mode_text(mode):
    if mode is None:
        return "No active signal"
    return f"{dims(mode.width, mode.height)}  ·  {hz(mode.rate)}"


def mode_key(mode):
    if mode is None:
        return None
    return mode.width, mode.height, mode.rate


def round_path(ctx, x, y, width, height, radius):
    ctx.new_sub_path()
    ctx.arc(x + width - radius, y + radius, radius, -math.pi / 2, 0)
    ctx.arc(x + width - radius, y + height - radius, radius, 0, math.pi / 2)
    ctx.arc(x + radius, y + height - radius, radius, math.pi / 2, math.pi)
    ctx.arc(x + radius, y + radius, radius, math.pi, 3 * math.pi / 2)
    ctx.close_path()


def draw_monitor(_area, ctx, width, height):
    scale = min(width / 240, height / 156)
    ctx.translate((width - 240 * scale) / 2, (height - 156 * scale) / 2)
    ctx.scale(scale, scale)

    halo = cairo.RadialGradient(120, 69, 10, 120, 69, 110)
    halo.add_color_stop_rgba(0, 0.74, 0.74, 0.74, 0.20)
    halo.add_color_stop_rgba(1, 0.48, 0.48, 0.48, 0)
    ctx.set_source(halo)
    ctx.paint()

    ctx.save()
    ctx.translate(120, 137)
    ctx.scale(1, 0.14)
    floor = cairo.RadialGradient(0, 0, 6, 0, 0, 90)
    floor.add_color_stop_rgba(0, 0.02, 0.02, 0.02, 0.7)
    floor.add_color_stop_rgba(1, 0.02, 0.02, 0.02, 0)
    ctx.set_source(floor)
    ctx.arc(0, 0, 90, 0, math.tau)
    ctx.fill()
    ctx.restore()

    metal = cairo.LinearGradient(105, 0, 135, 0)
    metal.add_color_stop_rgb(0, 0.30, 0.30, 0.31)
    metal.add_color_stop_rgb(0.48, 0.62, 0.62, 0.63)
    metal.add_color_stop_rgb(1, 0.35, 0.35, 0.36)
    round_path(ctx, 108, 106, 24, 28, 4)
    ctx.set_source(metal)
    ctx.fill()
    round_path(ctx, 82, 132, 76, 5, 2.5)
    ctx.set_source_rgb(0.64, 0.64, 0.65)
    ctx.fill()

    bezel = cairo.LinearGradient(0, 18, 0, 115)
    bezel.add_color_stop_rgb(0, 0.28, 0.28, 0.29)
    bezel.add_color_stop_rgb(1, 0.14, 0.14, 0.15)
    round_path(ctx, 34, 18, 172, 100, 10)
    ctx.set_source(bezel)
    ctx.fill_preserve()

    edge = cairo.LinearGradient(0, 18, 0, 117)
    edge.add_color_stop_rgba(0, 0.87, 0.87, 0.88, 0.85)
    edge.add_color_stop_rgba(1, 0.53, 0.53, 0.54, 0.6)
    ctx.set_line_width(1.1)
    ctx.set_source(edge)
    ctx.stroke()

    ctx.save()
    round_path(ctx, 40, 24, 160, 84, 6)
    ctx.clip()
    surface = cairo.LinearGradient(40, 26, 200, 105)
    surface.add_color_stop_rgb(0, 0.21, 0.21, 0.22)
    surface.add_color_stop_rgb(0.68, 0.35, 0.35, 0.36)
    surface.add_color_stop_rgb(1, 0.17, 0.17, 0.18)
    ctx.set_source(surface)
    ctx.paint()

    ctx.move_to(28, 113)
    ctx.curve_to(78, 73, 99, 77, 136, 48)
    ctx.curve_to(162, 29, 180, 23, 216, 21)
    ctx.line_to(216, 113)
    ctx.close_path()
    glass = cairo.LinearGradient(83, 64, 166, 104)
    glass.add_color_stop_rgba(0, 0.92, 0.92, 0.93, 0.78)
    glass.add_color_stop_rgba(1, 0.63, 0.63, 0.64, 0.18)
    ctx.set_source(glass)
    ctx.fill_preserve()
    ctx.set_source_rgba(0.94, 0.94, 0.95, 0.53)
    ctx.set_line_width(0.85)
    ctx.stroke()

    for shift in (0, 5, 10):
        ctx.move_to(54, 112 + shift)
        ctx.curve_to(118, 97 + shift, 138, 56 + shift, 202, 45 + shift)
        ctx.set_source_rgba(0.94, 0.94, 0.95, 0.18)
        ctx.stroke()
    ctx.restore()

    ctx.arc(120, 113, 1, 0, math.tau)
    ctx.set_source_rgb(0.80, 0.80, 0.81)
    ctx.fill()


class SettingsWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=TITLE)
        self.set_default_size(1010, 640)
        self.set_size_request(800, 560)
        self.add_css_class("settings-window")
        self.displays: list[Display] = []
        self.display = None
        self.selection = None
        self.automatic = True
        self.updating = False
        self.last_error = None
        self.preview = None
        self.preview_window = None
        self.preview_timer = 0
        self.refresh_timer = 0
        self.dimensions = []
        self.rates = []

        titlebar = Gtk.HeaderBar()
        titlebar.add_css_class("window-header")
        titlebar.set_title_widget(label(TITLE, "window-title"))
        self.set_titlebar(titlebar)
        body = row()
        body.add_css_class("workspace")
        self.set_child(body)
        body.append(self.make_sidebar())

        self.pages = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.pages.set_hexpand(True)
        self.pages.set_vexpand(True)
        self.pages.add_named(self.make_display_page(), "display")
        self.pages.add_named(self.make_diagnostics_page(), "diagnostics")
        body.append(self.pages)
        self.connect("close-request", self.close_requested)
        self.refresh()
        self.refresh_timer = GLib.timeout_add_seconds(4, self.poll)

    def make_sidebar(self):
        sidebar = column(18)
        sidebar.add_css_class("rail")
        sidebar.set_size_request(220, -1)

        brand = row(10)
        brand.add_css_class("brand")
        mark = icon("video-display-symbolic", 20)
        mark.add_css_class("brand-mark")
        brand.append(mark)
        brand.append(label("Display Relay", "brand-text"))
        sidebar.append(brand)

        nav = column(4)
        self.display_nav = self.nav_button("Settings", "preferences-desktop-display-symbolic")
        diagnostic_nav = self.nav_button("Diagnostics", "utilities-system-monitor-symbolic")
        self.diagnostic_nav = diagnostic_nav
        diagnostic_nav.set_group(self.display_nav)
        self.display_nav.set_active(True)
        self.display_nav.connect("toggled", lambda button: self.activate_page(button, "display"))
        diagnostic_nav.connect("toggled", lambda button: self.activate_page(button, "diagnostics"))
        nav.append(self.display_nav)
        nav.append(diagnostic_nav)
        sidebar.append(nav)

        connected = column(7)
        connected.append(label("MONITORS", "section-label"))
        self.monitor_list = column(4)
        connected.append(self.monitor_list)
        sidebar.append(connected)

        spacer = column()
        spacer.set_vexpand(True)
        sidebar.append(spacer)

        startup = column(5)
        startup.add_css_class("startup-card")
        startup_head = row(7)
        startup_title = label("Auto-apply settings", "startup-title")
        startup_title.set_hexpand(True)
        startup_head.append(startup_title)
        self.autostart_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.autostart_switch.set_tooltip_text("Apply settings at sign-in and on reconnect")
        self.autostart_switch.update_property([Gtk.AccessibleProperty.LABEL], ["Auto-apply settings"])
        self.autostart_switch.connect("notify::active", self.autostart_changed)
        startup_head.append(self.autostart_switch)
        startup.append(startup_head)
        note = label("At sign-in or on reconnect", "micro")
        note.set_wrap(True)
        startup.append(note)
        sidebar.append(startup)
        return sidebar

    def nav_button(self, text, icon_name):
        button = Gtk.ToggleButton()
        button.add_css_class("navigation")
        content = row(10)
        content.append(icon(icon_name))
        content.append(label(text))
        button.set_child(content)
        return button

    def activate_page(self, button, page):
        if button.get_active():
            self.pages.set_visible_child_name(page)
            if page == "diagnostics":
                self.update_diagnostics()

    def select_page(self, name):
        self.display_nav.set_active(name == "display")
        self.diagnostic_nav.set_active(name == "diagnostics")

    def make_display_page(self):
        page = column()
        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        scroller.set_vexpand(True)
        content = column(15)
        content.add_css_class("page-content")
        scroller.set_child(content)
        page.append(scroller)

        header = row(12)
        headline = column(4)
        headline.set_hexpand(True)
        self.screen_title = label("External display", "page-title")
        self.screen_title.set_ellipsize(Pango.EllipsizeMode.END)
        headline.append(self.screen_title)
        self.screen_subtitle = label("", "subtitle")
        headline.append(self.screen_subtitle)
        header.append(headline)
        self.display_state = row(6)
        self.display_state.set_valign(Gtk.Align.CENTER)
        self.display_state.add_css_class("display-state")
        state_dot = Gtk.Box()
        state_dot.add_css_class("state-dot")
        state_dot.set_valign(Gtk.Align.CENTER)
        self.display_state.append(state_dot)
        self.display_state_label = label()
        self.display_state.append(self.display_state_label)
        header.append(self.display_state)
        self.refresh_button = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        self.refresh_button.add_css_class("icon-button")
        self.refresh_button.set_valign(Gtk.Align.CENTER)
        self.refresh_button.set_tooltip_text("Refresh displays (Ctrl+R)")
        self.refresh_button.connect("clicked", lambda _button: self.refresh(force=True))
        header.append(self.refresh_button)
        content.append(header)

        self.display_content = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.display_content.add_named(self.make_settings(), "settings")
        self.display_content.add_named(self.make_empty(), "empty")
        content.append(self.display_content)

        footer = row(10)
        footer.add_css_class("page-footer")
        self.status = label("", "status-text")
        self.status.set_wrap(True)
        self.status.set_hexpand(True)
        footer.append(self.status)
        self.apply_button = Gtk.Button(label="Apply Changes")
        self.apply_button.add_css_class("primary-action")
        self.apply_button.set_valign(Gtk.Align.CENTER)
        self.apply_button.connect("clicked", self.apply_clicked)
        footer.append(self.apply_button)
        page.append(footer)
        return page

    def make_empty(self):
        empty = column(10)
        empty.add_css_class("surface")
        empty.add_css_class("empty")
        empty.append(icon("video-display-symbolic", 42))
        empty_title = label("No external displays", "card-title")
        empty_title.set_xalign(0.5)
        empty.append(empty_title)
        self.empty_message = label("Connect a monitor and make sure the adapter is powered on.", "subtitle")
        self.empty_message.set_xalign(0.5)
        self.empty_message.set_wrap(True)
        empty.append(self.empty_message)
        return empty

    def make_settings(self):
        settings = column(16)
        info = row(10)
        info.add_css_class("monitor-surface")
        info_text = column(10)
        info_text.set_valign(Gtk.Align.CENTER)
        info_text.set_hexpand(True)

        values = row(18)
        native = column(4)
        native.append(label("NATIVE RESOLUTION", "section-label"))
        self.native_value = label("", "metric")
        self.native_rate_value = label("", "metric-detail")
        native.append(self.native_value)
        native.append(self.native_rate_value)
        values.append(native)
        metric_separator = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        metric_separator.add_css_class("metric-separator")
        values.append(metric_separator)
        active = column(4)
        active.append(label("IN USE", "section-label"))
        self.active_value = label("", "metric")
        self.active_rate_value = label("", "metric-detail")
        active.append(self.active_value)
        active.append(self.active_rate_value)
        values.append(active)
        info_text.append(values)

        connection = row(7)
        connection.add_css_class("connection-chip")
        connection.set_halign(Gtk.Align.START)
        connection.append(icon("network-wired-symbolic", 14))
        self.transport_value = label()
        connection.append(self.transport_value)
        info_text.append(connection)
        info.append(info_text)
        preview = Gtk.DrawingArea(content_width=184, content_height=151)
        preview.set_draw_func(draw_monitor)
        preview.set_valign(Gtk.Align.CENTER)
        info.append(preview)
        settings.append(info)

        controls = column(12)
        controls.add_css_class("surface")
        form_header = row(10)
        form_title = label("Display mode", "card-title")
        form_title.set_hexpand(True)
        form_header.append(form_title)
        segmented = row(3)
        segmented.add_css_class("segmented")
        self.auto_button = Gtk.ToggleButton(label="Automatic")
        self.manual_button = Gtk.ToggleButton(label="Manual")
        self.manual_button.set_group(self.auto_button)
        self.auto_button.connect("toggled", lambda button: self.mode_policy_changed(button, True))
        self.manual_button.connect("toggled", lambda button: self.mode_policy_changed(button, False))
        segmented.append(self.auto_button)
        segmented.append(self.manual_button)
        form_header.append(segmented)
        controls.append(form_header)
        form_separator = Gtk.Separator()
        form_separator.add_css_class("form-separator")
        controls.append(form_separator)

        form = row(14)
        self.resolution = self.add_dropdown(form, "Resolution")
        self.refresh_rate = self.add_dropdown(form, "Refresh rate")
        self.resolution.connect("notify::selected", self.resolution_changed)
        self.refresh_rate.connect("notify::selected", self.rate_changed)
        controls.append(form)

        note = row(8)
        note.add_css_class("mode-note")
        self.note_icon = icon("dialog-information-symbolic", 16)
        self.note_icon.set_valign(Gtk.Align.START)
        note.append(self.note_icon)
        self.mode_note = label()
        self.mode_note.set_wrap(True)
        note.append(self.mode_note)
        controls.append(note)
        settings.append(controls)
        return settings

    def add_dropdown(self, parent, text):
        field = column(6)
        field.set_hexpand(True)
        field.append(label(text, "field-label"))
        dropdown = Gtk.DropDown()
        dropdown.add_css_class("setting-select")
        dropdown.set_tooltip_text(text)
        dropdown.update_property([Gtk.AccessibleProperty.LABEL], [text])
        field.append(dropdown)
        parent.append(field)
        return dropdown

    def make_diagnostics_page(self):
        page = column(14)
        page.add_css_class("page-content")
        header = row(10)
        title = label("Diagnostics", "page-title")
        title.set_hexpand(True)
        header.append(title)
        refresh = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        refresh.add_css_class("icon-button")
        refresh.set_tooltip_text("Refresh diagnostics (Ctrl+R)")
        refresh.connect("clicked", lambda _button: self.refresh(force=True))
        header.append(refresh)
        copy = Gtk.Button(label="Copy Report")
        copy.add_css_class("secondary-action")
        copy.connect("clicked", self.copy_diagnostics)
        header.append(copy)
        page.append(header)

        self.diagnostic_view = Gtk.TextView(editable=False, cursor_visible=False, monospace=True)
        self.diagnostic_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.diagnostic_view.add_css_class("report-text")
        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        scroller.add_css_class("report-surface")
        scroller.set_vexpand(True)
        scroller.set_child(self.diagnostic_view)
        page.append(scroller)
        self.diagnostic_status = label("", "status-text")
        page.append(self.diagnostic_status)
        return page

    def show_status(self, message="", error=False):
        self.status.set_text(message)
        if error:
            self.status.add_css_class("error-text")
        else:
            self.status.remove_css_class("error-text")

    def poll(self):
        if self.preview is None:
            self.refresh()
        return GLib.SOURCE_CONTINUE

    def refresh(self, force=False):
        if self.preview is not None:
            return
        try:
            displays = get_displays()
            settings = get_settings()
        except DisplayError as exc:
            self.last_error = str(exc)
            self.displays = []
            self.display = None
            self.rebuild_list()
            self.render_display()
            self.show_status(str(exc), error=True)
            if self.pages.get_visible_child_name() == "diagnostics":
                self.update_diagnostics()
            return

        had_error = self.last_error is not None
        self.last_error = None
        self.updating = True
        self.autostart_switch.set_active(settings.get("autostart", True))
        self.updating = False
        if displays == self.displays and not (force or had_error):
            if not displays:
                self.render_display()
            return

        previous = self.selection
        previous_identity = self.display.identity if self.display else None
        self.displays = displays
        self.display = next((item for item in displays if item.name == previous), None)
        if self.display is None and displays:
            self.display = next((item for item in displays if item.enabled), displays[0])
        self.selection = self.display.name if self.display else None
        self.rebuild_list()
        self.render_display()
        identity = self.display.identity if self.display else None
        if self.selection != previous or identity != previous_identity or force or had_error:
            self.load_profile(settings)
        elif self.display is not None:
            self.rebuild_form(self.chosen_mode())
        if had_error:
            self.show_status()
        if self.pages.get_visible_child_name() == "diagnostics":
            self.update_diagnostics()

    def rebuild_list(self):
        while (child := self.monitor_list.get_first_child()) is not None:
            self.monitor_list.remove(child)
        if not self.displays:
            self.monitor_list.append(label("No monitors connected", "micro"))
            return
        for display in self.displays:
            button = Gtk.Button()
            button.add_css_class("monitor-entry")
            if display.name == self.selection:
                button.add_css_class("selected-monitor")
            content = row(8)
            display_icon = icon("video-display-symbolic", 17)
            display_icon.set_valign(Gtk.Align.CENTER)
            content.append(display_icon)
            description = column(2)
            description.set_hexpand(True)
            name = label(display.label, "monitor-name")
            name.set_ellipsize(Pango.EllipsizeMode.END)
            name.set_max_width_chars(16)
            description.append(name)
            description.append(label(display.name, "micro"))
            content.append(description)
            button.set_child(content)
            button.set_tooltip_text(display.label)
            button.connect("clicked", self.select_display, display.name)
            self.monitor_list.append(button)

    def select_display(self, _button, name):
        self.display = next((item for item in self.displays if item.name == name), None)
        self.selection = name
        self.select_page("display")
        self.rebuild_list()
        self.render_display()
        try:
            self.load_profile(get_settings())
        except DisplayError as exc:
            self.show_status(str(exc), error=True)

    def render_display(self):
        display = self.display
        self.display_content.set_visible_child_name("settings" if display else "empty")
        self.apply_button.set_visible(display is not None)
        self.display_state.set_visible(display is not None)
        if display is None:
            self.screen_title.set_text("External displays")
            self.screen_subtitle.set_text("Displays available in this session")
            self.empty_message.set_text(self.last_error or "Connect a monitor and make sure the adapter is powered on.")
            self.apply_button.set_sensitive(False)
            return
        self.screen_title.set_text(display.label)
        self.screen_subtitle.set_text(display.name)
        self.display_state_label.set_text("Active" if display.enabled else "Inactive")
        if display.enabled:
            self.display_state.add_css_class("state-active")
        else:
            self.display_state.remove_css_class("state-active")
        self.native_value.set_text(dims(*display.native) if display.native else "EDID unavailable")
        self.native_rate_value.set_text(hz(display.native_rate) if display.native_rate else "")
        if display.current:
            self.active_value.set_text(dims(display.current.width, display.current.height))
            self.active_rate_value.set_text(hz(display.current.rate))
        else:
            self.active_value.set_text("No signal")
            self.active_rate_value.set_text("")
        details = [display.transport]
        if display.usb_speed:
            details.append(display.usb_speed)
        self.transport_value.set_text("  ·  ".join(details))

    def load_profile(self, settings):
        if self.display is None:
            return
        profile = settings.get("profiles", {}).get(self.display.identity, {})
        self.automatic = profile.get("automatic", True)
        key = tuple(profile.get(field) for field in ("width", "height", "rate"))
        selected = next((item for item in self.display.modes if mode_key(item) == key), self.display.current)
        self.rebuild_form(selected)

    def rebuild_form(self, selected):
        display = self.display
        if display is None:
            return
        self.updating = True
        self.auto_button.set_active(self.automatic)
        self.manual_button.set_active(not self.automatic)
        desired = recommended_mode(display) if self.automatic else selected
        self.dimensions = list(dict.fromkeys((item.width, item.height) for item in display.modes))
        if desired is None or (desired.width, desired.height) not in self.dimensions:
            desired = recommended_mode(display)
        self.resolution.set_model(Gtk.StringList.new([dims(*size) for size in self.dimensions]))
        if desired:
            self.resolution.set_selected(self.dimensions.index((desired.width, desired.height)))
        self.populate_rates(desired)
        self.resolution.set_sensitive(not self.automatic and bool(self.dimensions))
        self.refresh_rate.set_sensitive(not self.automatic and bool(self.rates))
        self.updating = False
        self.update_mode_note()

    def populate_rates(self, preferred=None):
        index = self.resolution.get_selected()
        size = self.dimensions[index] if index < len(self.dimensions) else None
        # More than one timing can produce the same size and nominal frequency.
        # Keep a single visible entry for the exact values accepted by the backend.
        rates = {}
        if self.display:
            for item in self.display.modes:
                if (item.width, item.height) == size:
                    rates.setdefault(item.rate, item)
        self.rates = list(rates.values())
        self.refresh_rate.set_model(Gtk.StringList.new([hz(item.rate) for item in self.rates]))
        chosen = next((index for index, item in enumerate(self.rates) if mode_key(item) == mode_key(preferred)), 0)
        if self.rates:
            self.refresh_rate.set_selected(chosen)

    def chosen_mode(self):
        index = self.refresh_rate.get_selected()
        return self.rates[index] if index < len(self.rates) else None

    def update_mode_note(self):
        display = self.display
        choice = self.chosen_mode()
        if display is None or choice is None:
            self.apply_button.set_sensitive(False)
            self.mode_note.set_text("No display modes are available for this monitor.")
            return
        native = display.native
        if self.automatic and native and (choice.width, choice.height) != native:
            self.mode_note.set_text(
                f"Automatic mode will use {mode_text(choice)} with this connection."
            )
        elif self.automatic:
            self.mode_note.set_text("Automatic mode prefers the resolution recommended by the monitor.")
        else:
            self.mode_note.set_text("Refresh rate applies to the monitor signal. USB display performance depends on the adapter.")
        self.apply_button.set_sensitive(True)

    def mode_policy_changed(self, button, automatic):
        if self.updating or not button.get_active():
            return
        self.automatic = automatic
        self.rebuild_form(self.chosen_mode())
        self.show_status()

    def resolution_changed(self, *_args):
        if self.updating:
            return
        self.updating = True
        self.populate_rates(self.chosen_mode())
        self.refresh_rate.set_sensitive(not self.automatic and bool(self.rates))
        self.updating = False
        self.update_mode_note()
        self.show_status()

    def rate_changed(self, *_args):
        if not self.updating:
            self.update_mode_note()
            self.show_status()

    def autostart_changed(self, switch, _param):
        if self.updating:
            return
        enabled = switch.get_active()
        try:
            set_autostart(enabled)
        except DisplayError as exc:
            self.updating = True
            switch.set_active(not enabled)
            self.updating = False
            self.show_status(str(exc), error=True)
            return
        self.show_status("Auto-apply enabled." if enabled else "Auto-apply disabled.")

    def update_diagnostics(self):
        try:
            report = diagnostics(self.displays)
        except DisplayError as exc:
            report = str(exc)
        if self.last_error:
            report = f"{self.last_error}\n\n{report}"
        self.diagnostic_view.get_buffer().set_text(report)
        self.diagnostic_status.set_text("")

    def copy_diagnostics(self, _button):
        buffer = self.diagnostic_view.get_buffer()
        report = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)
        self.get_clipboard().set(report)
        self.diagnostic_status.set_text("Report copied to the clipboard.")

    def apply_clicked(self, _button):
        display, choice = self.display, self.chosen_mode()
        if display is None or choice is None or self.preview is not None:
            return
        try:
            if mode_key(choice) == mode_key(display.current):
                save_profile(display, self.automatic, choice)
                self.show_status("Preference saved.")
                return
            apply_mode(display, choice)
        except DisplayError as exc:
            self.show_status(str(exc), error=True)
            return
        self.preview = (display, display.current, choice, self.automatic)
        self.open_preview()

    def open_preview(self):
        window = Gtk.Window(application=self.get_application(), title="Confirm display settings")
        window.set_transient_for(self)
        window.set_modal(True)
        window.set_resizable(False)
        window.set_default_size(420, -1)
        window.add_css_class("preview-window")
        panel = column(12)
        panel.add_css_class("preview-panel")
        panel.append(label("Keep these display settings?", "card-title"))
        panel.append(label(mode_text(self.preview[2]), "subtitle"))
        self.preview_countdown = label("", "status-text")
        panel.append(self.preview_countdown)
        actions = row(8)
        actions.set_halign(Gtk.Align.END)
        revert = Gtk.Button(label="Revert")
        revert.add_css_class("secondary-action")
        revert.connect("clicked", lambda _button: self.finish_preview(False))
        keep = Gtk.Button(label="Keep")
        keep.add_css_class("primary-action")
        keep.connect("clicked", lambda _button: self.finish_preview(True))
        actions.append(revert)
        actions.append(keep)
        panel.append(actions)
        window.set_child(panel)
        window.set_default_widget(revert)
        window.connect("close-request", self.preview_close_requested)
        controller = Gtk.EventControllerKey.new()
        controller.connect("key-pressed", self.preview_key)
        window.add_controller(controller)
        self.preview_window = window
        self.preview_deadline = GLib.get_monotonic_time() + PREVIEW_SECONDS * 1_000_000
        self.update_countdown()
        self.preview_timer = GLib.timeout_add(250, self.update_countdown)
        window.present()

    def preview_key(self, _controller, key, _keycode, _modifiers):
        if key == Gdk.KEY_Escape:
            self.finish_preview(False)
            return True
        return False

    def preview_close_requested(self, _window):
        self.finish_preview(False)
        return True

    def update_countdown(self):
        seconds = math.ceil((self.preview_deadline - GLib.get_monotonic_time()) / 1_000_000)
        if seconds <= 0:
            self.preview_timer = 0
            self.finish_preview(False)
            return GLib.SOURCE_REMOVE
        self.preview_countdown.set_text(f"Reverting in {seconds} s unless you keep these settings.")
        return GLib.SOURCE_CONTINUE

    def finish_preview(self, keep):
        if self.preview is None:
            return
        display, old_mode, new_mode, automatic = self.preview
        self.preview = None
        if self.preview_timer:
            GLib.source_remove(self.preview_timer)
            self.preview_timer = 0
        window, self.preview_window = self.preview_window, None
        if window:
            window.destroy()
        try:
            if keep:
                self.save_preview(display, automatic, new_mode, old_mode)
                message = "Display settings saved."
            else:
                restore_mode(display, old_mode)
                message = "Previous display settings restored."
        except DisplayError as exc:
            self.refresh(force=True)
            self.show_status(str(exc), error=True)
            return
        self.refresh(force=True)
        self.show_status(message)

    @staticmethod
    def save_preview(display, automatic, new_mode, old_mode):
        try:
            save_profile(display, automatic, new_mode)
        except DisplayError as error:
            try:
                restore_mode(display, old_mode)
            except DisplayError as restore_error:
                raise DisplayError(f"{error} {restore_error}") from restore_error
            raise

    def close_requested(self, _window):
        self.finish_preview(False)
        if self.refresh_timer:
            GLib.source_remove(self.refresh_timer)
            self.refresh_timer = 0
        return False


class SettingsApplication(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID)

    def do_startup(self):
        Gtk.Application.do_startup(self)
        provider = Gtk.CssProvider()
        provider.load_from_path(str(Path(__file__).with_name("style.css")))
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_USER + 1
        )
        Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", True)
        self.add_shortcut("refresh", "<Control>r", lambda window: window.refresh(force=True))
        self.add_shortcut("display", "<Control>1", lambda window: window.select_page("display"))
        self.add_shortcut("diagnostics", "<Control>2", lambda window: window.select_page("diagnostics"))
        self.add_shortcut("quit", "<Control>q", lambda window: window.close())

    def add_shortcut(self, name, accelerator, callback):
        action = Gio.SimpleAction.new(name, None)

        def activate(_action, _value):
            windows = [window for window in self.get_windows() if isinstance(window, SettingsWindow)]
            if windows:
                callback(windows[0])

        action.connect("activate", activate)
        self.add_action(action)
        self.set_accels_for_action(f"app.{name}", [accelerator])

    def do_activate(self):
        window = next((window for window in self.get_windows() if isinstance(window, SettingsWindow)), None)
        if window is None:
            window = SettingsWindow(self)
        window.present()


if __name__ == "__main__":
    GLib.set_prgname(APP_ID)
    raise SystemExit(SettingsApplication().run())
