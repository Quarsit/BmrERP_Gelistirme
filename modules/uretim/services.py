"""Faz 3 — Üretim & Fason Takibi iş kuralları: Kesim Emri, Tekil Plaka Üretimi, Fire ve Maliyet Dağıtımı."""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session, joinedload

from core.accounting import calculate_tax_breakdown, create_cari_hareket
from core.audit import log_audit
from core.auth import get_active_firma_id
from core.database import lock_for_update, safe_commit
from core.excel_import import parse_mapped_excel_rows
from core.inventory import (
    create_slabs_from_cutting_order,
    get_block_snapshot,
    get_lot_landed_cost_usd,
    get_order_snapshot,
    is_lot_linked_to_order,
    list_child_slabs_for_block,
    update_lot_status_and_record_movement,
)
from core.models import (
    MONEY_QUANT,
    PARA_BIRIMLERI,
    RATE_QUANT,
    Cariler,
    Depolar,
    Firmalar,
    KdvOranlari,
    YuzeyIslemleri,
)
from core.tcmb import KurBulunamadiError, convert_amount_to_usd, get_usd_conversion_rate
from core.utils import (
    code_upper,
    code_upper_opt,
    format_tr_number,
    is_checked,
    parse_decimal,
    tr_upper,
    tr_upper_opt,
)
from modules.uretim.models import (
    URETIM_DURUMLARI,
    URETIM_TIPI_KODLARI,
    UretimEmirleri,
)

QTY_QUANT = Decimal("0.001")
PCT_QUANT = Decimal("0.01")


def _parse_optional_fk(raw: Any) -> int | None:
    text = (str(raw) if raw is not None else "").strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def parse_start_slab_number(raw: Any, *, default: int = 1) -> tuple[int, list[str]]:
    """Plaka başlangıç numarasını (0 veya pozitif tam sayı) doğrular."""
    text = (str(raw) if raw is not None else "").strip()
    if text == "":
        return max(0, int(default)), []
    if text.startswith("-"):
        return max(0, int(default)), ["Plaka başlangıç numarası negatif olamaz (0 veya daha büyük tam sayı giriniz)."]
    if not text.isdigit():
        return max(0, int(default)), ["Plaka başlangıç numarası geçerli bir tam sayı olmalıdır."]
    return int(text), []


def parse_excluded_slab_numbers(raw: Any) -> tuple[set[int], str | None, list[str]]:
    """Virgülle/boşlukla ayrılmış hariç tutulacak (kırık/fire) plaka numaralarını ayrıştırır."""
    text = (str(raw) if raw is not None else "").strip()
    if not text:
        return set(), None, []

    tokens = [tok.strip() for tok in text.replace(";", ",").replace(" ", ",").split(",") if tok.strip()]
    excluded: set[int] = set()
    errors: list[str] = []
    for tok in tokens:
        if tok.startswith("-"):
            errors.append(f"Hariç tutulacak plaka numaraları negatif olamaz: '{tok}'.")
            continue
        if not tok.isdigit():
            errors.append(f"Geçersiz hariç tutulacak plaka numarası: '{tok}' (yalnızca tam sayı giriniz).")
            continue
        excluded.add(int(tok))

    if errors:
        return set(), None, errors
    normalized = ", ".join(str(n) for n in sorted(excluded)) if excluded else None
    return excluded, normalized, []


