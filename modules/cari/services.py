"""Cari Hesaplar iş kuralları: Çok yönlü cari hareketler, atomik Kasa/Banka/Transfer eşleşmesi, Kişiler & Temaslar."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from urllib.parse import urlencode

from sqlalchemy import desc, func, or_, select
from sqlalchemy.orm import Session, joinedload

from core.accounting import (
    CARI_HAREKET_TIPI_ETIKETLERI,
    CARI_ISLEM_ALT_TIPI_MAP,
    INVOICE_PAYMENT_MOVEMENT_TYPES,
    apply_cari_firma_bakiye_delta,
    consolidate_cari_hareket_rows,
    convert_payment_amount_to_invoice_currency,
    create_cari_hareket,
    create_cek_senet_for_cari_hareket,
    get_invoice_paid_amount,
    get_invoices_paid_map,
    reverse_cari_firma_bakiye_delta,
)
from core.audit import log_audit
from core.auth import get_active_firma_id
from core.database import apply_for_update, lock_for_update, safe_commit
from core.inventory import (
    create_kur_farki_sales_invoice_core,
    get_order_numbers_map,
    get_order_snapshot,
    get_sales_invoice_snapshot,
    list_invoices_for_cari,
    list_open_sales_invoices_for_payment,
    list_orders_for_cari,
    list_sales_invoices_for_kur_farki,
    mark_sales_invoices_kur_farki_islendi,
)
from core.kdv import KdvDonemKilitliError, assert_kdv_donemi_acik
from core.kmh_gecmis import validate_gecmis_tarihli_cikis
from core.models import (
    MONEY_QUANT,
    PARA_BIRIMLERI,
    RATE_QUANT,
    TEMAS_KANAL_KODLARI,
    CariFirmaBakiyeleri,
    CariHareketleri,
    CariKisiler,
    Cariler,
    CariTemaslar,
    KasaBanka,
    KasaBankaHareketleri,
    KdvOranlari,
)
from core.tcmb import KurBulunamadiError, get_tcmb_rate_for_date
from core.utils import (
    code_upper,
    code_upper_opt,
    format_input_decimal,
    format_rate,
    format_tr_number,
    is_checked,
    parse_decimal,
    tr_upper,
    tr_upper_opt,
)

KASA_BANKA_REQUIRED_TYPES: frozenset[str] = frozenset(
    {"TAHSILAT", "ODEME", "AVANS_TAHSILATI", "AVANS_ODEMESI"}
)
KARSI_CARI_REQUIRED_TYPES: frozenset[str] = frozenset({"BAKIYE_TRANSFER"})
KARSI_CARI_OPTIONAL_TYPES: frozenset[str] = frozenset({"MAHSUP"})
PURCHASE_DEBT_TYPES: frozenset[str] = frozenset(
    {"ALIS_FATURASI", "MASRAF_FATURASI", "FASON_FATURASI"}
)
LOCKED_SOURCE_MODULES: frozenset[str] = frozenset(
    {"fatura", "stok_maliyet", "uretim", "siparis_avans_aktarim", "ceksenet"}
)


def is_hareket_editable_in_cari(hareket: CariHareketleri) -> bool:
    """Fatura / Stok Maliyet / Üretim kaynaklı otomatik kayıtlar hariç düzenleme/iptale izin verir."""
    if not hareket.aktif or hareket.durum == "İPTAL":
        return False
    src = (hareket.kaynak_modul or "").strip().lower()
    return src not in LOCKED_SOURCE_MODULES


def _resolve_hareket_source_link(
    hareket: CariHareketleri,
    kalemler: list[dict[str, Any]] | None = None,
) -> dict[str, str] | None:
    """Belge kaynaklı cari hareket için doğrudan kaynak belge/düzenleme sayfası linki üretir."""
    src = (hareket.kaynak_modul or "").strip().lower()
    alt = hareket.resolved_alt_tipi
    belge_no = (hareket.belge_no or "").strip()

    if src == "ceksenet" and hareket.kaynak_id:
        return {
            "url": f"/ceksenet/{int(hareket.kaynak_id)}",
            "label": "Çek / Senet Detayı",
        }

    if src == "siparis_avans_aktarim" and hareket.bagli_siparis_id:
        return {
            "url": f"/cari/{hareket.cari_id}/siparis-ekstresi?siparis_id={int(hareket.bagli_siparis_id)}",
            "label": "Sipariş Ekstresi",
        }

    if src == "fatura" or alt == "SATIS_FATURASI":
        fid = hareket.kaynak_id or hareket.bagli_fatura_id
        if fid:
            return {"url": f"/fatura/{int(fid)}", "label": "Belgeye Git / Düzenle"}

    if src == "stok_maliyet" or alt == "MASRAF_FATURASI":
        params: dict[str, str] = {}
        if belge_no:
            params["q"] = belge_no
        if hareket.kaynak_id:
            params["edit_doc"] = str(int(hareket.kaynak_id))
        qs = f"?{urlencode(params)}" if params else ""
        return {"url": f"/stok/maliyet-dokumu{qs}", "label": "Belgeye Git / Düzenle"}

    if src == "uretim" or alt == "FASON_FATURASI":
        if hareket.kaynak_id:
            return {"url": f"/uretim/{int(hareket.kaynak_id)}", "label": "Belgeye Git / Düzenle"}
        qs = f"?{urlencode({'q': belge_no})}" if belge_no else ""
        return {"url": f"/stok/maliyet-dokumu{qs}", "label": "Belgeye Git / Düzenle"}

    if src in ("stok_alis", "stok_giris", "stok") or alt == "ALIS_FATURASI":
        if belge_no:
            return {
                "url": f"/stok/maliyet-dokumu?{urlencode({'q': belge_no})}",
                "label": "Belgeye Git",
            }
        if kalemler:
            first_lot = next((k.get("lot_id") for k in kalemler if k.get("lot_id")), None)
            if first_lot:
                return {"url": f"/stok/lot/{int(first_lot)}", "label": "Stok Kartına Git"}

    if hareket.bagli_fatura_id:
        return {"url": f"/fatura/{int(hareket.bagli_fatura_id)}", "label": "Belgeye Git / Düzenle"}
    if hareket.bagli_siparis_id:
        return {"url": f"/siparis/{int(hareket.bagli_siparis_id)}", "label": "Siparişe Git"}
    return None


def _resolve_effective_rate(
    session: Session,
    *,
    tarih: date,
    para_birimi: str,
    sozlesme_kuru_mu: bool,
    manual_rate: Decimal | None,
) -> tuple[Decimal, date | None]:
    """İşlem dövizine göre uygulanacak 4 ondalıklı kuru (TCMB veya Sözleşme Kuru) çözer."""
    pb = para_birimi.upper()
    if sozlesme_kuru_mu:
        if manual_rate is None or manual_rate <= Decimal("0.0000"):
            raise ValueError("Sözleşme kuru seçildiğinde sıfırdan büyük bir kur girilmelidir.")
        return manual_rate.quantize(RATE_QUANT, rounding=ROUND_HALF_UP), None

    if pb == "TRY":
        return Decimal("1.0000"), tarih

    rate, rate_date = get_tcmb_rate_for_date(session, tarih, pb)
    return rate.quantize(RATE_QUANT, rounding=ROUND_HALF_UP), rate_date


def _convert_cari_to_kb_amount(
    session: Session,
    *,
    tarih: date,
    cari_tutar: Decimal,
    cari_pb: str,
    kb_pb: str,
    uygulanan_kur: Decimal,
    sozlesme_kuru_mu: bool,
) -> tuple[Decimal, Decimal]:
    """Cari tutarını seçilen Kasa/Banka hesabı dövizine kesin Decimal hassasiyetiyle çevirir.

    Dönüş: (kb_tutar, kullanilan_cevirim_kuru)
    """
    src = cari_pb.upper()
    dst = kb_pb.upper()
    amt = cari_tutar.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    if src == dst:
        return amt, Decimal("1.0000")

    if src in ("USD", "EUR") and dst == "TRY":
        rate = uygulanan_kur.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
        if rate <= Decimal("0.0000"):
            raise ValueError("Döviz çevrim kuru sıfırdan büyük olmalıdır.")
        kb_amt = (amt * rate).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        return kb_amt, rate

    if src == "TRY" and dst in ("USD", "EUR"):
        if sozlesme_kuru_mu and uygulanan_kur > Decimal("0.0000"):
            rate = uygulanan_kur.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
        else:
            rate, _ = get_tcmb_rate_for_date(session, tarih, dst)
        if rate <= Decimal("0.0000"):
            raise ValueError(f"{dst} için geçerli çevrim kuru bulunamadı.")
        kb_amt = (amt / rate).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        return kb_amt, rate

    # USD <-> EUR çapraz çevrim (TRY bazlı)
    src_try = uygulanan_kur.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
    if src_try <= Decimal("0.0000"):
        src_try, _ = get_tcmb_rate_for_date(session, tarih, src)
    dst_try, _ = get_tcmb_rate_for_date(session, tarih, dst)
    if dst_try <= Decimal("0.0000"):
        raise ValueError(f"{dst} için geçerli TCMB kuru bulunamadı.")
    kb_amt = ((amt * src_try) / dst_try).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    cross_rate = (src_try / dst_try).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
    return kb_amt, cross_rate


def _parse_settlement_target(form: dict[str, Any]) -> tuple[int | None, int | None]:
    """Formdan gelen kapatılacak belge değerini (bagli_fatura_id, alis_hareket_id) olarak ayrıştırır."""
    raw_sel = str(form.get("kapatilacak_belge") or "").strip().upper()
    if raw_sel.startswith("FATURA:") and raw_sel[7:].isdigit():
        return int(raw_sel[7:]), None
    if raw_sel.startswith("ALIS:") and raw_sel[5:].isdigit():
        return None, int(raw_sel[5:])
    if raw_sel.isdigit():
        return int(raw_sel), None

    raw_fatura = str(form.get("bagli_fatura_id") or "").strip()
    if raw_fatura.isdigit():
        return int(raw_fatura), None
    return None, None


def _get_alis_closed_map(session: Session, alis_ids: list[int]) -> dict[int, Decimal]:
    clean_ids = [int(i) for i in alis_ids if i]
    if not clean_ids:
        return {}
    rows = session.execute(
        select(
            CariHareketleri.kaynak_id,
            func.coalesce(func.sum(CariHareketleri.borc), Decimal("0.00")),
        )
        .where(
            CariHareketleri.kaynak_modul == "cari_alis_kapama",
            CariHareketleri.kaynak_id.in_(clean_ids),
            CariHareketleri.aktif.is_(True),
        )
        .group_by(CariHareketleri.kaynak_id)
    ).all()
    return {
        int(aid): Decimal(tot or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        for aid, tot in rows
        if aid is not None
    }


def list_open_settlement_targets(
    session: Session,
    *,
    firma_id: int | None,
    cari_id: int | None,
    include_fatura_id: int | None = None,
    include_alis_id: int | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Carinin açık satış faturalarını ve açık alış/maliyet borçlarını kalan tutarlarıyla listeler."""
    if cari_id is None:
        return {"satis_faturalari": [], "alis_borclari": []}

    # 1) Açık Satış Faturaları
    raw_invoices = list_open_sales_invoices_for_payment(session, firma_id, cari_id=cari_id)
    inv_ids = [int(inv["id"]) for inv in raw_invoices]
    paid_map = get_invoices_paid_map(session, inv_ids)
    open_invoices: list[dict[str, Any]] = []
    for inv in raw_invoices:
        iid = int(inv["id"])
        toplam = Decimal(inv.get("genel_toplam") or Decimal("0.00")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        odenen = paid_map.get(iid, Decimal("0.00"))
        kalan = max(Decimal("0.00"), (toplam - odenen).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP))
        if kalan > Decimal("0.00") or (include_fatura_id is not None and iid == include_fatura_id):
            open_invoices.append(
                {
                    "id": iid,
                    "value": f"FATURA:{iid}",
                    "fatura_no": inv["fatura_no"],
                    "tarih": inv.get("fatura_tarihi"),
                    "vade_tarihi": inv.get("vade_tarihi"),
                    "para_birimi": (inv.get("para_birimi") or "USD").upper(),
                    "genel_toplam": toplam,
                    "odenen": odenen,
                    "kalan": kalan,
                }
            )

    # 2) Açık Alış / Masraf / Fason Borçları
    alis_conds = [
        CariHareketleri.cari_id == cari_id,
        CariHareketleri.aktif.is_(True),
        CariHareketleri.alacak > Decimal("0.00"),
        or_(
            CariHareketleri.islem_alt_tipi.in_(PURCHASE_DEBT_TYPES),
            CariHareketleri.hareket_tipi.in_(PURCHASE_DEBT_TYPES),
        ),
    ]
    if firma_id is not None:
        alis_conds.append(CariHareketleri.firma_id == firma_id)

    alis_rows = list(
        session.scalars(
            select(CariHareketleri)
            .where(*alis_conds)
            .order_by(desc(CariHareketleri.tarih), desc(CariHareketleri.id))
        ).all()
    )
    alis_ids = [r.id for r in alis_rows]
    alis_closed_map = _get_alis_closed_map(session, alis_ids)

    open_alis: list[dict[str, Any]] = []
    for r in alis_rows:
        toplam = Decimal(r.alacak or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        odenen = alis_closed_map.get(r.id, Decimal("0.00"))
        kalan = max(Decimal("0.00"), (toplam - odenen).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP))
        if kalan > Decimal("0.00") or (include_alis_id is not None and r.id == include_alis_id):
            open_alis.append(
                {
                    "id": r.id,
                    "value": f"ALIS:{r.id}",
                    "belge_no": r.belge_no or f"CH-{r.id}",
                    "tip_etiketi": CARI_HAREKET_TIPI_ETIKETLERI.get(
                        r.resolved_alt_tipi, r.resolved_alt_tipi
                    ),
                    "aciklama": r.aciklama,
                    "tarih": r.tarih,
                    "vade_tarihi": r.vade_tarihi,
                    "para_birimi": (r.para_birimi or "TRY").upper(),
                    "toplam": toplam,
                    "odenen": odenen,
                    "kalan": kalan,
                }
            )

    return {"satis_faturalari": open_invoices, "alis_borclari": open_alis}


