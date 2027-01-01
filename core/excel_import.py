"""Paylaşılan Excel (.xlsx / .xls) toplu stok ve kesim listesi ayrıştırma motoru.

Bu modül `core/` katmanında yer alır; hem `modules/stok/` hem de `modules/uretim/`
tarafından cross-module bağımlılık oluşturmadan güvenle kullanılır.
Tüm sayısal hesaplamalarda yalnızca `decimal.Decimal` (`ROUND_HALF_UP`) kullanılır.
"""

from __future__ import annotations

import io
import re
import xml.etree.ElementTree as ET
from decimal import ROUND_HALF_UP, Decimal
from html.parser import HTMLParser
from typing import Any

from openpyxl import load_workbook

try:
    from defusedxml import ElementTree as DefusedET
except ImportError:
    DefusedET = None

from core.utils import format_tr_number, parse_decimal

DIM_QUANT = Decimal("0.01")
QTY_QUANT = Decimal("0.001")
MONEY_QUANT = Decimal("0.01")

OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
MAX_EXCEL_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_EXCEL_ROWS = 10_000
_UNSAFE_XML_RE = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)

# Kategori bazlı eşleştirme alan tanımları
EXCEL_FIELD_DEFS: dict[str, list[dict[str, Any]]] = {
    "BLOK": [
        {"key": "blok_no", "label": "Blok No", "required": True},
        {"key": "boy_cm", "label": "Boy (cm)", "required": True},
        {"key": "yukseklik_cm", "label": "Yükseklik (cm)", "required": True},
        {"key": "en_cm", "label": "En (cm)", "required": True},
        {"key": "cinsi", "label": "Cins", "required": False},
        {"key": "tonaj", "label": "Tonaj", "required": False},
        {"key": "alis_fiyati", "label": "Alış Fiyatı", "required": False},
        {"key": "aciklama", "label": "Açıklama", "required": False},
    ],
    "PLAKA": [
        {"key": "boy_cm", "label": "Boy (cm)", "required": True},
        {"key": "yukseklik_cm", "label": "Yükseklik (cm)", "required": True},
        {"key": "blok_no", "label": "Blok No", "required": False},
        {"key": "kalinlik_cm", "label": "Kalınlık (cm)", "required": False},
        {"key": "yuzey_islemi", "label": "Özellik / Yüzey", "required": False},
        {"key": "cinsi", "label": "Cins", "required": False},
        {"key": "adet", "label": "Adet", "required": False},
        {"key": "alis_fiyati", "label": "Alış Fiyatı", "required": False},
        {"key": "aciklama", "label": "Açıklama", "required": False},
    ],
    "EBATLI": [
        {"key": "kasa_no", "label": "Kasa / Parti No", "required": False},
        {"key": "boy_cm", "label": "Boy (cm)", "required": True},
        {"key": "en_cm", "label": "En (cm)", "required": True},
        {"key": "kalinlik_cm", "label": "Kalınlık (cm)", "required": False},
        {"key": "adet", "label": "Adet", "required": True},
        {"key": "cinsi", "label": "Cins", "required": False},
        {"key": "yuzey_islemi", "label": "Özellik / Yüzey", "required": False},
        {"key": "alis_fiyati", "label": "Alış Fiyatı", "required": False},
        {"key": "aciklama", "label": "Açıklama", "required": False},
    ],
}

# Kesim tamamlama (Üretim) modunda kullanılan sadeleştirilmiş PLAKA alanları
URETIM_CUTTING_FIELD_DEFS: list[dict[str, Any]] = [
    {"key": "boy_cm", "label": "Boy (cm)", "required": True},
    {"key": "yukseklik_cm", "label": "Yükseklik (cm)", "required": True},
    {"key": "kalinlik_cm", "label": "Kalınlık (cm)", "required": False},
    {"key": "adet", "label": "Adet", "required": False},
    {"key": "aciklama", "label": "Açıklama", "required": False},
]

# Türkçe & İngilizce sütun başlığı eş anlamlıları (normalize edilmiş ASCII küçük harf)
_SYNONYMS_COMMON: dict[str, tuple[str, ...]] = {
    "blok_no": (
        "blok no",
        "block no",
        "blok",
        "block",
        "blok kodu",
        "block code",
        "block number",
        "blok numarasi",
        "lot no",
        "lot",
        "parti no",
        "parti",
        "stok kodu",
    ),
    "kasa_no": (
        "kasa no",
        "kasa / parti no",
        "kasa parti no",
        "kasa",
        "crate no",
        "crate",
        "sandik no",
        "sandik",
        "paket no",
        "paket",
        "bundle no",
        "bundle",
        "parti no",
        "parti",
        "lot no",
    ),
    "boy_cm": (
        "boy",
        "boy cm",
        "length",
        "length cm",
        "uzunluk",
        "uzunluk cm",
        "boyu",
        "len",
        "l",
    ),
    "yukseklik_cm": (
        "yukseklik",
        "yukseklik cm",
        "height",
        "height cm",
        "yuk",
        "h",
    ),
    "en_cm": (
        "en",
        "en cm",
        "width",
        "width cm",
        "genislik",
        "genislik cm",
        "w",
    ),
    "kalinlik_cm": (
        "kalinlik",
        "kalinlik cm",
        "thickness",
        "thickness cm",
        "thick",
        "thk",
        "kal",
        "t",
    ),
    "yuzey_islemi": (
        "yuzey",
        "yuzey islemi",
        "ozellik / yuzey",
        "ozellik yuzey",
        "ozellik",
        "surface",
        "finish",
        "islem",
        "process",
    ),
    "cinsi": (
        "cins",
        "cinsi",
        "tas cinsi",
        "tas",
        "material",
        "stone",
        "stone type",
        "mermer",
        "marble",
        "malzeme",
        "urun",
        "product",
        "variety",
    ),
    "tonaj": (
        "tonaj",
        "ton",
        "tons",
        "weight",
        "agirlik",
        "net ton",
        "brut ton",
        "mt",
        "net weight",
        "gross weight",
    ),
    "adet": (
        "adet",
        "qty",
        "quantity",
        "pcs",
        "piece",
        "pieces",
        "plaka adedi",
        "parca adedi",
        "sayi",
        "count",
        "slab count",
    ),
    "alis_fiyati": (
        "alis fiyati",
        "fiyat",
        "birim fiyat",
        "birim fiyati",
        "price",
        "unit price",
        "maliyet",
        "cost",
        "birim maliyet",
    ),
    "aciklama": (
        "aciklama",
        "not",
        "notlar",
        "note",
        "notes",
        "remark",
        "remarks",
        "comment",
        "description",
        "detay",
    ),
}

