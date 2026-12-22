# -*- coding: utf-8 -*-
"""Arayüz renkleri. Her renk (açık tema, koyu tema) çiftidir."""

import customtkinter as ctk

BG = ("#f5f5f5", "#202020")
SIDEBAR = ("#e9e9e9", "#1a1a1a")
SURFACE = ("#ffffff", "#262626")
HOVER = ("#eeeeee", "#2e2e2e")
SELECTED = ("#f0f5f3", "#292e2c")
LINE = ("#dddddd", "#343434")
TEXT = ("#1c1c1c", "#ececec")
MUTED = ("#5e5e5e", "#a3a3a3")
BUTTON = ("#dedede", "#363636")
BUTTON_HOVER = ("#d2d2d2", "#414141")
ACCENT = ("#1f6b57", "#2f7d68")
ACCENT_HOVER = ("#195847", "#38907a")
SUCCESS = ("#1f6b57", "#6fbfa6")
WARNING = ("#8a5a00", "#d9a441")
DANGER = ("#b3372f", "#b0453d")
DANGER_HOVER = ("#972c25", "#c2524a")
ERROR = ("#b3372f", "#e07a72")

CATEGORY_COLORS = {
    "developer": "#4a6785",
    "vs_family": "#6d5a86",
    "engineering": "#8a6a3f",
    "it_admin": "#566270",
    "design_video": "#8c5166",
    "notes": "#5d7446",
    "system": "#5b6e76",
    "browser": "#3f7480",
    "basic": "#80703c",
    "office": "#8a5541",
    "media": "#785a75",
    "comm": "#40786a",
    "gaming": "#5a5f8c",
    "network": "#7b4f4f",
    "hardware": "#6b6a55",
}
DEFAULT_CATEGORY_COLOR = "#666666"

BUTTON_STYLE = {
    "fg_color": BUTTON,
    "hover_color": BUTTON_HOVER,
    "text_color": TEXT,
    "corner_radius": 4,
}
PRIMARY_STYLE = {
    "fg_color": ACCENT,
    "hover_color": ACCENT_HOVER,
    "text_color": "#ffffff",
    "corner_radius": 4,
}
DANGER_STYLE = {
    "fg_color": DANGER,
    "hover_color": DANGER_HOVER,
    "text_color": "#ffffff",
    "corner_radius": 4,
}
MENU_STYLE = {
    "fg_color": BUTTON,
    "button_color": BUTTON,
    "button_hover_color": BUTTON_HOVER,
    "text_color": TEXT,
    "dropdown_fg_color": SURFACE,
    "dropdown_hover_color": HOVER,
    "dropdown_text_color": TEXT,
    "corner_radius": 4,
}


def pick(color):
    """(açık, koyu) çiftinden geçerli temanın rengini döner; düz tk bileşenleri için."""
    return color if isinstance(color, str) else color[ctk.get_appearance_mode() == "Dark"]
