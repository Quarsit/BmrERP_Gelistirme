"""Birleşmiş Milletler 193 üye ülke referans verisi ve otomatik TR/EN belge dili motoru."""

from __future__ import annotations

import unicodedata
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.utils import format_tr_date, format_tr_number

if TYPE_CHECKING:
    from core.models import Ulkeler

# Birleşmiş Milletler (UN) 193 üye devletinin tamamı: (ISO 3166-1 alpha-2, Türkçe ad, İngilizce ad, sıra)
UN_COUNTRIES: tuple[tuple[str, str, str, int], ...] = (
    ("TR", "Türkiye", "Türkiye", 1),
    ("AF", "Afganistan", "Afghanistan", 100),
    ("DE", "Almanya", "Germany", 100),
    ("US", "Amerika Birleşik Devletleri", "United States", 100),
    ("AD", "Andorra", "Andorra", 100),
    ("AO", "Angola", "Angola", 100),
    ("AG", "Antigua ve Barbuda", "Antigua and Barbuda", 100),
    ("AR", "Arjantin", "Argentina", 100),
    ("AL", "Arnavutluk", "Albania", 100),
    ("AU", "Avustralya", "Australia", 100),
    ("AT", "Avusturya", "Austria", 100),
    ("AZ", "Azerbaycan", "Azerbaijan", 100),
    ("BS", "Bahamalar", "Bahamas", 100),
    ("BH", "Bahreyn", "Bahrain", 100),
    ("BD", "Bangladeş", "Bangladesh", 100),
    ("BB", "Barbados", "Barbados", 100),
    ("BY", "Belarus", "Belarus", 100),
    ("BE", "Belçika", "Belgium", 100),
    ("BZ", "Belize", "Belize", 100),
    ("BJ", "Benin", "Benin", 100),
    ("BT", "Bhutan", "Bhutan", 100),
    ("AE", "Birleşik Arap Emirlikleri", "United Arab Emirates", 100),
    ("GB", "Birleşik Krallık", "United Kingdom", 100),
    ("BO", "Bolivya", "Bolivia", 100),
    ("BA", "Bosna-Hersek", "Bosnia and Herzegovina", 100),
    ("BW", "Botsvana", "Botswana", 100),
    ("BR", "Brezilya", "Brazil", 100),
    ("BN", "Brunei", "Brunei Darussalam", 100),
    ("BG", "Bulgaristan", "Bulgaria", 100),
    ("BF", "Burkina Faso", "Burkina Faso", 100),
    ("BI", "Burundi", "Burundi", 100),
    ("DZ", "Cezayir", "Algeria", 100),
    ("DJ", "Cibuti", "Djibouti", 100),
    ("TD", "Çad", "Chad", 100),
    ("CZ", "Çekya", "Czechia", 100),
    ("CN", "Çin", "China", 100),
    ("DK", "Danimarka", "Denmark", 100),
    ("TL", "Doğu Timor", "Timor-Leste", 100),
    ("DM", "Dominika", "Dominica", 100),
    ("DO", "Dominik Cumhuriyeti", "Dominican Republic", 100),
    ("EC", "Ekvador", "Ecuador", 100),
    ("GQ", "Ekvator Ginesi", "Equatorial Guinea", 100),
    ("SV", "El Salvador", "El Salvador", 100),
    ("ID", "Endonezya", "Indonesia", 100),
    ("ER", "Eritre", "Eritrea", 100),
    ("AM", "Ermenistan", "Armenia", 100),
    ("EE", "Estonya", "Estonia", 100),
    ("SZ", "Esvatini", "Eswatini", 100),
    ("ET", "Etiyopya", "Ethiopia", 100),
    ("MA", "Fas", "Morocco", 100),
    ("FJ", "Fiji", "Fiji", 100),
    ("CI", "Fildişi Sahili", "Côte d'Ivoire", 100),
    ("PH", "Filipinler", "Philippines", 100),
    ("FI", "Finlandiya", "Finland", 100),
    ("FR", "Fransa", "France", 100),
    ("GA", "Gabon", "Gabon", 100),
    ("GM", "Gambiya", "Gambia", 100),
    ("GH", "Gana", "Ghana", 100),
    ("GN", "Gine", "Guinea", 100),
    ("GW", "Gine-Bissau", "Guinea-Bissau", 100),
    ("GD", "Grenada", "Grenada", 100),
    ("GT", "Guatemala", "Guatemala", 100),
    ("GY", "Guyana", "Guyana", 100),
    ("ZA", "Güney Afrika", "South Africa", 100),
    ("KR", "Güney Kore", "South Korea", 100),
    ("SS", "Güney Sudan", "South Sudan", 100),
    ("GE", "Gürcistan", "Georgia", 100),
    ("HT", "Haiti", "Haiti", 100),
    ("HR", "Hırvatistan", "Croatia", 100),
    ("IN", "Hindistan", "India", 100),
    ("NL", "Hollanda", "Netherlands", 100),
    ("HN", "Honduras", "Honduras", 100),
    ("IQ", "Irak", "Iraq", 100),
    ("IR", "İran", "Iran", 100),
    ("IE", "İrlanda", "Ireland", 100),
    ("ES", "İspanya", "Spain", 100),
    ("IL", "İsrail", "Israel", 100),
    ("SE", "İsveç", "Sweden", 100),
    ("CH", "İsviçre", "Switzerland", 100),
    ("IT", "İtalya", "Italy", 100),
    ("IS", "İzlanda", "Iceland", 100),
    ("JM", "Jamaika", "Jamaica", 100),
    ("JP", "Japonya", "Japan", 100),
    ("KH", "Kamboçya", "Cambodia", 100),
    ("CM", "Kamerun", "Cameroon", 100),
    ("CA", "Kanada", "Canada", 100),
    ("ME", "Karadağ", "Montenegro", 100),
    ("QA", "Katar", "Qatar", 100),
    ("KZ", "Kazakistan", "Kazakhstan", 100),
    ("KE", "Kenya", "Kenya", 100),
    ("CY", "Kıbrıs", "Cyprus", 100),
    ("KG", "Kırgızistan", "Kyrgyzstan", 100),
    ("KI", "Kiribati", "Kiribati", 100),
    ("CO", "Kolombiya", "Colombia", 100),
    ("KM", "Komorlar", "Comoros", 100),
    ("CG", "Kongo Cumhuriyeti", "Republic of the Congo", 100),
    ("CD", "Kongo Demokratik Cumhuriyeti", "Democratic Republic of the Congo", 100),
    ("CR", "Kosta Rika", "Costa Rica", 100),
    ("KW", "Kuveyt", "Kuwait", 100),
    ("KP", "Kuzey Kore", "North Korea", 100),
    ("MK", "Kuzey Makedonya", "North Macedonia", 100),
    ("CU", "Küba", "Cuba", 100),
    ("LA", "Laos", "Lao People's Democratic Republic", 100),
    ("LS", "Lesotho", "Lesotho", 100),
    ("LV", "Letonya", "Latvia", 100),
    ("LR", "Liberya", "Liberia", 100),
    ("LY", "Libya", "Libya", 100),
    ("LI", "Lihtenştayn", "Liechtenstein", 100),
    ("LT", "Litvanya", "Lithuania", 100),
    ("LB", "Lübnan", "Lebanon", 100),
    ("LU", "Lüksemburg", "Luxembourg", 100),
    ("HU", "Macaristan", "Hungary", 100),
    ("MG", "Madagaskar", "Madagascar", 100),
    ("MW", "Malavi", "Malawi", 100),
    ("MV", "Maldivler", "Maldives", 100),
    ("MY", "Malezya", "Malaysia", 100),
    ("ML", "Mali", "Mali", 100),
    ("MT", "Malta", "Malta", 100),
    ("MH", "Marshall Adaları", "Marshall Islands", 100),
    ("MU", "Mauritius", "Mauritius", 100),
    ("MX", "Meksika", "Mexico", 100),
    ("EG", "Mısır", "Egypt", 100),
    ("FM", "Mikronezya", "Micronesia", 100),
    ("MN", "Moğolistan", "Mongolia", 100),
    ("MD", "Moldova", "Moldova", 100),
    ("MC", "Monako", "Monaco", 100),
    ("MR", "Moritanya", "Mauritania", 100),
    ("MZ", "Mozambik", "Mozambique", 100),
    ("MM", "Myanmar", "Myanmar", 100),
    ("NA", "Namibya", "Namibia", 100),
    ("NR", "Nauru", "Nauru", 100),
    ("NP", "Nepal", "Nepal", 100),
    ("NE", "Nijer", "Niger", 100),
    ("NG", "Nijerya", "Nigeria", 100),
    ("NI", "Nikaragua", "Nicaragua", 100),
    ("NO", "Norveç", "Norway", 100),
    ("CF", "Orta Afrika Cumhuriyeti", "Central African Republic", 100),
    ("UZ", "Özbekistan", "Uzbekistan", 100),
    ("PK", "Pakistan", "Pakistan", 100),
    ("PW", "Palau", "Palau", 100),
    ("PA", "Panama", "Panama", 100),
    ("PG", "Papua Yeni Gine", "Papua New Guinea", 100),
    ("PY", "Paraguay", "Paraguay", 100),
    ("PE", "Peru", "Peru", 100),
    ("PL", "Polonya", "Poland", 100),
    ("PT", "Portekiz", "Portugal", 100),
    ("RO", "Romanya", "Romania", 100),
    ("RW", "Ruanda", "Rwanda", 100),
    ("RU", "Rusya", "Russian Federation", 100),
    ("KN", "Saint Kitts ve Nevis", "Saint Kitts and Nevis", 100),
    ("LC", "Saint Lucia", "Saint Lucia", 100),
    ("VC", "Saint Vincent ve Grenadinler", "Saint Vincent and the Grenadines", 100),
    ("WS", "Samoa", "Samoa", 100),
    ("SM", "San Marino", "San Marino", 100),
    ("ST", "São Tomé ve Príncipe", "Sao Tome and Principe", 100),
    ("SN", "Senegal", "Senegal", 100),
    ("SC", "Seyşeller", "Seychelles", 100),
    ("RS", "Sırbistan", "Serbia", 100),
    ("SL", "Sierra Leone", "Sierra Leone", 100),
    ("SG", "Singapur", "Singapore", 100),
    ("SK", "Slovakya", "Slovakia", 100),
    ("SI", "Slovenya", "Slovenia", 100),
    ("SB", "Solomon Adaları", "Solomon Islands", 100),
    ("SO", "Somali", "Somalia", 100),
    ("LK", "Sri Lanka", "Sri Lanka", 100),
    ("SD", "Sudan", "Sudan", 100),
    ("SR", "Surinam", "Suriname", 100),
    ("SY", "Suriye", "Syrian Arab Republic", 100),
    ("SA", "Suudi Arabistan", "Saudi Arabia", 100),
    ("CL", "Şili", "Chile", 100),
    ("TJ", "Tacikistan", "Tajikistan", 100),
    ("TZ", "Tanzanya", "Tanzania", 100),
    ("TH", "Tayland", "Thailand", 100),
    ("TG", "Togo", "Togo", 100),
    ("TO", "Tonga", "Tonga", 100),
    ("TT", "Trinidad ve Tobago", "Trinidad and Tobago", 100),
    ("TN", "Tunus", "Tunisia", 100),
    ("TV", "Tuvalu", "Tuvalu", 100),
    ("TM", "Türkmenistan", "Turkmenistan", 100),
    ("UG", "Uganda", "Uganda", 100),
    ("UA", "Ukrayna", "Ukraine", 100),
    ("OM", "Umman", "Oman", 100),
    ("UY", "Uruguay", "Uruguay", 100),
    ("JO", "Ürdün", "Jordan", 100),
    ("VU", "Vanuatu", "Vanuatu", 100),
    ("VE", "Venezuela", "Venezuela", 100),
    ("VN", "Vietnam", "Viet Nam", 100),
    ("YE", "Yemen", "Yemen", 100),
    ("NZ", "Yeni Zelanda", "New Zealand", 100),
    ("CV", "Yeşil Burun Adaları", "Cabo Verde", 100),
    ("GR", "Yunanistan", "Greece", 100),
    ("ZM", "Zambiya", "Zambia", 100),
    ("ZW", "Zimbabve", "Zimbabwe", 100),
)

