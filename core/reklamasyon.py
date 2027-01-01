"""Paket 5 Çekirdek Servisi: Reklamasyon (Credit Note) mahsup, referans formatlama ve konsinye köprüsü.

Modüller arası cross-module import yasağına uygun olarak `modules/siparis`,
`modules/fatura`, `modules/eposta`, `modules/reklamasyon` ve `core/cashflow`
tarafından ortak tüketilir.
"""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from core.i18n_docs import format_doc_money
from core.models import (
    MONEY_QUANT,
    KonsinyeKayitlari,
    Reklamasyonlar,
    ReklamasyonMahsuplari,
)


def _q2(val: Any) -> Decimal:
    if val is None:
        return Decimal("0.00")
    if isinstance(val, Decimal):
        return val.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    return Decimal(str(val)).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def build_reklamasyon_source_ref(
    reklamasyon: Reklamasyonlar | None,
    *,
    lang: str = "tr",
) -> str:
    """Reklamasyonun kaynak PI / Fatura ve CN numarasını okunabilir referans metnine çevirir."""
    if reklamasyon is None:
        return "-"
    is_en = (lang or "tr").strip().lower() == "en"
    pi_no = (reklamasyon.kaynak_proforma_no or "").strip()
    ci_no = (reklamasyon.kaynak_fatura_no or "").strip()
    cn_no = (reklamasyon.reklamasyon_no or "").strip()

    parts: list[str] = []
    if pi_no:
        parts.append(f"PI {pi_no}")
    if ci_no:
        parts.append(f"CI {ci_no}" if is_en else f"Fatura {ci_no}")

    if parts and cn_no:
        return f"{' / '.join(parts)} — {cn_no}"
    if parts:
        return " / ".join(parts)
    return cn_no or f"CN#{reklamasyon.id}"


def format_reklamasyon_discount_label(
    reklamasyon: Reklamasyonlar | None,
    *,
    lang: str = "tr",
) -> str:
    """İndirim satırı başlık metni (tutar hariç):
    TR: Reklamasyon İndirimi (Kaynak: PI PIMLS373746 / Fatura CI446772 — CN-2026-0001)
    EN: Claim / Credit Note Discount (Ref: PI PIMLS373746 / CI CI446772 — CN-2026-0001)
    """
    is_en = (lang or "tr").strip().lower() == "en"
    ref = build_reklamasyon_source_ref(reklamasyon, lang=lang)
    if is_en:
        return f"Claim / Credit Note Discount (Ref: {ref})"
    return f"Reklamasyon İndirimi (Kaynak: {ref})"


def format_reklamasyon_discount_line(
    mahsup: ReklamasyonMahsuplari,
    para_birimi: str,
    *,
    lang: str = "tr",
) -> str:
    """Tam indirim satırı metni (ekran, PDF, A4 yazdırma ve Excel için tek doğruluk kaynağı):
    TR: Reklamasyon İndirimi (Kaynak: PI PIMLS373746 / Fatura CI446772 — CN-2026-0001): -1.000,00 USD
    EN: Claim / Credit Note Discount (Ref: PI PIMLS373746 / CI CI446772 — CN-2026-0001): -1,000.00 USD
    """
    label = format_reklamasyon_discount_label(mahsup.reklamasyon, lang=lang)
    amt = _q2(mahsup.tutar)
    money_str = format_doc_money(amt, para_birimi, lang=lang)
    return f"{label}: -{money_str}"


def list_mahsuplar_for_target(
    session: Session,
    *,
    hedef_tip: str,
    hedef_id: int,
) -> list[ReklamasyonMahsuplari]:
    """Bir proforma veya satış faturasına uygulanmış tüm reklamasyon mahsuplarını sıralı döndürür."""
    tip = (hedef_tip or "").strip().upper()
    return list(
        session.scalars(
            select(ReklamasyonMahsuplari)
            .options(joinedload(ReklamasyonMahsuplari.reklamasyon))
            .where(
                ReklamasyonMahsuplari.hedef_tip == tip,
                ReklamasyonMahsuplari.hedef_id == int(hedef_id),
            )
            .order_by(ReklamasyonMahsuplari.id.asc())
        )
        .unique()
        .all()
    )


