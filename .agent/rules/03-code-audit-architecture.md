---
trigger: always_on
description: MermerERP modüler mimari sınırları (core/ + modules/), cross-module izolasyon ve Ruff/Pytest kod denetim zorunluluğu.
---

# 03 — Modüler Mimari ve Kod Denetim Kuralları

## 1. Katman Ayrımı (`core/` + `modules/`)
- **`core/` (Çekirdek Kütüphane):**
  - Veritabanı motoru ve oturum yönetimi (`core/database.py`), tüm modüllerin ortak kullandığı ana veri modelleri (`core/models.py`), yapılandırma (`core/config.py`), modül kayıt sistemi (`core/registry.py`) ve ortak yardımcılar (`core/utils.py`).
  - `core/` katmanı hiçbir zaman `modules/` altından import yapmaz (tek yönlü bağımlılık: `modules/* -> core/*`).
- **`modules/<modul_adi>/` (Bağımsız İş Modülleri):**
  - Her iş modülü kendi Flask Blueprint'i, `routes.py`, `services.py` (iş kuralları ve sorgular), varsa kendi `models.py` dosyası ve `templates/<modul_adi>/` klasörü ile izole bir paket olarak yapılandırılır.
  - Route fonksiyonları ince (thin controller) tutulur; doğrulama, hesaplama ve veritabanı sorguları `services.py` katmanında yazılır.

## 2. Modüller Arası Sıkı İzolasyon (Cross-Module Import Yasağı)
- Bir iş modülü (`modules/satis/`, `modules/uretim/`, `modules/finans/` vb.), başka bir iş modülünün iç dosyalarından (`routes.py`, `services.py`, yardımcı fonksiyonlar) **doğrudan import yapamaz**.
- Modüller arası paylaşılan ana tablolar, sabitler, doğrulayıcılar ve ortak servisler **yalnızca `core/` katmanına** yerleştirilir ve tüm modüller tarafından `core` üzerinden tüketilir.
- Modül kaydı tek merkezden (`modules/__init__.py` → `register_all_modules()`) yapılır.

## 3. Görev Sonu Kod Denetimi ve Test Zorunluluğu
- Her kod değişikliği veya yeni modül eklemesi tamamlandığında aşağıdaki iki denetim `.venv` içinde çalıştırılmalı ve hatasız (exit code 0) geçmelidir:
  1. **Statik Kod Denetimi:** `.venv\Scripts\ruff.exe check .`
  2. **Otomatik Testler:** `.venv\Scripts\pytest.exe`
- Yeni eklenen her kritik iş kuralı (özellikle bakiye/limit, kur, stok birimi, fire ve vergi hesaplamaları) için `tests/` altında ilgili birim/entegrasyon testleri yazılmadan görev tamamlanmış sayılmaz.
