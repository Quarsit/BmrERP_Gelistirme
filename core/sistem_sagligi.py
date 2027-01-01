"""Sistem Sağlığı & Veri Tutarlılığı Tarayıcısı (SALT-OKUNUR).

Hiçbir kayıt yazmaz/düzeltmez; yalnızca tutarsızlık bulgularını raporlar. Tüm sorgular aktif ``firma_id``
ile sınırlıdır. Çıktıya yalnızca iş verisi özetleri girer; bağlantı dizesi (``DATABASE_URL``), parola,
token vb. sırlar çıktıdan maskelenir (``maskele``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.database import Base
from core.models import (
    MONEY_QUANT,
    CariFirmaBakiyeleri,
    CariHareketleri,
    Cariler,
    KasaBanka,
    KasaBankaHareketleri,
)

SEVIYE_KRITIK = "KRITIK"
SEVIYE_UYARI = "UYARI"
SEVIYE_BILGI = "BILGI"
SEVIYE_ETIKETLERI: dict[str, str] = {
    SEVIYE_KRITIK: "Sorun",
    SEVIYE_UYARI: "Uyarı",
    SEVIYE_BILGI: "Bilgi",
}

YEDEK_UYARI_GUN = 7
YEDEK_KRITIK_GUN = 30
MAX_BULGU_PER_KONTROL = 50

_ZERO = Decimal("0.00")

_SECRET_PATTERNS = (
    re.compile(r"[a-zA-Z][a-zA-Z0-9+.\-]*://[^\s:@/]+:[^\s@/]+@[^\s/]+[^\s]*"),
    re.compile(r"(?i)(password|parola|sifre|secret|token|api[_-]?key|database_url)\s*[=:]\s*\S+"),
)


def maskele(text: str | None) -> str:
    """Metindeki bağlantı dizesi / parola / token benzeri sırları maskeler."""
    out = text or ""
    for pat in _SECRET_PATTERNS:
        out = pat.sub("***", out)
    return out


def _q(v: Any) -> Decimal:
    return Decimal(v if v is not None else _ZERO).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class SaglikBulgusu:
    kontrol: str
    seviye: str
    baslik: str
    mesaj: str
    kayit: str = ""

    @property
    def seviye_etiketi(self) -> str:
        return SEVIYE_ETIKETLERI.get(self.seviye, self.seviye)


@dataclass
class SaglikRaporu:
    firma_id: int | None
    uretim_zamani: datetime
    bulgular: list[SaglikBulgusu] = field(default_factory=list)
    kontroller: list[tuple[str, str]] = field(default_factory=list)  # (kod, ad)

    @property
    def sorun_sayisi(self) -> int:
        return sum(1 for b in self.bulgular if b.seviye == SEVIYE_KRITIK)

    @property
    def uyari_sayisi(self) -> int:
        return sum(1 for b in self.bulgular if b.seviye == SEVIYE_UYARI)

    @property
    def rozet_sayisi(self) -> int:
        """Panodaki rozet: sorun + uyarı toplamı."""
        return self.sorun_sayisi + self.uyari_sayisi

    @property
    def saglikli(self) -> bool:
        return self.rozet_sayisi == 0


def _cap(rows: list[SaglikBulgusu], kontrol: str, baslik: str) -> list[SaglikBulgusu]:
    if len(rows) <= MAX_BULGU_PER_KONTROL:
        return rows
    kalan = len(rows) - MAX_BULGU_PER_KONTROL
    kesik = rows[:MAX_BULGU_PER_KONTROL]
    kesik.append(
        SaglikBulgusu(kontrol, SEVIYE_BILGI, baslik, f"... ve {kalan} bulgu daha (liste kısaltıldı).")
    )
    return kesik


# ---------------------------------------------------------------------------
# 1) Cari bakiye <-> hareket toplamı
# ---------------------------------------------------------------------------
def kontrol_cari_bakiye(session: Session, firma_id: int | None) -> list[SaglikBulgusu]:
    kontrol = "cari_bakiye"
    baslik = "Cari bakiye ↔ hareket toplamı"
    sums_stmt = (
        select(
            CariHareketleri.cari_id,
            CariHareketleri.para_birimi,
            func.coalesce(func.sum(CariHareketleri.borc), _ZERO),
            func.coalesce(func.sum(CariHareketleri.alacak), _ZERO),
        )
        .where(CariHareketleri.aktif.is_(True))
        .group_by(CariHareketleri.cari_id, CariHareketleri.para_birimi)
    )
    bak_stmt = select(CariFirmaBakiyeleri)
    if firma_id is not None:
        sums_stmt = sums_stmt.where(CariHareketleri.firma_id == firma_id)
        bak_stmt = bak_stmt.where(CariFirmaBakiyeleri.firma_id == firma_id)

    hareket_toplam: dict[tuple[int, str], tuple[Decimal, Decimal]] = {
        (int(cid), str(pb)): (_q(b), _q(a)) for cid, pb, b, a in session.execute(sums_stmt).all()
    }
    bakiyeler = {(b.cari_id, b.para_birimi): b for b in session.scalars(bak_stmt).all()}

    cari_ids = {k[0] for k in hareket_toplam} | {k[0] for k in bakiyeler}
    unvanlar: dict[int, str] = {}
    if cari_ids:
        unvanlar = {
            cid: f"{kod} - {unvan}"
            for cid, kod, unvan in session.execute(
                select(Cariler.id, Cariler.cari_kodu, Cariler.unvan).where(Cariler.id.in_(cari_ids))
            ).all()
        }

    out: list[SaglikBulgusu] = []
    for key in sorted(set(hareket_toplam) | set(bakiyeler)):
        h_borc, h_alacak = hareket_toplam.get(key, (_ZERO, _ZERO))
        bak = bakiyeler.get(key)
        b_borc = _q(bak.borc_toplami) if bak else _ZERO
        b_alacak = _q(bak.alacak_toplami) if bak else _ZERO
        if (b_borc, b_alacak) != (h_borc, h_alacak):
            out.append(
                SaglikBulgusu(
                    kontrol,
                    SEVIYE_KRITIK,
                    baslik,
                    f"{key[1]}: kayıtlı bakiye borç {b_borc} / alacak {b_alacak}; "
                    f"hareket toplamı borç {h_borc} / alacak {h_alacak} "
                    f"(fark borç {b_borc - h_borc}, alacak {b_alacak - h_alacak}).",
                    unvanlar.get(key[0], f"Cari #{key[0]}"),
                )
            )
    return _cap(out, kontrol, baslik)


# ---------------------------------------------------------------------------
# 2) Kasa/Banka bakiye <-> hareket toplamı
# ---------------------------------------------------------------------------
def kontrol_kasa_banka(session: Session, firma_id: int | None) -> list[SaglikBulgusu]:
    kontrol = "kasa_banka"
    baslik = "Kasa/Banka bakiye ↔ hareket toplamı"
    hesap_stmt = select(KasaBanka).where(KasaBanka.aktif.is_(True)).order_by(KasaBanka.hesap_kodu)
    hr_stmt = select(
        KasaBankaHareketleri.kasa_banka_id,
        KasaBankaHareketleri.islem_turu,
        func.coalesce(func.sum(KasaBankaHareketleri.tutar), _ZERO),
        func.count(KasaBankaHareketleri.id),
    ).where(KasaBankaHareketleri.aktif.is_(True))
    if firma_id is not None:
        hesap_stmt = hesap_stmt.where(KasaBanka.firma_id == firma_id)
        hr_stmt = hr_stmt.where(KasaBankaHareketleri.firma_id == firma_id)
    hr_stmt = hr_stmt.group_by(KasaBankaHareketleri.kasa_banka_id, KasaBankaHareketleri.islem_turu)

    net: dict[int, Decimal] = {}
    adet: dict[int, int] = {}
    for kb_id, tur, toplam, cnt in session.execute(hr_stmt).all():
        isaret = Decimal("1") if tur == "TAHSILAT" else Decimal("-1")
        net[int(kb_id)] = net.get(int(kb_id), _ZERO) + isaret * _q(toplam)
        adet[int(kb_id)] = adet.get(int(kb_id), 0) + int(cnt)

    out: list[SaglikBulgusu] = []
    for h in session.scalars(hesap_stmt).all():
        ref = f"{h.hesap_kodu} - {h.hesap_adi}"
        bakiye = _q(h.guncel_bakiye)
        kmh = _q(h.kmh_limiti)
        # Sert kural ihlalleri
        if h.hesap_tipi == "Kasa" and bakiye < _ZERO:
            out.append(
                SaglikBulgusu(kontrol, SEVIYE_KRITIK, baslik, f"Kasa bakiyesi negatif: {bakiye} {h.para_birimi}.", ref)
            )
        elif h.hesap_tipi == "Banka" and bakiye < -kmh:
            out.append(
                SaglikBulgusu(
                    kontrol, SEVIYE_KRITIK, baslik,
                    f"Banka bakiyesi {bakiye} {h.para_birimi}, KMH limiti ({kmh}) aşılmış.", ref,
                )
            )
        if h.id in net:
            fark = (bakiye - _q(net[h.id])).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
            # Fark = hesap kartındaki açılış/elle girilen bakiye olabilir -> uyarı seviyesi
            if fark != _ZERO:
                out.append(
                    SaglikBulgusu(
                        kontrol, SEVIYE_UYARI, baslik,
                        f"Kart bakiyesi {bakiye} {h.para_birimi}; {adet[h.id]} aktif hareketin net toplamı "
                        f"{_q(net[h.id])} {h.para_birimi} (fark {fark}). Açılış bakiyesi veya elle düzeltme olabilir.",
                        ref,
                    )
                )
    return _cap(out, kontrol, baslik)


# ---------------------------------------------------------------------------
# 3) Onaylı faturalar <-> cari / stok / sevkiyat bağlantısı
# ---------------------------------------------------------------------------
def kontrol_fatura_baglanti(session: Session, firma_id: int | None) -> list[SaglikBulgusu]:
    kontrol = "fatura_baglanti"
    baslik = "Onaylı fatura ↔ cari/stok/sevkiyat bağlantısı"
    ftr = Base.metadata.tables.get("faturalar")
    kal = Base.metadata.tables.get("fatura_kalemleri")
    svk = Base.metadata.tables.get("sevkiyatlar")
    shr = Base.metadata.tables.get("stok_hareketleri")
    if ftr is None:
        return []

    stmt = select(ftr).where(ftr.c.durum == "ONAYLANDI").order_by(ftr.c.id)
    if firma_id is not None:
        stmt = stmt.where(ftr.c.firma_id == firma_id)
    faturalar = session.execute(stmt).mappings().all()
    if not faturalar:
        return []

    fatura_ids = [int(f["id"]) for f in faturalar]
    cari_hr = {
        h.id: h
        for h in session.scalars(
            select(CariHareketleri).where(
                CariHareketleri.id.in_([f["cari_hareket_id"] for f in faturalar if f["cari_hareket_id"]])
            )
        ).all()
    }
    sevkiyatlar: dict[int, Any] = {}
    sevk_ids = {int(f["sevkiyat_id"]) for f in faturalar if f["sevkiyat_id"]}
    if sevk_ids and svk is not None:
        sevkiyatlar = {
            int(r["id"]): r
            for r in session.execute(select(svk).where(svk.c.id.in_(sevk_ids))).mappings().all()
        }
    lot_by_fatura: dict[int, set[int]] = {}
    if kal is not None:
        for fid, lid in session.execute(
            select(kal.c.fatura_id, kal.c.stok_lot_id).where(
                kal.c.fatura_id.in_(fatura_ids), kal.c.stok_lot_id.is_not(None)
            )
        ).all():
            lot_by_fatura.setdefault(int(fid), set()).add(int(lid))
    cikis: set[tuple[str, int]] = set()
    if shr is not None:
        cikis_stmt = select(shr.c.belge_no, shr.c.lot_id).where(
            shr.c.hareket_tipi == "SATIS_FATURASI_CIKIS"
        )
        if firma_id is not None and "firma_id" in shr.c:
            cikis_stmt = cikis_stmt.where(shr.c.firma_id == firma_id)
        cikis = {(str(b), int(lot)) for b, lot in session.execute(cikis_stmt).all()}

    out: list[SaglikBulgusu] = []
    for f in faturalar:
        ref = str(f["fatura_no"])
        ch = cari_hr.get(f["cari_hareket_id"]) if f["cari_hareket_id"] else None
        if ch is None or not ch.aktif:
            out.append(
                SaglikBulgusu(
                    kontrol, SEVIYE_KRITIK, baslik,
                    "Onaylı faturanın aktif cari borç hareketi bulunamadı.", ref,
                )
            )
        sid = f["sevkiyat_id"]
        if sid:
            s = sevkiyatlar.get(int(sid))
            if s is None or s["durum"] == "İPTAL":
                out.append(
                    SaglikBulgusu(
                        kontrol, SEVIYE_KRITIK, baslik,
                        "Faturaya bağlı sevkiyat bulunamadı veya iptal edilmiş.", ref,
                    )
                )
            elif s["durum"] != "SEVK_EDILDI":
                out.append(
                    SaglikBulgusu(
                        kontrol, SEVIYE_UYARI, baslik,
                        f"Fatura onaylı ancak bağlı sevkiyat henüz 'Sevk Edildi' değil ({s['sevkiyat_no']}).", ref,
                    )
                )
        else:
            eksik = [lid for lid in sorted(lot_by_fatura.get(int(f["id"]), set())) if (ref, lid) not in cikis]
            if eksik:
                out.append(
                    SaglikBulgusu(
                        kontrol, SEVIYE_UYARI, baslik,
                        f"Sevkiyatsız onaylı faturada {len(eksik)} stok lotu için stok çıkış hareketi yok.", ref,
                    )
                )
    return _cap(out, kontrol, baslik)


# ---------------------------------------------------------------------------
# 4) Son yedek yaşı
# ---------------------------------------------------------------------------
def kontrol_yedek_yasi(
    yedekler: list[dict[str, Any]] | None = None,
    *,
    simdi: datetime | None = None,
) -> list[SaglikBulgusu]:
    kontrol = "yedek_yasi"
    baslik = "Son yedek yaşı"
    now = simdi or datetime.now()
    if yedekler is None:
        try:
            from core.backup import get_backup_dir, list_backups

            kok = get_backup_dir()
            yedekler = list_backups(kok) if kok.exists() else []
        except Exception:  # noqa: BLE001
            return [SaglikBulgusu(kontrol, SEVIYE_UYARI, baslik, "Yedek dizini okunamadı.")]
    if not yedekler:
        return [SaglikBulgusu(kontrol, SEVIYE_KRITIK, baslik, "Hiç yedek bulunamadı. Acilen yedek alınız.")]
    son = max(y["created_at"] for y in yedekler)
    gun = (now - son).days
    ad = maskele(str(next((y["filename"] for y in yedekler if y["created_at"] == son), "")))
    if gun >= YEDEK_KRITIK_GUN:
        seviye = SEVIYE_KRITIK
    elif gun >= YEDEK_UYARI_GUN:
        seviye = SEVIYE_UYARI
    else:
        return []
    return [
        SaglikBulgusu(
            kontrol, seviye, baslik,
            f"Son yedek {gun} gün önce alınmış ({son:%d.%m.%Y %H:%M}). Önerilen azami yaş {YEDEK_UYARI_GUN} gün.",
            ad,
        )
    ]


KONTROLLER: tuple[tuple[str, str], ...] = (
    ("cari_bakiye", "Cari bakiye ↔ hareket toplamı"),
    ("kasa_banka", "Kasa/Banka bakiye ↔ hareket toplamı"),
    ("fatura_baglanti", "Onaylı fatura ↔ cari/stok/sevkiyat bağlantısı"),
    ("yedek_yasi", "Son yedek yaşı"),
)


def tara(
    session: Session,
    firma_id: int | None,
    *,
    yedekler: list[dict[str, Any]] | None = None,
    simdi: datetime | None = None,
) -> SaglikRaporu:
    """Tüm kontrolleri çalıştırır (salt-okunur). Sonuçtaki tüm metinler sır maskelemeden geçer."""
    now = simdi or datetime.now()
    bulgular: list[SaglikBulgusu] = []
    bulgular += kontrol_cari_bakiye(session, firma_id)
    bulgular += kontrol_kasa_banka(session, firma_id)
    bulgular += kontrol_fatura_baglanti(session, firma_id)
    bulgular += kontrol_yedek_yasi(yedekler, simdi=now)
    temiz = [
        SaglikBulgusu(b.kontrol, b.seviye, b.baslik, maskele(b.mesaj), maskele(b.kayit)) for b in bulgular
    ]
    sira = {SEVIYE_KRITIK: 0, SEVIYE_UYARI: 1, SEVIYE_BILGI: 2}
    temiz.sort(key=lambda b: sira.get(b.seviye, 9))
    return SaglikRaporu(firma_id=firma_id, uretim_zamani=now, bulgular=temiz, kontroller=list(KONTROLLER))


def rozet_sayisi(session: Session, firma_id: int | None) -> int:
    """Admin panosu rozeti için sorun + uyarı sayısı."""
    return tara(session, firma_id).rozet_sayisi