def build_mahsup_display_rows(
    mahsuplar: list[ReklamasyonMahsuplari],
    para_birimi: str,
    *,
    lang: str = "tr",
) -> list[dict[str, Any]]:
    """Şablonlar, PDF ve Excel çıktıları için zenginleştirilmiş reklamasyon indirim satırları."""
    rows: list[dict[str, Any]] = []
    pb = (para_birimi or "USD").upper()
    for m in mahsuplar:
        cn = m.reklamasyon
        tutar = _q2(m.tutar)
        rows.append(
            {
                "id": m.id,
                "reklamasyon_id": m.reklamasyon_id,
                "reklamasyon_no": cn.reklamasyon_no if cn else f"CN#{m.reklamasyon_id}",
                "kaynak_proforma_no": (cn.kaynak_proforma_no or "") if cn else "",
                "kaynak_fatura_no": (cn.kaynak_fatura_no or "") if cn else "",
                "tutar": tutar,
                "para_birimi": pb,
                "label": format_reklamasyon_discount_label(cn, lang=lang),
                "line_text": format_reklamasyon_discount_line(m, pb, lang=lang),
                "line_text_tr": format_reklamasyon_discount_line(m, pb, lang="tr"),
                "line_text_en": format_reklamasyon_discount_line(m, pb, lang="en"),
            }
        )
    return rows


def list_available_reklamasyon_credits(
    session: Session,
    *,
    firma_id: int | None,
    cari_id: int,
    para_birimi: str | None = None,
    include_target_tip: str | None = None,
    include_target_id: int | None = None,
) -> list[dict[str, Any]]:
    """Carinin yeni proforma/faturada kullanabileceği açık reklamasyon kredilerini döndürür.

    Düzenleme ekranında (`include_target_tip` & `include_target_id` verildiğinde),
    bu belgede zaten kullanılmış tutarları da mevcut seçilebilir limite ekler.
    """
    existing_on_target: dict[int, Decimal] = {}
    if include_target_tip and include_target_id:
        for m in list_mahsuplar_for_target(
            session,
            hedef_tip=include_target_tip,
            hedef_id=int(include_target_id),
        ):
            existing_on_target[m.reklamasyon_id] = _q2(
                existing_on_target.get(m.reklamasyon_id, Decimal("0.00")) + _q2(m.tutar)
            )

    stmt = select(Reklamasyonlar).where(
        Reklamasyonlar.cari_id == int(cari_id),
        Reklamasyonlar.uygulama_tipi == "SONRAKI_SIPARISE_KREDI",
        Reklamasyonlar.durum.in_(("ONAYLANDI", "ACIK", "KISMI_KULLANILDI")),
    )
    if firma_id is not None:
        stmt = stmt.where(Reklamasyonlar.firma_id == firma_id)
    if para_birimi:
        stmt = stmt.where(Reklamasyonlar.para_birimi == para_birimi.strip().upper())

    stmt = stmt.order_by(Reklamasyonlar.tarih.asc(), Reklamasyonlar.id.asc())
    credits: list[dict[str, Any]] = []
    for cn in session.scalars(stmt).all():
        applied_here = existing_on_target.get(cn.id, Decimal("0.00"))
        available = _q2(_q2(cn.kalan_tutar) + applied_here)
        if available <= Decimal("0.00"):
            continue
        credits.append(
            {
                "id": cn.id,
                "reklamasyon_no": cn.reklamasyon_no,
                "tarih": cn.tarih.isoformat() if cn.tarih else "",
                "para_birimi": cn.para_birimi,
                "tutar": _q2(cn.tutar),
                "kalan_tutar": available,
                "mevcut_secili_tutar": applied_here,
                "kaynak_proforma_no": cn.kaynak_proforma_no or "",
                "kaynak_fatura_no": cn.kaynak_fatura_no or "",
                "gerekce": cn.gerekce,
                "gerekce_etiketi": cn.gerekce_etiketi,
                "ref_tr": build_reklamasyon_source_ref(cn, lang="tr"),
                "ref_en": build_reklamasyon_source_ref(cn, lang="en"),
                "label_tr": format_reklamasyon_discount_label(cn, lang="tr"),
                "label_en": format_reklamasyon_discount_label(cn, lang="en"),
            }
        )
    return credits


def _recompute_reklamasyon_status(cn: Reklamasyonlar) -> None:
    """Kullanılan / kalan tutar tutarlılığını ve durum geçişini (ACIK / KISMI_KULLANILDI / KAPALI) günceller."""
    toplam = _q2(cn.tutar)
    kull = _q2(cn.kullanilan_tutar)
    if kull < Decimal("0.00"):
        kull = Decimal("0.00")
    if kull > toplam:
        kull = toplam
    kalan = _q2(toplam - kull)
    cn.kullanilan_tutar = kull
    cn.kalan_tutar = kalan
    if cn.durum in ("IPTAL", "ONAY_BEKLIYOR"):
        return
    if kalan <= Decimal("0.00"):
        cn.durum = "KAPALI"
    elif kull > Decimal("0.00"):
        cn.durum = "KISMI_KULLANILDI"
    else:
        cn.durum = "ONAYLANDI"


