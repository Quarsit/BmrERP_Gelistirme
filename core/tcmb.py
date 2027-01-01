"""TCMB XML Döviz Kurları Otomasyon Servisi (01.01.2019'dan bugüne + Tatil Önbelleği)."""

from __future__ import annotations

import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.database import SessionLocal, safe_commit
from core.models import RATE_QUANT, DovizBosGunler, DovizKurlari

TCMB_START_DATE = date(2019, 1, 1)
TCMB_TODAY_URL = "https://www.tcmb.gov.tr/kurlar/today.xml"
TCMB_USER_AGENT = "MermerERP-TCMB-Sync/1.0 (+https://mermererp.local)"


class TcmbNotFoundError(Exception):
    """TCMB'de belirtilen tarih için kur bülteni yayımlanmamış (HTTP 404)."""


class TcmbFetchError(Exception):
    """Geçici ağ veya sunucu hatası (önbelleğe alınmamalı)."""


def build_tcmb_archive_url(target_date: date) -> str:
    """Belirtilen tarih için TCMB resmi XML arşiv URL'ini üretir."""
    return f"https://www.tcmb.gov.tr/kurlar/{target_date.strftime('%Y%m')}/{target_date.strftime('%d%m%Y')}.xml"


def _parse_rate_decimal(text: str | None) -> Decimal | None:
    if not text or not text.strip():
        return None
    try:
        val = Decimal(text.strip().replace(",", "."))
    except InvalidOperation:
        return None
    if val <= Decimal("0"):
        return None
    return val.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)


def parse_tcmb_xml(xml_bytes: bytes, fallback_date: date | None = None) -> dict[str, Any]:
    """TCMB XML içeriğinden USD ve EUR Döviz Alış/Satış kurlarını 4 ondalık Decimal olarak ayrıştırır."""
    root = ET.fromstring(xml_bytes)

    bulletin_date = fallback_date
    tarih_attr = (root.attrib.get("Tarih") or "").strip()
    if tarih_attr:
        try:
            bulletin_date = datetime.strptime(tarih_attr, "%d.%m.%Y").date()
        except ValueError:
            pass

    rates: dict[str, dict[str, Decimal | None]] = {}
    for currency in root.findall("Currency"):
        code = (currency.attrib.get("CurrencyCode") or currency.attrib.get("Kod") or "").strip().upper()
        if code in ("USD", "EUR"):
            buying = _parse_rate_decimal(currency.findtext("ForexBuying"))
            selling = _parse_rate_decimal(currency.findtext("ForexSelling"))
            rates[code] = {"alis": buying, "satis": selling}

    usd = rates.get("USD", {})
    eur = rates.get("EUR", {})
    if not (usd.get("alis") and usd.get("satis") and eur.get("alis") and eur.get("satis")):
        raise TcmbNotFoundError("XML içinde geçerli USD/EUR kurları bulunamadı.")

    if bulletin_date is None:
        raise TcmbFetchError("TCMB XML bülten tarihi ayrıştırılamadı.")

    return {
        "tarih": bulletin_date,
        "usd_alis": usd["alis"],
        "usd_satis": usd["satis"],
        "eur_alis": eur["alis"],
        "eur_satis": eur["satis"],
    }


