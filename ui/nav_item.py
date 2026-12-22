# -*- coding: utf-8 -*-
"""Kenar çubuğu satırı: renk işareti, ad ve sağa hizalı sayı."""

import tkinter as tk

from ui import theme


class NavItem(tk.Frame):
    def __init__(self, master, text, command, fonts, count=None, color=None):
        super().__init__(master, cursor="hand2", takefocus=1, highlightthickness=1)
        self.active = False
        self.hovered = False
        self.color = color

        self.bar = tk.Frame(self, width=3)
        self.bar.pack(side="left", fill="y")
        self.dot = tk.Frame(self, width=8, height=8)
        self.dot.pack(side="left", padx=(11, 0))
        self.label = tk.Label(self, text=text, font=fonts["nav"], anchor="w", bd=0)
        self.label.pack(side="left", fill="x", expand=True, padx=(9, 4), pady=6)
        self.count = tk.Label(self, text="" if count is None else str(count), font=fonts["desc"], anchor="e", bd=0)
        self.count.pack(side="right", padx=(0, 12))

        for w in (self, self.dot, self.label, self.count):
            w.bind("<Button-1>", lambda e: command())
        self.bind("<Enter>", lambda e: self._hover(True))
        self.bind("<Leave>", self._on_leave)
        for key in ("<Return>", "<space>"):
            self.bind(key, lambda e: command())
        self.refresh_theme()

    def _on_leave(self, event):
        if not (0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height()):
            self._hover(False)

    def _hover(self, on):
        self.hovered = on
        self.refresh_theme()

    def set_active(self, active):
        self.active = active
        self.refresh_theme()

    def refresh_theme(self):
        bg = theme.pick(theme.BUTTON if self.active else theme.HOVER if self.hovered else theme.SIDEBAR)
        for w in (self, self.label, self.count):
            w.configure(bg=bg)
        self.configure(highlightbackground=bg, highlightcolor=theme.pick(theme.TEXT))
        self.bar.configure(bg=theme.pick(theme.ACCENT) if self.active else bg)
        self.dot.configure(bg=self.color or bg)
        self.label.configure(fg=theme.pick(theme.TEXT))
        self.count.configure(fg=theme.pick(theme.MUTED))