# Kategoriye özel ek eş anlamlılar (ör. PLAKA'da En/Width -> yukseklik_cm; EBATLI'da Yükseklik/Height -> en_cm)
_SYNONYMS_BY_CATEGORY: dict[str, dict[str, tuple[str, ...]]] = {
    "PLAKA": {
        "yukseklik_cm": (
            "yukseklik",
            "yukseklik cm",
            "height",
            "height cm",
            "yuk",
            "h",
            "en",
            "en cm",
            "width",
            "width cm",
            "genislik",
            "w",
        ),
    },
    "EBATLI": {
        "en_cm": (
            "en",
            "en cm",
            "width",
            "width cm",
            "genislik",
            "w",
            "yukseklik",
            "yukseklik cm",
            "height",
            "h",
        ),
    },
}

_SUMMARY_PREFIXES: tuple[str, ...] = (
    "toplam",
    "genel toplam",
    "ara toplam",
    "total",
    "grand total",
    "subtotal",
    "sub total",
    "sum",
    "ozet",
    "ortalama",
    "average",
    "avg",
    "dipnot",
    "not",
    "note",
    "aciklama",
    "imza",
    "hazirlayan",
    "onaylayan",
)

_TR_FOLD_MAP = str.maketrans(
    {
        "İ": "i",
        "I": "i",
        "ı": "i",
        "Ş": "s",
        "ş": "s",
        "Ğ": "g",
        "ğ": "g",
        "Ü": "u",
        "ü": "u",
        "Ö": "o",
        "ö": "o",
        "Ç": "c",
        "ç": "c",
    }
)


