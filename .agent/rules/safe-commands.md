---
trigger: always_on
description: BmrERP proje dizinindeki güvenli .venv kod denetimi, test, şema ve TCMB komutları.
---

# Güvenli Proje Komutları (`.venv`)

`C:\Projeler\BmrERP` çalışma dizini içindeki aşağıdaki sanal ortam komutları güvenli standart proje komutlarıdır ve her görevde ek kullanıcı onayı beklemeden doğrudan çalıştırılabilir:

- **Statik Kod Denetimi:** `.venv\Scripts\ruff.exe check .` (ve `--fix` ile güvenli otomatik düzeltme)
- **Otomatik Testler:** `.venv\Scripts\pytest.exe`
- **Veritabanı Şema Oluşturma / İdempotent Yükseltme:** `.venv\Scripts\flask.exe --app app init-db`
- **TCMB Kur Senkronizasyonu:** `.venv\Scripts\flask.exe --app app sync-tcmb`
- **Salt-Okunur / `test_client` Doğrulamaları:** `.venv\Scripts\python.exe -c "..."` ile yapılan veritabanı durum sorguları ve Flask `test_client()` rota/HTML kontrolleri

> **Not:** Yalnızca proje kökündeki `.venv` yorumlayıcısı kullanılır; veritabanında yıkıcı (`DROP`, `TRUNCATE`, toplu `DELETE`) işlemler bu kapsamda değildir ve kullanıcı onayı olmadan çalıştırılmaz.