_TR_ALPHABET = "abcçdefgğhıijklmnoöprsştuüvyz"
_TR_ORDER = {ch: idx for idx, ch in enumerate(_TR_ALPHABET)}


def tr_sort_key(text: str) -> tuple[int, ...]:
    """Türkçe alfabe sırasına göre sıralama anahtarı üretir."""
    lowered = (text or "").replace("I", "ı").replace("İ", "i").lower()
    return tuple(_TR_ORDER.get(ch, 100 + ord(ch)) for ch in lowered)


def _fold_country_key(raw: str | None) -> str:
    """Ülke adını/kodunu aksan, noktalama ve Türkçe harf farklarından arındırarak normalize eder."""
    if not raw:
        return ""
    s = str(raw).strip()
    if not s:
        return ""
    # Türkçe özel harfleri ASCII eşleniklerine indirge
    tr_map = str.maketrans(
        "ÇĞİİIÖŞÜçğıiöşü",
        "CGIIİOSUcgiiosu",
    )
    s = s.translate(tr_map)
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = s.upper()
    # Noktalama/tire yerine boşluk
    cleaned = []
    for ch in s:
        if ch.isalnum():
            cleaned.append(ch)
        else:
            cleaned.append(" ")
    return " ".join("".join(cleaned).split())


# Yaygın eski/serbest metin ülke yazımları için ek eşleme tablosu
_LEGACY_COUNTRY_ALIASES: dict[str, str] = {
    "TR": "TR",
    "TUR": "TR",
    "TURKEY": "TR",
    "TURKIYE": "TR",
    "TURKIYE CUMHURIYETI": "TR",
    "REPUBLIC OF TURKEY": "TR",
    "REPUBLIC OF TURKIYE": "TR",
    "US": "US",
    "USA": "US",
    "U S A": "US",
    "U S": "US",
    "ABD": "US",
    "A B D": "US",
    "AMERICA": "US",
    "AMERIKA": "US",
    "UNITED STATES": "US",
    "UNITED STATES OF AMERICA": "US",
    "AMERIKA BIRLESIK DEVLETLERI": "US",
    "GB": "GB",
    "UK": "GB",
    "U K": "GB",
    "ENGLAND": "GB",
    "INGILTERE": "GB",
    "GREAT BRITAIN": "GB",
    "BRITAIN": "GB",
    "UNITED KINGDOM": "GB",
    "BIRLESIK KRALLIK": "GB",
    "AE": "AE",
    "UAE": "AE",
    "U A E": "AE",
    "BAE": "AE",
    "B A E": "AE",
    "DUBAI": "AE",
    "UNITED ARAB EMIRATES": "AE",
    "BIRLESIK ARAP EMIRLIKLERI": "AE",
    "NL": "NL",
    "HOLLAND": "NL",
    "HOLLANDA": "NL",
    "THE NETHERLANDS": "NL",
    "DE": "DE",
    "DEUTSCHLAND": "DE",
    "ALMANYA": "DE",
    "GERMANY": "DE",
    "CN": "CN",
    "PRC": "CN",
    "PEOPLES REPUBLIC OF CHINA": "CN",
    "RU": "RU",
    "RUSSIA": "RU",
    "RUSYA": "RU",
    "RUSYA FEDERASYONU": "RU",
    "KR": "KR",
    "KOREA": "KR",
    "SOUTH KOREA": "KR",
    "REPUBLIC OF KOREA": "KR",
    "KOREA REPUBLIC OF": "KR",
    "KP": "KP",
    "NORTH KOREA": "KP",
    "DPRK": "KP",
    "SA": "SA",
    "KSA": "SA",
    "SAUDI": "SA",
    "SUUDI ARABISTAN": "SA",
    "CZ": "CZ",
    "CZECH REPUBLIC": "CZ",
    "CEK CUMHURIYETI": "CZ",
    "CEKYA": "CZ",
    "VN": "VN",
    "VIETNAM": "VN",
    "VIET NAM": "VN",
    "LA": "LA",
    "LAOS": "LA",
    "LAO PDR": "LA",
    "SY": "SY",
    "SYRIA": "SY",
    "SURIYE": "SY",
    "IR": "IR",
    "IRAN": "IR",
    "ISLAMIC REPUBLIC OF IRAN": "IR",
    "BY": "BY",
    "BEYAZ RUSYA": "BY",
    "CI": "CI",
    "IVORY COAST": "CI",
    "COTE D IVOIRE": "CI",
    "COTE DIVOIRE": "CI",
    "SZ": "SZ",
    "SWAZILAND": "SZ",
    "CV": "CV",
    "CAPE VERDE": "CV",
    "MM": "MM",
    "BURMA": "MM",
    "TL": "TL",
    "EAST TIMOR": "TL",
    "CG": "CG",
    "CONGO": "CG",
    "CD": "CD",
    "DR CONGO": "CD",
    "DRC": "CD",
    "BN": "BN",
    "BRUNEI": "BN",
    "MK": "MK",
    "MACEDONIA": "MK",
    "MAKEDONYA": "MK",
    "CY": "CY",
    "GUNEY KIBRIS": "CY",
    "KKTC": "TR",
    "MD": "MD",
    "REPUBLIC OF MOLDOVA": "MD",
    "TZ": "TZ",
    "UNITED REPUBLIC OF TANZANIA": "TZ",
    "VE": "VE",
    "VENEZUELA BOLIVARIAN REPUBLIC OF": "VE",
    "BO": "BO",
    "BOLIVIA PLURINATIONAL STATE OF": "BO",
    "FM": "FM",
    "FEDERATED STATES OF MICRONESIA": "FM",
}