def normalize_header_text(raw: Any) -> str:
    """Excel başlık metnini Türkçe-duyarlı küçük harf ve sade boşluklu hale getirir."""
    if raw is None:
        return ""
    text = str(raw).translate(_TR_FOLD_MAP).lower()
    text = re.sub(r"[\(\)\[\]\{\}\-_/\\.:;,+*]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def get_field_defs(kategori: str, *, mode: str = "stok") -> list[dict[str, Any]]:
    """Seçili kategori ve moda göre sütun eşleştirme alan tanımlarını döndürür."""
    if mode == "uretim":
        return list(URETIM_CUTTING_FIELD_DEFS)
    kat = (kategori or "PLAKA").strip().upper()
    return list(EXCEL_FIELD_DEFS.get(kat, EXCEL_FIELD_DEFS["PLAKA"]))


def _cell_to_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "EVET" if value else "HAYIR"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        # openpyxl sayısal hücreleri float döndürür; gereksiz .0 ve bilimsel gösterimi temizle
        dec = Decimal(str(value))
        if dec == dec.to_integral_value():
            return str(dec.to_integral_value())
        return format(dec.normalize(), "f")
    return str(value).strip()


def _parse_excel_decimal(value: Any, *, decimals: int = 2) -> Decimal | None:
    """Excel hücresinden kesin Decimal değeri ayrıştırır (boşsa None)."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("Geçersiz sayısal değer.")
    if isinstance(value, Decimal):
        quant = Decimal("1").scaleb(-decimals)
        return value.quantize(quant, rounding=ROUND_HALF_UP)
    if isinstance(value, int):
        quant = Decimal("1").scaleb(-decimals)
        return Decimal(value).quantize(quant, rounding=ROUND_HALF_UP)
    if isinstance(value, float):
        quant = Decimal("1").scaleb(-decimals)
        return Decimal(str(value)).quantize(quant, rounding=ROUND_HALF_UP)

    text = str(value).strip()
    if not text:
        return None
    # Tedarikçi dosyalarındaki birim soneklerini (cm, ton, m2, $, €, TL vb.) temizle
    cleaned = re.sub(r"\s*(cm|mm|m2|m²|m3|m³|ton|t|kg|adet|pcs|usd|eur|try|tl|\$|€|₺)\s*$", "", text, flags=re.IGNORECASE).strip()
    if not cleaned:
        return None
    return parse_decimal(cleaned, decimals=decimals, allow_negative=False)


def _parse_excel_int(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("Geçersiz tam sayı değeri.")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        dec = Decimal(str(value))
        if dec != dec.to_integral_value():
            raise ValueError(f"Adet tam sayı olmalıdır: '{value}'")
        return int(dec)
    text = str(value).strip()
    if not text:
        return None
    dec = _parse_excel_decimal(text, decimals=2)
    if dec is None:
        return None
    if dec != dec.to_integral_value():
        raise ValueError(f"Adet tam sayı olmalıdır: '{text}'")
    return int(dec)


class _SimpleHTMLTableParser(HTMLParser):
    """Bazı tedarikçi yazılımlarının `.xls` uzantısıyla kaydettiği HTML tablolarını okur."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._in_cell = False
        self._current_row: list[str] | None = None
        self._cell_buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "tr":
            self._current_row = []
        elif t in ("td", "th") and self._current_row is not None:
            self._in_cell = True
            self._cell_buf = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th") and self._in_cell and self._current_row is not None:
            self._current_row.append("".join(self._cell_buf).strip())
            self._in_cell = False
            self._cell_buf = []
        elif t == "tr" and self._current_row is not None:
            if any(c != "" for c in self._current_row):
                self.rows.append(self._current_row)
            self._current_row = None

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._cell_buf.append(data)


def _read_spreadsheetml_xml(file_bytes: bytes) -> dict[str, list[list[Any]]]:
    """Excel 2003 XML (SpreadsheetML `.xls`) dosyalarını XXE korumalı olarak ayrıştırır."""
    if _UNSAFE_XML_RE.search(file_bytes):
        raise ValueError("Güvenlik nedeniyle DTD/ENTITY içeren XML Excel dosyaları reddedildi.")
    if DefusedET is not None:
        root = DefusedET.fromstring(file_bytes)
    else:
        root = ET.fromstring(file_bytes)
    sheets: dict[str, list[list[Any]]] = {}
    for elem in root.iter():
        if elem.tag.endswith("Worksheet"):
            name = None
            for k, v in elem.attrib.items():
                if k.endswith("Name"):
                    name = v
                    break
            sheet_name = name or f"Sayfa{len(sheets) + 1}"
            rows: list[list[Any]] = []
            for row_el in elem.iter():
                if row_el.tag.endswith("Row"):
                    if len(rows) >= MAX_EXCEL_ROWS:
                        raise ValueError(
                            f"Excel sayfası izin verilen maksimum satır sınırını ({MAX_EXCEL_ROWS}) aşıyor."
                        )
                    row_vals: list[Any] = []
                    for cell_el in row_el:
                        if cell_el.tag.endswith("Cell"):
                            idx_attr = None
                            for k, v in cell_el.attrib.items():
                                if k.endswith("Index"):
                                    idx_attr = int(v)
                                    break
                            if idx_attr is not None:
                                while len(row_vals) < idx_attr - 1:
                                    row_vals.append(None)
                            val = None
                            for child in cell_el:
                                if child.tag.endswith("Data"):
                                    val = child.text
                                    break
                            row_vals.append(val)
                    rows.append(row_vals)
            sheets[sheet_name] = rows
    return sheets


def _load_raw_sheets(file_bytes: bytes, filename: str) -> dict[str, list[list[Any]]]:
    """`.xlsx` (ve HTML/XML tabanlı `.xls`) çalışma kitabının tüm sayfalarını satır listesi olarak yükler."""
    if not file_bytes:
        raise ValueError("Yüklenen dosya boş.")
    if len(file_bytes) > MAX_EXCEL_BYTES:
        raise ValueError("Excel dosyası izin verilen maksimum boyut sınırını (10 MB) aşıyor.")

    lower_name = (filename or "").strip().lower()
    if lower_name and not (
        lower_name.endswith(".xlsx")
        or lower_name.endswith(".xlsm")
        or lower_name.endswith(".xls")
    ):
        raise ValueError("Yalnızca Excel dosyaları (.xlsx veya .xls) desteklenmektedir.")

    if file_bytes.startswith(OLE2_MAGIC):
        raise ValueError(
            "Eski ikili .xls (Excel 97-2003) biçimi doğrudan okunamıyor. "
            "Lütfen dosyayı Excel'de 'Farklı Kaydet → Excel Çalışma Kitabı (.xlsx)' olarak kaydedip tekrar yükleyiniz."
        )

    # HTML / XML tabanlı .xls çıktıları (ZIP/PK başlığı yoksa kontrol et)
    if not file_bytes.startswith(b"PK"):
        head = file_bytes[:512].lstrip().lower()
        if b"<workbook" in head or b"schemas-microsoft-com:office:spreadsheet" in head:
            try:
                sheets = _read_spreadsheetml_xml(file_bytes)
                if sheets:
                    return sheets
            except ET.ParseError as exc:
                raise ValueError(f"XML Excel dosyası okunamadı: {exc}") from exc
        if b"<table" in head or b"<html" in head:
            parser = _SimpleHTMLTableParser()
            parser.feed(file_bytes.decode("utf-8", errors="replace"))
            if parser.rows:
                return {"Sayfa1": parser.rows}
        raise ValueError("Geçerli bir Excel (.xlsx) dosyası okunamadı. Lütfen dosyanın bozuk olmadığını kontrol ediniz.")

    try:
        wb_ro = load_workbook(io.BytesIO(file_bytes), data_only=True, read_only=True)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"Excel dosyası açılamadı: {exc}") from exc

    try:
        for name in wb_ro.sheetnames:
            ws_ro = wb_ro[name]
            if ws_ro.max_row is not None and ws_ro.max_row > MAX_EXCEL_ROWS:
                raise ValueError(
                    f"'{name}' sayfası izin verilen maksimum satır sınırını ({MAX_EXCEL_ROWS}) aşıyor."
                )
    finally:
        wb_ro.close()

    try:
        wb = load_workbook(io.BytesIO(file_bytes), data_only=True, read_only=False)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"Excel dosyası açılamadı: {exc}") from exc

    sheets: dict[str, list[list[Any]]] = {}
    try:
        for name in wb.sheetnames:
            ws = wb[name]
            rows: list[list[Any]] = []
            for row in ws.iter_rows(values_only=True):
                if len(rows) >= MAX_EXCEL_ROWS:
                    raise ValueError(
                        f"'{name}' sayfası izin verilen maksimum satır sınırını ({MAX_EXCEL_ROWS}) aşıyor."
                    )
                rows.append(list(row))
            _propagate_merged_cells(ws, rows)
            sheets[name] = rows
    finally:
        wb.close()

    if not sheets:
        raise ValueError("Excel dosyasında okunabilir çalışma sayfası bulunamadı.")
    return sheets


