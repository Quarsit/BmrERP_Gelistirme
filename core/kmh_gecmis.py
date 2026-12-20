"""Geçmiş tarihli Kasa/Banka çıkışları için gün sonu bakiye (KMH / eksi bakiye) doğrulaması.

Geçmişe dönük bir çıkış, yalnızca anlık bakiyeyi değil işlem tarihinden bugüne (ve ileri tarihli
hareketlerin son gününe) kadar TÜM ara günlerin gün sonu bakiyesini düşürür. Bu modül her günün
bakiyesini ``Decimal`` ile yeniden kurar ve limit aşımında anlaşılır Türkçe hata fırlatır.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.models import MONEY_QUANT, KasaBanka, KasaBankaHareketleri
from core.utils import format_tr_date, format_tr_number

_ZERO = Decimal("0.00")


def _q(value: Decimal | None) -> Decimal:
    return Decimal(value if value is not None else _ZERO).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def _signed(h: KasaBankaHareketleri) -> Decimal:
    tutar = _q(h.tutar)
    return tutar if h.islem_turu == "TAHSILAT" else -tutar


def validate_gecmis_tarihli_cikis(
    session: Session,
    hesap: KasaBanka,
    *,
    tarih: date,
    tutar: Decimal,
    haric_hareket_id: int | None = None,
    bugun: date | None = None,
) -> None:
    """Geçmiş tarihli çıkış (ekleme/güncelleme) tüm ara gün sonu bakiyelerini limit içinde tutmalıdır.

    ``haric_hareket_id``: güncellenen mevcut hareket (eski etkisi deftereden çıkarılıp yenisi eklenir).
    Bugün ve sonrası tarihli işlemler için anlık bakiye kontrolü (``check_and_withdraw``) yeterlidir.
    """
    if isinstance(tutar, float) or not isinstance(tutar, Decimal):
        raise TypeError("Çıkış tutarı kesinlikle Decimal tipinde olmalıdır.")
    today = bugun or date.today()
    if tarih >= today:
        return

    cikis = _q(tutar)
    if cikis <= _ZERO:
        return

    if haric_hareket_id is None and cikis > hesap.available_funds():
        # Anlık bakiye/limit zaten yetersiz: standart "Yetersiz bakiye/limit" hatası (check_and_withdraw) verir.
        return

    hareketler = list(
        session.scalars(
            select(KasaBankaHareketleri).where(
                KasaBankaHareketleri.kasa_banka_id == hesap.id,
                KasaBankaHareketleri.aktif.is_(True),
            )
        ).all()
    )
    toplam_etki = sum((_signed(h) for h in hareketler), _ZERO)
    # Defter dışı açılış bakiyesi: güncel bakiye - tüm aktif hareketlerin net etkisi
    acilis = _q(hesap.guncel_bakiye) - toplam_etki

    gunluk: dict[date, Decimal] = {}
    for h in hareketler:
        if haric_hareket_id is not None and h.id == haric_hareket_id:
            continue
        gunluk[h.tarih] = gunluk.get(h.tarih, _ZERO) + _signed(h)

    son_gun = max([today, *gunluk.keys()])
    kmh = _q(hesap.kmh_limiti) if hesap.hesap_tipi == "Banka" else _ZERO
    alt_sinir = -kmh

    bakiye = acilis + sum((v for d, v in gunluk.items() if d < tarih), _ZERO)
    gun = tarih
    while gun <= son_gun:
        bakiye += gunluk.get(gun, _ZERO)
        gun_sonu = (bakiye - cikis).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        if gun_sonu < alt_sinir:
            pb = hesap.para_birimi or "TRY"
            if hesap.hesap_tipi == "Banka":
                neden = (
                    f"KMH limitini ({format_tr_number(kmh, 2)} {pb}) aşıyor "
                    f"(gün sonu bakiyesi {format_tr_number(gun_sonu, 2)} {pb} olurdu)"
                )
            else:
                neden = (
                    f"kasa bakiyesini sıfırın altına düşürüyor "
                    f"(gün sonu bakiyesi {format_tr_number(gun_sonu, 2)} {pb} olurdu)"
                )
            raise ValueError(
                f"Geçmiş tarihli çıkış reddedildi: {format_tr_date(tarih)} tarihli "
                f"{format_tr_number(cikis, 2)} {pb} tutarındaki çıkış, {format_tr_date(gun)} "
                f"gün sonunda {neden}. Tarihi/tutarı gözden geçiriniz veya hesaba önce giriş yapınız."
            )
        gun += timedelta(days=1)