UN_COUNTRY_BY_ISO: dict[str, tuple[str, str, str, int]] = {
    iso: (iso, ad_tr, ad_en, sira) for iso, ad_tr, ad_en, sira in UN_COUNTRIES
}


def _build_country_lookup() -> dict[str, str]:
    lookup: dict[str, str] = {}
    for iso, ad_tr, ad_en, _ in UN_COUNTRIES:
        lookup[_fold_country_key(iso)] = iso
        lookup[_fold_country_key(ad_tr)] = iso
        lookup[_fold_country_key(ad_en)] = iso
    for alias, iso in _LEGACY_COUNTRY_ALIASES.items():
        lookup[_fold_country_key(alias)] = iso
    return lookup


_COUNTRY_LOOKUP: dict[str, str] = _build_country_lookup()


def normalize_country_iso(raw: str | None) -> str | None:
    """ISO kodu, Türkçe/İngilizce ülke adı veya eski serbest metni 2 harfli ISO koduna çözümler."""
    key = _fold_country_key(raw)
    if not key:
        return None
    return _COUNTRY_LOOKUP.get(key)


def get_country_info(iso_kod: str | None) -> tuple[str, str, str, int] | None:
    """ISO koduna karşılık gelen (iso_kod, ad_tr, ad_en, sira) demetini döndürür."""
    if not iso_kod:
        return None
    return UN_COUNTRY_BY_ISO.get(str(iso_kod).strip().upper())