def _propagate_merged_cells(ws: Any, rows: list[list[Any]]) -> None:
    """Birleştirilmiş (`ws.merged_cells.ranges`) hücrelerin sol-üst değerini boş alt/yan hücrelere yayar.

    Tamamen boş alt satırları yapay olarak doldurmamak için dikey birleştirmelerde yalnızca
    en az bir verisi bulunan satırlara yayılım yapılır.
    """
    merged_ranges = list(getattr(ws, "merged_cells", None).ranges) if getattr(ws, "merged_cells", None) else []
    if not merged_ranges or not rows:
        return

    row_has_raw_data = [
        any(_cell_to_text(cell) != "" for cell in row)
        for row in rows
    ]

    for rng in merged_ranges:
        min_row, min_col, max_row, max_col = rng.min_row, rng.min_col, rng.max_row, rng.max_col
        if min_row < 1 or min_col < 1 or min_row > len(rows):
            continue
        top_row = rows[min_row - 1]
        if min_col > len(top_row):
            continue
        top_val = top_row[min_col - 1]
        if top_val is None or _cell_to_text(top_val) == "":
            continue

        row_end = min(max_row, len(rows))
        for r_idx in range(min_row - 1, row_end):
            # Dikey yayılımda tamamen boş dip/fazla satırlara yapay değer kopyalama
            if r_idx > (min_row - 1) and not row_has_raw_data[r_idx]:
                continue
            target_row = rows[r_idx]
            if len(target_row) < max_col:
                target_row.extend([None] * (max_col - len(target_row)))
            for c_idx in range(min_col - 1, max_col):
                if target_row[c_idx] is None or _cell_to_text(target_row[c_idx]) == "":
                    target_row[c_idx] = top_val


def is_summary_or_empty_row(row_values: list[Any]) -> bool:
    """Boş satırları, toplam/ara toplam ve dipnot satırlarını tespit eder."""
    non_empty = [_cell_to_text(c) for c in row_values if _cell_to_text(c) != ""]
    if not non_empty:
        return True

    first_norm = normalize_header_text(non_empty[0])
    if first_norm:
        for prefix in _SUMMARY_PREFIXES:
            if first_norm == prefix or first_norm.startswith(prefix + " ") or first_norm.startswith(prefix + ":"):
                return True

    # Birleştirilmiş Blok/Bandıl sütunları olsa bile ilk 4 dolu hücrede "TOPLAM" / "TOTAL" varsa filtrele
    exact_summary_tokens = (
        "toplam",
        "genel toplam",
        "ara toplam",
        "total",
        "grand total",
        "subtotal",
        "sub total",
    )
    for cell_txt in non_empty[1:5]:
        norm = normalize_header_text(cell_txt)
        if norm in exact_summary_tokens:
            return True

    return False


def _detect_header_row_index(rows: list[list[Any]]) -> int:
    """İlk 10 satır içinden başlık satırının 0-tabanlı indeksini tahmin eder."""
    all_known_tokens: set[str] = set()
    for syns in _SYNONYMS_COMMON.values():
        all_known_tokens.update(syns)

    best_idx = 0
    best_score = -1
    scan_limit = min(len(rows), 10)
    for idx in range(scan_limit):
        row = rows[idx]
        texts = [_cell_to_text(c) for c in row]
        non_empty = [t for t in texts if t != ""]
        if not non_empty:
            continue
        score = 0
        for t in non_empty:
            norm = normalize_header_text(t)
            if not norm:
                continue
            if norm in all_known_tokens:
                score += 10
            elif any(tok in norm for tok in ("blok", "block", "boy", "length", "yuksek", "height", "en", "width", "kalin", "thick", "cins", "material", "ton", "weight", "fiyat", "price", "adet", "qty", "kasa", "yuzey", "surface")):
                score += 5
            elif not re.fullmatch(r"[\d\.,\-\s]+", t):
                score += 1
        if score > best_score:
            best_score = score
            best_idx = idx
    return best_idx


def _extract_sheet_headers_and_rows(raw_rows: list[list[Any]]) -> tuple[int, list[str], list[tuple[int, list[Any]]]]:
    """Bir çalışma sayfasından başlık satırı indeksi, sütun başlıkları ve veri satırlarını çıkarır.

    Döndürülen veri satırları `(excel_row_num_1_based, row_values)` demetleridir.
    """
    if not raw_rows:
        return 0, [], []

    header_idx = _detect_header_row_index(raw_rows)
    header_row = raw_rows[header_idx]
    max_cols = max((len(r) for r in raw_rows[header_idx:]), default=len(header_row))
    # Tamamen boş sağ sütunları kırp
    effective_cols = 0
    for c_idx in range(max_cols):
        if any(
            c_idx < len(r) and _cell_to_text(r[c_idx]) != ""
            for r in raw_rows[header_idx:]
        ):
            effective_cols = c_idx + 1

    headers: list[str] = []
    for c_idx in range(effective_cols):
        raw_h = header_row[c_idx] if c_idx < len(header_row) else None
        h_text = _cell_to_text(raw_h)
        headers.append(h_text if h_text else f"Sütun {c_idx + 1}")

    data_rows: list[tuple[int, list[Any]]] = []
    for r_idx in range(header_idx + 1, len(raw_rows)):
        row = raw_rows[r_idx]
        padded = [row[c] if c < len(row) else None for c in range(effective_cols)]
        # Excel satır numarası 1-tabanlıdır
        data_rows.append((r_idx + 1, padded))

    return header_idx, headers, data_rows