def _validate_hareket_form(
    session: Session,
    form: dict[str, Any],
    *,
    firma_id: int,
    fallback_cari_id: int | None = None,
    exclude_cari_hareket_id: int | None = None,
    lock_for_write: bool = False,
) -> tuple[dict[str, Any] | None, list[str]]:
    errors: list[str] = []

    raw_cari = str(form.get("cari_id") or (fallback_cari_id or "")).strip()
    cari = session.get(Cariler, int(raw_cari)) if raw_cari.isdigit() else None
    if cari is None or (cari.firma_id is not None and cari.firma_id != firma_id):
        cari = None
        errors.append("Geçerli bir cari hesap seçiniz.")

    alt_tipi = code_upper(form.get("islem_alt_tipi") or form.get("hareket_tipi") or "")
    tip_meta = CARI_ISLEM_ALT_TIPI_MAP.get(alt_tipi)
    if tip_meta is None:
        errors.append("Geçerli bir cari işlem tipi seçiniz.")

    tarih = date.today()
    raw_tarih = str(form.get("tarih") or "").strip()
    if raw_tarih:
        try:
            tarih = date.fromisoformat(raw_tarih)
        except ValueError:
            errors.append("Geçersiz belge tarihi formatı.")

    vade_tarihi: date | None = None
    raw_vade = str(form.get("vade_tarihi") or "").strip()
    if raw_vade:
        try:
            vade_tarihi = date.fromisoformat(raw_vade)
        except ValueError:
            errors.append("Geçersiz vade tarihi formatı.")

    para_birimi = code_upper(form.get("para_birimi") or (cari.para_birimi if cari else "TRY"))
    if para_birimi not in PARA_BIRIMLERI:
        errors.append(f"Geçersiz para birimi: {para_birimi}")

    tutar = Decimal("0.00")
    try:
        tutar = parse_decimal(form.get("tutar"), decimals=2, allow_negative=False)
        if tutar <= Decimal("0.00"):
            errors.append("İşlem tutarı sıfırdan büyük olmalıdır.")
    except ValueError as exc:
        errors.append(f"Tutar: {exc}")

    sozlesme_kuru_mu = is_checked(form.get("sozlesme_kuru_mu"))
    manual_kur: Decimal | None = None
    raw_kur = str(form.get("uygulanan_kur") or form.get("kur_degeri") or "").strip()
    if raw_kur:
        try:
            manual_kur = parse_decimal(raw_kur, decimals=4, allow_negative=False)
            if manual_kur <= Decimal("0.0000"):
                errors.append("Kur değeri sıfırdan büyük olmalıdır.")
        except ValueError as exc:
            errors.append(f"Uygulanan Kur: {exc}")
    elif sozlesme_kuru_mu:
        errors.append("Sözleşme kuru seçildiğinde 4 ondalıklı kur değeri girilmelidir.")

    hesap: KasaBanka | None = None
    if tip_meta is not None and tip_meta["kasa_gerekli"]:
        raw_kb = str(form.get("kasa_banka_hesap_id") or form.get("kasa_banka_id") or "").strip()
        if raw_kb.isdigit():
            hesap = (
                lock_for_update(session, KasaBanka, int(raw_kb))
                if lock_for_write
                else session.get(KasaBanka, int(raw_kb))
            )
        if hesap is None or not hesap.aktif:
            errors.append("Bu işlem tipi için aktif bir Kasa / Banka hesabı seçilmelidir.")
        elif hesap.firma_id is not None and hesap.firma_id != firma_id:
            errors.append("Seçilen Kasa / Banka hesabı aktif firmaya ait değil.")

    karsi_cari: Cariler | None = None
    raw_karsi = str(form.get("karsi_cari_id") or "").strip()
    if tip_meta is not None:
        if tip_meta["karsi_cari"] == "zorunlu":
            karsi_cari = session.get(Cariler, int(raw_karsi)) if raw_karsi.isdigit() else None
            if karsi_cari is not None and karsi_cari.firma_id is not None and karsi_cari.firma_id != firma_id:
                karsi_cari = None
            if karsi_cari is None:
                errors.append("Bakiye Transfer işlemi için karşı cari seçilmelidir.")
            elif cari is not None and karsi_cari.id == cari.id:
                errors.append("Bakiye Transfer işleminde karşı cari aynı cari olamaz.")
        elif tip_meta["karsi_cari"] == "opsiyonel" and raw_karsi.isdigit():
            karsi_cari = session.get(Cariler, int(raw_karsi))
            if karsi_cari is not None and karsi_cari.firma_id is not None and karsi_cari.firma_id != firma_id:
                karsi_cari = None
            if karsi_cari is None:
                errors.append("Seçilen karşı cari bulunamadı.")
            elif cari is not None and karsi_cari.id == cari.id:
                errors.append("Mahsup işleminde karşı cari aynı cari olamaz.")

    bagli_fatura_id, alis_kapama_id = _parse_settlement_target(form)
    fatura_snap: dict[str, Any] | None = None
    if bagli_fatura_id is not None:
        # Kanonik kilit sırası: KasaBanka (yukarıda kilitlendi) -> Faturalar
        fatura_snap = get_sales_invoice_snapshot(
            session,
            bagli_fatura_id,
            for_update=lock_for_write,
        )
        if fatura_snap is None or fatura_snap.get("firma_id") != firma_id:
            errors.append("Bağlanan satış faturası bulunamadı veya aktif firmaya ait değil.")
            bagli_fatura_id = None
        elif cari is not None and fatura_snap.get("cari_id") != cari.id:
            errors.append("Bağlanan satış faturası seçili cari hesaba ait değil.")
            bagli_fatura_id = None
        elif fatura_snap.get("durum") != "ONAYLANDI":
            errors.append("Yalnızca ONAYLANDI durumundaki satış faturaları bağlanabilir.")
            bagli_fatura_id = None
        elif alt_tipi in INVOICE_PAYMENT_MOVEMENT_TYPES and tutar > Decimal("0.00"):
            f_pb = (fatura_snap.get("para_birimi") or para_birimi).upper()
            f_toplam = Decimal(fatura_snap.get("genel_toplam") or Decimal("0.00")).quantize(
                MONEY_QUANT, rounding=ROUND_HALF_UP
            )
            try:
                if para_birimi == f_pb:
                    odeme_fatura_pb = tutar.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
                else:
                    try_amt = tutar if para_birimi == "TRY" else None
                    p_kur: Decimal | None = None
                    if try_amt is None:
                        p_kur, _ = _resolve_effective_rate(
                            session,
                            tarih=tarih,
                            para_birimi=para_birimi,
                            sozlesme_kuru_mu=sozlesme_kuru_mu,
                            manual_rate=manual_kur,
                        )
                    raw_f_kur = fatura_snap.get("kur")
                    f_kur: Decimal | None = None
                    if f_pb != "TRY":
                        if raw_f_kur is not None and Decimal(raw_f_kur) > Decimal("0.0000"):
                            f_kur = Decimal(raw_f_kur)
                        else:
                            f_kur, _ = get_tcmb_rate_for_date(
                                session,
                                fatura_snap.get("fatura_tarihi") or tarih,
                                f_pb,
                            )
                    odeme_fatura_pb = convert_payment_amount_to_invoice_currency(
                        tutar,
                        para_birimi,
                        f_pb,
                        payment_kur=p_kur,
                        fatura_kur=f_kur,
                        try_amount=try_amt,
                    )
                f_odenen = get_invoice_paid_amount(
                    session,
                    bagli_fatura_id,
                    firma_id=firma_id,
                    cari_id=fatura_snap.get("cari_id"),
                    exclude_cari_hareket_id=exclude_cari_hareket_id,
                )
            except ValueError as exc:
                errors.append(str(exc))
                bagli_fatura_id = None
            else:
                f_kalan = max(
                    Decimal("0.00"),
                    (f_toplam - f_odenen).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
                )
                if odeme_fatura_pb > f_kalan:
                    errors.append(
                        f"İşlem tutarı ({format_tr_number(odeme_fatura_pb, 2)} {f_pb}) "
                        f"bağlı faturanın kalan bakiyesini ({format_tr_number(f_kalan, 2)} {f_pb}) aşamaz."
                    )
                    bagli_fatura_id = None

    if alis_kapama_id is not None:
        alis_hrk = session.get(CariHareketleri, alis_kapama_id)
        if (
            alis_hrk is None
            or not alis_hrk.aktif
            or (alis_hrk.firma_id is not None and alis_hrk.firma_id != firma_id)
            or (cari is not None and alis_hrk.cari_id != cari.id)
        ):
            errors.append("Bağlanan alış / maliyet kaydı bulunamadı veya seçili cariye ait değil.")
            alis_kapama_id = None

    bagli_siparis_id: int | None = None
    raw_sip = str(form.get("bagli_siparis_id") or "").strip()
    if raw_sip.isdigit():
        sip_snap = get_order_snapshot(session, int(raw_sip))
        if (
            sip_snap is None
            or sip_snap.get("firma_id") != firma_id
            or (cari is not None and sip_snap.get("cari_id") != cari.id)
        ):
            errors.append("Bağlanan sipariş bulunamadı, aktif firmaya veya seçili cariye ait değil.")
        else:
            bagli_siparis_id = int(sip_snap["id"])

    if errors or cari is None or tip_meta is None:
        return None, errors

    try:
        uygulanan_kur, _ = _resolve_effective_rate(
            session,
            tarih=tarih,
            para_birimi=para_birimi,
            sozlesme_kuru_mu=sozlesme_kuru_mu,
            manual_rate=manual_kur,
        )
    except ValueError as exc:
        return None, [str(exc)]

    belge_no = code_upper_opt(form.get("belge_no"))
    if not belge_no and fatura_snap is not None:
        belge_no = fatura_snap.get("fatura_no")

    raw_aciklama = tr_upper_opt(form.get("aciklama"))
    if raw_aciklama:
        aciklama = raw_aciklama
    else:
        base_desc = tr_upper(tip_meta["etiket"])
        if hesap is not None:
            base_desc = f"{base_desc} — {hesap.hesap_adi}"
        if karsi_cari is not None:
            base_desc = f"{base_desc} ({karsi_cari.unvan})"
        if fatura_snap is not None:
            base_desc = f"{base_desc} [{fatura_snap['fatura_no']}]"
        aciklama = base_desc

    kur_farkina_tabi = (
        False
        if alt_tipi in ("KUR_FARKI_BORC", "KUR_FARKI_ALACAK")
        else (
            is_checked(form.get("kur_farkina_tabi"))
            if ("kur_farkina_tabi" in form or "kur_farkina_tabi_present" in form)
            else True
        )
    )

    return {
        "cari": cari,
        "alt_tipi": alt_tipi,
        "tip_meta": tip_meta,
        "yon": tip_meta["yon"],
        "tarih": tarih,
        "vade_tarihi": vade_tarihi,
        "para_birimi": para_birimi,
        "tutar": tutar.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
        "sozlesme_kuru_mu": sozlesme_kuru_mu,
        "uygulanan_kur": uygulanan_kur,
        "kur_farkina_tabi": kur_farkina_tabi,
        "hesap": hesap,
        "karsi_cari": karsi_cari,
        "bagli_fatura_id": bagli_fatura_id,
        "alis_kapama_id": alis_kapama_id,
        "bagli_siparis_id": bagli_siparis_id,
        "belge_no": belge_no,
        "aciklama": aciklama[:300],
    }, []


def _hareket_audit_snapshot(h: CariHareketleri) -> dict[str, Any]:
    return {
        "id": h.id,
        "cari_id": h.cari_id,
        "tarih": h.tarih,
        "vade_tarihi": h.vade_tarihi,
        "islem_alt_tipi": h.resolved_alt_tipi,
        "yon": h.resolved_yon,
        "belge_no": h.belge_no,
        "borc": h.borc,
        "alacak": h.alacak,
        "para_birimi": h.para_birimi,
        "sozlesme_kuru_mu": h.sozlesme_kuru_mu,
        "uygulanan_kur": h.resolved_kur,
        "kasa_banka_hesap_id": h.kasa_banka_hesap_id,
        "kasa_banka_hareket_id": h.kasa_banka_hareket_id,
        "bagli_fatura_id": h.bagli_fatura_id,
        "bagli_siparis_id": h.bagli_siparis_id,
        "karsi_cari_id": h.karsi_cari_id,
        "durum": h.durum,
    }


def _find_partner_hareket(session: Session, hareket: CariHareketleri) -> CariHareketleri | None:
    if hareket.kaynak_modul == "cari_transfer" and hareket.kaynak_id:
        partner = session.get(CariHareketleri, hareket.kaynak_id)
        if partner is not None and partner.id != hareket.id:
            return partner
    return None