def fetch_url_bytes(url: str, timeout: float = 10.0) -> bytes:
    """TCMB XML adresinden ham bayt verisi indirir (404 ve ağ hatalarını ayırır)."""
    req = urllib.request.Request(url, headers={"User-Agent": TCMB_USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 404:
                raise TcmbNotFoundError(f"404: {url}")
            return resp.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise TcmbNotFoundError(f"404: {url}") from exc
        raise TcmbFetchError(f"HTTP {exc.code}: {url}") from exc
    except urllib.error.URLError as exc:
        raise TcmbFetchError(f"Ağ hatası ({url}): {exc.reason}") from exc
    except TimeoutError as exc:
        raise TcmbFetchError(f"Zaman aşımı ({url})") from exc


def fetch_latest_tcmb_date(fetcher: Callable[[str], bytes] = fetch_url_bytes) -> tuple[date | None, dict[str, Any] | None]:
    """TCMB today.xml üzerinden yayımlanmış en son gerçek iş günü tarihini ve kurunu alır."""
    try:
        raw = fetcher(TCMB_TODAY_URL)
        parsed = parse_tcmb_xml(raw)
        return parsed["tarih"], parsed
    except Exception:  # noqa: BLE001
        return None, None


def _fetch_single_day(
    target_date: date,
    fetcher: Callable[[str], bytes],
) -> tuple[date, str, dict[str, Any] | None]:
    """Tek bir gün için TCMB sorgusu yapar. Dönüş: (tarih, 'ok'|'holiday'|'error', payload)."""
    url = build_tcmb_archive_url(target_date)
    try:
        raw = fetcher(url)
        parsed = parse_tcmb_xml(raw, fallback_date=target_date)
        # Arşiv URL'i istenen tarihe karşılık gelir; tarihi hedef günle hizala
        parsed["tarih"] = target_date
        return target_date, "ok", parsed
    except TcmbNotFoundError:
        return target_date, "holiday", None
    except Exception:  # noqa: BLE001
        return target_date, "error", None


def sync_tcmb_rates(
    session: Session | None = None,
    *,
    start_date: date = TCMB_START_DATE,
    end_date: date | None = None,
    fetcher: Callable[[str], bytes] = fetch_url_bytes,
    max_workers: int = 8,
    use_today_ceiling: bool = True,
) -> dict[str, Any]:
    """start_date ile end_date arasındaki eksik iş günlerini TCMB'den çekip veritabanına kaydeder.

    - Zaten `doviz_kurlari` veya `doviz_bos_gunler` tablosunda bulunan günler tekrar sorgulanmaz.
    - Hafta sonları HTTP isteği atılmadan `doviz_bos_gunler` önbelleğine yazılır.
    - HTTP 404 dönen resmi tatiller `doviz_bos_gunler` tablosuna eklenir.
    - Geçici ağ/sunucu hataları önbelleğe yazılmaz; sonraki çalışmada yeniden denenir.
    """
    requested_end = end_date or date.today()
    latest_published_date: date | None = None
    today_payload: dict[str, Any] | None = None

    if use_today_ceiling:
        latest_published_date, today_payload = fetch_latest_tcmb_date(fetcher=fetcher)
        if latest_published_date is not None and latest_published_date < requested_end:
            effective_end = latest_published_date
        else:
            effective_end = requested_end
    else:
        effective_end = requested_end

    if start_date > effective_end:
        return {
            "start_date": start_date.isoformat(),
            "end_date": effective_end.isoformat(),
            "added_business_days": 0,
            "cached_holidays": 0,
            "cached_weekends": 0,
            "skipped_existing": 0,
            "failed_days": 0,
        }

    own_session = session is None
    db = SessionLocal() if own_session else session

    try:
        existing_rates = set(db.scalars(select(DovizKurlari.tarih)).all())
        existing_empty = set(db.scalars(select(DovizBosGunler.tarih)).all())
        known_dates = existing_rates | existing_empty

        # today.xml'den gelen güncel bülteni hemen değerlendir (ekstra istek gerekmez)
        added_business_days = 0
        cached_holidays = 0
        cached_weekends = 0
        skipped_existing = 0
        failed_days = 0

        if (
            today_payload is not None
            and start_date <= today_payload["tarih"] <= effective_end
            and today_payload["tarih"] not in known_dates
        ):
            kur = DovizKurlari(
                tarih=today_payload["tarih"],
                usd_alis=today_payload["usd_alis"],
                usd_satis=today_payload["usd_satis"],
                eur_alis=today_payload["eur_alis"],
                eur_satis=today_payload["eur_satis"],
            )
            kur.validate_rates()
            db.add(kur)
            known_dates.add(today_payload["tarih"])
            added_business_days += 1

        weekdays_to_fetch: list[date] = []
        cursor = start_date
        while cursor <= effective_end:
            if cursor in known_dates:
                skipped_existing += 1
            elif cursor.weekday() >= 5:
                db.add(DovizBosGunler(tarih=cursor, neden="HAFTA SONU"))
                known_dates.add(cursor)
                cached_weekends += 1
            else:
                weekdays_to_fetch.append(cursor)
            cursor += timedelta(days=1)

        if cached_weekends > 0 or added_business_days > 0:
            ok, err = safe_commit(db)
            if not ok:
                raise RuntimeError(err or "Hafta sonu önbellek kaydı başarısız.")

        # Eksik hafta içi günlerini en yeniden en eskiye sıralayarak paralel sorgula;
        # böylece arka plan senkronizasyonu sürerken bile güncel tarihlerde ara boşluk oluşmaz.
        if weekdays_to_fetch:
            weekdays_to_fetch.reverse()
            pending_count = 0
            worker_count = max(1, min(max_workers, len(weekdays_to_fetch)))
            with ThreadPoolExecutor(max_workers=worker_count) as pool:
                future_map = {
                    pool.submit(_fetch_single_day, day, fetcher): day for day in weekdays_to_fetch
                }
                for future in as_completed(future_map):
                    day, status, payload = future.result()
                    if status == "ok" and payload is not None:
                        kur = DovizKurlari(
                            tarih=day,
                            usd_alis=payload["usd_alis"],
                            usd_satis=payload["usd_satis"],
                            eur_alis=payload["eur_alis"],
                            eur_satis=payload["eur_satis"],
                        )
                        kur.validate_rates()
                        db.add(kur)
                        added_business_days += 1
                        pending_count += 1
                    elif status == "holiday":
                        # Bugünün henüz açıklanmamış bülteni değilse tatil önbelleğine yaz
                        if latest_published_date is None or day <= latest_published_date:
                            db.add(DovizBosGunler(tarih=day, neden="RESMİ TATİL / KUR YOK"))
                            cached_holidays += 1
                            pending_count += 1
                    else:
                        failed_days += 1

                    if pending_count >= 100:
                        ok, err = safe_commit(db)
                        if not ok:
                            raise RuntimeError(err or "TCMB toplu kayıt hatası.")
                        pending_count = 0

            if pending_count > 0:
                ok, err = safe_commit(db)
                if not ok:
                    raise RuntimeError(err or "TCMB son paket kaydı başarısız.")

        return {
            "start_date": start_date.isoformat(),
            "end_date": effective_end.isoformat(),
            "added_business_days": added_business_days,
            "cached_holidays": cached_holidays,
            "cached_weekends": cached_weekends,
            "skipped_existing": skipped_existing,
            "failed_days": failed_days,
        }
    finally:
        if own_session:
            db.close()


# --- Arka Plan Senkronizasyon Durum Yönetimi (Uygulama Açılışı ve UI Tetiklemesi) ---

_sync_lock = threading.Lock()
_sync_state: dict[str, Any] = {
    "running": False,
    "last_result": None,
    "last_error": None,
    "last_finished_at": None,
}


def get_tcmb_sync_status() -> dict[str, Any]:
    """Arka plan TCMB senkronizasyonunun anlık durumunu döndürür."""
    with _sync_lock:
        return dict(_sync_state)


def start_background_tcmb_sync(
    *,
    start_date: date = TCMB_START_DATE,
    end_date: date | None = None,
) -> bool:
    """TCMB senkronizasyonunu bloklamadan arka plan thread'inde başlatır.

    Zaten çalışıyorsa False döndürür (çift çalışmayı önler).
    """
    with _sync_lock:
        if _sync_state["running"]:
            return False
        _sync_state["running"] = True
        _sync_state["last_error"] = None

    def _runner() -> None:
        try:
            result = sync_tcmb_rates(start_date=start_date, end_date=end_date)
            with _sync_lock:
                _sync_state["last_result"] = result
                _sync_state["last_finished_at"] = datetime.now().strftime("%d.%m.%Y %H:%M")
        except Exception as exc:  # noqa: BLE001
            with _sync_lock:
                _sync_state["last_error"] = str(exc)
        finally:
            with _sync_lock:
                _sync_state["running"] = False

    thread = threading.Thread(target=_runner, name="mermererp-tcmb-sync", daemon=True)
    thread.start()
    return True


KUR_ARAMA_GUN_SINIRI = 10
KUR_TURLERI: tuple[str, ...] = ("alis", "satis")
TCMB_DESTEKLENEN_PARA_BIRIMLERI: frozenset[str] = frozenset(
    {
        "USD", "EUR", "GBP", "AUD", "DKK", "CHF", "SEK", "CAD", "KWD", "NOK", "SAR",
        "JPY", "BGN", "RON", "RUB", "CNY", "PKR", "QAR", "KRW", "AZN", "AED",
    }
)
KUR_BULUNAMADI_MESAJI = "Bu tarih ve para birimi için TCMB kuru bulunamadı"


class KurBulunamadiError(ValueError):
    """Belirtilen tarih ve para birimi için (en fazla 10 gün geriye dönük) TCMB kuru bulunamadı."""


class DesteklenmeyenParaBirimiError(KurBulunamadiError):
    """TCMB kur bülteninde bulunmayan / desteklenmeyen para birimi kodu."""


_DIGER_KUR_ONBELLEK_MAX_SIZE = 512
_DIGER_KUR_ONBELLEK_TTL_SECONDS = 6 * 3600.0
_diger_kur_onbellek_lock = threading.Lock()
_diger_kur_onbellek: dict[tuple[date, str], tuple[Decimal, Decimal]] = {}
_diger_kur_onbellek_ts: dict[tuple[date, str], float] = {}


def _get_cached_diger_kur(key: tuple[date, str]) -> tuple[Decimal, Decimal] | None:
    now = time.monotonic()
    with _diger_kur_onbellek_lock:
        rates = _diger_kur_onbellek.get(key)
        if rates is None:
            _diger_kur_onbellek_ts.pop(key, None)
            return None
        ts = _diger_kur_onbellek_ts.get(key)
        if ts is not None and (now - ts) > _DIGER_KUR_ONBELLEK_TTL_SECONDS:
            _diger_kur_onbellek.pop(key, None)
            _diger_kur_onbellek_ts.pop(key, None)
            return None
        return rates


def _set_cached_diger_kur(key: tuple[date, str], rates: tuple[Decimal, Decimal]) -> None:
    now = time.monotonic()
    with _diger_kur_onbellek_lock:
        if len(_diger_kur_onbellek) >= _DIGER_KUR_ONBELLEK_MAX_SIZE and key not in _diger_kur_onbellek:
            expired = [
                k
                for k, ts in _diger_kur_onbellek_ts.items()
                if (now - ts) > _DIGER_KUR_ONBELLEK_TTL_SECONDS
            ]
            for k in expired:
                _diger_kur_onbellek.pop(k, None)
                _diger_kur_onbellek_ts.pop(k, None)
            if len(_diger_kur_onbellek) >= _DIGER_KUR_ONBELLEK_MAX_SIZE:
                oldest_key = min(
                    _diger_kur_onbellek.keys(),
                    key=lambda k: _diger_kur_onbellek_ts.get(k, 0.0),
                )
                _diger_kur_onbellek.pop(oldest_key, None)
                _diger_kur_onbellek_ts.pop(oldest_key, None)
        _diger_kur_onbellek[key] = rates
        _diger_kur_onbellek_ts[key] = now


def normalize_kur_turu(kur_turu: str | None) -> str:
    """Kur türünü ``alis`` / ``satis`` olarak doğrular (boşsa ``satis``)."""
    val = (kur_turu or "satis").strip().lower()
    val = {"döviz alış": "alis", "döviz satış": "satis", "satış": "satis", "alış": "alis"}.get(val, val)
    if val not in KUR_TURLERI:
        raise ValueError("Kur türü 'alis' veya 'satis' olmalıdır.")
    return val


def _kur_arama_baslangici(target_date: date) -> date:
    return target_date - timedelta(days=KUR_ARAMA_GUN_SINIRI)


def _find_kur_row(session: Session, target_date: date) -> DovizKurlari | None:
    """Hedef gün ve ondan en fazla 10 gün öncesi içindeki en yakın kur kaydını döndürür (ileri tarihli kur yok)."""
    return session.scalar(
        select(DovizKurlari)
        .where(
            DovizKurlari.tarih <= target_date,
            DovizKurlari.tarih >= _kur_arama_baslangici(target_date),
        )
        .order_by(DovizKurlari.tarih.desc())
        .limit(1)
    )


def _parse_currency_rates(xml_bytes: bytes, code: str) -> tuple[Decimal, Decimal] | None:
    root = ET.fromstring(xml_bytes)
    for currency in root.findall("Currency"):
        cur_code = (currency.attrib.get("CurrencyCode") or currency.attrib.get("Kod") or "").strip().upper()
        if cur_code != code:
            continue
        unit_raw = (currency.findtext("Unit") or "1").strip()
        try:
            unit = Decimal(unit_raw) if unit_raw else Decimal("1")
        except InvalidOperation:
            unit = Decimal("1")
        if unit <= Decimal("0"):
            unit = Decimal("1")
        buying = _parse_rate_decimal(currency.findtext("ForexBuying"))
        selling = _parse_rate_decimal(currency.findtext("ForexSelling"))
        if buying and selling:
            if unit != Decimal("1"):
                buying = (buying / unit).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
                selling = (selling / unit).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
            return buying, selling
    return None


def _fetch_other_currency_rate(
    target_date: date,
    code: str,
    fetcher: Callable[[str], bytes],
    *,
    use_cache: bool = True,
) -> tuple[Decimal, Decimal, date]:
    """USD/EUR dışı para birimleri için TCMB arşiv XML'inden (max 10 gün geriye) alış/satış kurunu çeker."""
    for offset in range(KUR_ARAMA_GUN_SINIRI + 1):
        day = target_date - timedelta(days=offset)
        if use_cache:
            cached = _get_cached_diger_kur((day, code))
            if cached is not None:
                return cached[0], cached[1], day
        if day.weekday() >= 5 or day < TCMB_START_DATE:
            continue
        try:
            raw = fetcher(build_tcmb_archive_url(day))
        except TcmbNotFoundError:
            continue
        except TcmbFetchError as exc:
            raise KurBulunamadiError(f"{KUR_BULUNAMADI_MESAJI} (TCMB erişim hatası: {exc})") from exc
        try:
            rates = _parse_currency_rates(raw, code)
        except ET.ParseError:
            rates = None
        if rates is not None:
            if use_cache:
                _set_cached_diger_kur((day, code), rates)
            return rates[0], rates[1], day
    raise KurBulunamadiError(f"{KUR_BULUNAMADI_MESAJI} ({code}, {target_date.strftime('%d.%m.%Y')})")


def get_tcmb_rate_for_date(
    session: Session,
    target_date: date,
    para_birimi: str,
    kur_turu: str = "satis",
    *,
    fetcher: Callable[[str], bytes] | None = None,
) -> tuple[Decimal, date]:
    """Belirtilen tarih (veya en fazla 10 gün önceki en yakın iş günü) için TCMB Döviz Alış/Satış kurunu döndürür.

    - ``kur_turu``: ``"satis"`` (varsayılan, geriye uyumlu) veya ``"alis"``.
    - Kur bulunamazsa asla ``1.0`` dönmez; ``KurBulunamadiError`` fırlatılır.
    - Hedef günden sonraki (ileri tarihli) kur asla kullanılmaz.
    - Desteklenmeyen para birimi ``DesteklenmeyenParaBirimiError`` ile reddedilir.
    """
    pb = (para_birimi or "TRY").strip().upper()
    turu = normalize_kur_turu(kur_turu)
    if pb == "TRY":
        return Decimal("1.0000"), target_date
    if pb not in TCMB_DESTEKLENEN_PARA_BIRIMLERI:
        raise DesteklenmeyenParaBirimiError(f"Desteklenmeyen para birimi: {pb}")

    if pb in ("USD", "EUR"):
        kur = _find_kur_row(session, target_date)
        if kur is None:
            raise KurBulunamadiError(
                f"{KUR_BULUNAMADI_MESAJI} ({pb}, {target_date.strftime('%d.%m.%Y')})"
            )
        raw = getattr(kur, f"{pb.lower()}_{turu}")
        if raw is None or Decimal(raw) <= Decimal("0"):
            raise KurBulunamadiError(
                f"{KUR_BULUNAMADI_MESAJI} ({pb}, {target_date.strftime('%d.%m.%Y')})"
            )
        return Decimal(raw).quantize(RATE_QUANT, rounding=ROUND_HALF_UP), kur.tarih

    alis, satis, gun = _fetch_other_currency_rate(
        target_date,
        pb,
        fetcher or fetch_url_bytes,
        use_cache=(fetcher is None),
    )
    return (alis if turu == "alis" else satis), gun


def get_usd_conversion_rate(
    session: Session,
    target_date: date,
    para_birimi: str,
) -> tuple[Decimal, date]:
    """Baz döviz USD'ye çevrim için TCMB kurunu 4 ondalık Decimal olarak döndürür.

    - USD: ``1.0000``
    - EUR: EUR/USD çapraz kuru (``eur_satis / usd_satis``, ör. ``1.1000`` -> 1 EUR = 1.10 USD)
    - TRY: USD/TRY satış kuru (``usd_satis``, ör. ``38.5000`` -> 1 USD = 38.50 TRY)

    Kur bulunamazsa (en fazla 10 gün geriye) ``KurBulunamadiError`` fırlatılır; sessiz ``1.0`` yoktur.
    """
    pb = (para_birimi or "USD").strip().upper()
    if pb == "USD":
        return Decimal("1.0000"), target_date
    if pb not in ("EUR", "TRY"):
        raise DesteklenmeyenParaBirimiError(f"Desteklenmeyen para birimi: {pb}")

    kur = _find_kur_row(session, target_date)
    if kur is None:
        raise KurBulunamadiError(f"{KUR_BULUNAMADI_MESAJI} ({pb}, {target_date.strftime('%d.%m.%Y')})")

    usd_satis = Decimal(kur.usd_satis)
    eur_satis = Decimal(kur.eur_satis)
    if usd_satis <= Decimal("0"):
        raise KurBulunamadiError(f"{KUR_BULUNAMADI_MESAJI} ({pb}, {target_date.strftime('%d.%m.%Y')})")

    if pb == "EUR":
        cross = (eur_satis / usd_satis).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
        return cross, kur.tarih
    return usd_satis.quantize(RATE_QUANT, rounding=ROUND_HALF_UP), kur.tarih


def convert_amount_to_usd(
    tutar: Decimal,
    para_birimi: str,
    kur_degeri: Decimal,
) -> Decimal:
    """Verilen tutarı kesin Decimal hassasiyetiyle baz döviz USD'ye çevirir (2 ondalık).

    - USD: doğrudan tutar
    - EUR: ``tutar * kur_degeri`` (EUR/USD çapraz kuru, ör. 1,1000)
    - TRY: ``kur_degeri >= 1`` ise USD/TRY kuru (``tutar / kur_degeri``),
           ``0 < kur_degeri < 1`` ise doğrudan TRY->USD çarpanı (``tutar * kur_degeri``)
    """
    money_q = Decimal("0.01")
    pb = (para_birimi or "USD").strip().upper()
    amt = Decimal(tutar).quantize(money_q, rounding=ROUND_HALF_UP)
    rate = Decimal(kur_degeri).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
    if rate <= Decimal("0"):
        raise ValueError("Döviz çevrim kuru sıfırdan büyük olmalıdır.")

    if pb == "USD":
        return amt
    if pb == "EUR":
        return (amt * rate).quantize(money_q, rounding=ROUND_HALF_UP)
    if pb == "TRY":
        if rate >= Decimal("1.0000"):
            return (amt / rate).quantize(money_q, rounding=ROUND_HALF_UP)
        return (amt * rate).quantize(money_q, rounding=ROUND_HALF_UP)
    raise ValueError(f"Desteklenmeyen para birimi: '{pb}'.")