def resolve_cari_doc_lang(cari: Any | None) -> str:
    """Carinin ülkesine göre otomatik belge dilini döndürür.

    - Cari yoksa, ülke boşsa veya Türkiye (`TR`) ise -> ``"tr"``
    - Türkiye dışındaki tüm ülkeler için -> ``"en"``
    """
    if cari is None:
        return "tr"

    iso_raw = getattr(cari, "ulke_kodu", None)
    if iso_raw and str(iso_raw).strip():
        iso_clean = str(iso_raw).strip().upper()
        return "tr" if iso_clean == "TR" else "en"

    ulke_raw = getattr(cari, "ulke", None)
    if not ulke_raw or not str(ulke_raw).strip():
        return "tr"

    resolved_iso = normalize_country_iso(str(ulke_raw))
    if resolved_iso is not None:
        return "tr" if resolved_iso == "TR" else "en"

    # Bilinmeyen ama dolu serbest metin ülke adı varsa Türkiye dışı kabul edilir
    return "en"


def resolve_doc_lang(cari: Any | None = None, explicit_lang: str | None = None) -> str:
    """URL'de açık `?lang=tr|en` varsa onu, yoksa carinin ülkesine göre otomatik dili döndürür."""
    if explicit_lang:
        cleaned = str(explicit_lang).strip().lower()
        if cleaned in {"tr", "en"}:
            return cleaned
    return resolve_cari_doc_lang(cari)