def create_cari_hareket_full(
    session: Session,
    form: dict[str, Any],
    *,
    firma_id: int | None = None,
    user_id: int | None = None,
    fallback_cari_id: int | None = None,
) -> tuple[CariHareketleri | None, list[str]]:
    """Çok yönlü cari hareketi atomik olarak oluşturur (Kasa/Banka, Karşı Cari Transfer, Fatura/Sipariş + Denetim)."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if resolved_firma is None:
        return None, ["Aktif firma bağlamı bulunamadı."]

    # Modaldan 'Sipariş Avans Aktarımı' seçildiyse özel atomik avans kaydırma servisine yönlendir
    if code_upper(form.get("islem_alt_tipi") or form.get("hareket_tipi") or "") == "SIPARIS_AVANS_AKTARIM":
        raw_cari_id = str(form.get("cari_id") or (fallback_cari_id or "")).strip()
        if not raw_cari_id.isdigit():
            return None, ["Geçerli bir cari hesap seçiniz."]
        raw_src = str(form.get("kaynak_siparis_id") or "").strip()
        raw_dst = str(form.get("hedef_siparis_id") or form.get("bagli_siparis_id") or "").strip()
        if not raw_src.isdigit() or not raw_dst.isdigit():
            return None, ["Avans aktarımı için hem kaynak siparişi hem hedef siparişi seçiniz."]
        cikis_h, _, errs = reassign_advance_between_orders(
            session,
            cari_id=int(raw_cari_id),
            kaynak_siparis_id=int(raw_src),
            hedef_siparis_id=int(raw_dst),
            tutar_raw=form.get("tutar"),
            para_birimi=code_upper(form.get("para_birimi") or "USD"),
            tarih_raw=str(form.get("tarih") or ""),
            aciklama=str(form.get("aciklama") or ""),
            firma_id=resolved_firma,
            user_id=user_id,
        )
        return cikis_h, errs

    parsed, errors = _validate_hareket_form(
        session,
        form,
        firma_id=resolved_firma,
        fallback_cari_id=fallback_cari_id,
        lock_for_write=True,
    )
    if errors or parsed is None:
        session.rollback()
        return None, errors

    cari: Cariler = parsed["cari"]
    alt_tipi: str = parsed["alt_tipi"]
    tip_meta: dict[str, Any] = parsed["tip_meta"]
    yon: str = parsed["yon"]
    tutar: Decimal = parsed["tutar"]
    pb: str = parsed["para_birimi"]
    uygulanan_kur: Decimal = parsed["uygulanan_kur"]
    hesap: KasaBanka | None = parsed["hesap"]
    karsi_cari: Cariler | None = parsed["karsi_cari"]

    borc_val = tutar if yon == "BORC" else Decimal("0.00")
    alacak_val = tutar if yon == "ALACAK" else Decimal("0.00")

    kaynak_modul = "cari_alis_kapama" if parsed["alis_kapama_id"] else "cari"
    kaynak_id = parsed["alis_kapama_id"]

    try:
        # 0) Deadlock önleme: KasaBanka satır kilidini CariFirmaBakiyeleri öncesinde al
        if tip_meta["kasa_gerekli"] and hesap is not None:
            hesap = lock_for_update(session, KasaBanka, hesap.id)
            if hesap is None:
                raise ValueError("Seçilen Kasa/Banka hesabı bulunamadı.")

        # 1) Ana Cari Hareketi oluştur ve bakiyeye işle
        hareket = CariHareketleri(
            firma_id=resolved_firma,
            cari_id=cari.id,
            tarih=parsed["tarih"],
            vade_tarihi=parsed["vade_tarihi"],
            hareket_tipi=alt_tipi[:40],
            islem_alt_tipi=alt_tipi[:40],
            yon=yon,
            belge_no=parsed["belge_no"][:60] if parsed["belge_no"] else None,
            aciklama=parsed["aciklama"][:300],
            para_birimi=pb,
            borc=borc_val,
            alacak=alacak_val,
            kur_degeri=uygulanan_kur,
            sozlesme_kuru_mu=parsed["sozlesme_kuru_mu"],
            uygulanan_kur=uygulanan_kur,
            kasa_banka_hesap_id=hesap.id if hesap is not None else None,
            kasa_banka_hareket_id=None,
            bagli_fatura_id=parsed["bagli_fatura_id"],
            bagli_siparis_id=parsed["bagli_siparis_id"],
            karsi_cari_id=karsi_cari.id if karsi_cari is not None else None,
            kaynak_modul=kaynak_modul,
            kaynak_id=kaynak_id,
            kur_farkina_tabi=parsed["kur_farkina_tabi"],
            kur_farki_islendi=(alt_tipi in ("KUR_FARKI_BORC", "KUR_FARKI_ALACAK")),
            durum="AKTİF",
            aktif=True,
            olusturan_id=user_id,
        )
        session.add(hareket)
        session.flush()

        apply_cari_firma_bakiye_delta(
            session,
            firma_id=resolved_firma,
            cari_id=cari.id,
            para_birimi=pb,
            borc=borc_val,
            alacak=alacak_val,
        )

        # 2) Kasa/Banka gerektiren işlemlerde atomik Kasa/Banka hareketi & KMH/eksi bakiye kontrolü
        if tip_meta["kasa_gerekli"] and hesap is not None:
            kb_pb = (hesap.para_birimi or "TRY").upper()
            kb_tutar, kb_rate = _convert_cari_to_kb_amount(
                session,
                tarih=parsed["tarih"],
                cari_tutar=tutar,
                cari_pb=pb,
                kb_pb=kb_pb,
                uygulanan_kur=uygulanan_kur,
                sozlesme_kuru_mu=parsed["sozlesme_kuru_mu"],
            )
            # TRY -> USD/EUR çevriminde gerçek uygulanan kuru da cari kaydına sakla
            if pb == "TRY" and kb_pb in ("USD", "EUR"):
                hareket.uygulanan_kur = kb_rate
                hareket.kur_degeri = kb_rate

            kb_turu = str(tip_meta["kb_turu"])  # TAHSILAT | ODEME
            if kb_turu == "TAHSILAT":
                hesap.apply_balance_change(kb_tutar)
            else:
                validate_gecmis_tarihli_cikis(
                    session, hesap, tarih=parsed["tarih"], tutar=kb_tutar
                )
                hesap.check_and_withdraw(kb_tutar)

            kb_hrk = KasaBankaHareketleri(
                firma_id=resolved_firma,
                kasa_banka_id=hesap.id,
                cari_id=cari.id,
                cari_hareket_id=hareket.id,
                fatura_id=parsed["bagli_fatura_id"],
                tarih=parsed["tarih"],
                islem_turu=kb_turu,
                belge_no=hareket.belge_no,
                aciklama=hareket.aciklama[:300],
                tutar=kb_tutar,
                para_birimi=kb_pb,
                cari_tutar=tutar,
                cari_para_birimi=pb,
                kur_degeri=kb_rate,
                durum="AKTİF",
                aktif=True,
                olusturan_id=user_id,
            )
            session.add(kb_hrk)
            session.flush()
            hareket.kasa_banka_hareket_id = kb_hrk.id
            session.flush()

        # 3) Karşı Cari ters yönlü hareket (Bakiye Transfer veya karşı carili Mahsup)
        if karsi_cari is not None:
            reverse_yon = "ALACAK" if yon == "BORC" else "BORC"
            rev_borc = tutar if reverse_yon == "BORC" else Decimal("0.00")
            rev_alacak = tutar if reverse_yon == "ALACAK" else Decimal("0.00")
            rev_aciklama = (
                f"{tr_upper(tip_meta['etiket'])} — KARŞI CARİ: {cari.unvan}"
                + (f" | {parsed['aciklama']}" if form.get("aciklama") else "")
            )[:300]

            karsi_hrk = CariHareketleri(
                firma_id=resolved_firma,
                cari_id=karsi_cari.id,
                tarih=parsed["tarih"],
                vade_tarihi=parsed["vade_tarihi"],
                hareket_tipi=alt_tipi[:40],
                islem_alt_tipi=alt_tipi[:40],
                yon=reverse_yon,
                belge_no=hareket.belge_no,
                aciklama=rev_aciklama,
                para_birimi=pb,
                borc=rev_borc,
                alacak=rev_alacak,
                kur_degeri=hareket.uygulanan_kur or uygulanan_kur,
                sozlesme_kuru_mu=parsed["sozlesme_kuru_mu"],
                uygulanan_kur=hareket.uygulanan_kur or uygulanan_kur,
                karsi_cari_id=cari.id,
                bagli_siparis_id=parsed["bagli_siparis_id"],
                kaynak_modul="cari_transfer",
                kaynak_id=hareket.id,
                durum="AKTİF",
                aktif=True,
                olusturan_id=user_id,
            )
            session.add(karsi_hrk)
            session.flush()

            hareket.kaynak_modul = "cari_transfer"
            hareket.kaynak_id = karsi_hrk.id
            session.flush()

            apply_cari_firma_bakiye_delta(
                session,
                firma_id=resolved_firma,
                cari_id=karsi_cari.id,
                para_birimi=pb,
                borc=rev_borc,
                alacak=rev_alacak,
            )

        # 3B) Alınan / Verilen Çek-Senet portföy kaydı (atomik CekSenetler + tarihçe)
        if alt_tipi in ("ALINAN_CEK", "VERILEN_CEK"):
            create_cek_senet_for_cari_hareket(
                session,
                firma_id=resolved_firma,
                cari_hareket=hareket,
                yon="ALINAN" if alt_tipi == "ALINAN_CEK" else "VERILEN",
                evrak_turu=str(form.get("cek_evrak_turu") or "CEK"),
                belge_no=parsed["belge_no"],
                vade_tarihi=parsed["vade_tarihi"],
                banka_adi=tr_upper_opt(form.get("cek_banka_adi")),
                sube_adi=tr_upper_opt(form.get("cek_sube_adi")),
                hesap_no=code_upper_opt(form.get("cek_hesap_no")),
                aciklama=parsed["aciklama"],
                user_id=user_id,
            )

        # 4) Merkezi Denetim İzi
        log_audit(
            session,
            modul="CARI",
            islem_turu="OLUSTURMA",
            belge_kodu=hareket.belge_no or f"CH-{hareket.id}",
            gerekce=f"{cari.unvan} • {tip_meta['etiket']} ({tutar} {pb})",
            sonraki=_hareket_audit_snapshot(hareket),
            firma_id=resolved_firma,
        )
        session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return None, [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return None, [err or "Cari hareket veritabanına kaydedilemedi."]
    return hareket, []


def update_cari_hareket_full(
    session: Session,
    hareket: CariHareketleri,
    form: dict[str, Any],
    *,
    firma_id: int | None = None,
    user_id: int | None = None,
) -> tuple[CariHareketleri | None, list[str]]:
    """Mevcut cari hareketi (ve bağlı kasa/banka ile karşı cari hareketini) atomik olarak günceller."""
    resolved_firma = (
        firma_id
        if firma_id is not None
        else (hareket.firma_id if hareket.firma_id is not None else get_active_firma_id())
    )
    if resolved_firma is None:
        return None, ["Aktif firma bağlamı bulunamadı."]
    if not is_hareket_editable_in_cari(hareket):
        return None, ["Bu hareket iptal edilmiş veya başka bir modül belgesine bağlı olduğu için düzenlenemez."]

    old_kb_hrk: KasaBankaHareketleri | None = (
        session.get(KasaBankaHareketleri, hareket.kasa_banka_hareket_id)
        if hareket.kasa_banka_hareket_id
        else None
    )
    if old_kb_hrk is None:
        old_kb_hrk = session.scalar(
            select(KasaBankaHareketleri).where(
                KasaBankaHareketleri.cari_hareket_id == hareket.id,
                KasaBankaHareketleri.aktif.is_(True),
            )
        )

    # Kanonik kilit sırası: KasaBanka (artan ID) -> Faturalar
    pre_kb_ids: set[int] = set()
    if old_kb_hrk is not None and old_kb_hrk.aktif:
        pre_kb_ids.add(int(old_kb_hrk.kasa_banka_id))
    raw_new_kb = str(form.get("kasa_banka_hesap_id") or form.get("kasa_banka_id") or "").strip()
    if raw_new_kb.isdigit():
        pre_kb_ids.add(int(raw_new_kb))
    locked_kb_map: dict[int, KasaBanka | None] = {
        kid: lock_for_update(session, KasaBanka, kid)
        for kid in sorted(pre_kb_ids)
    }

    parsed, errors = _validate_hareket_form(
        session,
        form,
        firma_id=resolved_firma,
        fallback_cari_id=hareket.cari_id,
        exclude_cari_hareket_id=hareket.id,
        lock_for_write=True,
    )
    if errors or parsed is None:
        session.rollback()
        return None, errors

    onceki_snap = _hareket_audit_snapshot(hareket)
    cari: Cariler = parsed["cari"]
    alt_tipi: str = parsed["alt_tipi"]
    tip_meta: dict[str, Any] = parsed["tip_meta"]
    yon: str = parsed["yon"]
    tutar: Decimal = parsed["tutar"]
    pb: str = parsed["para_birimi"]
    uygulanan_kur: Decimal = parsed["uygulanan_kur"]
    new_hesap: KasaBanka | None = parsed["hesap"]
    new_karsi: Cariler | None = parsed["karsi_cari"]

    new_borc = tutar if yon == "BORC" else Decimal("0.00")
    new_alacak = tutar if yon == "ALACAK" else Decimal("0.00")
    old_partner = _find_partner_hareket(session, hareket)

    try:
        # 0) Deadlock önleme: tüm KasaBanka satırları _validate_hareket_form öncesi artan ID ile kilitlendi
        if tip_meta["kasa_gerekli"] and new_hesap is not None:
            new_hesap = locked_kb_map.get(new_hesap.id) or new_hesap
            if new_hesap is None:
                raise ValueError("Seçilen Kasa/Banka hesabı bulunamadı.")

        # Deadlock önleme: CariHareketleri (hareket + old_partner) artan ID sırasıyla kilitle
        ch_lock_ids = {hareket.id}
        if old_partner is not None:
            ch_lock_ids.add(old_partner.id)
        locked_ch_map: dict[int, CariHareketleri | None] = {
            cid: lock_for_update(session, CariHareketleri, cid)
            for cid in sorted(ch_lock_ids)
        }
        locked_hareket = locked_ch_map.get(hareket.id)
        if locked_hareket is None or not is_hareket_editable_in_cari(locked_hareket):
            raise ValueError("Bu hareket güncellenemez (iptal edilmiş veya bağlı belge).")
        hareket = locked_hareket

        # Kilit alındıktan sonra bağlı Kasa/Banka ve karşı cari hareketlerini taze olarak yeniden oku
        refreshed_partner = _find_partner_hareket(session, hareket)
        if refreshed_partner is not None:
            if refreshed_partner.id in locked_ch_map:
                old_partner = locked_ch_map.get(refreshed_partner.id)
            else:
                old_partner = lock_for_update(session, CariHareketleri, refreshed_partner.id)
        else:
            old_partner = None

        refreshed_kb_hrk: KasaBankaHareketleri | None = (
            session.get(KasaBankaHareketleri, hareket.kasa_banka_hareket_id)
            if hareket.kasa_banka_hareket_id
            else None
        )
        if refreshed_kb_hrk is None:
            refreshed_kb_hrk = session.scalar(
                select(KasaBankaHareketleri).where(
                    KasaBankaHareketleri.cari_hareket_id == hareket.id,
                    KasaBankaHareketleri.aktif.is_(True),
                )
            )
        if refreshed_kb_hrk is not None:
            if refreshed_kb_hrk.aktif and refreshed_kb_hrk.kasa_banka_id not in locked_kb_map:
                locked_kb_map[refreshed_kb_hrk.kasa_banka_id] = lock_for_update(
                    session, KasaBanka, refreshed_kb_hrk.kasa_banka_id
                )
            old_kb_hrk = lock_for_update(session, KasaBankaHareketleri, refreshed_kb_hrk.id)
        else:
            old_kb_hrk = None

        # 1) Eski ana cari bakiye etkisini geri al
        reverse_cari_firma_bakiye_delta(
            session,
            firma_id=resolved_firma,
            cari_id=hareket.cari_id,
            para_birimi=hareket.para_birimi,
            borc=Decimal(hareket.borc or Decimal("0.00")),
            alacak=Decimal(hareket.alacak or Decimal("0.00")),
        )

        # 2) Kasa/Banka bakiye & hareket mutabakatı
        effective_kur = uygulanan_kur
        new_kb_hrk_id: int | None = None
        new_kb_hesap_id: int | None = None

        if tip_meta["kasa_gerekli"] and new_hesap is not None:
            new_kb_pb = (new_hesap.para_birimi or "TRY").upper()
            new_kb_tutar, new_kb_rate = _convert_cari_to_kb_amount(
                session,
                tarih=parsed["tarih"],
                cari_tutar=tutar,
                cari_pb=pb,
                kb_pb=new_kb_pb,
                uygulanan_kur=uygulanan_kur,
                sozlesme_kuru_mu=parsed["sozlesme_kuru_mu"],
            )
            if pb == "TRY" and new_kb_pb in ("USD", "EUR"):
                effective_kur = new_kb_rate

            new_kb_turu = str(tip_meta["kb_turu"])
            new_signed_delta = new_kb_tutar if new_kb_turu == "TAHSILAT" else -new_kb_tutar

            if old_kb_hrk is not None and old_kb_hrk.aktif:
                old_hesap = locked_kb_map.get(old_kb_hrk.kasa_banka_id)
                old_kb_tutar = Decimal(old_kb_hrk.tutar or Decimal("0.00")).quantize(
                    MONEY_QUANT, rounding=ROUND_HALF_UP
                )
                old_signed_delta = (
                    old_kb_tutar if old_kb_hrk.islem_turu == "TAHSILAT" else -old_kb_tutar
                )

                if old_hesap is not None and old_hesap.id == new_hesap.id:
                    # Aynı hesapta net farkı tek adımda uygula (KMH ve eksi kasa doğrulamalı)
                    net_delta = (new_signed_delta - old_signed_delta).quantize(
                        MONEY_QUANT, rounding=ROUND_HALF_UP
                    )
                    if new_kb_turu != "TAHSILAT" and not (
                        old_kb_hrk.islem_turu == new_kb_turu
                        and old_kb_hrk.tarih == parsed["tarih"]
                        and old_kb_tutar == new_kb_tutar
                    ):
                        if (
                            old_kb_hrk.islem_turu == "TAHSILAT"
                            and parsed["tarih"] > old_kb_hrk.tarih
                        ):
                            # TAHSILAT -> ODEME ileri tarih taşımasında [old_date, new_date - 1] ara gün kontrolü
                            validate_gecmis_tarihli_cikis(
                                session,
                                new_hesap,
                                tarih=old_kb_hrk.tarih,
                                tutar=old_kb_tutar,
                                haric_hareket_id=None,
                                bugun=parsed["tarih"] - timedelta(days=1),
                            )
                        validate_gecmis_tarihli_cikis(
                            session,
                            new_hesap,
                            tarih=parsed["tarih"],
                            tutar=new_kb_tutar,
                            haric_hareket_id=old_kb_hrk.id,
                        )
                    elif (
                        old_kb_hrk.islem_turu == "TAHSILAT"
                        and new_kb_turu == "TAHSILAT"
                    ):
                        if parsed["tarih"] > old_kb_hrk.tarih:
                            # Tahsilat ileri tarihe taşındığında ara günlerde old_kb_tutar kadar çıkış oluşur
                            validate_gecmis_tarihli_cikis(
                                session,
                                new_hesap,
                                tarih=old_kb_hrk.tarih,
                                tutar=old_kb_tutar,
                                haric_hareket_id=None,
                                bugun=parsed["tarih"] - timedelta(days=1),
                            )
                            if net_delta < Decimal("0.00"):
                                validate_gecmis_tarihli_cikis(
                                    session,
                                    new_hesap,
                                    tarih=parsed["tarih"],
                                    tutar=-net_delta,
                                    haric_hareket_id=None,
                                )
                        elif net_delta < Decimal("0.00"):
                            validate_gecmis_tarihli_cikis(
                                session,
                                new_hesap,
                                tarih=old_kb_hrk.tarih,
                                tutar=-net_delta,
                                haric_hareket_id=None,
                            )
                    if net_delta != Decimal("0.00"):
                        new_hesap.apply_balance_change(net_delta)
                else:
                    if old_hesap is not None:
                        if old_signed_delta > Decimal("0.00"):
                            validate_gecmis_tarihli_cikis(
                                session,
                                old_hesap,
                                tarih=old_kb_hrk.tarih,
                                tutar=old_signed_delta,
                                haric_hareket_id=None,
                            )
                        old_hesap.apply_balance_change(-old_signed_delta)
                    if new_kb_turu == "TAHSILAT":
                        new_hesap.apply_balance_change(new_kb_tutar)
                    else:
                        validate_gecmis_tarihli_cikis(
                            session, new_hesap, tarih=parsed["tarih"], tutar=new_kb_tutar
                        )
                        new_hesap.check_and_withdraw(new_kb_tutar)

                old_kb_hrk.kasa_banka_id = new_hesap.id
                old_kb_hrk.cari_id = cari.id
                old_kb_hrk.fatura_id = parsed["bagli_fatura_id"]
                old_kb_hrk.tarih = parsed["tarih"]
                old_kb_hrk.islem_turu = new_kb_turu
                old_kb_hrk.belge_no = parsed["belge_no"][:60] if parsed["belge_no"] else None
                old_kb_hrk.aciklama = parsed["aciklama"][:300]
                old_kb_hrk.tutar = new_kb_tutar
                old_kb_hrk.para_birimi = new_kb_pb
                old_kb_hrk.cari_tutar = tutar
                old_kb_hrk.cari_para_birimi = pb
                old_kb_hrk.kur_degeri = new_kb_rate
                old_kb_hrk.durum = "AKTİF"
                old_kb_hrk.aktif = True
                session.flush()
                new_kb_hrk_id = old_kb_hrk.id
                new_kb_hesap_id = new_hesap.id
            else:
                if new_kb_turu == "TAHSILAT":
                    new_hesap.apply_balance_change(new_kb_tutar)
                else:
                    validate_gecmis_tarihli_cikis(
                        session, new_hesap, tarih=parsed["tarih"], tutar=new_kb_tutar
                    )
                    new_hesap.check_and_withdraw(new_kb_tutar)
                created_kb = KasaBankaHareketleri(
                    firma_id=resolved_firma,
                    kasa_banka_id=new_hesap.id,
                    cari_id=cari.id,
                    cari_hareket_id=hareket.id,
                    fatura_id=parsed["bagli_fatura_id"],
                    tarih=parsed["tarih"],
                    islem_turu=new_kb_turu,
                    belge_no=parsed["belge_no"][:60] if parsed["belge_no"] else None,
                    aciklama=parsed["aciklama"][:300],
                    tutar=new_kb_tutar,
                    para_birimi=new_kb_pb,
                    cari_tutar=tutar,
                    cari_para_birimi=pb,
                    kur_degeri=new_kb_rate,
                    durum="AKTİF",
                    aktif=True,
                    olusturan_id=user_id,
                )
                session.add(created_kb)
                session.flush()
                new_kb_hrk_id = created_kb.id
                new_kb_hesap_id = new_hesap.id
        elif old_kb_hrk is not None and old_kb_hrk.aktif:
            # Artık kasa/banka gerektirmeyen tipe çevrildi -> eski kasa/banka hareketini geri al
            old_hesap = locked_kb_map.get(old_kb_hrk.kasa_banka_id)
            old_kb_tutar = Decimal(old_kb_hrk.tutar or Decimal("0.00")).quantize(
                MONEY_QUANT, rounding=ROUND_HALF_UP
            )
            if old_hesap is not None:
                rev_delta = -old_kb_tutar if old_kb_hrk.islem_turu == "TAHSILAT" else old_kb_tutar
                if old_kb_hrk.islem_turu == "TAHSILAT":
                    validate_gecmis_tarihli_cikis(
                        session,
                        old_hesap,
                        tarih=old_kb_hrk.tarih,
                        tutar=old_kb_tutar,
                    )
                old_hesap.apply_balance_change(rev_delta)
            old_kb_hrk.aktif = False
            old_kb_hrk.durum = "İPTAL"
            session.flush()

        # 3) Karşı Cari hareketi mutabakatı
        if old_partner is not None and old_partner.aktif:
            reverse_cari_firma_bakiye_delta(
                session,
                firma_id=resolved_firma,
                cari_id=old_partner.cari_id,
                para_birimi=old_partner.para_birimi,
                borc=Decimal(old_partner.borc or Decimal("0.00")),
                alacak=Decimal(old_partner.alacak or Decimal("0.00")),
            )

        kaynak_modul = "cari_alis_kapama" if parsed["alis_kapama_id"] else "cari"
        kaynak_id = parsed["alis_kapama_id"]

        if new_karsi is not None:
            reverse_yon = "ALACAK" if yon == "BORC" else "BORC"
            rev_borc = tutar if reverse_yon == "BORC" else Decimal("0.00")
            rev_alacak = tutar if reverse_yon == "ALACAK" else Decimal("0.00")
            rev_aciklama = (
                f"{tr_upper(tip_meta['etiket'])} — KARŞI CARİ: {cari.unvan}"
                + (f" | {parsed['aciklama']}" if form.get("aciklama") else "")
            )[:300]

            if old_partner is not None:
                partner = old_partner
                partner.cari_id = new_karsi.id
                partner.tarih = parsed["tarih"]
                partner.vade_tarihi = parsed["vade_tarihi"]
                partner.hareket_tipi = alt_tipi[:40]
                partner.islem_alt_tipi = alt_tipi[:40]
                partner.yon = reverse_yon
                partner.belge_no = parsed["belge_no"][:60] if parsed["belge_no"] else None
                partner.aciklama = rev_aciklama
                partner.para_birimi = pb
                partner.borc = rev_borc
                partner.alacak = rev_alacak
                partner.kur_degeri = effective_kur
                partner.sozlesme_kuru_mu = parsed["sozlesme_kuru_mu"]
                partner.uygulanan_kur = effective_kur
                partner.karsi_cari_id = cari.id
                partner.bagli_siparis_id = parsed["bagli_siparis_id"]
                partner.kaynak_modul = "cari_transfer"
                partner.kaynak_id = hareket.id
                partner.durum = "AKTİF"
                partner.aktif = True
            else:
                partner = CariHareketleri(
                    firma_id=resolved_firma,
                    cari_id=new_karsi.id,
                    tarih=parsed["tarih"],
                    vade_tarihi=parsed["vade_tarihi"],
                    hareket_tipi=alt_tipi[:40],
                    islem_alt_tipi=alt_tipi[:40],
                    yon=reverse_yon,
                    belge_no=parsed["belge_no"][:60] if parsed["belge_no"] else None,
                    aciklama=rev_aciklama,
                    para_birimi=pb,
                    borc=rev_borc,
                    alacak=rev_alacak,
                    kur_degeri=effective_kur,
                    sozlesme_kuru_mu=parsed["sozlesme_kuru_mu"],
                    uygulanan_kur=effective_kur,
                    karsi_cari_id=cari.id,
                    bagli_siparis_id=parsed["bagli_siparis_id"],
                    kaynak_modul="cari_transfer",
                    kaynak_id=hareket.id,
                    durum="AKTİF",
                    aktif=True,
                    olusturan_id=user_id,
                )
                session.add(partner)
            session.flush()
            kaynak_modul = "cari_transfer"
            kaynak_id = partner.id

            apply_cari_firma_bakiye_delta(
                session,
                firma_id=resolved_firma,
                cari_id=new_karsi.id,
                para_birimi=pb,
                borc=rev_borc,
                alacak=rev_alacak,
            )
        elif old_partner is not None and old_partner.aktif:
            old_partner.aktif = False
            old_partner.durum = "İPTAL"
            session.flush()

        # 4) Ana Cari Hareketi güncelle ve yeni bakiyeyi uygula
        hareket.cari_id = cari.id
        hareket.tarih = parsed["tarih"]
        hareket.vade_tarihi = parsed["vade_tarihi"]
        hareket.hareket_tipi = alt_tipi[:40]
        hareket.islem_alt_tipi = alt_tipi[:40]
        hareket.yon = yon
        hareket.belge_no = parsed["belge_no"][:60] if parsed["belge_no"] else None
        hareket.aciklama = parsed["aciklama"][:300]
        hareket.para_birimi = pb
        hareket.borc = new_borc
        hareket.alacak = new_alacak
        hareket.kur_degeri = effective_kur
        hareket.sozlesme_kuru_mu = parsed["sozlesme_kuru_mu"]
        hareket.uygulanan_kur = effective_kur
        hareket.kur_farkina_tabi = parsed["kur_farkina_tabi"]
        hareket.kasa_banka_hesap_id = new_kb_hesap_id
        hareket.kasa_banka_hareket_id = new_kb_hrk_id
        hareket.bagli_fatura_id = parsed["bagli_fatura_id"]
        hareket.bagli_siparis_id = parsed["bagli_siparis_id"]
        hareket.karsi_cari_id = new_karsi.id if new_karsi is not None else None
        hareket.kaynak_modul = kaynak_modul
        hareket.kaynak_id = kaynak_id
        hareket.durum = "AKTİF"
        hareket.aktif = True
        session.flush()

        apply_cari_firma_bakiye_delta(
            session,
            firma_id=resolved_firma,
            cari_id=cari.id,
            para_birimi=pb,
            borc=new_borc,
            alacak=new_alacak,
        )

        # 5) Denetim İzi
        log_audit(
            session,
            modul="CARI",
            islem_turu="GUNCELLEME",
            belge_kodu=hareket.belge_no or f"CH-{hareket.id}",
            gerekce=f"{cari.unvan} • {tip_meta['etiket']} düzenlendi ({tutar} {pb})",
            onceki=onceki_snap,
            sonraki=_hareket_audit_snapshot(hareket),
            firma_id=resolved_firma,
        )
        session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return None, [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return None, [err or "Cari hareket güncellenemedi."]
    return hareket, []


def cancel_cari_hareket_full(
    session: Session,
    hareket: CariHareketleri,
    *,
    gerekce: str,
) -> tuple[bool, list[str]]:
    """Cari hareketi zorunlu gerekçeyle atomik iptal eder; bağlı kasa/banka ve karşı cariyi geri alır."""
    clean_reason = (gerekce or "").strip()
    if len(clean_reason) < 5:
        return False, ["İptal gerekçesi en az 5 karakter olmalıdır."]

    # Kilit sırası: varsa KasaBanka -> hareket (CariHareketleri) -> CariFirmaBakiyeleri
    kb_hrk_preview: KasaBankaHareketleri | None = (
        session.get(KasaBankaHareketleri, hareket.kasa_banka_hareket_id)
        if hareket.kasa_banka_hareket_id
        else None
    )
    if kb_hrk_preview is None:
        kb_hrk_preview = session.scalar(
            select(KasaBankaHareketleri).where(
                KasaBankaHareketleri.cari_hareket_id == hareket.id,
                KasaBankaHareketleri.aktif.is_(True),
            )
        )
    locked_hesap: KasaBanka | None = None
    if kb_hrk_preview is not None and kb_hrk_preview.aktif:
        locked_hesap = lock_for_update(session, KasaBanka, kb_hrk_preview.kasa_banka_id)

    # Deadlock önleme: varsa KasaBanka -> CariHareketleri (artan ID) -> KasaBankaHareketleri -> CariFirmaBakiyeleri
    partner_ref = _find_partner_hareket(session, hareket)
    ch_lock_ids = {hareket.id}
    if partner_ref is not None:
        ch_lock_ids.add(partner_ref.id)
    locked_ch_map: dict[int, CariHareketleri | None] = {
        cid: lock_for_update(session, CariHareketleri, cid)
        for cid in sorted(ch_lock_ids)
    }
    locked_hareket = locked_ch_map.get(hareket.id)
    if locked_hareket is None:
        return False, ["Cari hareket kaydı bulunamadı."]
    hareket = locked_hareket
    if not is_hareket_editable_in_cari(hareket):
        return False, ["Bu hareket zaten iptal edilmiş veya başka bir modül belgesine bağlı olduğu için buradan iptal edilemez."]

    onceki_snap = _hareket_audit_snapshot(hareket)
    resolved_firma = hareket.firma_id

    try:
        # 1) Bağlı Kasa/Banka hareketini kilitli hareketten yeniden okuyup kilitle ve geri al
        kb_hrk: KasaBankaHareketleri | None = None
        refreshed_kb_ref: KasaBankaHareketleri | None = (
            session.get(KasaBankaHareketleri, hareket.kasa_banka_hareket_id)
            if hareket.kasa_banka_hareket_id
            else None
        )
        if refreshed_kb_ref is None:
            refreshed_kb_ref = session.scalar(
                select(KasaBankaHareketleri).where(
                    KasaBankaHareketleri.cari_hareket_id == hareket.id,
                    KasaBankaHareketleri.aktif.is_(True),
                )
            )
        if refreshed_kb_ref is not None:
            kb_hrk = lock_for_update(session, KasaBankaHareketleri, refreshed_kb_ref.id)
        if kb_hrk is not None and kb_hrk.aktif:
            hesap = (
                locked_hesap
                if locked_hesap is not None and locked_hesap.id == kb_hrk.kasa_banka_id
                else lock_for_update(session, KasaBanka, kb_hrk.kasa_banka_id)
            )
            kb_tutar = Decimal(kb_hrk.tutar or Decimal("0.00")).quantize(
                MONEY_QUANT, rounding=ROUND_HALF_UP
            )
            if hesap is not None:
                rev_delta = -kb_tutar if kb_hrk.islem_turu == "TAHSILAT" else kb_tutar
                if kb_hrk.islem_turu == "TAHSILAT":
                    validate_gecmis_tarihli_cikis(
                        session,
                        hesap,
                        tarih=kb_hrk.tarih,
                        tutar=kb_tutar,
                    )
                hesap.apply_balance_change(rev_delta)
            kb_hrk.aktif = False
            kb_hrk.durum = "İPTAL"
            kb_hrk.aciklama = f"{kb_hrk.aciklama} | İPTAL: {tr_upper(clean_reason)}"[:300]

        # 2) Karşı Cari transfer/mahsup hareketini kilit altında yeniden okuyup geri al
        refreshed_partner_ref = _find_partner_hareket(session, hareket)
        partner: CariHareketleri | None = None
        if refreshed_partner_ref is not None:
            if refreshed_partner_ref.id in locked_ch_map:
                partner = locked_ch_map.get(refreshed_partner_ref.id)
            else:
                partner = lock_for_update(session, CariHareketleri, refreshed_partner_ref.id)
        if partner is not None and partner.aktif:
            if partner.firma_id is not None:
                reverse_cari_firma_bakiye_delta(
                    session,
                    firma_id=partner.firma_id,
                    cari_id=partner.cari_id,
                    para_birimi=partner.para_birimi,
                    borc=Decimal(partner.borc or Decimal("0.00")),
                    alacak=Decimal(partner.alacak or Decimal("0.00")),
                )
            partner.aktif = False
            partner.durum = "İPTAL"
            partner.aciklama = f"{partner.aciklama} | İPTAL: {tr_upper(clean_reason)}"[:300]

        # 3) Ana Cari hareketini ve bakiyesini geri al
        if resolved_firma is not None:
            reverse_cari_firma_bakiye_delta(
                session,
                firma_id=resolved_firma,
                cari_id=hareket.cari_id,
                para_birimi=hareket.para_birimi,
                borc=Decimal(hareket.borc or Decimal("0.00")),
                alacak=Decimal(hareket.alacak or Decimal("0.00")),
            )
        hareket.aktif = False
        hareket.durum = "İPTAL"
        hareket.aciklama = f"{hareket.aciklama} | İPTAL: {tr_upper(clean_reason)}"[:300]

        # 4) Merkezi Denetim İzi
        log_audit(
            session,
            modul="CARI",
            islem_turu="IPTAL",
            belge_kodu=hareket.belge_no or f"CH-{hareket.id}",
            gerekce=clean_reason,
            onceki=onceki_snap,
            sonraki={
                "durum": "İPTAL",
                "kasa_banka_iptal": kb_hrk.id if kb_hrk is not None else None,
                "karsi_hareket_iptal": partner.id if partner is not None else None,
            },
            firma_id=resolved_firma,
        )
        session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return False, [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Cari hareket iptal edilemedi."]
    return True, []


def serialize_hareket_for_modal(hareket: CariHareketleri) -> dict[str, Any]:
    """Düzenleme modalını ön-doldurmak için hareket kaydını JSON-uyumlu sözlüğe çevirir."""
    kapatilacak = ""
    if hareket.bagli_fatura_id:
        kapatilacak = f"FATURA:{hareket.bagli_fatura_id}"
    elif hareket.kaynak_modul == "cari_alis_kapama" and hareket.kaynak_id:
        kapatilacak = f"ALIS:{hareket.kaynak_id}"

    return {
        "id": hareket.id,
        "cari_id": str(hareket.cari_id),
        "islem_alt_tipi": hareket.resolved_alt_tipi,
        "tarih": hareket.tarih.isoformat() if hareket.tarih else date.today().isoformat(),
        "vade_tarihi": hareket.vade_tarihi.isoformat() if hareket.vade_tarihi else "",
        "belge_no": hareket.belge_no or "",
        "tutar": format_input_decimal(hareket.tutar, 2),
        "para_birimi": (hareket.para_birimi or "TRY").upper(),
        "sozlesme_kuru_mu": bool(hareket.sozlesme_kuru_mu),
        "kur_farkina_tabi": bool(hareket.kur_farkina_tabi),
        "uygulanan_kur": format_input_decimal(hareket.resolved_kur, 4),
        "kasa_banka_hesap_id": str(hareket.kasa_banka_hesap_id) if hareket.kasa_banka_hesap_id else "",
        "karsi_cari_id": str(hareket.karsi_cari_id) if hareket.karsi_cari_id else "",
        "kapatilacak_belge": kapatilacak,
        "bagli_siparis_id": str(hareket.bagli_siparis_id) if hareket.bagli_siparis_id else "",
        "aciklama": hareket.aciklama or "",
    }


def _build_balance_status_label(cari: Cariler, net: Decimal) -> tuple[str, str]:
    """Cari rolü ve net bakiye yönüne göre anlaşılır ticari durum etiketi ve semantik renk döndürür."""
    is_musteri = cari.has_role("MÜŞTERİ")
    is_tedarikci = cari.has_role("TEDARİKÇİ") or cari.has_role("ÜRETİCİ")

    if net > Decimal("0.00"):
        if is_tedarikci and not is_musteri:
            return "tedarikçi borçlu (fazla ödeme / avans)", "info"
        return "müşteri borçlu", "negative"
    if net < Decimal("0.00"):
        if is_musteri and not is_tedarikci:
            return "müşteri alacaklı (avans / iade)", "positive"
        return "tedarikçiye borçluyuz", "critical"
    return "bakiyesiz / dengeli", "neutral"


def _format_rate_badge(h: CariHareketleri, kb_pb: str | None = None) -> str:
    pb = (h.para_birimi or "TRY").upper()
    kur = h.resolved_kur
    kaynak = "Sözleşme Kuru" if h.sozlesme_kuru_mu else "TCMB"
    if pb != "TRY":
        return f"1 {pb} = {format_rate(kur)} ₺ · {kaynak}"
    if kb_pb and kb_pb != "TRY" and kur != Decimal("1.0000"):
        return f"1 {kb_pb} = {format_rate(kur)} ₺ · {kaynak}"
    return ""


def get_cari_detail_context(
    session: Session,
    cari: Cariler,
    *,
    firma_id: int | None = None,
) -> dict[str, Any]:
    """Tam donanımlı Cari Kart Detay ekranı için tüm finansal, belge, temas ve kişi verilerini toplar."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()

    # 1) Döviz Bazlı Bakiyeler
    bakiye_rows = (
        list(
            session.scalars(
                select(CariFirmaBakiyeleri)
                .where(
                    CariFirmaBakiyeleri.firma_id == resolved_firma,
                    CariFirmaBakiyeleri.cari_id == cari.id,
                )
                .order_by(CariFirmaBakiyeleri.para_birimi.asc())
            ).all()
        )
        if resolved_firma is not None
        else []
    )

    bakiyeler: list[dict[str, Any]] = []
    for row in bakiye_rows:
        net = row.net_bakiye
        lbl, tone = _build_balance_status_label(cari, net)
        bakiyeler.append(
            {
                "para_birimi": (row.para_birimi or "TRY").upper(),
                "borc": Decimal(row.borc_toplami or Decimal("0.00")).quantize(
                    MONEY_QUANT, rounding=ROUND_HALF_UP
                ),
                "alacak": Decimal(row.alacak_toplami or Decimal("0.00")).quantize(
                    MONEY_QUANT, rounding=ROUND_HALF_UP
                ),
                "net": net,
                "net_mutlak": abs(net),
                "yon": row.bakiye_yonu,
                "durum_etiketi": lbl,
                "durum_renk": tone,
            }
        )
    if not bakiyeler:
        default_pb = (cari.para_birimi or "TRY").upper()
        lbl, tone = _build_balance_status_label(cari, Decimal("0.00"))
        bakiyeler.append(
            {
                "para_birimi": default_pb,
                "borc": Decimal("0.00"),
                "alacak": Decimal("0.00"),
                "net": Decimal("0.00"),
                "net_mutlak": Decimal("0.00"),
                "yon": "DENGELİ",
                "durum_etiketi": lbl,
                "durum_renk": tone,
            }
        )

    # 2) Açık Fatura / Alış & Vadesi Geçen Hesabı
    settlement_targets = list_open_settlement_targets(
        session, firma_id=resolved_firma, cari_id=cari.id
    )
    today = date.today()
    overdue_map: dict[str, Decimal] = {}

    for inv in settlement_targets["satis_faturalari"]:
        vade = inv.get("vade_tarihi")
        if vade is not None and vade < today and inv["kalan"] > Decimal("0.00"):
            pb = inv["para_birimi"]
            overdue_map[pb] = (overdue_map.get(pb, Decimal("0.00")) + inv["kalan"]).quantize(
                MONEY_QUANT, rounding=ROUND_HALF_UP
            )

    for alis in settlement_targets["alis_borclari"]:
        vade = alis.get("vade_tarihi")
        if vade is not None and vade < today and alis["kalan"] > Decimal("0.00"):
            pb = alis["para_birimi"]
            overdue_map[pb] = (overdue_map.get(pb, Decimal("0.00")) + alis["kalan"]).quantize(
                MONEY_QUANT, rounding=ROUND_HALF_UP
            )

    # Vadesi geçmiş aktif çek/senet hareketleri
    cek_conds = [
        CariHareketleri.cari_id == cari.id,
        CariHareketleri.aktif.is_(True),
        CariHareketleri.vade_tarihi.is_not(None),
        CariHareketleri.vade_tarihi < today,
        CariHareketleri.islem_alt_tipi.in_(("ALINAN_CEK", "VERILEN_CEK")),
    ]
    if resolved_firma is not None:
        cek_conds.append(CariHareketleri.firma_id == resolved_firma)
    for cek in session.scalars(select(CariHareketleri).where(*cek_conds)).all():
        pb = (cek.para_birimi or "TRY").upper()
        overdue_map[pb] = (overdue_map.get(pb, Decimal("0.00")) + cek.tutar).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )

    vadesi_gecen = [
        {"para_birimi": pb, "tutar": tutar}
        for pb, tutar in sorted(overdue_map.items())
        if tutar > Decimal("0.00")
    ]

    # 3) Son Hareketler (eski parçalı belgeler tek satırda konsolide edilir, en yeni 50 konsolide kayıt)
    hrk_conds = [CariHareketleri.cari_id == cari.id, CariHareketleri.aktif.is_(True)]
    if resolved_firma is not None:
        hrk_conds.append(CariHareketleri.firma_id == resolved_firma)

    raw_hrk = list(
        session.scalars(
            select(CariHareketleri)
            .where(*hrk_conds)
            .order_by(desc(CariHareketleri.tarih), desc(CariHareketleri.id))
            .limit(500)
        ).all()
    )
    consolidated_hrk = consolidate_cari_hareket_rows(session, raw_hrk)[:50]

    kb_ids = {
        g["hareket"].kasa_banka_hesap_id
        for g in consolidated_hrk
        if g["hareket"].kasa_banka_hesap_id
    }
    kb_map = (
        {
            kb.id: kb
            for kb in session.scalars(select(KasaBanka).where(KasaBanka.id.in_(kb_ids))).all()
        }
        if kb_ids
        else {}
    )
    karsi_ids = {
        g["hareket"].karsi_cari_id for g in consolidated_hrk if g["hareket"].karsi_cari_id
    }
    karsi_map = (
        {
            c.id: c
            for c in session.scalars(select(Cariler).where(Cariler.id.in_(karsi_ids))).all()
        }
        if karsi_ids
        else {}
    )

    order_ids_in_detail = [
        int(g["hareket"].bagli_siparis_id)
        for g in consolidated_hrk
        if g["hareket"].bagli_siparis_id
    ]
    order_no_map = get_order_numbers_map(session, order_ids_in_detail)
    adv_ids = [
        g["hareket"].id
        for g in consolidated_hrk
        if g["hareket"].aktif
        and g["hareket"].bagli_siparis_id
        and g["hareket"].resolved_alt_tipi in ("AVANS_TAHSILATI", "AVANS_ODEMESI")
    ]
    reassigned_map = get_advance_reassigned_map(session, adv_ids)

    son_hareketler: list[dict[str, Any]] = []
    for grp in consolidated_hrk:
        h = grp["hareket"]
        kb_obj = kb_map.get(h.kasa_banka_hesap_id) if h.kasa_banka_hesap_id else None
        karsi_obj = karsi_map.get(h.karsi_cari_id) if h.karsi_cari_id else None
        sip_no = order_no_map.get(int(h.bagli_siparis_id), "") if h.bagli_siparis_id else ""
        is_adv_with_order = (
            h.aktif
            and bool(h.bagli_siparis_id)
            and h.resolved_alt_tipi in ("AVANS_TAHSILATI", "AVANS_ODEMESI")
        )
        adv_rem = (
            max(
                Decimal("0.00"),
                (h.tutar - reassigned_map.get(h.id, Decimal("0.00"))).quantize(
                    MONEY_QUANT, rounding=ROUND_HALF_UP
                ),
            )
            if is_adv_with_order
            else Decimal("0.00")
        )
        son_hareketler.append(
            {
                "hareket": h,
                "hareket_ids": grp["hareket_ids"],
                "is_grouped": grp["is_grouped"],
                "alt_tipi": grp["alt_tipi"],
                "tip_etiketi": grp["tip_etiketi"],
                "yon": grp["yon"],
                "tutar": grp["tutar"],
                "display_aciklama": grp["display_aciklama"],
                "siparis_no": sip_no,
                "can_reassign_advance": is_adv_with_order and adv_rem > Decimal("0.00"),
                "advance_remaining": adv_rem,
                "kalemler": grp["kalemler"],
                "kalem_sayisi": grp["kalem_sayisi"],
                "kalem_ozet": grp["kalem_ozet"],
                "kur_etiketi": _format_rate_badge(h, kb_obj.para_birimi if kb_obj else None),
                "kasa_banka_adi": kb_obj.hesap_adi if kb_obj else "",
                "kasa_banka_pb": kb_obj.para_birimi if kb_obj else "",
                "karsi_cari_unvan": karsi_obj.unvan if karsi_obj else "",
                "editable": (not grp["is_grouped"]) and is_hareket_editable_in_cari(h),
                "source_link": _resolve_hareket_source_link(h, grp["kalemler"]),
                "modal_data": serialize_hareket_for_modal(h),
            }
        )

    # 4) Belgeler (Siparişler & Satış Faturaları)
    siparisler = list_orders_for_cari(session, resolved_firma, cari.id, limit=25)
    faturalar = list_invoices_for_cari(session, resolved_firma, cari.id, limit=25)

    # 5) Kişiler & Temas Geçmişi
    kisi_stmt = select(CariKisiler).where(CariKisiler.cari_id == cari.id)
    if resolved_firma is not None:
        kisi_stmt = kisi_stmt.where(CariKisiler.firma_id == resolved_firma)
    kisiler = list(session.scalars(kisi_stmt.order_by(CariKisiler.ad_soyad.asc())).all())

    temas_stmt = (
        select(CariTemaslar)
        .options(joinedload(CariTemaslar.olusturan))
        .where(CariTemaslar.cari_id == cari.id)
    )
    if resolved_firma is not None:
        temas_stmt = temas_stmt.where(CariTemaslar.firma_id == resolved_firma)
    temaslar = list(
        session.scalars(
            temas_stmt.order_by(desc(CariTemaslar.tarih), desc(CariTemaslar.id)).limit(40)
        ).all()
    )

    # 6) Modal seçenekleri (Kasa/Banka hesapları ve Karşı Cariler)
    kb_stmt = select(KasaBanka).where(KasaBanka.aktif.is_(True)).order_by(KasaBanka.hesap_kodu.asc())
    if resolved_firma is not None:
        kb_stmt = kb_stmt.where(KasaBanka.firma_id == resolved_firma)
    hesaplar = list(session.scalars(kb_stmt).all())

    cari_stmt = select(Cariler).where(Cariler.aktif.is_(True)).order_by(Cariler.unvan.asc())
    if resolved_firma is not None:
        cari_stmt = cari_stmt.where(Cariler.firma_id == resolved_firma)
    tum_cariler = list(session.scalars(cari_stmt).all())

    return {
        "bakiyeler": bakiyeler,
        "vadesi_gecen": vadesi_gecen,
        "son_hareketler": son_hareketler,
        "siparisler": siparisler,
        "faturalar": faturalar,
        "settlement_targets": settlement_targets,
        "kisiler": kisiler,
        "temaslar": temaslar,
        "hesaplar": hesaplar,
        "tum_cariler": tum_cariler,
    }