def auto_map_columns(
    headers: list[str],
    kategori: str,
    *,
    mode: str = "stok",
) -> dict[str, int | None]:
    """Türkçe & İngilizce eş anlamlılara göre Excel sütun başlıklarını otomatik eşleştirir."""
    kat = (kategori or "PLAKA").strip().upper()
    field_defs = get_field_defs(kat, mode=mode)
    norm_headers = [normalize_header_text(h) for h in headers]

    mapping: dict[str, int | None] = {f["key"]: None for f in field_defs}
    used_cols: set[int] = set()

    def _synonyms_for(field_key: str) -> tuple[str, ...]:
        cat_override = _SYNONYMS_BY_CATEGORY.get(kat, {}).get(field_key)
        if cat_override is not None:
            return cat_override
        return _SYNONYMS_COMMON.get(field_key, ())

    # Geçiş 1: Tam başlık eşleşmesi (en yüksek güven)
    for fdef in field_defs:
        key = fdef["key"]
        syns = _synonyms_for(key)
        for col_idx, nh in enumerate(norm_headers):
            if col_idx in used_cols or not nh:
                continue
            if nh in syns:
                mapping[key] = col_idx
                used_cols.add(col_idx)
                break

    # Geçiş 2: Kısmi / kelime tabanlı eşleşme (uzun eş anlamlılara öncelik)
    for fdef in field_defs:
        key = fdef["key"]
        if mapping[key] is not None:
            continue
        syns = sorted((s for s in _synonyms_for(key) if len(s) >= 2), key=len, reverse=True)
        for col_idx, nh in enumerate(norm_headers):
            if col_idx in used_cols or not nh:
                continue
            tokens = set(nh.split())
            matched = False
            for syn in syns:
                if " " in syn:
                    if syn in nh:
                        matched = True
                        break
                else:
                    if syn in tokens or (len(syn) >= 4 and syn in nh):
                        matched = True
                        break
            if matched:
                mapping[key] = col_idx
                used_cols.add(col_idx)
                break

    return mapping


def inspect_excel_workbook(
    file_bytes: bytes,
    filename: str,
    *,
    default_kategori: str = "PLAKA",
    mode: str = "stok",
) -> dict[str, Any]:
    """Adım 1: Excel dosyasını okur; sayfa listesi, satır sayıları ve başlıkları döndürür."""
    raw_sheets = _load_raw_sheets(file_bytes, filename)
    sheets_info: list[dict[str, Any]] = []
    total_valid_rows = 0

    for sheet_name, raw_rows in raw_sheets.items():
        header_idx, headers, data_rows = _extract_sheet_headers_and_rows(raw_rows)
        non_summary_rows = [r for _, r in data_rows if not is_summary_or_empty_row(r)]
        row_count = len(non_summary_rows)
        total_valid_rows += row_count

        # Her kategori için otomatik eşleştirme önerilerini hazırla
        auto_maps: dict[str, dict[str, int | None]] = {}
        if mode == "uretim":
            auto_maps["PLAKA"] = auto_map_columns(headers, "PLAKA", mode="uretim")
        else:
            for kat in ("BLOK", "PLAKA", "EBATLI"):
                auto_maps[kat] = auto_map_columns(headers, kat, mode="stok")

        sheets_info.append(
            {
                "name": sheet_name,
                "header_row": header_idx + 1,
                "row_count": row_count,
                "headers": [{"index": i, "label": h} for i, h in enumerate(headers)],
                "auto_mappings": auto_maps,
            }
        )

    # En çok veri satırı olan ilk sayfayı varsayılan seç
    default_sheet = sheets_info[0]["name"]
    for sh in sheets_info:
        if sh["row_count"] > 0:
            default_sheet = sh["name"]
            break

    return {
        "filename": filename or "dosya.xlsx",
        "sheet_count": len(sheets_info),
        "total_rows": total_valid_rows,
        "default_sheet": default_sheet,
        "default_kategori": "PLAKA" if mode == "uretim" else default_kategori,
        "sheets": sheets_info,
        "field_defs": {
            "URETIM": URETIM_CUTTING_FIELD_DEFS,
            **EXCEL_FIELD_DEFS,
        },
    }