def release_target_reklamasyon_mahsuplari(
    session: Session,
    *,
    hedef_tip: str,
    hedef_id: int,
) -> Decimal:
    """Hedef proforma/fatura iptal edildiğinde veya mahsup kaldırıldığında tüm kredileri geri iade eder.

    Eşzamanlı güncelleme (lost update) riskini önlemek için reklamasyon kayıtları
    `cn_id` sırasıyla PostgreSQL `FOR UPDATE` (+ `populate_existing=True`) ile kilitlenir.
    Commit çağıran atomik transaction'a bırakılır.
    """
    existing = list_mahsuplar_for_target(session, hedef_tip=hedef_tip, hedef_id=hedef_id)
    if not existing:
        return Decimal("0.00")

    release_by_cn: dict[int, Decimal] = {}
    released_total = Decimal("0.00")
    for m in existing:
        amt = _q2(m.tutar)
        cn_id = int(m.reklamasyon_id)
        release_by_cn[cn_id] = _q2(release_by_cn.get(cn_id, Decimal("0.00")) + amt)
        released_total = _q2(released_total + amt)
        session.delete(m)

    # Deadlock riskini azaltmak için reklamasyon kayıtlarını cn_id sırasıyla kilitleyip atomik azalt
    for cn_id in sorted(release_by_cn):
        cn = _get_reklamasyon_for_sync(session, cn_id)
        if cn is not None:
            cn.kullanilan_tutar = max(
                Decimal("0.00"),
                _q2(_q2(cn.kullanilan_tutar) - release_by_cn[cn_id]),
            )
            _recompute_reklamasyon_status(cn)

    if release_by_cn:
        session.flush()
    return released_total


def parse_mahsup_selections_from_form(form: Any) -> list[tuple[int, Decimal]]:
    """Formdan gelen `reklamasyon_mahsup_id[]` + `reklamasyon_mahsup_tutar[]` çiftlerini ayrıştırır."""
    from core.utils import parse_decimal

    if hasattr(form, "getlist"):
        raw_ids = form.getlist("reklamasyon_mahsup_id[]")
        raw_amounts = form.getlist("reklamasyon_mahsup_tutar[]")
    else:
        raw_ids = form.get("reklamasyon_mahsup_id[]") or []
        raw_amounts = form.get("reklamasyon_mahsup_tutar[]") or []
        if isinstance(raw_ids, (str, int)):
            raw_ids = [raw_ids]
        if isinstance(raw_amounts, (str, int, Decimal)):
            raw_amounts = [raw_amounts]

    merged: dict[int, Decimal] = {}
    for idx, rid in enumerate(raw_ids):
        rid_str = str(rid or "").strip()
        if not rid_str.isdigit():
            continue
        amt_raw = raw_amounts[idx] if idx < len(raw_amounts) else ""
        amt_str = str(amt_raw or "").strip()
        if not amt_str:
            continue
        amt = parse_decimal(amt_str, decimals=2, allow_negative=False)
        if amt <= Decimal("0.00"):
            continue
        key = int(rid_str)
        merged[key] = _q2(merged.get(key, Decimal("0.00")) + amt)
    return list(merged.items())


def _get_reklamasyon_for_sync(session: Session, cn_id: int) -> Reklamasyonlar | None:
    """Eşzamanlı çift mahsup kullanımını önlemek için PostgreSQL'de satır kilidi (`FOR UPDATE`) alır."""
    stmt = (
        select(Reklamasyonlar)
        .where(Reklamasyonlar.id == int(cn_id))
        .execution_options(populate_existing=True)
    )
    bind = session.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    return session.execute(stmt).scalar_one_or_none()