def list_all_cari_hareketleri(
    session: Session,
    *,
    cari_id: str = "",
    islem_alt_tipi: str = "",
    yon: str = "",
    para_birimi: str = "",
    baslangic: str = "",
    bitis: str = "",
    evrak_no: str = "",
    q: str = "",
    durum: str = "AKTİF",
    firma_id: int | None = None,
) -> dict[str, Any]:
    """Tüm carilerin borç/alacak hareketlerini çoklu filtrelerle ve döviz özetleriyle döndürür."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()

    stmt = (
        select(CariHareketleri)
        .join(Cariler, CariHareketleri.cari_id == Cariler.id)
        .options(joinedload(CariHareketleri.cari), joinedload(CariHareketleri.olusturan))
    )
    if resolved_firma is not None:
        stmt = stmt.where(CariHareketleri.firma_id == resolved_firma)

    if cari_id and str(cari_id).strip().isdigit():
        stmt = stmt.where(CariHareketleri.cari_id == int(str(cari_id).strip()))

    if islem_alt_tipi:
        tip_up = code_upper(islem_alt_tipi)
        stmt = stmt.where(
            or_(
                CariHareketleri.islem_alt_tipi == tip_up,
                CariHareketleri.hareket_tipi == tip_up,
            )
        )

    yon_up = code_upper(yon)
    if yon_up == "BORC":
        stmt = stmt.where(CariHareketleri.borc > Decimal("0.00"))
    elif yon_up == "ALACAK":
        stmt = stmt.where(CariHareketleri.alacak > Decimal("0.00"))

    pb_up = code_upper(para_birimi)
    if pb_up in PARA_BIRIMLERI:
        stmt = stmt.where(CariHareketleri.para_birimi == pb_up)

    if baslangic:
        try:
            stmt = stmt.where(CariHareketleri.tarih >= date.fromisoformat(baslangic))
        except ValueError:
            pass
    if bitis:
        try:
            stmt = stmt.where(CariHareketleri.tarih <= date.fromisoformat(bitis))
        except ValueError:
            pass

    if evrak_no:
        ev_clean = evrak_no.strip()
        stmt = stmt.where(CariHareketleri.belge_no.ilike(f"%{ev_clean}%"))

    if q:
        q_clean = q.strip()
        like_raw = f"%{q_clean}%"
        like_up = f"%{tr_upper(q_clean)}%"
        stmt = stmt.where(
            or_(
                CariHareketleri.belge_no.ilike(like_raw),
                CariHareketleri.aciklama.ilike(like_raw),
                CariHareketleri.aciklama.ilike(like_up),
                Cariler.unvan.ilike(like_raw),
                Cariler.unvan.ilike(like_up),
                Cariler.cari_kodu.ilike(like_raw),
            )
        )

    durum_up = tr_upper(durum or "AKTİF")
    if durum_up == "AKTİF":
        stmt = stmt.where(CariHareketleri.aktif.is_(True))
    elif durum_up == "İPTAL":
        stmt = stmt.where(CariHareketleri.aktif.is_(False))

    rows = list(
        session.scalars(
            stmt.order_by(desc(CariHareketleri.tarih), desc(CariHareketleri.id))
        )
        .unique()
        .all()
    )

    consolidated_rows = consolidate_cari_hareket_rows(session, rows)

    kb_ids = {
        g["hareket"].kasa_banka_hesap_id
        for g in consolidated_rows
        if g["hareket"].kasa_banka_hesap_id
    }
    kb_map = (
        {
            kb.id: kb
            for kb in session.scalars(select(KasaBanka).where(KasaBanka.id.in_(kb_ids))).all()
        }
        if kb_ids
        else {}
    )
    karsi_ids = {
        g["hareket"].karsi_cari_id for g in consolidated_rows if g["hareket"].karsi_cari_id
    }
    karsi_map = (
        {
            c.id: c
            for c in session.scalars(select(Cariler).where(Cariler.id.in_(karsi_ids))).all()
        }
        if karsi_ids
        else {}
    )

    items: list[dict[str, Any]] = []
    borc_by_pb: dict[str, Decimal] = {}
    alacak_by_pb: dict[str, Decimal] = {}

    for grp in consolidated_rows:
        h = grp["hareket"]
        pb = grp["para_birimi"]
        borc_v = grp["borc"]
        alacak_v = grp["alacak"]
        if h.aktif:
            borc_by_pb[pb] = (borc_by_pb.get(pb, Decimal("0.00")) + borc_v).quantize(
                MONEY_QUANT, rounding=ROUND_HALF_UP
            )
            alacak_by_pb[pb] = (alacak_by_pb.get(pb, Decimal("0.00")) + alacak_v).quantize(
                MONEY_QUANT, rounding=ROUND_HALF_UP
            )
        kb_obj = kb_map.get(h.kasa_banka_hesap_id) if h.kasa_banka_hesap_id else None
        karsi_obj = karsi_map.get(h.karsi_cari_id) if h.karsi_cari_id else None
        items.append(
            {
                "hareket": h,
                "hareket_ids": grp["hareket_ids"],
                "is_grouped": grp["is_grouped"],
                "alt_tipi": grp["alt_tipi"],
                "tip_etiketi": grp["tip_etiketi"],
                "yon": grp["yon"],
                "borc": borc_v,
                "alacak": alacak_v,
                "display_aciklama": grp["display_aciklama"],
                "kalemler": grp["kalemler"],
                "kalem_sayisi": grp["kalem_sayisi"],
                "kalem_ozet": grp["kalem_ozet"],
                "kur_etiketi": _format_rate_badge(h, kb_obj.para_birimi if kb_obj else None),
                "kasa_banka_adi": kb_obj.hesap_adi if kb_obj else "",
                "karsi_cari_unvan": karsi_obj.unvan if karsi_obj else "",
                "editable": (not grp["is_grouped"]) and is_hareket_editable_in_cari(h),
                "source_link": _resolve_hareket_source_link(h, grp["kalemler"]),
                "modal_data": serialize_hareket_for_modal(h),
            }
        )

    currencies = sorted(set(borc_by_pb.keys()) | set(alacak_by_pb.keys()))
    summary_by_pb = []
    for pb in currencies:
        b = borc_by_pb.get(pb, Decimal("0.00"))
        a = alacak_by_pb.get(pb, Decimal("0.00"))
        net = (b - a).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        summary_by_pb.append(
            {
                "para_birimi": pb,
                "toplam_borc": b,
                "toplam_alacak": a,
                "net": net,
                "net_mutlak": abs(net),
                "net_yon": "BORÇLU" if net > 0 else ("ALACAKLI" if net < 0 else "DENGELİ"),
            }
        )

    return {
        "items": items,
        "summary_by_pb": summary_by_pb,
    }


def count_active_cari_hareketler(session: Session, *, firma_id: int | None = None) -> int:
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = select(func.count(CariHareketleri.id)).where(CariHareketleri.aktif.is_(True))
    if resolved_firma is not None:
        stmt = stmt.where(CariHareketleri.firma_id == resolved_firma)
    return int(session.scalar(stmt) or 0)


# ============================================================================
# CARİ KİŞİLER / YETKİLİLER & TEMAS GEÇMİŞİ SERVİSLERİ
# ============================================================================


def save_cari_kisi(
    session: Session,
    cari: Cariler,
    form: dict[str, Any],
    *,
    kisi: CariKisiler | None = None,
    firma_id: int | None = None,
) -> tuple[CariKisiler | None, list[str]]:
    """Cari karta yetkili kişi ekler veya mevcut kişiyi günceller."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    ad_soyad = tr_upper_opt(form.get("ad_soyad"))
    if not ad_soyad:
        return None, ["Yetkili kişi adı soyadı zorunludur."]

    unvan = tr_upper_opt(form.get("unvan"))
    telefon = (str(form.get("telefon") or "").strip())[:40] or None
    eposta = (str(form.get("eposta") or "").strip().lower())[:160] or None
    notlar = tr_upper_opt(form.get("notlar"))

    is_edit = kisi is not None
    if kisi is None:
        kisi = CariKisiler(
            firma_id=resolved_firma,
            cari_id=cari.id,
            ad_soyad=ad_soyad[:160],
            unvan=unvan[:120] if unvan else None,
            telefon=telefon,
            eposta=eposta,
            notlar=notlar,
        )
        session.add(kisi)
    else:
        kisi.ad_soyad = ad_soyad[:160]
        kisi.unvan = unvan[:120] if unvan else None
        kisi.telefon = telefon
        kisi.eposta = eposta
        kisi.notlar = notlar

    session.flush()
    log_audit(
        session,
        modul="CARI",
        islem_turu="GUNCELLEME" if is_edit else "OLUSTURMA",
        belge_kodu=f"{cari.cari_kodu}/KISI-{kisi.id}",
        gerekce=f"{cari.unvan} — Yetkili: {kisi.ad_soyad}",
        sonraki={"ad_soyad": kisi.ad_soyad, "unvan": kisi.unvan, "telefon": kisi.telefon},
        firma_id=resolved_firma,
    )
    ok, err = safe_commit(session)
    if not ok:
        return None, [err or "Yetkili kişi kaydedilemedi."]
    return kisi, []


