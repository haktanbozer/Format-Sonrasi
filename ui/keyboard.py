# -*- coding: utf-8 -*-
"""CustomTkinter bileşenlerine klavye odağı ekler (Tab ile gezinme, Enter/Boşluk ile çalıştırma)."""

import tkinter as tk

import customtkinter as ctk

from ui import theme


def _action(widget):
    if isinstance(widget, ctk.CTkButton):
        return widget.invoke
    if isinstance(widget, ctk.CTkSwitch):
        return widget.toggle
    if isinstance(widget, ctk.CTkOptionMenu):
        return getattr(widget, "_open_dropdown_menu", None)
    return None


def _enable(widget, action):
    # CTk kendi bind/configure yöntemlerini iç bileşenlere yönlendirir; odak dış çerçevede tutulur
    tk.Misc.configure(widget, takefocus=1)

    def run(_event):
        action()
        return "break"

    for key in ("<Return>", "<space>"):
        tk.Misc.bind(widget, key, run)
    if not isinstance(widget, ctk.CTkOptionMenu):
        tk.Misc.bind(widget, "<FocusIn>", lambda e: widget.configure(border_width=2, border_color=theme.TEXT))
        tk.Misc.bind(widget, "<FocusOut>", lambda e: widget.configure(border_width=0))
    else:
        tk.Misc.bind(widget, "<FocusIn>", lambda e: widget.configure(fg_color=theme.BUTTON_HOVER))
        tk.Misc.bind(widget, "<FocusOut>", lambda e: widget.configure(fg_color=theme.BUTTON))


def enable_keyboard(parent):
    """Verilen bileşenin altındaki tüm düğme, anahtar ve açılır listeleri klavyeyle kullanılabilir yapar."""
    for child in parent.winfo_children():
        action = _action(child)
        if action:
            _enable(child, action)
        else:
            enable_keyboard(child)
