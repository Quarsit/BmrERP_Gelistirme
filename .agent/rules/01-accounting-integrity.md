---
trigger: always_on
description: MermerERP muhasebe, parasal hassasiyet, Kasa/Banka KMH limitleri, atomik işlem ve Türkçe formatlama kuralları.
---

# 01 — Muhasebesel Doğruluk ve Finansal Bütünlük Kuralları

MermerERP içerisindeki tüm finans, cari, fatura, stok değerleme ve kasa/banka işlemlerinde aşağıdaki kurallar **kesin ve istisnasız** olarak uygulanır:

## 1. Parasal ve Kur Hassasiyeti (`Decimal` + `Numeric`)
- Para tutarları, bakiyeler, vergiler ve iskonto hesaplamalarında **asla `float` kullanılmaz**; Python tarafında yalnızca `decimal.Decimal` (yuvarlama: `ROUND_HALF_UP`), veritabanında ise `Numeric(15, 2)` kullanılır.
- Döviz kurlarında (USD, EUR vb.) veritabanı sütun tipi **kesinlikle `Numeric(12, 4)`**, hesaplama hassasiyeti ise **4 ondalık hane** (`0.0001`) olmalıdır.
- Kullanıcı formlarından gelen sayısal girdiler her zaman `core.utils.parse_decimal(...)` ile ayrıştırılmalıdır; manuel `float(...)` veya ham string dönüşümü yasaktır.

## 2. Kasa ve Banka Bakiye / KMH Limit Kuralları
- **Kasa Hesapları (`hesap_tipi == "Kasa"`):**
  - Güncel bakiye **asla sıfırın altına düşemez** (`guncel_bakiye >= Decimal("0.00")`).
  - Kasa hesaplarına KMH limiti tanımlanamaz (`kmh_limiti == Decimal("0.00")`).
- **Banka Hesapları (`hesap_tipi == "Banka"`):**
  - KMH limiti negatif olamaz (`kmh_limiti >= Decimal("0.00")`).
  - Banka hesabı bakiyesi negatif olabilir, ancak tanımlı KMH limitini aşamaz (`guncel_bakiye >= -kmh_limiti`, yani `kullanilabilir_limit = guncel_bakiye + kmh_limiti >= Decimal("0.00")`).
- Tüm bakiye değişimleri `core.models.KasaBanka` üzerindeki doğrulama yöntemleri (`validate_balance_constraints()` / `apply_balance_change(...)`) üzerinden geçirilmelidir.

## 3. Atomik Transaction ve Rollback Zorunluluğu
- Cari hareket, kasa/banka hareketi ve stok hareketi gibi birden fazla tabloyu etkileyen tüm iş akışları **tek bir atomik veritabanı transaction'ı** içinde yürütülür.
- Herhangi bir adımda doğrulama veya veritabanı hatası oluştuğunda kısmi kayıt bırakılmadan **otomatik `rollback()`** yapılmalıdır (`core.database.safe_commit` veya `core.database.db_session`).
- Finansal geçmişi olan ana kayıtlar (Cari, Kasa/Banka, Ürün) fiziksel olarak silinmek yerine `aktif = False` yapılarak pasife alınır.

## 4. Arayüz Türkçe Sayı / Para / Kur Formatı
- Tüm kullanıcı ekranlarında (List Report, Object Page, özet kartlar) binlik ayraç **nokta (`.`)**, ondalık ayraç **virgül (`,`)** olarak gösterilir.
- Şablonlarda ham sayı yazdırmak yerine çekirdek Jinja2 filtreleri kullanılmalıdır:
  - Parasal tutarlar: `{{ tutar|tr_money(para_birimi) }}` (ör. `125.000,50 TRY`)
  - Döviz kurları (4 hane): `{{ kur|tr_rate }}` (ör. `38,4520`)
  - Genel sayılar: `{{ miktar|tr_num }}`
  - Tarihler: `{{ tarih|tr_date }}` (ör. `12.12.2026`)