def delete_cari_kisi(session: Session, kisi: CariKisiler, cari: Cariler) -> tuple[bool, list[str]]:
    snap = {"ad_soyad": kisi.ad_soyad, "unvan": kisi.unvan, "telefon": kisi.telefon}
    firma_id = kisi.firma_id or get_active_firma_id()
    log_audit(
        session,
        modul="CARI",
        islem_turu="SILME",
        belge_kodu=f"{cari.cari_kodu}/KISI-{kisi.id}",
        gerekce=f"{cari.unvan} — Yetkili silindi: {kisi.ad_soyad}",
        onceki=snap,
        firma_id=firma_id,
    )
    session.delete(kisi)
    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Yetkili kişi silinemedi."]
    return True, []


def create_cari_temas(
    session: Session,
    cari: Cariler,
    form: dict[str, Any],
    *,
    firma_id: int | None = None,
    user_id: int | None = None,
) -> tuple[CariTemaslar | None, list[str]]:
    """Cari karta yeni temas / görüşme kaydı ekler."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    errors: list[str] = []

    tarih = date.today()
    raw_tarih = str(form.get("tarih") or "").strip()
    if raw_tarih:
        try:
            tarih = date.fromisoformat(raw_tarih)
        except ValueError:
            errors.append("Geçersiz temas tarihi.")

    kanal = code_upper(form.get("kanal") or "TELEFON")
    if kanal not in TEMAS_KANAL_KODLARI:
        errors.append("Geçerli bir iletişim kanalı seçiniz.")

    ozet = tr_upper_opt(form.get("ozet"))
    if not ozet:
        errors.append("Görüşme / temas özeti zorunludur.")

    if errors or ozet is None:
        return None, errors

    temas = CariTemaslar(
        firma_id=resolved_firma,
        cari_id=cari.id,
        tarih=tarih,
        kanal=kanal,
        ozet=ozet,
        olusturan_id=user_id,
    )
    session.add(temas)
    session.flush()

    log_audit(
        session,
        modul="CARI",
        islem_turu="OLUSTURMA",
        belge_kodu=f"{cari.cari_kodu}/TEMAS-{temas.id}",
        gerekce=f"{cari.unvan} — {kanal} teması kaydedildi",
        sonraki={"tarih": tarih, "kanal": kanal, "ozet": ozet[:120]},
        firma_id=resolved_firma,
    )
    ok, err = safe_commit(session)
    if not ok:
        return None, [err or "Temas kaydı oluşturulamadı."]
    return temas, []


def delete_cari_temas(
    session: Session,
    temas: CariTemaslar,
    cari: Cariler,
) -> tuple[bool, list[str]]:
    snap = {"tarih": temas.tarih, "kanal": temas.kanal, "ozet": temas.ozet[:120]}
    firma_id = temas.firma_id or get_active_firma_id()
    log_audit(
        session,
        modul="CARI",
        islem_turu="SILME",
        belge_kodu=f"{cari.cari_kodu}/TEMAS-{temas.id}",
        gerekce=f"{cari.unvan} — Temas kaydı silindi",
        onceki=snap,
        firma_id=firma_id,
    )
    session.delete(temas)
    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Temas kaydı silinemedi."]
    return True, []


# ============================================================================
# 6. SİPARİŞ AVANSI KAYDIRMA / AKTARIMI & SİPARİŞ BAZLI CARİ EKSTRE
# ============================================================================


def get_advance_reassigned_map(
    session: Session,
    hareket_ids: list[int],
) -> dict[int, Decimal]:
    """Belirtilen avans hareketlerinden daha önce başka siparişe kaydırılmış toplam tutarları döndürür."""
    clean_ids = sorted({int(i) for i in hareket_ids if i})
    if not clean_ids:
        return {}
    rows = session.execute(
        select(
            CariHareketleri.kaynak_id,
            func.coalesce(func.sum(CariHareketleri.borc + CariHareketleri.alacak), Decimal("0.00")),
        )
        .where(
            CariHareketleri.kaynak_modul == "siparis_avans_aktarim",
            CariHareketleri.islem_alt_tipi == "AVANS_KAYDIRMA_CIKIS",
            CariHareketleri.kaynak_id.in_(clean_ids),
            CariHareketleri.aktif.is_(True),
        )
        .group_by(CariHareketleri.kaynak_id)
    ).all()
    return {
        int(src_id): Decimal(tot or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        for src_id, tot in rows
        if src_id is not None
    }


def _create_advance_reassignment_pair(
    session: Session,
    *,
    firma_id: int,
    cari: Cariler,
    eski_siparis: dict[str, Any],
    yeni_siparis: dict[str, Any],
    tutar: Decimal,
    para_birimi: str,
    tarih: date,
    is_tahsilat: bool,
    source_hareket_id: int | None,
    not_text: str,
    user_id: int | None,
) -> tuple[CariHareketleri, CariHareketleri]:
    """Cari genel bakiyesini bozmadan eski siparişten avans düşüşü ve yeni siparişe avans girişi yazar."""
    eski_no = str(eski_siparis.get("siparis_no") or f"#{eski_siparis['id']}")
    yeni_no = str(yeni_siparis.get("siparis_no") or f"#{yeni_siparis['id']}")
    base_desc = f"Avans Kaydırma: {eski_no} → {yeni_no}"
    clean_note = (not_text or "").strip()
    full_desc = f"{base_desc} | {clean_note}"[:300] if clean_note else base_desc[:300]
    belge_no = f"AVN-{eski_no}"[:60]

    kur_val = Decimal("1.0000")
    if para_birimi != "TRY":
        kur_val, _ = get_tcmb_rate_for_date(session, tarih, para_birimi)
        kur_val = kur_val.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)

    if is_tahsilat:
        cikis_yon, cikis_borc, cikis_alacak = "BORC", tutar, Decimal("0.00")
        giris_yon, giris_borc, giris_alacak = "ALACAK", Decimal("0.00"), tutar
    else:
        cikis_yon, cikis_borc, cikis_alacak = "ALACAK", Decimal("0.00"), tutar
        giris_yon, giris_borc, giris_alacak = "BORC", tutar, Decimal("0.00")

    cikis_h = CariHareketleri(
        firma_id=firma_id,
        cari_id=cari.id,
        tarih=tarih,
        hareket_tipi="AVANS_KAYDIRMA_CIKIS",
        islem_alt_tipi="AVANS_KAYDIRMA_CIKIS",
        yon=cikis_yon,
        belge_no=belge_no,
        aciklama=full_desc,
        para_birimi=para_birimi,
        borc=cikis_borc,
        alacak=cikis_alacak,
        kur_degeri=kur_val,
        uygulanan_kur=kur_val,
        bagli_siparis_id=int(eski_siparis["id"]),
        kaynak_modul="siparis_avans_aktarim",
        kaynak_id=source_hareket_id,
        durum="AKTİF",
        aktif=True,
        olusturan_id=user_id,
    )
    giris_h = CariHareketleri(
        firma_id=firma_id,
        cari_id=cari.id,
        tarih=tarih,
        hareket_tipi="AVANS_KAYDIRMA_GIRIS",
        islem_alt_tipi="AVANS_KAYDIRMA_GIRIS",
        yon=giris_yon,
        belge_no=belge_no,
        aciklama=full_desc,
        para_birimi=para_birimi,
        borc=giris_borc,
        alacak=giris_alacak,
        kur_degeri=kur_val,
        uygulanan_kur=kur_val,
        bagli_siparis_id=int(yeni_siparis["id"]),
        kaynak_modul="siparis_avans_aktarim",
        kaynak_id=source_hareket_id,
        durum="AKTİF",
        aktif=True,
        olusturan_id=user_id,
    )
    session.add_all([cikis_h, giris_h])
    session.flush()

    # Çıkış + Giriş eşit tutarlı ters yönlü olduğundan genel net cari bakiye değişmez (borc +tutar, alacak +tutar)
    apply_cari_firma_bakiye_delta(
        session,
        firma_id=firma_id,
        cari_id=cari.id,
        para_birimi=para_birimi,
        borc=cikis_borc + giris_borc,
        alacak=cikis_alacak + giris_alacak,
    )

    log_audit(
        session,
        modul="CARI",
        islem_turu="AVANS_KAYDIRMA",
        belge_kodu=f"{eski_no}->{yeni_no}",
        gerekce=full_desc,
        onceki={
            "cari": cari.unvan,
            "kaynak_siparis": eski_no,
            "source_hareket_id": source_hareket_id,
        },
        sonraki={
            "hedef_siparis": yeni_no,
            "tutar": tutar,
            "para_birimi": para_birimi,
            "cikis_hareket_id": cikis_h.id,
            "giris_hareket_id": giris_h.id,
        },
        firma_id=firma_id,
    )
    return cikis_h, giris_h


def reassign_advance_to_order(
    session: Session,
    *,
    source_hareket_id: int,
    hedef_siparis_id: int,
    tutar_raw: Any = None,
    tarih_raw: str = "",
    aciklama: str = "",
    firma_id: int | None = None,
    user_id: int | None = None,
) -> tuple[CariHareketleri | None, CariHareketleri | None, list[str]]:
    """Mevcut bir avans hareketindeki tutarı (tamamını veya kısmi) müşterinin başka bir aktif siparişine kaydırır."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if resolved_firma is None:
        return None, None, ["Aktif firma bağlamı bulunamadı."]

    src = lock_for_update(session, CariHareketleri, source_hareket_id)
    if src is None or not src.aktif:
        return None, None, ["Kaynak avans hareketi bulunamadı veya iptal edilmiş."]
    if src.firma_id is not None and src.firma_id != resolved_firma:
        return None, None, ["Kaynak avans hareketi aktif firmaya ait değil."]

    alt_tip = src.resolved_alt_tipi
    if alt_tip not in ("AVANS_TAHSILATI", "AVANS_ODEMESI"):
        return None, None, ["Yalnızca Avans Tahsilatı veya Avans Ödemesi kayıtları başka siparişe kaydırılabilir."]
    if not src.bagli_siparis_id:
        return None, None, ["Kaynak avans hareketi herhangi bir siparişe bağlı değil."]

    eski_sip = get_order_snapshot(session, int(src.bagli_siparis_id))
    yeni_sip = get_order_snapshot(session, int(hedef_siparis_id))
    if eski_sip is None:
        return None, None, ["Kaynak sipariş kaydı bulunamadı."]
    if eski_sip.get("firma_id") is not None and int(eski_sip["firma_id"]) != resolved_firma:
        return None, None, ["Kaynak sipariş aktif firmaya ait değil."]
    if yeni_sip is None:
        return None, None, ["Hedef sipariş kaydı bulunamadı."]
    if int(yeni_sip["id"]) == int(eski_sip["id"]):
        return None, None, ["Hedef sipariş kaynak siparişle aynı olamaz."]
    if yeni_sip.get("firma_id") is not None and int(yeni_sip["firma_id"]) != resolved_firma:
        return None, None, ["Hedef sipariş aktif firmaya ait değil."]
    if int(yeni_sip["cari_id"]) != int(src.cari_id):
        return None, None, ["Hedef sipariş aynı cari hesaba ait olmalıdır."]
    if str(yeni_sip.get("durum") or "").upper() == "İPTAL":
        return None, None, ["İptal edilmiş bir siparişe avans aktarılamaz."]

    already = get_advance_reassigned_map(session, [src.id]).get(src.id, Decimal("0.00"))
    kalan = (src.tutar - already).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    if kalan <= Decimal("0.00"):
        return None, None, ["Bu avans kaydının tamamı daha önce başka siparişlere aktarılmış."]

    raw_tutar_str = str(tutar_raw or "").strip()
    if raw_tutar_str:
        try:
            tutar = parse_decimal(raw_tutar_str, decimals=2, allow_negative=False)
        except ValueError as exc:
            return None, None, [f"Aktarım Tutarı: {exc}"]
    else:
        tutar = kalan

    if tutar <= Decimal("0.00"):
        return None, None, ["Aktarım tutarı sıfırdan büyük olmalıdır."]
    if tutar > kalan:
        return (
            None,
            None,
            [f"Aktarım tutarı ({tutar}) bu avanstaki aktarılabilir kalan tutarı ({kalan}) aşamaz."],
        )

    tarih = date.today()
    if tarih_raw.strip():
        try:
            tarih = date.fromisoformat(tarih_raw.strip())
        except ValueError:
            return None, None, ["Geçersiz aktarım tarihi."]

    cari = session.get(Cariler, src.cari_id)
    if cari is None:
        return None, None, ["Cari hesap bulunamadı."]

    try:
        cikis_h, giris_h = _create_advance_reassignment_pair(
            session,
            firma_id=resolved_firma,
            cari=cari,
            eski_siparis=eski_sip,
            yeni_siparis=yeni_sip,
            tutar=tutar,
            para_birimi=(src.para_birimi or "USD").upper(),
            tarih=tarih,
            is_tahsilat=(alt_tip == "AVANS_TAHSILATI"),
            source_hareket_id=src.id,
            not_text=aciklama,
            user_id=user_id,
        )
    except (ValueError, TypeError) as exc:
        session.rollback()
        return None, None, [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return None, None, [err or "Avans aktarımı kaydedilemedi."]
    return cikis_h, giris_h, []


def reassign_advance_between_orders(
    session: Session,
    *,
    cari_id: int,
    kaynak_siparis_id: int,
    hedef_siparis_id: int,
    tutar_raw: Any,
    para_birimi: str = "USD",
    tarih_raw: str = "",
    aciklama: str = "",
    firma_id: int | None = None,
    user_id: int | None = None,
) -> tuple[CariHareketleri | None, CariHareketleri | None, list[str]]:
    """Cari Hareket Ekle modalından doğrudan kaynak sipariş → hedef sipariş avans aktarımı yapar."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if resolved_firma is None:
        return None, None, ["Aktif firma bağlamı bulunamadı."]

    cari = session.get(Cariler, cari_id)
    if cari is None:
        return None, None, ["Cari hesap bulunamadı."]
    if cari.firma_id is not None and cari.firma_id != resolved_firma:
        return None, None, ["Cari hesap aktif firmaya ait değil."]

    eski_sip = get_order_snapshot(session, kaynak_siparis_id)
    yeni_sip = get_order_snapshot(session, hedef_siparis_id)
    if eski_sip is None or yeni_sip is None:
        return None, None, ["Kaynak veya hedef sipariş bulunamadı."]
    if eski_sip.get("firma_id") is not None and int(eski_sip["firma_id"]) != resolved_firma:
        return None, None, ["Kaynak sipariş aktif firmaya ait değil."]
    if yeni_sip.get("firma_id") is not None and int(yeni_sip["firma_id"]) != resolved_firma:
        return None, None, ["Hedef sipariş aktif firmaya ait değil."]
    if int(eski_sip["id"]) == int(yeni_sip["id"]):
        return None, None, ["Kaynak ve hedef sipariş aynı olamaz."]
    if int(eski_sip["cari_id"]) != cari.id or int(yeni_sip["cari_id"]) != cari.id:
        return None, None, ["Her iki sipariş de seçili cariye ait olmalıdır."]
    if str(yeni_sip.get("durum") or "").upper() == "İPTAL":
        return None, None, ["İptal edilmiş bir siparişe avans aktarılamaz."]

    pb = code_upper(para_birimi or eski_sip.get("para_birimi") or "USD")
    if pb not in PARA_BIRIMLERI:
        return None, None, ["Geçerli bir para birimi seçiniz."]

    try:
        tutar = parse_decimal(tutar_raw, decimals=2, allow_negative=False)
        if tutar <= Decimal("0.00"):
            return None, None, ["Aktarım tutarı sıfırdan büyük olmalıdır."]
    except ValueError as exc:
        return None, None, [f"Tutar: {exc}"]

    # Kaynak siparişteki net avans bakiyesini hesapla (çift aktarım yarışına karşı FOR UPDATE kilidi)
    src_stmt = apply_for_update(
        session,
        select(CariHareketleri)
        .where(
            CariHareketleri.firma_id == resolved_firma,
            CariHareketleri.cari_id == cari.id,
            CariHareketleri.bagli_siparis_id == int(eski_sip["id"]),
            CariHareketleri.para_birimi == pb,
            CariHareketleri.aktif.is_(True),
        )
        .order_by(CariHareketleri.id),
    )
    src_rows = list(session.scalars(src_stmt.execution_options(populate_existing=True)).all())
    net_tahsilat_avans = Decimal("0.00")
    net_odeme_avans = Decimal("0.00")
    first_adv_id: int | None = None
    for r in src_rows:
        at = r.resolved_alt_tipi
        if at == "AVANS_TAHSILATI":
            net_tahsilat_avans += Decimal(r.alacak or Decimal("0.00"))
            if first_adv_id is None:
                first_adv_id = r.id
        elif at == "AVANS_KAYDIRMA_GIRIS" and Decimal(r.alacak or Decimal("0.00")) > 0:
            net_tahsilat_avans += Decimal(r.alacak or Decimal("0.00"))
        elif at == "AVANS_KAYDIRMA_CIKIS" and Decimal(r.borc or Decimal("0.00")) > 0:
            net_tahsilat_avans -= Decimal(r.borc or Decimal("0.00"))
        elif at == "AVANS_ODEMESI":
            net_odeme_avans += Decimal(r.borc or Decimal("0.00"))
            if first_adv_id is None:
                first_adv_id = r.id
        elif at == "AVANS_KAYDIRMA_GIRIS" and Decimal(r.borc or Decimal("0.00")) > 0:
            net_odeme_avans += Decimal(r.borc or Decimal("0.00"))
        elif at == "AVANS_KAYDIRMA_CIKIS" and Decimal(r.alacak or Decimal("0.00")) > 0:
            net_odeme_avans -= Decimal(r.alacak or Decimal("0.00"))

    if net_tahsilat_avans >= tutar:
        is_tahsilat = True
    elif net_odeme_avans >= tutar:
        is_tahsilat = False
    else:
        mevcut = max(net_tahsilat_avans, net_odeme_avans, Decimal("0.00")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        return (
            None,
            None,
            [f"Kaynak siparişte ({eski_sip['siparis_no']}) aktarılabilecek yeterli {pb} avans bakiyesi yok (Mevcut: {mevcut} {pb})."],
        )

    tarih = date.today()
    if tarih_raw.strip():
        try:
            tarih = date.fromisoformat(tarih_raw.strip())
        except ValueError:
            return None, None, ["Geçersiz belge tarihi."]

    try:
        cikis_h, giris_h = _create_advance_reassignment_pair(
            session,
            firma_id=resolved_firma,
            cari=cari,
            eski_siparis=eski_sip,
            yeni_siparis=yeni_sip,
            tutar=tutar.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
            para_birimi=pb,
            tarih=tarih,
            is_tahsilat=is_tahsilat,
            source_hareket_id=first_adv_id,
            not_text=aciklama,
            user_id=user_id,
        )
    except (ValueError, TypeError) as exc:
        session.rollback()
        return None, None, [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return None, None, [err or "Sipariş avans aktarımı kaydedilemedi."]
    return cikis_h, giris_h, []


def get_cari_order_statement(
    session: Session,
    cari: Cariler,
    *,
    firma_id: int | None = None,
    siparis_id: int | None = None,
) -> dict[str, Any]:
    """Carinin tüm siparişleri veya seçili bir siparişi için avans, fatura, ödeme ve yürüyen bakiye ekstresi üretir."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    orders = list_orders_for_cari(session, resolved_firma, cari.id, limit=200)
    invoices = list_invoices_for_cari(session, resolved_firma, cari.id, limit=300)

    order_by_id: dict[int, dict[str, Any]] = {int(o["id"]): o for o in orders}
    inv_to_order: dict[int, int] = {}
    invoiced_by_order: dict[int, Decimal] = {}
    for inv in invoices:
        oid = inv.get("siparis_id")
        if oid:
            oid_int = int(oid)
            inv_to_order[int(inv["id"])] = oid_int
            if str(inv.get("durum") or "").upper() != "İPTAL":
                invoiced_by_order[oid_int] = (
                    invoiced_by_order.get(oid_int, Decimal("0.00"))
                    + Decimal(inv.get("genel_toplam") or Decimal("0.00"))
                ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    hrk_conds = [CariHareketleri.cari_id == cari.id, CariHareketleri.aktif.is_(True)]
    if resolved_firma is not None:
        hrk_conds.append(CariHareketleri.firma_id == resolved_firma)
    all_hrks = list(
        session.scalars(
            select(CariHareketleri)
            .where(*hrk_conds)
            .order_by(CariHareketleri.tarih.asc(), CariHareketleri.id.asc())
        ).all()
    )

    # Her hareketi ilgili siparişe bağla (doğrudan bagli_siparis_id veya bağlı faturanın siparis_id'si)
    hrks_by_order: dict[int, list[CariHareketleri]] = {}
    order_linked_hrks: list[tuple[int, CariHareketleri]] = []
    for h in all_hrks:
        resolved_oid: int | None = None
        if h.bagli_siparis_id and int(h.bagli_siparis_id) in order_by_id:
            resolved_oid = int(h.bagli_siparis_id)
        elif h.bagli_fatura_id and int(h.bagli_fatura_id) in inv_to_order:
            resolved_oid = inv_to_order[int(h.bagli_fatura_id)]
        elif h.kaynak_modul == "fatura" and h.kaynak_id and int(h.kaynak_id) in inv_to_order:
            resolved_oid = inv_to_order[int(h.kaynak_id)]

        if resolved_oid is not None:
            hrks_by_order.setdefault(resolved_oid, []).append(h)
            order_linked_hrks.append((resolved_oid, h))

    # Her sipariş için özet kartları hesapla
    order_summaries: list[dict[str, Any]] = []
    for o in orders:
        oid = int(o["id"])
        pb = (o.get("para_birimi") or "USD").upper()
        is_cancelled = str(o.get("durum") or "").upper() == "İPTAL"
        orig_total = Decimal(
            o.get("cari_borc_tutari") or o.get("genel_toplam") or Decimal("0.00")
        ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        eff_total = Decimal("0.00") if is_cancelled else orig_total
        faturalanan = invoiced_by_order.get(oid, Decimal("0.00"))

        net_tahsilat = Decimal("0.00")
        for h in hrks_by_order.get(oid, []):
            if (h.para_birimi or "TRY").upper() != pb:
                continue
            at = h.resolved_alt_tipi
            if at in ("AVANS_TAHSILATI", "TAHSILAT", "ALINAN_CEK", "MAHSUP", "AVANS_KAYDIRMA_GIRIS"):
                net_tahsilat += Decimal(h.alacak or Decimal("0.00"))
            elif at in ("AVANS_KAYDIRMA_CIKIS", "IADE_ALIS"):
                net_tahsilat -= Decimal(h.borc or Decimal("0.00"))
            elif at == "IADE_SATIS":
                net_tahsilat += Decimal(h.alacak or Decimal("0.00"))
        net_tahsilat = net_tahsilat.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        kalan = (eff_total - net_tahsilat).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

        order_summaries.append(
            {
                "id": oid,
                "siparis_no": o["siparis_no"],
                "belge_tipi": o["belge_tipi"],
                "durum": o["durum"],
                "is_cancelled": is_cancelled,
                "siparis_tarihi": o["siparis_tarihi"],
                "para_birimi": pb,
                "orijinal_tutar": orig_total,
                "siparis_tutari": eff_total,
                "alinan_avans_tahsilat": net_tahsilat,
                "faturalanan_tutar": faturalanan,
                "kalan_bakiye": kalan,
                "hareket_sayisi": len(hrks_by_order.get(oid, [])),
            }
        )

    selected_order = next((s for s in order_summaries if siparis_id and s["id"] == siparis_id), None)
    scoped_summaries = [selected_order] if selected_order is not None else order_summaries
    scoped_order_ids = {s["id"] for s in scoped_summaries}

    # Döviz bazlı özet KPI toplamları
    kpi_by_pb: dict[str, dict[str, Decimal]] = {}
    for s in scoped_summaries:
        pb = s["para_birimi"]
        bucket = kpi_by_pb.setdefault(
            pb,
            {
                "siparis_tutari": Decimal("0.00"),
                "alinan_avans_tahsilat": Decimal("0.00"),
                "faturalanan_tutar": Decimal("0.00"),
                "kalan_bakiye": Decimal("0.00"),
            },
        )
        bucket["siparis_tutari"] = (bucket["siparis_tutari"] + s["siparis_tutari"]).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        bucket["alinan_avans_tahsilat"] = (
            bucket["alinan_avans_tahsilat"] + s["alinan_avans_tahsilat"]
        ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        bucket["faturalanan_tutar"] = (
            bucket["faturalanan_tutar"] + s["faturalanan_tutar"]
        ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        bucket["kalan_bakiye"] = (bucket["kalan_bakiye"] + s["kalan_bakiye"]).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )

    kpi_cards = [{"para_birimi": pb, **vals} for pb, vals in sorted(kpi_by_pb.items())]

    # Kronolojik hareket tablosu ve yürüyen bakiye (seçili sipariş veya tüm siparişler)
    running_by_pb: dict[str, Decimal] = {}
    entries: list[dict[str, Any]] = []
    for oid, h in order_linked_hrks:
        if oid not in scoped_order_ids:
            continue
        pb = (h.para_birimi or "TRY").upper()
        borc_v = Decimal(h.borc or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        alacak_v = Decimal(h.alacak or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        prev = running_by_pb.get(pb, Decimal("0.00"))
        cur = (prev + borc_v - alacak_v).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        running_by_pb[pb] = cur
        alt = h.resolved_alt_tipi
        entries.append(
            {
                "hareket": h,
                "siparis_id": oid,
                "siparis_no": order_by_id[oid]["siparis_no"],
                "siparis_durum": order_by_id[oid]["durum"],
                "tip_etiketi": CARI_HAREKET_TIPI_ETIKETLERI.get(alt, alt),
                "alt_tipi": alt,
                "borc": borc_v,
                "alacak": alacak_v,
                "para_birimi": pb,
                "yuruyen_bakiye": cur,
                "yuruyen_mutlak": abs(cur),
                "yuruyen_yon": "BORÇLU" if cur > 0 else ("ALACAKLI" if cur < 0 else "DENGELİ"),
            }
        )

    return {
        "orders": order_summaries,
        "selected_order": selected_order,
        "kpi_cards": kpi_cards,
        "entries": entries,
    }


# ============================================================================
# KUR FARKI HESAPLAMA & TEK TIKLA FATURALANDIRMA MOTORU
# ============================================================================

KUR_FARKI_YONTEMLERI: tuple[tuple[str, str], ...] = (
    ("KAPANAN", "Kapanan / Eşleşen Tahsilat & Ödemeler (Fatura Kuru vs. Ödeme Kuru)"),
    ("ACIK_BAKIYE", "Dönem Sonu Açık Bakiye Değerlemesi (TCMB / Değerleme Kuru)"),
)
KUR_FARKI_COLLECTION_TYPES: frozenset[str] = frozenset({"TAHSILAT", "AVANS_TAHSILATI", "ALINAN_CEK"})
KUR_FARKI_PAYMENT_TYPES: frozenset[str] = frozenset({"ODEME", "AVANS_ODEMESI", "VERILEN_CEK"})


def _is_domestic_cari(cari: Cariler) -> bool:
    ulke = tr_upper((cari.ulke or "TÜRKİYE").strip())
    return ulke in ("", "TÜRKİYE", "TURKIYE", "TURKEY", "TR")


def _compute_kur_farki_tax(
    abs_amount_try: Decimal,
    *,
    kdv_orani: Decimal,
    kdv_modu: str = "HARIC",
) -> tuple[Decimal, Decimal, Decimal]:
    """Kur farkı tutarının KDV hariç matrah, KDV tutarı ve genel toplamını kesin Decimal olarak hesaplar."""
    amt = abs_amount_try.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    oran = max(Decimal("0.00"), kdv_orani.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP))
    if amt <= Decimal("0.00") or oran == Decimal("0.00"):
        return amt, Decimal("0.00"), amt

    if (kdv_modu or "HARIC").upper() == "DAHIL":
        divisor = Decimal("1.00") + (oran / Decimal("100.00"))
        matrah = (amt / divisor).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        kdv = (amt - matrah).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        return matrah, kdv, amt

    kdv = (amt * oran / Decimal("100.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    genel = (amt + kdv).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    return amt, kdv, genel


def list_active_kdv_rates_for_kur_farki(session: Session) -> list[KdvOranlari]:
    return list(
        session.scalars(
            select(KdvOranlari)
            .where(KdvOranlari.aktif.is_(True))
            .order_by(KdvOranlari.sira_no.asc(), KdvOranlari.oran.desc())
        ).all()
    )


def calculate_kur_farki(
    session: Session,
    *,
    firma_id: int | None,
    cari: Cariler,
    para_birimi: str = "USD",
    yontem: str = "KAPANAN",
    degerleme_tarihi: date | None = None,
    manuel_kur: Decimal | None = None,
    kdv_orani: Decimal | None = None,
    kdv_modu: str = "HARIC",
) -> dict[str, Any]:
    """Seçili cari ve döviz için kur farkı satırlarını ve net fatura yönünü kesin Decimal ile hesaplar."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    pb = code_upper(para_birimi or "USD")
    if pb not in ("USD", "EUR"):
        pb = "USD"
    method = code_upper(yontem or "KAPANAN")
    if method not in ("KAPANAN", "ACIK_BAKIYE"):
        method = "KAPANAN"

    val_date = degerleme_tarihi or date.today()
    tcmb_rate, tcmb_date = get_tcmb_rate_for_date(session, val_date, pb)
    eff_val_rate = (
        manuel_kur.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
        if manuel_kur is not None and manuel_kur > Decimal("0.0000")
        else tcmb_rate.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
    )

    is_domestic = _is_domestic_cari(cari)
    default_kdv = Decimal("20.00") if is_domestic else Decimal("0.00")
    eff_kdv_orani = (
        kdv_orani.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        if kdv_orani is not None
        else default_kdv
    )
    if not is_domestic:
        eff_kdv_orani = Decimal("0.00")
    eff_kdv_modu = "DAHIL" if code_upper(kdv_modu) == "DAHIL" else "HARIC"

    # 1) Onaylı satış faturalarını çek
    all_sales_invs = list_sales_invoices_for_kur_farki(
        session,
        firma_id=resolved_firma,
        cari_id=cari.id,
        para_birimi=pb,
    )
    sales_inv_by_id = {int(inv["id"]): inv for inv in all_sales_invs}
    exempt_invoice_count = sum(1 for inv in all_sales_invs if not inv.get("kur_farkina_tabi", True))

    # 2) Aktif cari hareketlerini çek (aynı döviz)
    ch_conds = [
        CariHareketleri.cari_id == cari.id,
        CariHareketleri.aktif.is_(True),
        CariHareketleri.para_birimi == pb,
    ]
    if resolved_firma is not None:
        ch_conds.append(CariHareketleri.firma_id == resolved_firma)

    all_ch = list(
        session.scalars(
            select(CariHareketleri)
            .where(*ch_conds)
            .order_by(CariHareketleri.tarih.asc(), CariHareketleri.id.asc())
        ).all()
    )
    exempt_hareket_count = sum(
        1
        for h in all_ch
        if not h.kur_farkina_tabi
        and h.resolved_alt_tipi not in ("KUR_FARKI_BORC", "KUR_FARKI_ALACAK")
    )

    rows: list[dict[str, Any]] = []

    if method == "KAPANAN":
        # A) Satış Faturaları ↔ Tahsilatlar / Alınan Çekler
        inv_remaining: dict[int, Decimal] = {}
        for inv in all_sales_invs:
            if not inv.get("kur_farkina_tabi", True):
                continue
            inv_remaining[int(inv["id"])] = Decimal(inv["genel_toplam"] or Decimal("0.00")).quantize(
                MONEY_QUANT, rounding=ROUND_HALF_UP
            )

        eligible_collections = [
            h
            for h in all_ch
            if h.resolved_alt_tipi in KUR_FARKI_COLLECTION_TYPES
            and Decimal(h.alacak or Decimal("0.00")) > Decimal("0.00")
            and h.kur_farkina_tabi
            and not h.kur_farki_islendi
        ]

        # Önce zaten kur farkı işlenmiş tahsilatların kapattığı fatura tutarlarını düş (FIFO tutarlılığı için)
        already_processed_collections = [
            h
            for h in all_ch
            if h.resolved_alt_tipi in KUR_FARKI_COLLECTION_TYPES
            and Decimal(h.alacak or Decimal("0.00")) > Decimal("0.00")
            and h.kur_farki_islendi
        ]
        for ph in already_processed_collections:
            amt = Decimal(ph.alacak or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
            if ph.bagli_fatura_id and int(ph.bagli_fatura_id) in inv_remaining:
                inv_remaining[int(ph.bagli_fatura_id)] = max(
                    Decimal("0.00"), inv_remaining[int(ph.bagli_fatura_id)] - amt
                )
            else:
                rem = amt
                for inv in all_sales_invs:
                    iid = int(inv["id"])
                    if iid not in inv_remaining or inv_remaining[iid] <= Decimal("0.00"):
                        continue
                    take = min(rem, inv_remaining[iid])
                    inv_remaining[iid] -= take
                    rem -= take
                    if rem <= Decimal("0.00"):
                        break

        # Şimdi kur farkı işlenmemiş uygun tahsilatları eşleştir
        for h in eligible_collections:
            pay_amt = Decimal(h.alacak or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
            pay_rate = h.resolved_kur

            if h.bagli_fatura_id and int(h.bagli_fatura_id) in sales_inv_by_id:
                inv = sales_inv_by_id[int(h.bagli_fatura_id)]
                # Bağlı fatura kur farkından muaf ise tamamen atla
                if not inv.get("kur_farkina_tabi", True):
                    continue
                iid = int(inv["id"])
                raw_inv_kur = inv.get("kur")
                inv_rate = Decimal(raw_inv_kur) if raw_inv_kur is not None else Decimal("0.0000")
                if pb != "TRY" and inv_rate <= Decimal("0.0000"):
                    raise ValueError(
                        f"Fatura {inv.get('fatura_no')} ({pb}) için geçerli döviz kuru bulunamadı."
                    )
                if pb == "TRY" and inv_rate <= Decimal("0.0000"):
                    inv_rate = Decimal("1.0000")
                inv_rate = inv_rate.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
                matched_amt = min(pay_amt, inv_remaining.get(iid, pay_amt))
                if matched_amt <= Decimal("0.00"):
                    matched_amt = pay_amt
                inv_remaining[iid] = max(Decimal("0.00"), inv_remaining.get(iid, Decimal("0.00")) - matched_amt)
                fark_try = ((pay_rate - inv_rate) * matched_amt).quantize(
                    MONEY_QUANT, rounding=ROUND_HALF_UP
                )
                if fark_try != Decimal("0.00"):
                    rows.append(
                        {
                            "row_key": f"KPN-F{iid}-H{h.id}",
                            "tur": "SATIS_TAHSILAT",
                            "tur_etiketi": "Satış Faturası ↔ Tahsilat",
                            "belge_no": inv["fatura_no"],
                            "belge_tarihi": inv["fatura_tarihi"],
                            "karsi_belge_no": h.belge_no or f"CH-{h.id}",
                            "islem_tarihi": h.tarih,
                            "eslesen_tutar": matched_amt,
                            "para_birimi": pb,
                            "fatura_kuru": inv_rate,
                            "odeme_kuru": pay_rate,
                            "kur_farki_birim": (pay_rate - inv_rate).quantize(RATE_QUANT, rounding=ROUND_HALF_UP),
                            "fark_try": fark_try,
                            "source_fatura_ids": [iid] if inv_remaining[iid] == Decimal("0.00") else [],
                            "source_hareket_ids": [h.id],
                        }
                    )
            else:
                # Fatura bağlantısı olmayan tahsilatları kronolojik FIFO ile kur farkına tabi faturalarla eşle
                rem = pay_amt
                for inv in all_sales_invs:
                    iid = int(inv["id"])
                    if iid not in inv_remaining or inv_remaining[iid] <= Decimal("0.00"):
                        continue
                    matched_amt = min(rem, inv_remaining[iid]).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
                    inv_remaining[iid] = (inv_remaining[iid] - matched_amt).quantize(
                        MONEY_QUANT, rounding=ROUND_HALF_UP
                    )
                    rem = (rem - matched_amt).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
                    raw_inv_kur = inv.get("kur")
                    inv_rate = Decimal(raw_inv_kur) if raw_inv_kur is not None else Decimal("0.0000")
                    if pb != "TRY" and inv_rate <= Decimal("0.0000"):
                        raise ValueError(
                            f"Fatura {inv.get('fatura_no')} ({pb}) için geçerli döviz kuru bulunamadı."
                        )
                    if pb == "TRY" and inv_rate <= Decimal("0.0000"):
                        inv_rate = Decimal("1.0000")
                    inv_rate = inv_rate.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
                    fark_try = ((pay_rate - inv_rate) * matched_amt).quantize(
                        MONEY_QUANT, rounding=ROUND_HALF_UP
                    )
                    if fark_try != Decimal("0.00"):
                        rows.append(
                            {
                                "row_key": f"KPN-F{iid}-H{h.id}",
                                "tur": "SATIS_TAHSILAT",
                                "tur_etiketi": "Satış Faturası ↔ Tahsilat (FIFO)",
                                "belge_no": inv["fatura_no"],
                                "belge_tarihi": inv["fatura_tarihi"],
                                "karsi_belge_no": h.belge_no or f"CH-{h.id}",
                                "islem_tarihi": h.tarih,
                                "eslesen_tutar": matched_amt,
                                "para_birimi": pb,
                                "fatura_kuru": inv_rate,
                                "odeme_kuru": pay_rate,
                                "kur_farki_birim": (pay_rate - inv_rate).quantize(
                                    RATE_QUANT, rounding=ROUND_HALF_UP
                                ),
                                "fark_try": fark_try,
                                "source_fatura_ids": [iid] if inv_remaining[iid] == Decimal("0.00") else [],
                                "source_hareket_ids": [h.id],
                            }
                        )
                    if rem <= Decimal("0.00"):
                        break

        # B) Alış / Masraf / Fason Faturaları ↔ Ödemeler / Verilen Çekler
        alis_bills = [
            h
            for h in all_ch
            if h.resolved_alt_tipi in PURCHASE_DEBT_TYPES
            and Decimal(h.alacak or Decimal("0.00")) > Decimal("0.00")
            and h.kur_farkina_tabi
        ]
        alis_by_id = {h.id: h for h in alis_bills}
        alis_remaining: dict[int, Decimal] = {
            h.id: Decimal(h.alacak or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
            for h in alis_bills
        }

        eligible_payments = [
            h
            for h in all_ch
            if h.resolved_alt_tipi in KUR_FARKI_PAYMENT_TYPES
            and Decimal(h.borc or Decimal("0.00")) > Decimal("0.00")
            and h.kur_farkina_tabi
            and not h.kur_farki_islendi
        ]
        for p in eligible_payments:
            pay_amt = Decimal(p.borc or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
            pay_rate = p.resolved_kur
            linked_alis_id = (
                int(p.kaynak_id)
                if p.kaynak_modul == "cari_alis_kapama" and p.kaynak_id and int(p.kaynak_id) in alis_by_id
                else None
            )
            if linked_alis_id is not None:
                ab = alis_by_id[linked_alis_id]
                ab_rate = ab.resolved_kur
                matched_amt = min(pay_amt, alis_remaining.get(linked_alis_id, pay_amt))
                alis_remaining[linked_alis_id] = max(
                    Decimal("0.00"), alis_remaining.get(linked_alis_id, Decimal("0.00")) - matched_amt
                )
                # Alışta kur artarsa aleyhte (tedarikçi bize keser -> negatif), kur düşerse lehte (biz keseriz -> pozitif)
                fark_try = ((ab_rate - pay_rate) * matched_amt).quantize(
                    MONEY_QUANT, rounding=ROUND_HALF_UP
                )
                if fark_try != Decimal("0.00"):
                    rows.append(
                        {
                            "row_key": f"KPN-A{ab.id}-H{p.id}",
                            "tur": "ALIS_ODEME",
                            "tur_etiketi": "Alış/Masraf ↔ Ödeme",
                            "belge_no": ab.belge_no or f"CH-{ab.id}",
                            "belge_tarihi": ab.tarih,
                            "karsi_belge_no": p.belge_no or f"CH-{p.id}",
                            "islem_tarihi": p.tarih,
                            "eslesen_tutar": matched_amt,
                            "para_birimi": pb,
                            "fatura_kuru": ab_rate,
                            "odeme_kuru": pay_rate,
                            "kur_farki_birim": (ab_rate - pay_rate).quantize(
                                RATE_QUANT, rounding=ROUND_HALF_UP
                            ),
                            "fark_try": fark_try,
                            "source_fatura_ids": [],
                            "source_hareket_ids": [p.id],
                        }
                    )
            else:
                rem = pay_amt
                for ab in alis_bills:
                    if alis_remaining[ab.id] <= Decimal("0.00"):
                        continue
                    matched_amt = min(rem, alis_remaining[ab.id]).quantize(
                        MONEY_QUANT, rounding=ROUND_HALF_UP
                    )
                    alis_remaining[ab.id] = (alis_remaining[ab.id] - matched_amt).quantize(
                        MONEY_QUANT, rounding=ROUND_HALF_UP
                    )
                    rem = (rem - matched_amt).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
                    ab_rate = ab.resolved_kur
                    fark_try = ((ab_rate - pay_rate) * matched_amt).quantize(
                        MONEY_QUANT, rounding=ROUND_HALF_UP
                    )
                    if fark_try != Decimal("0.00"):
                        rows.append(
                            {
                                "row_key": f"KPN-A{ab.id}-H{p.id}",
                                "tur": "ALIS_ODEME",
                                "tur_etiketi": "Alış/Masraf ↔ Ödeme (FIFO)",
                                "belge_no": ab.belge_no or f"CH-{ab.id}",
                                "belge_tarihi": ab.tarih,
                                "karsi_belge_no": p.belge_no or f"CH-{p.id}",
                                "islem_tarihi": p.tarih,
                                "eslesen_tutar": matched_amt,
                                "para_birimi": pb,
                                "fatura_kuru": ab_rate,
                                "odeme_kuru": pay_rate,
                                "kur_farki_birim": (ab_rate - pay_rate).quantize(
                                    RATE_QUANT, rounding=ROUND_HALF_UP
                                ),
                                "fark_try": fark_try,
                                "source_fatura_ids": [],
                                "source_hareket_ids": [p.id],
                            }
                        )
                    if rem <= Decimal("0.00"):
                        break

    else:
        # YÖNTEM 2: DÖNEM SONU AÇIK BAKİYE DEĞERLEMESİ
        inv_ids = [int(inv["id"]) for inv in all_sales_invs]
        paid_map = get_invoices_paid_map(session, inv_ids)
        for inv in all_sales_invs:
            if not inv.get("kur_farkina_tabi", True) or inv.get("kur_farki_islendi", False):
                continue
            iid = int(inv["id"])
            toplam = Decimal(inv["genel_toplam"] or Decimal("0.00")).quantize(
                MONEY_QUANT, rounding=ROUND_HALF_UP
            )
            odenen = paid_map.get(iid, Decimal("0.00"))
            kalan = max(Decimal("0.00"), (toplam - odenen).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP))
            if kalan <= Decimal("0.00"):
                continue
            raw_inv_kur = inv.get("kur")
            inv_rate = Decimal(raw_inv_kur) if raw_inv_kur is not None else Decimal("0.0000")
            if pb != "TRY" and inv_rate <= Decimal("0.0000"):
                raise ValueError(
                    f"Fatura {inv.get('fatura_no')} ({pb}) için geçerli döviz kuru bulunamadı."
                )
            if pb == "TRY" and inv_rate <= Decimal("0.0000"):
                inv_rate = Decimal("1.0000")
            inv_rate = inv_rate.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
            fark_try = ((eff_val_rate - inv_rate) * kalan).quantize(
                MONEY_QUANT, rounding=ROUND_HALF_UP
            )
            if fark_try != Decimal("0.00"):
                rows.append(
                    {
                        "row_key": f"ACIK-F{iid}",
                        "tur": "ACIK_SATIS",
                        "tur_etiketi": "Açık Satış Faturası Değerlemesi",
                        "belge_no": inv["fatura_no"],
                        "belge_tarihi": inv["fatura_tarihi"],
                        "karsi_belge_no": f"Değerleme ({val_date.strftime('%d.%m.%Y')})",
                        "islem_tarihi": val_date,
                        "eslesen_tutar": kalan,
                        "para_birimi": pb,
                        "fatura_kuru": inv_rate,
                        "odeme_kuru": eff_val_rate,
                        "kur_farki_birim": (eff_val_rate - inv_rate).quantize(
                            RATE_QUANT, rounding=ROUND_HALF_UP
                        ),
                        "fark_try": fark_try,
                        "source_fatura_ids": [iid],
                        "source_hareket_ids": [],
                    }
                )

        alis_bills = [
            h
            for h in all_ch
            if h.resolved_alt_tipi in PURCHASE_DEBT_TYPES
            and Decimal(h.alacak or Decimal("0.00")) > Decimal("0.00")
            and h.kur_farkina_tabi
            and not h.kur_farki_islendi
        ]
        alis_closed = _get_alis_closed_map(session, [h.id for h in alis_bills])
        for ab in alis_bills:
            toplam = Decimal(ab.alacak or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
            odenen = alis_closed.get(ab.id, Decimal("0.00"))
            kalan = max(Decimal("0.00"), (toplam - odenen).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP))
            if kalan <= Decimal("0.00"):
                continue
            ab_rate = ab.resolved_kur
            fark_try = ((ab_rate - eff_val_rate) * kalan).quantize(
                MONEY_QUANT, rounding=ROUND_HALF_UP
            )
            if fark_try != Decimal("0.00"):
                rows.append(
                    {
                        "row_key": f"ACIK-A{ab.id}",
                        "tur": "ACIK_ALIS",
                        "tur_etiketi": "Açık Alış/Masraf Değerlemesi",
                        "belge_no": ab.belge_no or f"CH-{ab.id}",
                        "belge_tarihi": ab.tarih,
                        "karsi_belge_no": f"Değerleme ({val_date.strftime('%d.%m.%Y')})",
                        "islem_tarihi": val_date,
                        "eslesen_tutar": kalan,
                        "para_birimi": pb,
                        "fatura_kuru": ab_rate,
                        "odeme_kuru": eff_val_rate,
                        "kur_farki_birim": (ab_rate - eff_val_rate).quantize(
                            RATE_QUANT, rounding=ROUND_HALF_UP
                        ),
                        "fark_try": fark_try,
                        "source_fatura_ids": [],
                        "source_hareket_ids": [ab.id],
                    }
                )

    net_fark_try = sum((r["fark_try"] for r in rows), Decimal("0.00")).quantize(
        MONEY_QUANT, rounding=ROUND_HALF_UP
    )
    matrah_try, kdv_try, genel_try = _compute_kur_farki_tax(
        abs(net_fark_try),
        kdv_orani=eff_kdv_orani,
        kdv_modu=eff_kdv_modu,
    )
    if net_fark_try > Decimal("0.00"):
        yon_karari = "BIZ_KESERIZ"
        yon_ozet = "Biz Kur Farkı Faturası Keseceğiz (Cariye BORÇ)"
    elif net_fark_try < Decimal("0.00"):
        yon_karari = "KARSI_KESER"
        yon_ozet = "Karşı Taraf Bize Kur Farkı Faturası Kesecek (Cariye ALACAK)"
    else:
        yon_karari = "YOK"
        yon_ozet = "Hesaplanan net kur farkı bulunmuyor"

    return {
        "cari": cari,
        "para_birimi": pb,
        "yontem": method,
        "degerleme_tarihi": val_date,
        "degerleme_kuru": eff_val_rate,
        "tcmb_kuru": tcmb_rate,
        "tcmb_tarihi": tcmb_date,
        "is_domestic": is_domestic,
        "kdv_orani": eff_kdv_orani,
        "kdv_modu": eff_kdv_modu,
        "rows": rows,
        "net_fark_try": net_fark_try,
        "matrah_try": matrah_try,
        "kdv_try": kdv_try,
        "genel_try": genel_try,
        "yon_karari": yon_karari,
        "yon_ozet": yon_ozet,
        "exempt_invoice_count": exempt_invoice_count,
        "exempt_hareket_count": exempt_hareket_count,
    }


def execute_kur_farki_islem(
    session: Session,
    *,
    firma_id: int | None,
    cari_id: int,
    para_birimi: str,
    yontem: str,
    selected_row_keys: list[str],
    degerleme_tarihi: date | None = None,
    manuel_kur: Decimal | None = None,
    kdv_orani: Decimal | None = None,
    kdv_modu: str = "HARIC",
    fatura_tarihi: date | None = None,
    karsi_fatura_no: str = "",
    approve_immediately: bool = True,
    aciklama: str = "",
    user_id: int | None = None,
) -> tuple[dict[str, Any] | None, list[str]]:
    """Seçilen kur farkı satırlarını tek tıkla faturalandırır/cariye işler ve kaynakları kur_farki_islendi=True yapar."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if resolved_firma is None:
        return None, ["Aktif firma bağlamı bulunamadı."]

    cari = session.get(Cariler, cari_id)
    if cari is None or (cari.firma_id is not None and cari.firma_id != resolved_firma):
        return None, ["Geçerli bir cari hesap bulunamadı."]

    selected_set = {k.strip() for k in (selected_row_keys or []) if k and k.strip()}
    if not selected_set:
        return None, ["Kur farkı işlemek için en az bir satır seçmelisiniz."]

    # Eşzamanlı çift faturalamayı önlemek için calculate_kur_farki öncesinde
    # kaynak fatura ve CariHareketleri satırlarını artan ID sırasıyla FOR UPDATE kilitle.
    pb_upper = (para_birimi or "USD").strip().upper()
    inv_preview = list_sales_invoices_for_kur_farki(
        session,
        firma_id=resolved_firma,
        cari_id=cari.id,
        para_birimi=pb_upper,
    )
    for inv_id in sorted({int(row["id"]) for row in inv_preview if row.get("id")}):
        get_sales_invoice_snapshot(session, inv_id, for_update=True)

    list(
        session.scalars(
            apply_for_update(
                session,
                select(CariHareketleri)
                .where(
                    CariHareketleri.firma_id == resolved_firma,
                    CariHareketleri.cari_id == cari.id,
                    CariHareketleri.para_birimi == pb_upper,
                    CariHareketleri.aktif.is_(True),
                )
                .order_by(CariHareketleri.id.asc()),
            )
        ).all()
    )

    try:
        calc = calculate_kur_farki(
            session,
            firma_id=resolved_firma,
            cari=cari,
            para_birimi=para_birimi,
            yontem=yontem,
            degerleme_tarihi=degerleme_tarihi,
            manuel_kur=manuel_kur,
            kdv_orani=kdv_orani,
            kdv_modu=kdv_modu,
        )
    except KurBulunamadiError as exc:
        session.rollback()
        return None, [str(exc)]
    chosen_rows = [r for r in calc["rows"] if r["row_key"] in selected_set]
    if not chosen_rows:
        session.rollback()
        return None, [
            "Seçilen satırlar artık kur farkı için uygun değil (daha önce işlenmiş veya muaf olabilir)."
        ]

    net_try = sum((r["fark_try"] for r in chosen_rows), Decimal("0.00")).quantize(
        MONEY_QUANT, rounding=ROUND_HALF_UP
    )
    if net_try == Decimal("0.00"):
        session.rollback()
        return None, ["Seçilen satırların net kur farkı toplamı 0,00 TRY; fatura kesilemez."]

    eff_kdv_orani: Decimal = calc["kdv_orani"]
    eff_kdv_modu: str = calc["kdv_modu"]
    matrah_try, kdv_try, genel_try = _compute_kur_farki_tax(
        abs(net_try),
        kdv_orani=eff_kdv_orani,
        kdv_modu=eff_kdv_modu,
    )
    doc_date = fatura_tarihi or date.today()
    try:
        assert_kdv_donemi_acik(session, resolved_firma, doc_date)
    except KdvDonemKilitliError as exc:
        session.rollback()
        return None, [str(exc)]

    note = tr_upper_opt(aciklama) or f"{calc['para_birimi']} KUR FARKI ({len(chosen_rows)} SATIR)"

    src_fatura_ids: set[int] = set()
    src_hareket_ids: set[int] = set()
    for r in chosen_rows:
        src_fatura_ids.update(int(i) for i in r.get("source_fatura_ids", []) if i)
        src_hareket_ids.update(int(i) for i in r.get("source_hareket_ids", []) if i)

    try:
        if net_try > Decimal("0.00"):
            # BİZ KUR FARKI FATURASI KESİYORUZ (SatisFaturalari fatura_tipi='KUR_FARKI' + KUR_FARKI_BORC)
            line_items = [
                {
                    "kod": "KUR-FARKI",
                    "aciklama": (
                        f"{calc['para_birimi']} KUR FARKI: {r['belge_no']} / {r['karsi_belge_no']} "
                        f"({format_rate(r['fatura_kuru'])} -> {format_rate(r['odeme_kuru'])})"
                    ),
                    "tutar": r["fark_try"],
                }
                for r in chosen_rows
            ]
            # KDV dahilse satır toplamı matraha denk gelsin diye tek özet satır kullan
            if eff_kdv_modu == "DAHIL" and eff_kdv_orani > Decimal("0.00"):
                line_items = [
                    {
                        "kod": "KUR-FARKI",
                        "aciklama": f"{calc['para_birimi']} KUR FARKI MATRAHI ({len(chosen_rows)} EŞLEŞME)",
                        "tutar": matrah_try,
                    }
                ]

            fatura_id, fatura_no, ch_id = create_kur_farki_sales_invoice_core(
                session,
                firma_id=resolved_firma,
                cari_id=cari.id,
                fatura_tarihi=doc_date,
                ara_toplam_try=matrah_try,
                kdv_orani=eff_kdv_orani,
                kdv_tutari_try=kdv_try,
                genel_toplam_try=genel_try,
                aciklama=note,
                line_items=line_items,
                approve_immediately=approve_immediately,
                user_id=user_id,
            )
            result_info = {
                "yon": "BIZ_KESERIZ",
                "fatura_id": fatura_id,
                "belge_no": fatura_no,
                "cari_hareket_id": ch_id,
                "matrah_try": matrah_try,
                "kdv_try": kdv_try,
                "genel_try": genel_try,
                "row_count": len(chosen_rows),
            }
        else:
            # KARŞI TARAF BİZE KUR FARKI FATURASI KESİYOR (KUR_FARKI_ALACAK)
            clean_karsi_no = code_upper_opt(karsi_fatura_no)
            if not clean_karsi_no:
                session.rollback()
                return None, ["Karşı tarafın kestiği kur farkı fatura numarasını girmelisiniz."]

            ch = create_cari_hareket(
                session,
                firma_id=resolved_firma,
                cari_id=cari.id,
                tarih=doc_date,
                hareket_tipi="KUR_FARKI_ALACAK",
                islem_alt_tipi="KUR_FARKI_ALACAK",
                yon="ALACAK",
                belge_no=clean_karsi_no[:60],
                aciklama=f"KUR FARKI ALACAK ({clean_karsi_no}) — {note}"[:300],
                para_birimi="TRY",
                borc=Decimal("0.00"),
                alacak=genel_try,
                kur_degeri=Decimal("1.0000"),
                vade_tarihi=doc_date,
                kaynak_modul="cari_kur_farki",
                kaynak_id=None,
                kur_farkina_tabi=False,
                kur_farki_islendi=True,
                olusturan_id=user_id,
            )
            result_info = {
                "yon": "KARSI_KESER",
                "fatura_id": None,
                "belge_no": clean_karsi_no,
                "cari_hareket_id": ch.id,
                "matrah_try": matrah_try,
                "kdv_try": kdv_try,
                "genel_try": genel_try,
                "row_count": len(chosen_rows),
            }

        # Mükerrer kur farkı hesaplanmaması için kaynak fatura ve hareketleri işaretle
        if src_fatura_ids:
            mark_sales_invoices_kur_farki_islendi(session, src_fatura_ids)
        if src_hareket_ids:
            for hid in src_hareket_ids:
                h_obj = session.get(CariHareketleri, hid)
                if h_obj is not None:
                    h_obj.kur_farki_islendi = True
            session.flush()

        log_audit(
            session,
            modul="CARI",
            islem_turu="OLUSTURMA",
            belge_kodu=result_info["belge_no"],
            gerekce=f"{cari.unvan} • Kur Farkı ({result_info['yon']}) — {genel_try} TRY",
            sonraki={
                "cari_id": cari.id,
                "para_birimi": calc["para_birimi"],
                "yontem": calc["yontem"],
                "yon": result_info["yon"],
                "matrah_try": matrah_try,
                "kdv_try": kdv_try,
                "genel_try": genel_try,
                "source_fatura_ids": sorted(src_fatura_ids),
                "source_hareket_ids": sorted(src_hareket_ids),
            },
            firma_id=resolved_firma,
        )
        session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return None, [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return None, [err or "Kur farkı işlemi veritabanına kaydedilemedi."]
    return result_info, []