def get_active_countries(session: Session) -> list[Ulkeler]:
    """Aktif BM ülkelerini Türkiye en üstte, kalanlar Türkçe alfabetik sırada döndürür."""
    from core.models import Ulkeler

    rows = list(
        session.scalars(
            select(Ulkeler).where(Ulkeler.aktif.is_(True))
        ).all()
    )
    rows.sort(key=lambda u: (u.sira, tr_sort_key(u.ad_tr)))
    return rows


def format_doc_number(
    value: Any,
    lang: str = "tr",
    decimals: int = 2,
    default: str | None = None,
) -> str:
    """Belge diline göre sayı formatlar (TR: 1.250,50 | EN: 1,250.50)."""
    is_en = (lang or "tr").strip().lower() == "en"
    if default is None:
        default = ("0." + "0" * decimals) if (is_en and decimals > 0) else (
            "0" if decimals <= 0 else "0," + "0" * decimals
        )
    if not is_en:
        return format_tr_number(value, decimals=decimals, default=default)

    if value is None or value == "":
        return default
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return default

    quant = Decimal("1") if decimals <= 0 else Decimal("1." + ("0" * decimals))
    rounded = dec.quantize(quant, rounding=ROUND_HALF_UP)
    sign = "-" if rounded < 0 else ""
    abs_val = abs(rounded)
    formatted = f"{abs_val:,.{decimals}f}" if decimals > 0 else f"{abs_val:,.0f}"
    return f"{sign}{formatted}"