def sync_target_reklamasyon_mahsuplari(
    session: Session,
    *,
    firma_id: int,
    hedef_tip: str,
    hedef_id: int,
    hedef_no: str,
    cari_id: int,
    para_birimi: str,
    tarih: date,
    selections: list[tuple[int, Decimal]],
    max_applicable_total: Decimal | None = None,
    user_id: int | None = None,
) -> tuple[Decimal, list[str]]:
    """Hedef belge (PROFORMA / FATURA) için reklamasyon mahsuplarını atomik olarak senkronize eder.

    - Önceki mahsupları geri iade eder,
    - Yeni seçimleri doğrular (`cari_id`, `para_birimi`, `kalan_tutar`, `SONRAKI_SIPARISE_KREDI`),
    - `ReklamasyonMahsuplari` satırlarını yazar ve `Reklamasyonlar` bakiyelerini günceller.
    - Commit yapmaz; çağıran transaction içinde çalışır.
    """
    tip = (hedef_tip or "").strip().upper()
    pb = (para_birimi or "USD").strip().upper()

    # Önce varsa eski mahsupları geri bırak
    release_target_reklamasyon_mahsuplari(session, hedef_tip=tip, hedef_id=hedef_id)

    if not selections:
        return Decimal("0.00"), []

    errors: list[str] = []
    total_applied = Decimal("0.00")
    staged: list[tuple[Reklamasyonlar, Decimal]] = []

    # Deadlock riskini azaltmak için reklamasyon kayıtlarını ID sırasına göre kilitle
    for cn_id, raw_amt in sorted(selections, key=lambda item: int(item[0])):
        amt = _q2(raw_amt)
        if amt <= Decimal("0.00"):
            continue
        cn = _get_reklamasyon_for_sync(session, int(cn_id))
        if cn is None or cn.firma_id != firma_id:
            errors.append(f"Seçilen reklamasyon kaydı (ID: {cn_id}) bulunamadı.")
            continue
        if cn.cari_id != cari_id:
            errors.append(f"{cn.reklamasyon_no} reklamasyonu seçili cariye ait değil.")
            continue
        if cn.uygulama_tipi != "SONRAKI_SIPARISE_KREDI":
            errors.append(
                f"{cn.reklamasyon_no} 'Sonraki Siparişe Kredi' tipinde olmadığı için mahsup edilemez."
            )
            continue
        if cn.durum == "ONAY_BEKLIYOR":
            errors.append(
                f"{cn.reklamasyon_no} Yönetici / Yetkili Onayı Bekliyor; onaylanmadan kesin indirim olarak kullanılamaz."
            )
            continue
        if cn.durum == "IPTAL":
            errors.append(f"{cn.reklamasyon_no} iptal edildiği için kullanılamaz.")
            continue
        if (cn.para_birimi or "").upper() != pb:
            errors.append(
                f"{cn.reklamasyon_no} döviz birimi ({cn.para_birimi}) belge dövizi ({pb}) ile uyuşmuyor."
            )
            continue
        kalan = _q2(cn.kalan_tutar)
        if amt > kalan:
            errors.append(
                f"{cn.reklamasyon_no} için girilen mahsup ({amt} {pb}) kalan kredi limitini ({kalan} {pb}) aşıyor."
            )
            continue
        staged.append((cn, amt))
        total_applied = _q2(total_applied + amt)

    if max_applicable_total is not None and total_applied > _q2(max_applicable_total):
        errors.append(
            f"Toplam reklamasyon indirimi ({total_applied} {pb}) belge tutarını ({_q2(max_applicable_total)} {pb}) aşamaz."
        )

    if errors:
        return Decimal("0.00"), errors

    for cn, amt in staged:
        cn.kullanilan_tutar = _q2(_q2(cn.kullanilan_tutar) + amt)
        _recompute_reklamasyon_status(cn)
        mahsup = ReklamasyonMahsuplari(
            firma_id=firma_id,
            reklamasyon_id=cn.id,
            hedef_tip=tip,
            hedef_id=int(hedef_id),
            hedef_no=str(hedef_no)[:60],
            tutar=amt,
            tarih=tarih,
            aciklama=format_reklamasyon_discount_label(cn, lang="tr"),
            olusturan_id=user_id,
        )
        session.add(mahsup)

    session.flush()
    return total_applied, []


def get_konsinye_blocked_amounts_by_invoice(
    session: Session,
    fatura_ids: list[int],
    *,
    firma_id: int | None = None,
) -> dict[int, Decimal]:
    """Açık/Kısmi Satıldı konsinye kayıtlarının kaynak satış faturalarından düşülecek tutarlarını döndürür.

    Nakit Akışı projeksiyonunda konsinyeye alınan tutarlar normal vadesi gelen alacaktan düşülür.
    """
    clean_ids = [int(i) for i in fatura_ids if i]
    if not clean_ids:
        return {}
    conds = [
        KonsinyeKayitlari.kaynak_fatura_id.in_(clean_ids),
        KonsinyeKayitlari.durum.in_(("ACIK", "KISMI_SATILDI")),
        KonsinyeKayitlari.kalan_tutar > Decimal("0.00"),
    ]
    if firma_id is not None:
        conds.append(KonsinyeKayitlari.firma_id == int(firma_id))
    rows = session.execute(
        select(
            KonsinyeKayitlari.kaynak_fatura_id,
            func.coalesce(func.sum(KonsinyeKayitlari.kalan_tutar), Decimal("0.00")),
        )
        .where(*conds)
        .group_by(KonsinyeKayitlari.kaynak_fatura_id)
    ).all()
    return {
        int(fid): _q2(total)
        for fid, total in rows
        if fid is not None and _q2(total) > Decimal("0.00")
    }
