# -*- coding: utf-8 -*-
"""Arama için metin sadeleştirme."""

_FOLD = str.maketrans("İIıŞşĞğÇçÖöÜüÂâÎîÛû", "iiissggccoouuaaiiuu")


def fold(text: str) -> str:
    """Büyük/küçük harf ve Türkçe karakter farkını kaldırır: "İSTEMCİ", "istemci" ve "ıstemcı" aynı olur."""
    return text.translate(_FOLD).lower()