def format_doc_money(
    value: Any,
    currency: str = "TRY",
    lang: str = "tr",
    decimals: int = 2,
) -> str:
    """Belge diline göre tutar + para birimi formatlar."""
    num_str = format_doc_number(value, lang=lang, decimals=decimals)
    code = (currency or "TRY").upper()
    return f"{num_str} {code}"


_EN_MONTHS: tuple[str, ...] = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)


def format_doc_date(
    value: date | datetime | str | None,
    lang: str = "tr",
    default: str = "-",
) -> str:
    """Belge diline göre tarih formatlar (TR: 17.12.2026 | EN: 17 Dec 2026)."""
    if value is None or value == "":
        return default
    if (lang or "tr").strip().lower() != "en":
        return format_tr_date(value, default=default)

    if isinstance(value, datetime):
        return f"{value.day:02d} {_EN_MONTHS[value.month - 1]} {value.year}"
    if isinstance(value, date):
        return f"{value.day:02d} {_EN_MONTHS[value.month - 1]} {value.year}"
    return str(value)


def build_doc_email_template(
    doc_type: str,
    *,
    cari: Any | None = None,
    doc_no: str = "",
    firma_unvan: str = "MermerERP",
    lang: str | None = None,
    konteyner_no: str | None = None,
    bl_no: str | None = None,
) -> dict[str, str]:
    """Proforma, Satış Faturası, Packing List ve Cari Ekstre için alıcı ülkesine göre TR/EN e-posta şablonu üretir."""
    doc_lang = resolve_doc_lang(cari, lang)
    is_en = doc_lang == "en"
    unvan = getattr(cari, "unvan", None) or ("Partner" if is_en else "Yetkili")
    cari_kodu = getattr(cari, "cari_kodu", None) or "CARI"
    firma = (firma_unvan or "MermerERP").strip()
    kind = (doc_type or "").strip().lower()

    if kind == "proforma":
        if is_en:
            return {
                "lang": "en",
                "subject": f"{doc_no} — Proforma Invoice",
                "body": (
                    f"Dear {unvan},\n\n"
                    f"Please find attached our Proforma Invoice {doc_no}.\n\n"
                    f"Best regards,\n{firma}"
                ),
                "attachment_label": f"Attachment: {doc_no}.pdf",
            }
        return {
            "lang": "tr",
            "subject": f"{doc_no} — Proforma / Sipariş",
            "body": (
                f"Sayın {unvan},\n\n"
                f"{doc_no} numaralı proforma / sipariş belgeniz ekte sunulmuştur.\n\n"
                f"Saygılarımızla,\n{firma}"
            ),
            "attachment_label": f"Ek: {doc_no}.pdf",
        }

    if kind == "fatura":
        if is_en:
            return {
                "lang": "en",
                "subject": f"{doc_no} — Commercial Invoice",
                "body": (
                    f"Dear {unvan},\n\n"
                    f"Please find attached our Commercial Invoice {doc_no}.\n\n"
                    f"Best regards,\n{firma}"
                ),
                "attachment_label": f"Attachment: {doc_no}.pdf",
            }
        return {
            "lang": "tr",
            "subject": f"{doc_no} — Satış Faturası",
            "body": (
                f"Sayın {unvan},\n\n"
                f"{doc_no} numaralı satış faturanız ekte sunulmuştur.\n\n"
                f"Saygılarımızla,\n{firma}"
            ),
            "attachment_label": f"Ek: {doc_no}.pdf",
        }

    if kind == "packing_list":
        bl_suffix = f" (B/L: {bl_no})" if bl_no else ""
        if is_en:
            return {
                "lang": "en",
                "subject": f"{doc_no} — Packing List & Export Documents{bl_suffix}",
                "body": (
                    f"Dear {unvan},\n\n"
                    f"Please find attached the Packing List and shipping documents for shipment {doc_no} "
                    f"(Container: {konteyner_no or '-'}, B/L: {bl_no or '-'}).\n\n"
                    f"Best regards,\n{firma}"
                ),
                "attachment_label": f"Attachment: Packing_List_{doc_no}.pdf",
            }
        return {
            "lang": "tr",
            "subject": f"{doc_no} — Çeki Listesi & Sevkiyat Evrakları{bl_suffix}",
            "body": (
                f"Sayın {unvan},\n\n"
                f"{doc_no} numaralı sevkiyatımıza ait Çeki Listesi ve sevkiyat evrakları ekte sunulmuştur "
                f"(Konteyner: {konteyner_no or '-'}, B/L: {bl_no or '-'}).\n\n"
                f"Saygılarımızla,\n{firma}"
            ),
            "attachment_label": f"Ek: Packing_List_{doc_no}.pdf",
        }

    # Varsayılan: ekstre (Statement of Account / SOA)
    if is_en:
        return {
            "lang": "en",
            "subject": f"{unvan} — Statement of Account (SOA)",
            "body": (
                f"Dear {unvan},\n\n"
                f"Please find attached your updated Statement of Account (SOA) for reconciliation.\n\n"
                f"Best regards,\n{firma}"
            ),
            "attachment_label": f"Attachment: soa_{cari_kodu}.pdf",
        }
    return {
        "lang": "tr",
        "subject": f"{unvan} — Cari Hesap Ekstresi",
        "body": (
            f"Sayın {unvan},\n\n"
            f"Güncel cari hesap ekstreniz mutabakat amaçlı ekte sunulmuştur.\n\n"
            f"Saygılarımızla,\n{firma}"
        ),
        "attachment_label": f"Ek: ekstre_{cari_kodu}.pdf",
    }