def list_fason_cariler(session: Session, firma_id: int | None = None) -> list[Cariler]:
    """Fason imalat/cila atölyesi olarak seçilebilecek aktif firma carilerini (tedarikçi/üretici/fason üstte) döndürür."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = select(Cariler).where(Cariler.aktif.is_(True)).order_by(Cariler.unvan.asc())
    if resolved_firma is not None:
        stmt = stmt.where(Cariler.firma_id == resolved_firma)
    cariler = list(session.scalars(stmt).all())

    def _is_priority(c: Cariler) -> bool:
        if c.has_role("TEDARİKÇİ") or c.has_role("ÜRETİCİ"):
            return True
        up = tr_upper(c.unvan or "")
        return any(kw in up for kw in ("FASON", "FABRİK", "MERMER", "KESİM", "ATÖLYE"))

    return [c for c in cariler if _is_priority(c)] + [c for c in cariler if not _is_priority(c)]


def list_active_depolar(session: Session, firma_id: int | None = None) -> list[Depolar]:
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = select(Depolar).where(Depolar.aktif.is_(True)).order_by(Depolar.depo_kodu.asc())
    if resolved_firma is not None:
        stmt = stmt.where(Depolar.firma_id == resolved_firma)
    return list(session.scalars(stmt).all())


def list_active_yuzeyler(session: Session) -> list[YuzeyIslemleri]:
    return list(
        session.scalars(
            select(YuzeyIslemleri).where(YuzeyIslemleri.aktif.is_(True)).order_by(YuzeyIslemleri.ad.asc())
        ).all()
    )


def list_active_kdv_oranlari(session: Session) -> list[KdvOranlari]:
    return list(
        session.scalars(
            select(KdvOranlari)
            .where(KdvOranlari.aktif.is_(True))
            .order_by(KdvOranlari.oran.asc(), KdvOranlari.sira_no.asc())
        ).all()
    )


def generate_next_emri_no(
    session: Session,
    *,
    firma_id: int,
    baslangic_tarihi: date | None = None,
) -> str:
    """Şirket kısaltmalı tarih formatında benzersiz kesim emri numarası üretir ({KISA}-KSM-{YY}{MM}{DD}{NN})."""
    firma = session.get(Firmalar, firma_id)
    kisa = firma.resolved_kisa_kod if firma is not None else "FRM"
    target_date = baslangic_tarihi or date.today()
    stem = f"{kisa}-KSM-{target_date.strftime('%y%m%d')}"

    existing = session.scalars(
        select(UretimEmirleri.emri_no).where(
            UretimEmirleri.firma_id == firma_id,
            UretimEmirleri.emri_no.ilike(f"{stem}%"),
        )
    ).all()
    max_seq = 0
    for code in existing:
        cleaned = (code or "").strip().upper()
        if cleaned.startswith(stem):
            tail = cleaned[len(stem) :]
            if tail.isdigit():
                max_seq = max(max_seq, int(tail))
    return f"{stem}{max_seq + 1:02d}"


def list_uretim_emirleri(
    session: Session,
    *,
    q: str = "",
    durum: str = "",
    uretim_tipi: str = "",
    baslangic: str = "",
    bitis: str = "",
    firma_id: int | None = None,
) -> list[dict[str, Any]]:
    """Aktif firmanın kesim & fason emirlerini blok, sipariş, depo ve cari bilgileriyle listeler."""
    stmt = select(UretimEmirleri).options(
        joinedload(UretimEmirleri.fason_cari),
        joinedload(UretimEmirleri.hedef_depo),
        joinedload(UretimEmirleri.olusturan),
    )
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if resolved_firma is not None:
        stmt = stmt.where(UretimEmirleri.firma_id == resolved_firma)

    if durum and durum in URETIM_DURUMLARI:
        stmt = stmt.where(UretimEmirleri.durum == durum)
    if uretim_tipi:
        tip_code = code_upper(uretim_tipi)
        if tip_code in URETIM_TIPI_KODLARI:
            stmt = stmt.where(UretimEmirleri.uretim_tipi == tip_code)
    if baslangic:
        try:
            stmt = stmt.where(UretimEmirleri.baslangic_tarihi >= date.fromisoformat(baslangic))
        except ValueError:
            pass
    if bitis:
        try:
            stmt = stmt.where(UretimEmirleri.baslangic_tarihi <= date.fromisoformat(bitis))
        except ValueError:
            pass

    stmt = stmt.order_by(desc(UretimEmirleri.baslangic_tarihi), desc(UretimEmirleri.id))
    orders = list(session.scalars(stmt).all())

    q_clean = tr_upper(q.strip()) if q else ""
    results: list[dict[str, Any]] = []
    for emir in orders:
        block = get_block_snapshot(session, emir.kaynak_blok_id)
        sip = get_order_snapshot(session, emir.siparis_id) if emir.siparis_id else None
        if q_clean:
            hay_parts = [
                emir.emri_no or "",
                emir.hedef_yuzey or "",
                emir.fason_fatura_no or "",
                emir.aciklama or "",
                emir.fason_cari.unvan if emir.fason_cari else "",
                emir.hedef_depo.depo_adi if emir.hedef_depo else "",
                block["display_code"] if block else "",
                str(block.get("cinsi") or "") if block else "",
                sip["siparis_no"] if sip else "",
            ]
            if q_clean not in tr_upper(" ".join(hay_parts)):
                continue
        results.append({"emir": emir, "block": block, "order": sip})
    return results


def get_uretim_kpi_summary(
    session: Session,
    *,
    firma_id: int | None = None,
) -> dict[str, Any]:
    """Launchpad ve Üretim Listesi KPI özetini hesaplar."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    base_cond = []
    if resolved_firma is not None:
        base_cond.append(UretimEmirleri.firma_id == resolved_firma)

    kesimde_count = int(
        session.scalar(
            select(func.count(UretimEmirleri.id)).where(
                *base_cond, UretimEmirleri.durum == "KESİMDE"
            )
        )
        or 0
    )
    tamamlandi_count = int(
        session.scalar(
            select(func.count(UretimEmirleri.id)).where(
                *base_cond, UretimEmirleri.durum == "TAMAMLANDI"
            )
        )
        or 0
    )
    toplam_m2 = (
        session.scalar(
            select(func.coalesce(func.sum(UretimEmirleri.toplam_uretilen_m2), Decimal("0.000"))).where(
                *base_cond, UretimEmirleri.durum == "TAMAMLANDI"
            )
        )
        or Decimal("0.000")
    ).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
    toplam_plaka = int(
        session.scalar(
            select(func.coalesce(func.sum(UretimEmirleri.toplam_uretilen_adet), 0)).where(
                *base_cond, UretimEmirleri.durum == "TAMAMLANDI"
            )
        )
        or 0
    )
    fires = [
        Decimal(f)
        for f in session.scalars(
            select(UretimEmirleri.fire_orani_yuzde).where(
                *base_cond,
                UretimEmirleri.durum == "TAMAMLANDI",
                UretimEmirleri.fire_orani_yuzde.is_not(None),
            )
        ).all()
    ]
    ort_fire = (
        (sum(fires, Decimal("0.00")) / Decimal(len(fires))).quantize(PCT_QUANT, rounding=ROUND_HALF_UP)
        if fires
        else Decimal("0.00")
    )
    return {
        "kesimde_count": kesimde_count,
        "tamamlandi_count": tamamlandi_count,
        "toplam_m2": toplam_m2,
        "toplam_plaka": toplam_plaka,
        "ort_fire_yuzde": ort_fire,
    }