def parse_mapped_excel_rows(
    file_bytes: bytes,
    filename: str,
    *,
    sheet_name: str,
    kategori: str,
    mapping: dict[str, Any],
    default_kalinlik_cm: Decimal | None = None,
    default_birim_agirlik: Decimal | None = None,
    mode: str = "stok",
) -> dict[str, Any]:
    """Adım 3 & 4: Eşleştirilmiş sütunlara göre satırları Decimal hassasiyetinde ayrıştırır ve doğrular."""
    kat = "PLAKA" if mode == "uretim" else (kategori or "PLAKA").strip().upper()
    if kat not in EXCEL_FIELD_DEFS:
        raise ValueError(f"Desteklenmeyen ürün tipi: '{kat}'.")

    raw_sheets = _load_raw_sheets(file_bytes, filename)
    if sheet_name not in raw_sheets:
        if not sheet_name and raw_sheets:
            sheet_name = next(iter(raw_sheets.keys()))
        else:
            raise ValueError(f"'{sheet_name}' çalışma sayfası dosyada bulunamadı.")

    _, headers, data_rows = _extract_sheet_headers_and_rows(raw_sheets[sheet_name])
    field_defs = get_field_defs(kat, mode=mode)

    # Mapping indekslerini temiz int | None biçimine çevir
    clean_map: dict[str, int | None] = {}
    for fdef in field_defs:
        key = fdef["key"]
        raw_col = mapping.get(key)
        if raw_col is None or str(raw_col).strip() == "":
            clean_map[key] = None
        else:
            try:
                col_i = int(raw_col)
                clean_map[key] = col_i if 0 <= col_i < len(headers) else None
            except (TypeError, ValueError):
                clean_map[key] = None

    errors: list[str] = []
    # Zorunlu alan eşleştirme kontrolü
    for fdef in field_defs:
        if fdef["required"] and clean_map.get(fdef["key"]) is None:
            errors.append(f"'{fdef['label']}' zorunlu alanı için bir Excel sütunu eşleştirilmelidir.")

    if errors:
        return {
            "sheet_name": sheet_name,
            "kategori": kat,
            "rows": [],
            "preview_rows": [],
            "errors": errors,
            "skipped_count": 0,
            "summary": {
                "valid_count": 0,
                "error_count": len(errors),
                "skipped_count": 0,
                "total_adet": 0,
                "total_m2": "0,000",
                "total_m2_raw": "0.000",
                "total_m3": "0,000",
                "total_m3_raw": "0.000",
                "total_ton": "0,000",
                "total_ton_raw": "0.000",
                "detected_blok_nos": [],
                "single_blok_no": "",
            },
        }

    def _get_cell(row_vals: list[Any], field_key: str) -> Any:
        col_i = clean_map.get(field_key)
        if col_i is None or col_i >= len(row_vals):
            return None
        return row_vals[col_i]

    parsed_rows: list[dict[str, Any]] = []
    skipped_count = 0
    total_adet = 0
    total_m2 = Decimal("0.000")
    total_m3 = Decimal("0.000")
    total_ton = Decimal("0.000")

    fallback_kal = default_kalinlik_cm if default_kalinlik_cm and default_kalinlik_cm > 0 else Decimal("2.00")

    for excel_row_num, row_vals in data_rows:
        if is_summary_or_empty_row(row_vals):
            skipped_count += 1
            continue

        # Eşleştirilen tüm hücreler boşsa satırı dipnot/boş olarak atla
        mapped_non_empty = [
            _cell_to_text(_get_cell(row_vals, f["key"]))
            for f in field_defs
            if clean_map.get(f["key"]) is not None
        ]
        if not any(v != "" for v in mapped_non_empty):
            skipped_count += 1
            continue

        row_errors: list[str] = []
        rec: dict[str, Any] = {
            "excel_row": excel_row_num,
            "kategori": kat,
        }

        if kat == "BLOK":
            blok_no = _cell_to_text(_get_cell(row_vals, "blok_no")).strip()
            if not blok_no:
                row_errors.append("Blok No boş olamaz.")

            boy_cm = yukseklik_cm = en_cm = None
            for fkey, flbl in (
                ("boy_cm", "Boy (cm)"),
                ("yukseklik_cm", "Yükseklik (cm)"),
                ("en_cm", "En (cm)"),
            ):
                try:
                    val = _parse_excel_decimal(_get_cell(row_vals, fkey), decimals=2)
                    if val is None or val <= Decimal("0.00"):
                        row_errors.append(f"{flbl} sıfırdan büyük olmalıdır.")
                    if fkey == "boy_cm":
                        boy_cm = val
                    elif fkey == "yukseklik_cm":
                        yukseklik_cm = val
                    else:
                        en_cm = val
                except ValueError as exc:
                    row_errors.append(f"{flbl}: {exc}")

            tonaj: Decimal | None = None
            try:
                tonaj = _parse_excel_decimal(_get_cell(row_vals, "tonaj"), decimals=3)
                if tonaj is not None and tonaj <= Decimal("0.000"):
                    tonaj = None
            except ValueError as exc:
                row_errors.append(f"Tonaj: {exc}")

            alis_fiyati: Decimal | None = None
            try:
                alis_fiyati = _parse_excel_decimal(_get_cell(row_vals, "alis_fiyati"), decimals=2)
            except ValueError as exc:
                row_errors.append(f"Alış Fiyatı: {exc}")

            if row_errors:
                errors.append(f"Satır {excel_row_num}: " + " ".join(row_errors))
                continue

            assert boy_cm is not None and yukseklik_cm is not None and en_cm is not None
            hacim_m3 = ((boy_cm * yukseklik_cm * en_cm) / Decimal("1000000")).quantize(
                QTY_QUANT, rounding=ROUND_HALF_UP
            )
            eff_tonaj = tonaj
            if eff_tonaj is None and default_birim_agirlik and default_birim_agirlik > 0:
                eff_tonaj = (hacim_m3 * default_birim_agirlik).quantize(
                    QTY_QUANT, rounding=ROUND_HALF_UP
                )

            rec.update(
                {
                    "blok_no": blok_no,
                    "boy_cm": boy_cm,
                    "yukseklik_cm": yukseklik_cm,
                    "en_cm": en_cm,
                    "hacim_m3": hacim_m3,
                    "tonaj": eff_tonaj,
                    "cinsi": _cell_to_text(_get_cell(row_vals, "cinsi")),
                    "alis_fiyati": alis_fiyati,
                    "aciklama": _cell_to_text(_get_cell(row_vals, "aciklama")),
                    "adet": 1,
                }
            )
            total_adet += 1
            total_m3 = (total_m3 + hacim_m3).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
            if eff_tonaj is not None:
                total_ton = (total_ton + eff_tonaj).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)

        elif kat == "PLAKA":
            boy_cm = yukseklik_cm = None
            for fkey, flbl in (("boy_cm", "Boy (cm)"), ("yukseklik_cm", "Yükseklik (cm)")):
                try:
                    val = _parse_excel_decimal(_get_cell(row_vals, fkey), decimals=2)
                    if val is None or val <= Decimal("0.00"):
                        row_errors.append(f"{flbl} sıfırdan büyük olmalıdır.")
                    if fkey == "boy_cm":
                        boy_cm = val
                    else:
                        yukseklik_cm = val
                except ValueError as exc:
                    row_errors.append(f"{flbl}: {exc}")

            kalinlik_cm: Decimal | None = None
            try:
                kalinlik_cm = _parse_excel_decimal(_get_cell(row_vals, "kalinlik_cm"), decimals=2)
                if kalinlik_cm is not None and kalinlik_cm <= Decimal("0.00"):
                    row_errors.append("Kalınlık (cm) sıfırdan büyük olmalıdır.")
            except ValueError as exc:
                row_errors.append(f"Kalınlık (cm): {exc}")
            eff_kal = kalinlik_cm if kalinlik_cm is not None else fallback_kal

            adet = 1
            if clean_map.get("adet") is not None:
                try:
                    parsed_adet = _parse_excel_int(_get_cell(row_vals, "adet"))
                    if parsed_adet is not None:
                        if parsed_adet <= 0 or parsed_adet > 500:
                            row_errors.append("Adet 1 ile 500 arasında olmalıdır.")
                        else:
                            adet = parsed_adet
                except ValueError as exc:
                    row_errors.append(f"Adet: {exc}")

            alis_fiyati = None
            if mode != "uretim":
                try:
                    alis_fiyati = _parse_excel_decimal(_get_cell(row_vals, "alis_fiyati"), decimals=2)
                except ValueError as exc:
                    row_errors.append(f"Alış Fiyatı: {exc}")

            if row_errors:
                errors.append(f"Satır {excel_row_num}: " + " ".join(row_errors))
                continue

            assert boy_cm is not None and yukseklik_cm is not None
            single_m2 = ((boy_cm * yukseklik_cm) / Decimal("10000")).quantize(
                QTY_QUANT, rounding=ROUND_HALF_UP
            )
            row_m2 = (single_m2 * Decimal(adet)).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)

            rec.update(
                {
                    "blok_no": _cell_to_text(_get_cell(row_vals, "blok_no")) if mode != "uretim" else "",
                    "boy_cm": boy_cm,
                    "yukseklik_cm": yukseklik_cm,
                    "kalinlik_cm": eff_kal,
                    "adet": adet,
                    "single_m2": single_m2,
                    "row_m2": row_m2,
                    "yuzey_islemi": _cell_to_text(_get_cell(row_vals, "yuzey_islemi")) if mode != "uretim" else "",
                    "cinsi": _cell_to_text(_get_cell(row_vals, "cinsi")) if mode != "uretim" else "",
                    "alis_fiyati": alis_fiyati,
                    "aciklama": _cell_to_text(_get_cell(row_vals, "aciklama")),
                }
            )
            total_adet += adet
            total_m2 = (total_m2 + row_m2).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
            total_m3 = (total_m3 + (row_m2 * (eff_kal / Decimal("100")))).quantize(
                QTY_QUANT, rounding=ROUND_HALF_UP
            )

        elif kat == "EBATLI":
            boy_cm = en_cm = None
            for fkey, flbl in (("boy_cm", "Boy (cm)"), ("en_cm", "En (cm)")):
                try:
                    val = _parse_excel_decimal(_get_cell(row_vals, fkey), decimals=2)
                    if val is None or val <= Decimal("0.00"):
                        row_errors.append(f"{flbl} sıfırdan büyük olmalıdır.")
                    if fkey == "boy_cm":
                        boy_cm = val
                    else:
                        en_cm = val
                except ValueError as exc:
                    row_errors.append(f"{flbl}: {exc}")

            kalinlik_cm = None
            try:
                kalinlik_cm = _parse_excel_decimal(_get_cell(row_vals, "kalinlik_cm"), decimals=2)
                if kalinlik_cm is not None and kalinlik_cm <= Decimal("0.00"):
                    row_errors.append("Kalınlık (cm) sıfırdan büyük olmalıdır.")
            except ValueError as exc:
                row_errors.append(f"Kalınlık (cm): {exc}")
            eff_kal = kalinlik_cm if kalinlik_cm is not None else fallback_kal

            adet_val: int | None = None
            try:
                adet_val = _parse_excel_int(_get_cell(row_vals, "adet"))
                if adet_val is None or adet_val <= 0:
                    row_errors.append("Adet sıfırdan büyük bir tam sayı olmalıdır.")
            except ValueError as exc:
                row_errors.append(f"Adet: {exc}")

            alis_fiyati = None
            try:
                alis_fiyati = _parse_excel_decimal(_get_cell(row_vals, "alis_fiyati"), decimals=2)
            except ValueError as exc:
                row_errors.append(f"Alış Fiyatı: {exc}")

            if row_errors:
                errors.append(f"Satır {excel_row_num}: " + " ".join(row_errors))
                continue

            assert boy_cm is not None and en_cm is not None and adet_val is not None
            row_m2 = ((boy_cm * en_cm * Decimal(adet_val)) / Decimal("10000")).quantize(
                QTY_QUANT, rounding=ROUND_HALF_UP
            )

            rec.update(
                {
                    "kasa_no": _cell_to_text(_get_cell(row_vals, "kasa_no")),
                    "boy_cm": boy_cm,
                    "en_cm": en_cm,
                    "kalinlik_cm": eff_kal,
                    "adet": adet_val,
                    "row_m2": row_m2,
                    "yuzey_islemi": _cell_to_text(_get_cell(row_vals, "yuzey_islemi")),
                    "cinsi": _cell_to_text(_get_cell(row_vals, "cinsi")),
                    "alis_fiyati": alis_fiyati,
                    "aciklama": _cell_to_text(_get_cell(row_vals, "aciklama")),
                }
            )
            total_adet += adet_val
            total_m2 = (total_m2 + row_m2).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)

        parsed_rows.append(rec)

    # İlk 5 geçerli satırı istemci önizlemesi için serileştir
    preview_rows: list[dict[str, Any]] = []
    for r in parsed_rows[:5]:
        if kat == "BLOK":
            preview_rows.append(
                {
                    "excel_row": r["excel_row"],
                    "kod": r["blok_no"],
                    "olcu": f"{format_tr_number(r['boy_cm'], 0)} × {format_tr_number(r['yukseklik_cm'], 0)} × {format_tr_number(r['en_cm'], 0)} cm",
                    "adet": "1",
                    "miktar": f"{format_tr_number(r['hacim_m3'], 3)} m³"
                    + (f" / {format_tr_number(r['tonaj'], 3)} ton" if r.get("tonaj") else ""),
                    "cinsi": r.get("cinsi") or "— (ortak)",
                    "yuzey": "HAM",
                    "fiyat": format_tr_number(r["alis_fiyati"], 2) if r.get("alis_fiyati") is not None else "— (ortak)",
                    "aciklama": r.get("aciklama") or "",
                }
            )
        elif kat == "PLAKA":
            preview_rows.append(
                {
                    "excel_row": r["excel_row"],
                    "kod": r.get("blok_no") or "— (ortak)",
                    "olcu": f"{format_tr_number(r['boy_cm'], 0)} × {format_tr_number(r['yukseklik_cm'], 0)} × {format_tr_number(r['kalinlik_cm'], 1)} cm",
                    "adet": str(r["adet"]),
                    "miktar": f"{format_tr_number(r['row_m2'], 3)} m²",
                    "cinsi": r.get("cinsi") or "— (ortak)",
                    "yuzey": r.get("yuzey_islemi") or "— (ortak)",
                    "fiyat": format_tr_number(r["alis_fiyati"], 2) if r.get("alis_fiyati") is not None else "— (ortak)",
                    "aciklama": r.get("aciklama") or "",
                }
            )
        else:
            preview_rows.append(
                {
                    "excel_row": r["excel_row"],
                    "kod": r.get("kasa_no") or "— (otomatik)",
                    "olcu": f"{format_tr_number(r['boy_cm'], 0)} × {format_tr_number(r['en_cm'], 0)} × {format_tr_number(r['kalinlik_cm'], 1)} cm",
                    "adet": str(r["adet"]),
                    "miktar": f"{format_tr_number(r['row_m2'], 3)} m²",
                    "cinsi": r.get("cinsi") or "— (ortak)",
                    "yuzey": r.get("yuzey_islemi") or "— (ortak)",
                    "fiyat": format_tr_number(r["alis_fiyati"], 2) if r.get("alis_fiyati") is not None else "— (ortak)",
                    "aciklama": r.get("aciklama") or "",
                }
            )

    # Geçerli satırlarda tespit edilen benzersiz Blok No listesi (Adım 3 -> Adım 4 otomatik doldurma için)
    detected_blok_nos: list[str] = []
    seen_blok_nos: set[str] = set()
    for r in parsed_rows:
        bn = (r.get("blok_no") or "").strip().upper()
        if bn and bn not in seen_blok_nos:
            seen_blok_nos.add(bn)
            detected_blok_nos.append(bn)
    single_blok_no = detected_blok_nos[0] if len(detected_blok_nos) == 1 else ""

    return {
        "sheet_name": sheet_name,
        "kategori": kat,
        "rows": parsed_rows,
        "preview_rows": preview_rows,
        "errors": errors,
        "skipped_count": skipped_count,
        "summary": {
            "valid_count": len(parsed_rows),
            "error_count": len(errors),
            "skipped_count": skipped_count,
            "total_adet": total_adet,
            "total_m2": format_tr_number(total_m2, 3),
            "total_m2_raw": str(total_m2),
            "total_m3": format_tr_number(total_m3, 3),
            "total_m3_raw": str(total_m3),
            "total_ton": format_tr_number(total_ton, 3),
            "total_ton_raw": str(total_ton),
            "detected_blok_nos": detected_blok_nos,
            "single_blok_no": single_blok_no,
        },
    }


