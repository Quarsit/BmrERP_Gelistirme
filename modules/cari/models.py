"""Cari Hesaplar modülü ORM modelleri ve sabitleri.

Ana ORM sınıfları (`CariHareketleri`, `CariKisiler`, `CariTemaslar`) çekirdek `core.models`
üzerinde tanımlanarak `init-db` ve çoklu modül tutarlılığı garanti edilir ve buradan
modül içi standart arayüz olarak dışa aktarılır.
"""

from __future__ import annotations

from core.models import (
    TEMAS_KANAL_ETIKETLERI,
    TEMAS_KANAL_KODLARI,
    TEMAS_KANALLARI,
    CariFirmaBakiyeleri,
    CariHareketleri,
    CariKisiler,
    Cariler,
    CariTemaslar,
)

__all__ = [
    "Cariler",
    "CariFirmaBakiyeleri",
    "CariHareketleri",
    "CariKisiler",
    "CariTemaslar",
    "TEMAS_KANALLARI",
    "TEMAS_KANAL_KODLARI",
    "TEMAS_KANAL_ETIKETLERI",
]
