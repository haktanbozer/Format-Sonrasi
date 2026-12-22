# -*- coding: utf-8 -*-
"""
Format Sonrası Kurulum Sihirbazı - Uygulama Satırı (AppItemRow)
Liste 200'den fazla satır içerdiği için düz tk bileşenleri kullanılır.
"""

import tkinter as tk
from typing import Any, Callable, Dict, Optional

import customtkinter as ctk

from ui import theme

STATUS_COLORS = {
    "normal": theme.MUTED,
    "working": theme.TEXT,
    "success": theme.SUCCESS,
    "error": theme.ERROR,
}


def format_size(size_mb) -> str:
    if not isinstance(size_mb, (int, float)) or size_mb <= 0:
        return ""
    if size_mb >= 1000:
        return f"{size_mb / 1024:.1f} GB".replace(".", ",")
    return f"{round(size_mb)} MB"


ICON_SIZE = 28


class AppItemRow(tk.Frame):
    def __init__(self, master, app_data: Dict[str, Any], on_toggle_callback: Callable[[str, bool], None], fonts, **kwargs):
        self.scale = ctk.ScalingTracker.get_widget_scaling(master)
        super().__init__(master, height=round(50 * self.scale), cursor="hand2", takefocus=0, highlightthickness=1, **kwargs)
        self.grid_propagate(False)
        self.grid_columnconfigure(2, weight=1)
        self.grid_rowconfigure((0, 1), weight=1)

        self.app_data = app_data
        self.on_toggle_callback = on_toggle_callback
        self.is_installed = False
        self.visible = True
        self.selected = False
        self.hovered = False
        self.theme_gen = 0
        self.status_type = "normal"

        px = self._px
        self.box = tk.Canvas(self, width=px(18), height=px(18), highlightthickness=0, bd=0)
        self.box.grid(row=0, column=0, rowspan=2, padx=(px(14), px(12)))

        initial = next((ch for ch in app_data["name"] if ch.isalnum()), "?")
        # Harf rozeti ile gerçek simge aynı sabit alanı kullanır, geçişte satır oynamaz
        self.icon_image: Optional[tk.PhotoImage] = None
        badge_box = tk.Frame(self, width=px(ICON_SIZE), height=px(ICON_SIZE))
        badge_box.pack_propagate(False)
        badge_box.grid(row=0, column=1, rowspan=2, padx=(0, px(12)))
        self.badge = tk.Label(
            badge_box,
            text={"i": "İ", "ı": "I"}.get(initial, initial.upper()),
            font=fonts["badge"],
            fg="#ffffff",
            bg=theme.CATEGORY_COLORS.get(app_data.get("category"), theme.DEFAULT_CATEGORY_COLOR),
            bd=0,
            padx=0,
            pady=0,
        )
        self.badge.pack(fill="both", expand=True)

        self.title_label = tk.Label(self, text=app_data["name"], font=fonts["title"], anchor="w", bd=0, pady=0)
        self.title_label.grid(row=0, column=2, sticky="sw")
        self.desc_label = tk.Label(self, text=app_data["desc"], font=fonts["desc"], anchor="w", bd=0, pady=0)
        self.desc_label.grid(row=1, column=2, sticky="nw")

        self.status_badge = tk.Label(self, text="", font=fonts["status"], anchor="e")
        self.status_badge.grid(row=0, column=3, rowspan=2, padx=px(8), sticky="e")
        self.size_label = tk.Label(
            self, text=format_size(app_data.get("size_mb")), font=fonts["desc"], anchor="e", width=8
        )
        self.size_label.grid(row=0, column=4, rowspan=2, padx=(0, px(16)), sticky="e")

        self.line = tk.Frame(self, height=1)
        self.line.place(relx=0, rely=1.0, relwidth=1, anchor="sw")

        for w in (self, self.box, self.badge, self.title_label, self.desc_label, self.status_badge, self.size_label):
            w.bind("<Button-1>", self._on_click)
        self.bind("<space>", lambda e: self.toggle())
        self.bind("<Enter>", lambda e: self._hover(True))
        # Fare satır içindeki bir etikete geçtiğinde vurgu sönmesin
        self.bind("<Leave>", self._on_leave)
        self._apply_colors()

    def _px(self, value: int) -> int:
        return round(value * self.scale)

    def _on_click(self, _event):
        self.focus_set()
        self.toggle()

    def _on_leave(self, event):
        if not (0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height()):
            self._hover(False)

    def _hover(self, on: bool):
        self.hovered = on
        self._apply_colors()

    def _apply_colors(self):
        pick = theme.pick
        bg = pick(theme.SELECTED if self.selected else theme.HOVER if self.hovered else theme.SURFACE)
        for w in (self, self.box, self.title_label, self.desc_label, self.status_badge, self.size_label):
            w.configure(bg=bg)
        self.configure(highlightbackground=bg, highlightcolor=pick(theme.TEXT))
        if self.icon_image:
            self.badge.configure(bg=bg)
        self.title_label.configure(fg=pick(theme.TEXT))
        self.desc_label.configure(fg=pick(theme.MUTED))
        self.size_label.configure(fg=pick(theme.MUTED))
        self.status_badge.configure(fg=pick(STATUS_COLORS.get(self.status_type, theme.MUTED)))
        self.line.configure(bg=pick(theme.LINE))
        self._draw_box()

    def _draw_box(self):
        px, accent = self._px, theme.pick(theme.ACCENT)
        self.box.delete("all")
        self.box.create_rectangle(
            px(1), px(1), px(16), px(16),
            outline=accent if self.selected else theme.pick(theme.MUTED),
            fill=accent if self.selected else "",
        )
        if self.selected:
            self.box.create_line(px(4), px(9), px(7), px(12), px(13), px(5), fill="#ffffff", width=max(2, px(2)))

    def refresh_theme(self, gen: int):
        self.theme_gen = gen
        self._apply_colors()

    def toggle(self):
        self.set_selected(not self.selected)

    def set_selected(self, selected: bool, notify: bool = True):
        if selected == self.selected:
            return
        self.selected = selected
        self._apply_colors()
        if notify:
            self.on_toggle_callback(self.app_data["id"], selected)

    def mark_installed(self, installed: bool):
        if installed == self.is_installed:
            return
        self.is_installed = installed
        if not self.status_badge.cget("text") or not installed:
            self.set_status("Kurulu" if installed else "", "success" if installed else "normal")

    def set_icon(self, png: bytes):
        """Harf rozetinin yerine programın bilgisayardan okunan simgesini koyar."""
        try:
            self.icon_image = tk.PhotoImage(master=self, data=png, format="png")
        except tk.TclError:
            return
        self.badge.configure(image=self.icon_image, text="", bg=self.cget("bg"))

    def set_status(self, status: str, color_type: str = "normal"):
        self.status_type = color_type
        self.status_badge.configure(text=status, fg=theme.pick(STATUS_COLORS.get(color_type, theme.MUTED)))