def parse_optional_start_slab_number(raw_val: Any) -> tuple[int | None, list[str]]:
    """Excel içe aktarmada opsiyonel başlangıç plaka numarasını (boş -> None, 0 destekli) ayrıştırır."""
    text = (str(raw_val) if raw_val is not None else "").strip()
    if text == "":
        return None, []
    try:
        num = int(text)
    except ValueError:
        return None, [f"Başlangıç Plaka No geçerli bir tam sayı olmalıdır ('{text}')."]
    if num < 0:
        return None, ["Başlangıç Plaka No negatif olamaz (en az 0 giriniz)."]
    return num, []


def parse_excluded_slab_numbers_csv(raw_val: Any) -> tuple[set[int], str | None, list[str]]:
    """Virgülle ayrılmış hariç tutulacak plaka numaralarını (örn. '5, 7, 8') tam sayı kümesine çevirir."""
    text = (str(raw_val) if raw_val is not None else "").strip()
    if not text:
        return set(), None, []

    tokens = [tok.strip() for tok in re.split(r"[,;\s]+", text) if tok.strip()]
    excluded: set[int] = set()
    errors: list[str] = []
    for tok in tokens:
        if not re.fullmatch(r"-?\d+", tok):
            errors.append(
                f"Hariç tutulacak plaka numarası geçersiz: '{tok}' (yalnızca virgülle ayrılmış tam sayılar giriniz)."
            )
            continue
        val = int(tok)
        if val < 0:
            errors.append(f"Hariç tutulacak plaka numarası negatif olamaz: '{tok}'.")
            continue
        excluded.add(val)

    if errors or not excluded:
        return set(), None, errors
    normalized = ", ".join(str(n) for n in sorted(excluded))
    return excluded, normalized, []