def get_uretim_emri_detail(session: Session, emir_id: int) -> dict[str, Any] | None:
    emir = session.scalar(
        select(UretimEmirleri)
        .options(
            joinedload(UretimEmirleri.fason_cari),
            joinedload(UretimEmirleri.hedef_depo),
            joinedload(UretimEmirleri.olusturan),
            joinedload(UretimEmirleri.cari_hareket),
        )
        .where(UretimEmirleri.id == emir_id)
    )
    if emir is None:
        return None
    block = get_block_snapshot(session, emir.kaynak_blok_id)
    order = get_order_snapshot(session, emir.siparis_id) if emir.siparis_id else None
    slabs = list_child_slabs_for_block(session, emir.kaynak_blok_id)
    return {
        "emir": emir,
        "block": block,
        "order": order,
        "slabs": slabs,
    }


def create_cutting_order(
    session: Session,
    form: dict[str, Any],
    *,
    firma_id: int | None = None,
    user_id: int | None = None,
) -> tuple[UretimEmirleri | None, list[str]]:
    """Yeni blok kesim / fason emri açar; kaynak bloğu 'Kesimde' yapar ve hareket kaydını yazar."""
    errors: list[str] = []
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if resolved_firma is None:
        errors.append("Aktif firma seçimi bulunamadı.")

    kaynak_blok_id = _parse_optional_fk(form.get("kaynak_blok_id"))
    block = (
        get_block_snapshot(session, kaynak_blok_id, for_update=True)
        if kaynak_blok_id is not None
        else None
    )
    siparis_id = _parse_optional_fk(form.get("siparis_id"))

    if block is None:
        errors.append("Kesime verilecek geçerli bir BLOK seçiniz.")
    else:
        if str(block.get("kategori") or "").upper() != "BLOK":
            errors.append("Kesim emri yalnızca BLOK kategorisindeki stok kayıtları için açılabilir.")
        if resolved_firma is not None and block.get("firma_id") not in (None, resolved_firma):
            errors.append("Seçilen blok aktif firmaya ait değil.")
        durum = block.get("durum")
        if durum == "Stokta":
            pass
        elif durum == "Rezerve":
            if siparis_id is None or not is_lot_linked_to_order(session, int(block["id"]), siparis_id):
                errors.append(
                    "Rezerve durumdaki blok yalnızca bağlı olduğu Kesin Sipariş seçilerek kesime verilebilir."
                )
        else:
            errors.append(
                f"Seçilen blok ({block['display_code']}) '{durum}' durumunda olduğu için kesime verilemez."
            )

    if siparis_id is not None:
        sip = get_order_snapshot(session, siparis_id)
        if sip is None:
            errors.append("Seçilen bağlı sipariş bulunamadı.")
        elif resolved_firma is not None and sip.get("firma_id") != resolved_firma:
            errors.append("Seçilen sipariş aktif firmaya ait değil.")

    uretim_tipi = code_upper(form.get("uretim_tipi") or "KENDI_TESIS")
    if uretim_tipi not in URETIM_TIPI_KODLARI:
        errors.append("Geçerli bir üretim tipi seçiniz (KENDI_TESIS veya FASON).")

    fason_cari_id = _parse_optional_fk(form.get("fason_cari_id"))
    fason_cari: Cariler | None = None
    if uretim_tipi == "FASON":
        if fason_cari_id is None:
            errors.append("Fason imalat emrinde fason fabrika / cari seçimi zorunludur.")
        else:
            fason_cari = session.get(Cariler, fason_cari_id)
            if fason_cari is None or not fason_cari.aktif:
                errors.append("Seçilen fason carisi bulunamadı veya pasif durumda.")
            elif resolved_firma is not None and fason_cari.firma_id not in (None, resolved_firma):
                errors.append("Seçilen fason carisi aktif firmaya ait değil.")
    else:
        fason_cari_id = None

    hedef_depo_id = _parse_optional_fk(form.get("hedef_depo_id"))
    hedef_depo = session.get(Depolar, hedef_depo_id) if hedef_depo_id is not None else None
    if hedef_depo is None or not hedef_depo.aktif:
        errors.append("Plakaların gireceği aktif bir hedef depo seçiniz.")
    elif resolved_firma is not None and hedef_depo.firma_id not in (None, resolved_firma):
        errors.append("Seçilen hedef depo aktif firmaya ait değil.")

    hedef_kalinlik_cm = Decimal("2.00")
    try:
        hedef_kalinlik_cm = parse_decimal(
            form.get("hedef_kalinlik_cm"),
            decimals=2,
            allow_negative=False,
        )
        if hedef_kalinlik_cm <= Decimal("0.00"):
            errors.append("Hedef kalınlık sıfırdan büyük olmalıdır.")
    except ValueError as exc:
        errors.append(f"Hedef Kalınlık (cm): {exc}")

    hedef_yuzey = tr_upper((form.get("hedef_yuzey") or "").strip())
    if not hedef_yuzey:
        errors.append("Hedef yüzey işlemi seçilmesi zorunludur.")

    baslangic_tarihi = date.today()
    raw_bas = (form.get("baslangic_tarihi") or "").strip()
    if raw_bas:
        try:
            baslangic_tarihi = date.fromisoformat(raw_bas)
        except ValueError:
            errors.append("Geçersiz başlangıç tarihi formatı.")

    aciklama = tr_upper_opt(form.get("aciklama"))

    baslangic_plaka_no, start_errs = parse_start_slab_number(form.get("baslangic_plaka_no"), default=1)
    errors.extend(start_errs)
    _, haric_plaka_str, excl_errs = parse_excluded_slab_numbers(form.get("haric_plaka_nolari"))
    errors.extend(excl_errs)

    if errors or block is None or resolved_firma is None or hedef_depo is None:
        return None, errors

    emri_no = generate_next_emri_no(
        session,
        firma_id=resolved_firma,
        baslangic_tarihi=baslangic_tarihi,
    )

    try:
        emir = UretimEmirleri(
            firma_id=resolved_firma,
            emri_no=emri_no,
            kaynak_blok_id=int(block["id"]),
            siparis_id=siparis_id,
            uretim_tipi=uretim_tipi,
            fason_cari_id=fason_cari_id,
            hedef_depo_id=hedef_depo.id,
            hedef_kalinlik_cm=hedef_kalinlik_cm,
            hedef_yuzey=hedef_yuzey[:80],
            baslangic_tarihi=baslangic_tarihi,
            durum="KESİMDE",
            baslangic_plaka_no=baslangic_plaka_no,
            haric_plaka_nolari=haric_plaka_str,
            fason_tutar=Decimal("0.00"),
            fason_para_birimi="TRY",
            fason_kdv_orani=Decimal("20.00"),
            fason_kdv_dahil=False,
            kaynak_blok_maliyet_usd=Decimal(block.get("landed_cost_usd") or Decimal("0.00")),
            aciklama=aciklama,
            olusturan_id=user_id,
        )
        session.add(emir)
        session.flush()

        fason_info = f" • Fason: {fason_cari.unvan}" if fason_cari is not None else " • Kendi Tesis"
        update_lot_status_and_record_movement(
            session,
            lot_id=int(block["id"]),
            new_status="Kesimde",
            hareket_tipi="Kesime Verildi",
            tarih=baslangic_tarihi,
            belge_no=emri_no,
            aciklama=f"KESİME VERİLDİ ({emri_no}){fason_info} • Hedef: {hedef_yuzey} {format_tr_number(hedef_kalinlik_cm, 1)} cm",
            hedef_depo_id=hedef_depo.id,
        )
        log_audit(
            session,
            modul="URETIM",
            islem_turu="OLUSTURMA",
            belge_kodu=emri_no,
            gerekce=f"{block['display_code']} kesime verildi ({uretim_tipi})",
            sonraki={
                "emri_no": emri_no,
                "kaynak_blok": block["display_code"],
                "uretim_tipi": uretim_tipi,
                "hedef_yuzey": hedef_yuzey,
                "hedef_kalinlik_cm": hedef_kalinlik_cm,
            },
            firma_id=resolved_firma,
        )
    except (ValueError, TypeError) as exc:
        session.rollback()
        return None, [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return None, [err or "Kesim emri kaydedilemedi."]
    return emir, []


def calculate_cutting_yield_and_fire(
    *,
    blok_hacmi_m3: Decimal,
    plakalar_hacmi_m3: Decimal,
) -> Decimal:
    """Blok hacmi ve üretilen plaka hacminden kesin Decimal fire yüzdesini (sıfıra bölme korumalı) hesaplar."""
    if blok_hacmi_m3 <= Decimal("0.000"):
        return Decimal("0.00")
    raw_pct = ((blok_hacmi_m3 - plakalar_hacmi_m3) / blok_hacmi_m3) * Decimal("100")
    if raw_pct <= Decimal("0.00"):
        return Decimal("0.00")
    return raw_pct.quantize(PCT_QUANT, rounding=ROUND_HALF_UP)


def complete_cutting_order(
    session: Session,
    emir: UretimEmirleri,
    form: dict[str, Any],
    *,
    slab_groups: list[dict[str, Any]],
    user_id: int | None = None,
) -> tuple[UretimEmirleri | None, list[dict[str, Any]], list[str]]:
    """Kesim emrini tamamlar: tekil plakaları üretir, fire ve giydirilmiş maliyeti dağıtır, fason carisine işler."""
    errors: list[str] = []
    locked_emir = lock_for_update(session, UretimEmirleri, emir.id)
    if locked_emir is None:
        return None, [], ["Üretim emri kaydı bulunamadı."]
    emir = locked_emir
    if emir.durum != "KESİMDE":
        return None, [], [f"Yalnızca KESİMDE durumundaki emirler tamamlanabilir (Mevcut: {emir.durum})."]

    block = get_block_snapshot(session, emir.kaynak_blok_id, for_update=True)
    if block is None:
        return None, [], ["Kaynak blok kaydı bulunamadı."]

    tamamlanma_tarihi = date.today()
    raw_tam = (form.get("tamamlanma_tarihi") or "").strip()
    if raw_tam:
        try:
            tamamlanma_tarihi = date.fromisoformat(raw_tam)
        except ValueError:
            errors.append("Geçersiz tamamlanma tarihi formatı.")

    # Çıkan plaka gruplarını doğrula ve tekil plaka listesine aç
    if not slab_groups:
        errors.append("Kesim sonucu çıkan en az bir plaka ölçü satırı girmelisiniz.")

    slab_specs: list[dict[str, Decimal]] = []
    total_m2 = Decimal("0.000")
    plakalar_hacmi_m3 = Decimal("0.000000")

    for idx, grp in enumerate(slab_groups, start=1):
        try:
            boy = parse_decimal(grp.get("boy_cm"), decimals=2, allow_negative=False)
            yuk = parse_decimal(grp.get("yukseklik_cm"), decimals=2, allow_negative=False)
            raw_kal = (str(grp.get("kalinlik_cm") or "")).strip()
            kal = (
                parse_decimal(raw_kal, decimals=2, allow_negative=False)
                if raw_kal
                else Decimal(emir.hedef_kalinlik_cm or Decimal("2.00"))
            )
            raw_adet = (str(grp.get("adet") or "")).strip()
            adet = int(raw_adet) if raw_adet.isdigit() else 0
            if boy <= Decimal("0.00") or yuk <= Decimal("0.00") or kal <= Decimal("0.00"):
                raise ValueError("Boy, yükseklik ve kalınlık sıfırdan büyük olmalıdır.")
            if adet <= 0 or adet > 500:
                raise ValueError("Plaka adedi 1 ile 500 arasında olmalıdır.")

            single_m2 = ((boy * yuk) / Decimal("10000")).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
            for _ in range(adet):
                slab_specs.append({"boy_cm": boy, "yukseklik_cm": yuk, "kalinlik_cm": kal})
                total_m2 = (total_m2 + single_m2).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
                plakalar_hacmi_m3 += single_m2 * (kal / Decimal("100"))
        except (ValueError, TypeError) as exc:
            errors.append(f"Plaka Satırı #{idx}: {exc}")

    # Fason fatura & KDV alanlarını doğrula
    fason_tutar = Decimal("0.00")
    raw_fason_tutar = (str(form.get("fason_tutar") or "")).strip()
    if raw_fason_tutar:
        try:
            fason_tutar = parse_decimal(raw_fason_tutar, decimals=2, allow_negative=False)
        except ValueError as exc:
            errors.append(f"Fason Tutar: {exc}")

    fason_para_birimi = code_upper(form.get("fason_para_birimi") or emir.fason_para_birimi or "TRY")
    if fason_para_birimi not in PARA_BIRIMLERI:
        errors.append("Geçerli bir fason para birimi seçiniz (TRY, USD, EUR).")

    fason_kdv_orani = Decimal("20.00")
    raw_kdv = (str(form.get("fason_kdv_orani") if form.get("fason_kdv_orani") is not None else "")).strip()
    if raw_kdv != "":
        try:
            fason_kdv_orani = parse_decimal(raw_kdv, decimals=2, allow_negative=False)
            if fason_kdv_orani < Decimal("0.00") or fason_kdv_orani > Decimal("100.00"):
                errors.append("Fason KDV oranı %0 ile %100 arasında olmalıdır.")
        except ValueError as exc:
            errors.append(f"Fason KDV Oranı: {exc}")

    fason_kdv_dahil = is_checked(form.get("fason_kdv_dahil"))
    fason_fatura_no = code_upper_opt(form.get("fason_fatura_no"))

    fason_kur_degeri = Decimal("1.0000")
    raw_kur = (str(form.get("fason_kur_degeri") or "")).strip()
    if fason_para_birimi == "USD":
        fason_kur_degeri = Decimal("1.0000")
    elif raw_kur:
        try:
            fason_kur_degeri = parse_decimal(raw_kur, decimals=4, allow_negative=False)
            if fason_kur_degeri <= Decimal("0.0000"):
                errors.append("USD çevrim kuru sıfırdan büyük olmalıdır.")
        except ValueError as exc:
            errors.append(f"USD Çevrim Kuru: {exc}")
    else:
        try:
            fason_kur_degeri, _ = get_usd_conversion_rate(
                session, tamamlanma_tarihi, fason_para_birimi
            )
        except KurBulunamadiError as exc:
            errors.append(str(exc))
            fason_kur_degeri = Decimal("1.0000")

    # Opsiyonel fason cari güncellemesi (tamamlama anında seçilebilirse)
    form_fason_cari = _parse_optional_fk(form.get("fason_cari_id"))
    effective_fason_cari_id = form_fason_cari if form_fason_cari is not None else emir.fason_cari_id
    if effective_fason_cari_id is not None:
        fc = session.get(Cariler, effective_fason_cari_id)
        if fc is None or (fc.firma_id is not None and fc.firma_id != emir.firma_id):
            errors.append("Seçilen fason carisi bulunamadı veya aktif firmaya ait değil.")

    # Plaka başlangıç numarası (0 destekli) ve hariç tutulacak (kırık/fire) plaka numaraları
    default_start = emir.baslangic_plaka_no if emir.baslangic_plaka_no is not None else 1
    baslangic_plaka_no, start_errs = parse_start_slab_number(
        form.get("baslangic_plaka_no"),
        default=default_start,
    )
    errors.extend(start_errs)

    raw_haric = (
        form.get("haric_plaka_nolari")
        if "haric_plaka_nolari" in form
        else emir.haric_plaka_nolari
    )
    haric_plaka_set, haric_plaka_str, excl_errs = parse_excluded_slab_numbers(raw_haric)
    errors.extend(excl_errs)

    if errors or not slab_specs:
        return None, [], errors or ["En az bir geçerli plaka satırı giriniz."]

    # 1) Fire ve verim hesabı
    blok_hacmi_m3 = Decimal(block.get("computed_hacim_m3") or Decimal("0.000"))
    fire_orani_yuzde = calculate_cutting_yield_and_fire(
        blok_hacmi_m3=blok_hacmi_m3,
        plakalar_hacmi_m3=plakalar_hacmi_m3,
    )

    # 2) Giydirilmiş maliyet hesabı (Blok Landed USD + Fason KDV Hariç Net USD)
    blok_landed_usd = get_lot_landed_cost_usd(session, emir.kaynak_blok_id)
    if fason_tutar > Decimal("0.00"):
        fason_net, _, fason_brut = calculate_tax_breakdown(
            fason_tutar,
            fason_kdv_orani,
            kdv_dahil=fason_kdv_dahil,
        )
        fason_net_usd = convert_amount_to_usd(fason_net, fason_para_birimi, fason_kur_degeri)
    else:
        fason_net = Decimal("0.00")
        fason_brut = Decimal("0.00")
        fason_net_usd = Decimal("0.00")

    toplam_uretim_maliyeti_usd = (blok_landed_usd + fason_net_usd).quantize(
        MONEY_QUANT, rounding=ROUND_HALF_UP
    )

    yuzey_obj = session.scalar(
        select(YuzeyIslemleri).where(YuzeyIslemleri.ad == tr_upper(emir.hedef_yuzey))
    )

    try:
        # 3) Tekil plakaları üret (başlangıç no & hariç tutulanları atla) ve giydirilmiş maliyeti m² oranında dağıt
        created_slabs = create_slabs_from_cutting_order(
            session,
            source_block=block,
            firma_id=emir.firma_id,
            hedef_depo_id=emir.hedef_depo_id,
            hedef_yuzey=emir.hedef_yuzey,
            yuzey_islemi_id=yuzey_obj.id if yuzey_obj is not None else None,
            slab_specs=slab_specs,
            total_production_cost_usd=toplam_uretim_maliyeti_usd,
            emri_no=emir.emri_no,
            tamamlanma_tarihi=tamamlanma_tarihi,
            baslangic_plaka_no=baslangic_plaka_no,
            haric_plaka_nolari=haric_plaka_set,
            user_id=user_id,
        )

        # 4) Fason faturası ve fason cari varsa KDV dahil brüt tutarı cariye TEK konsolide hareket olarak işle
        cari_hareket_id: int | None = None
        if fason_brut > Decimal("0.00") and effective_fason_cari_id is not None:
            ftr_part = f" [Ftr: {fason_fatura_no}]" if fason_fatura_no else ""
            if len(created_slabs) > 1:
                first_sc = created_slabs[0]["display_code"]
                last_sc = created_slabs[-1]["display_code"]
                if "-" in first_sc and "-" in last_sc and first_sc.rsplit("-", 1)[0] == last_sc.rsplit("-", 1)[0]:
                    slab_range = f"{first_sc}..{last_sc.rsplit('-', 1)[1]}"
                else:
                    slab_range = f"{first_sc}..{last_sc}"
                prefix_lbl = f"{slab_range} ({len(created_slabs)} Plaka)"
            else:
                prefix_lbl = block["display_code"]
            cari_desc = (
                f"{prefix_lbl} - Fason İmalat/Cila ({emir.emri_no}){ftr_part}"
            )[:300]
            hareket = create_cari_hareket(
                session,
                firma_id=emir.firma_id,
                cari_id=effective_fason_cari_id,
                tarih=tamamlanma_tarihi,
                hareket_tipi="FASON_FATURASI",
                belge_no=fason_fatura_no or emir.emri_no,
                aciklama=cari_desc,
                para_birimi=fason_para_birimi,
                borc=Decimal("0.00"),
                alacak=fason_brut,
                kur_degeri=fason_kur_degeri.quantize(RATE_QUANT, rounding=ROUND_HALF_UP),
                kaynak_modul="uretim",
                kaynak_id=emir.id,
                olusturan_id=user_id,
            )
            cari_hareket_id = hareket.id

        # 5) Kaynak bloğu "Tükendi (Kesildi)" durumuna al ve yaşam döngüsüne işle
        haric_log = f" • Hariç Tutulan: {haric_plaka_str}" if haric_plaka_str else ""
        range_log = (
            f" ({created_slabs[0]['display_code']}..{created_slabs[-1]['display_code']})"
            if created_slabs
            else ""
        )
        update_lot_status_and_record_movement(
            session,
            lot_id=emir.kaynak_blok_id,
            new_status="Tükendi (Kesildi)",
            hareket_tipi="Üretim Tüketimi",
            tarih=tamamlanma_tarihi,
            belge_no=emir.emri_no,
            aciklama=(
                f"KESİM TAMAMLANDI ({emir.emri_no}): {len(created_slabs)} PLAKA{range_log} / "
                f"{format_tr_number(total_m2, 3)} m² ÜRETİLDİ (FİRE: %{format_tr_number(fire_orani_yuzde, 2)}){haric_log}"
            ),
            hedef_depo_id=emir.hedef_depo_id,
        )

        # 6) Üretim emri kaydını güncelle
        emir.durum = "TAMAMLANDI"
        emir.tamamlanma_tarihi = tamamlanma_tarihi
        emir.fire_orani_yuzde = fire_orani_yuzde
        emir.toplam_uretilen_m2 = total_m2
        emir.toplam_uretilen_adet = len(created_slabs)
        emir.baslangic_plaka_no = baslangic_plaka_no
        emir.haric_plaka_nolari = haric_plaka_str
        emir.fason_cari_id = effective_fason_cari_id
        emir.fason_tutar = fason_tutar.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        emir.fason_para_birimi = fason_para_birimi
        emir.fason_kdv_orani = fason_kdv_orani.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        emir.fason_kdv_dahil = fason_kdv_dahil
        emir.fason_fatura_no = fason_fatura_no[:60] if fason_fatura_no else None
        emir.cari_hareket_id = cari_hareket_id
        emir.kaynak_blok_maliyet_usd = blok_landed_usd
        emir.fason_net_usd = fason_net_usd
        emir.toplam_maliyet_usd = toplam_uretim_maliyeti_usd

        ek_not = tr_upper_opt(form.get("tamamlama_notu"))
        if ek_not:
            emir.aciklama = f"{emir.aciklama} | {ek_not}" if emir.aciklama else ek_not
        log_audit(
            session,
            modul="URETIM",
            islem_turu="KESIM_TAMAMLA",
            belge_kodu=emir.emri_no,
            gerekce=f"{len(created_slabs)} tekil plaka ({format_tr_number(total_m2, 3)} m²) üretildi",
            sonraki={
                "emri_no": emir.emri_no,
                "uretilen_adet": len(created_slabs),
                "uretilen_m2": total_m2,
                "fire_orani_yuzde": fire_orani_yuzde,
                "toplam_maliyet_usd": toplam_uretim_maliyeti_usd,
                "haric_plaka_nolari": haric_plaka_str,
            },
            firma_id=emir.firma_id,
        )
        session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return None, [], [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return None, [], [err or "Kesim tamamlama işlemi kaydedilemedi."]
    return emir, created_slabs, []


def complete_cutting_order_from_excel(
    session: Session,
    emir: UretimEmirleri,
    *,
    file_bytes: bytes,
    filename: str,
    form: dict[str, Any],
    mapping: dict[str, Any],
    user_id: int | None = None,
) -> tuple[UretimEmirleri | None, list[dict[str, Any]], list[str]]:
    """Kesim listesi Excel dosyasını ayrıştırıp `complete_cutting_order` akışıyla plakaları üretir."""
    if emir.durum != "KESİMDE":
        return None, [], [f"Yalnızca KESİMDE durumundaki emirler tamamlanabilir (Mevcut: {emir.durum})."]

    sheet_name = (form.get("sheet_name") or "").strip()
    default_kal = Decimal(emir.hedef_kalinlik_cm or Decimal("2.00"))
    try:
        parsed = parse_mapped_excel_rows(
            file_bytes,
            filename,
            sheet_name=sheet_name,
            kategori="PLAKA",
            mapping=mapping,
            default_kalinlik_cm=default_kal,
            mode="uretim",
        )
    except ValueError as exc:
        return None, [], [str(exc)]

    if parsed["errors"]:
        return None, [], parsed["errors"]

    rows = parsed["rows"]
    if not rows:
        return None, [], ["Excel dosyasında içe aktarılacak geçerli plaka satırı bulunamadı."]

    slab_groups = [
        {
            "boy_cm": str(r["boy_cm"]),
            "yukseklik_cm": str(r["yukseklik_cm"]),
            "kalinlik_cm": str(r["kalinlik_cm"]),
            "adet": str(r["adet"]),
        }
        for r in rows
    ]
    return complete_cutting_order(
        session,
        emir,
        form,
        slab_groups=slab_groups,
        user_id=user_id,
    )


def cancel_cutting_order(
    session: Session,
    emir: UretimEmirleri,
    *,
    gerekce: str = "",
) -> tuple[bool, str]:
    """Henüz tamamlanmamış (KESİMDE) kesim emrini iptal eder ve ana bloğu tekrar 'Stokta' durumuna alır."""
    locked_emir = lock_for_update(session, UretimEmirleri, emir.id)
    if locked_emir is None:
        return False, "Üretim emri kaydı bulunamadı."
    emir = locked_emir
    if emir.durum != "KESİMDE":
        return False, f"Yalnızca KESİMDE durumundaki emirler iptal edilebilir (Mevcut: {emir.durum})."

    clean_reason = tr_upper((gerekce or "").strip())
    if not clean_reason:
        return False, "Kesim emri iptali için gerekçe belirtilmesi zorunludur."

    try:
        emir.durum = "İPTAL"
        note = f"İPTAL GEREKÇESİ: {clean_reason}"
        emir.aciklama = f"{emir.aciklama} | {note}" if emir.aciklama else note

        update_lot_status_and_record_movement(
            session,
            lot_id=emir.kaynak_blok_id,
            new_status="Stokta",
            hareket_tipi="Üretim İptali",
            tarih=date.today(),
            belge_no=emir.emri_no,
            aciklama=f"KESİM EMRİ İPTAL EDİLDİ ({emir.emri_no}) — {clean_reason}",
        )
        log_audit(
            session,
            modul="URETIM",
            islem_turu="IPTAL",
            belge_kodu=emir.emri_no,
            gerekce=clean_reason,
            onceki={"durum": "KESİMDE"},
            sonraki={"durum": "İPTAL"},
            firma_id=emir.firma_id,
        )
        session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return False, str(exc)

    ok, err = safe_commit(session)
    if not ok:
        return False, err or "Kesim emri iptal edilemedi."
    return True, f"'{emir.emri_no}' kesim emri iptal edildi ve kaynak blok tekrar stoğa alındı."


def search_uretim_for_global_search(
    session: Session,
    query: str,
    firma_id: int | None = None,
) -> dict[str, Any] | None:
    """Global Shell Bar araması için kesim emri sonuçlarını döndürür."""
    matches = list_uretim_emirleri(session, q=query, firma_id=firma_id)[:10]
    if not matches:
        return None
    rows = []
    for entry in matches:
        em: UretimEmirleri = entry["emir"]
        blk = entry["block"]
        blk_txt = blk["display_code"] if blk else "-"
        rows.append(
            {
                "code": em.emri_no,
                "title": f"{blk_txt} • {em.uretim_tipi_etiketi}",
                "subtitle": f"{em.hedef_yuzey} {format_tr_number(em.hedef_kalinlik_cm, 1)} cm • {em.durum}",
                "endpoint": "uretim.uretim_detail",
                "params": {"emir_id": em.id},
            }
        )
    return {"title": "Üretim & Fason İmalat Emirleri", "rows": rows}
