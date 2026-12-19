---
trigger: always_on
description: MermerERP SAP Fiori Morning Horizon arayüz standartları, List Report, Object Page, tabular-nums ve Launchpad Tile kaydı.
---

# 02 — SAP Fiori Morning Horizon Arayüz Standartları

MermerERP'ye eklenen her yeni ekran ve modül, **SAP Fiori Morning Horizon** tasarım dili ve mevcut kabuk (`templates/base.html` + `static/css/fiori.css`) ile birebir uyumlu olmalıdır:

## 1. Sayfa Desenleri
- **Liste Ekranları (Fiori List Report):**
  - Sayfa üst başlığı (`fiori-page-header`) + ekmek kırıntısı (`fiori-breadcrumb`) + birincil aksiyon butonu (`fiori-btn--emphasized`).
  - Yatay filtre çubuğu (`fiori-card fiori-filterbar` + `Filtrele` / `Temizle`).
  - Kayıt sayacı (`fiori-count-badge`) içeren tablo araç çubuğu (`fiori-toolbar`) ve yatay kaydırmalı temiz tablo (`fiori-table-wrap` > `fiori-table`).
  - Kayıt yoksa standart boş durum bileşeni (`fiori-empty`).
- **Form ve Detay Ekranları (Fiori Object Page):**
  - Bölümlendirilmiş kart içi formlar (`fiori-card fiori-object-section` + `fiori-section-heading` + `fiori-form-grid`).
  - Zorunlu alanlar `<span class="req">*</span>` ile işaretlenir.
  - Kaydet ve İptal aksiyonları her zaman sabit alt çubukta (`fiori-object-footer`) yer alır.

## 2. Tablo ve Sayısal Hizalama
- Tüm parasal tutar, miktar, fiyat, kur, oran ve bakiye sütunları (`<th>` ve `<td>`) **mutlaka `class="num"`** sınıfını taşımalıdır (`text-align: right; font-variant-numeric: tabular-nums;`).
- Formlardaki sayısal giriş kutularında `class="fiori-input fiori-input--num"` ve `inputmode="decimal"` kullanılır.
- Durum bilgileri yalnızca semantik Fiori etiketleriyle (`fiori-status--positive`, `fiori-status--negative`, `fiori-status--info`, `fiori-status--neutral`) gösterilir.

## 3. Bildirimler (`MessageStrip`)
- Kullanıcı bildirimleri doğrudan `flask.flash(...)` yerine `core.utils` altındaki standart yardımcılarla gönderilir:
  - `flash_success(...)` → `positive`
  - `flash_error(...)` → `negative`
  - `flash_warning(...)` → `critical`
  - `flash_info(...)` → `information`

## 4. Launchpad ve Shell Bar Entegrasyonu
- Yeni eklenen her modül kendi uygulama kartlarını (`TileSpec`) ve Blueprint tanımını (`ModuleSpec`) `core/registry.py` üzerinden `module_registry` sistemine kaydeder.
- `templates/base.html` veya `templates/launchpad.html` içine modüle özel sabit (hard-coded) menü linki ya da kart eklenmez; navigasyon tamamen `module_registry` üzerinden dinamik beslenir.
