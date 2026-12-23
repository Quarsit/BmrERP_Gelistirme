# MermerERP — Şifreli Bulut Yedekleme, `ERP_SMTP_KEY` Saklama ve Felaket Kurtarma Kılavuzu

Bu rehber, üretim ortamında alınan veritabanı (`veri_db_*.sql.gz`), belge ekleri (`veri_uploads_*.zip`) ve kaynak kod (`sistem_*.zip`) yedeklerinin buluta şifreli aktarılmasını, şifreleme anahtarlarının çevrimdışı güvenliğini ve aylık geri yükleme tatbikatını adım adım açıklar.

---

## 1. Kritik Güvenlik Kuralı: `ERP_SMTP_KEY` ve `.env` Yedeğe Girmez!

MermerERP güvenlik mimarisi gereği:

1. **`.env` dosyası hiçbir zaman yedek arşivlerine (`sistem_*.zip` veya `veri_*.sql.gz`) dahil edilmez.**
2. Veritabanındaki `firmalar.smtp_parola_enc` ve `kullanicilar.smtp_parola_enc` sütunları, yalnızca sunucu ortam değişkenindeki **`ERP_SMTP_KEY`** (Fernet 32-byte base64 anahtarı) ile çözülebilir (`enc:v1:...`).
3. **Eğer veritabanı yedeğiyle aynı yerde `ERP_SMTP_KEY` saklanırsa** bulut hesabı ele geçirildiğinde saldırgan hem veritabanına hem de kurumsal e-posta parolalarına erişebilir.
4. **Eğer `ERP_SMTP_KEY` tamamen kaybedilirse**, veritabanı yedeği eksiksiz geri yüklense bile kayıtlı hiçbir SMTP/IMAP parolası çözülemez (`SmtpPasswordDecryptError`) ve tüm firma/kullanıcı e-posta parolalarının arayüzden yeniden girilmesi gerekir.

### Zorunlu Saklama Prosedürü
- `ERP_SMTP_KEY`, `FLASK_SECRET_KEY`, `BACKUP_GPG_PASSPHRASE` ve `rclone` şifreleme parolalarını **sunucu ve bulut yedek klasörü dışında** iki ayrı yerde saklayın:
  1. Kurumsal parola yöneticisi (ör. Bitwarden / KeePassXC / 1Password kasası).
  2. Şirket kasasında kilitli tutulan **çevrimdışı (offline) basılı kurtarma zarfı** veya şifreli USB bellek.
- Yeni bir Fernet anahtarı üretmek gerektiğinde:
  ```powershell
  .venv\Scripts\python.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
  ```

---

## 2. Şifreli Bulut Yedeği Kurulum Seçenekleri

MermerERP bulut yedekleme motoru (`core/backup.py`) iki farklı uçtan uca şifreleme yöntemini destekler. Herhangi biri tanımlı değilse mevcut yedekleme akışı kesilmez ancak **Yedekleme & Kurtarma ekranında ve sunucu loglarında açık güvenlik uyarısı** üretilir.

### Seçenek A — `rclone crypt` ile Şifreli Uzak Hedef (Önerilen)

`rclone crypt`, Google Drive / OneDrive / S3 üzerindeki klasörü şeffaf biçimde (dosya içerikleri + dosya adları dahil) `XSalsa20 + Poly1305` ile şifreler.

#### Kurulum Adımları
1. Önce standart bulut bağlantınızı oluşturun (`rclone config` → ör. `gdrive`).
2. Ardından `rclone config` içinde yeni bir **`crypt`** uzak hedefi tanımlayın:
   - **Name:** `gdrive_crypt`
   - **Type:** `crypt` (`Encrypt/Decrypt a remote`)
   - **Remote:** `gdrive:MermerERP_Encrypted`
   - **Filename encryption:** `standard`
   - **Password / Salt (password2):** Güçlü rastgele parola seçin ve parola yöneticisine kaydedin.
3. `.env` dosyanıza (veya Admin Panosu → Yedekleme Ayarları ekranına) şifreli hedefi tanımlayın:
   ```dotenv
   BACKUP_CLOUD_ENABLED=true
   BACKUP_RCLONE_REMOTE=gdrive_crypt:MermerERP_Backups
   BACKUP_RCLONE_CRYPT_MODE=true
   BACKUP_RETENTION_DAYS=30
   ```
   > İpucu: Uzak hedef adı `crypt` içeriyorsa (ör. `gdrive_crypt:...`) veya `BACKUP_RCLONE_CRYPT_MODE=true` ayarlıysa sistem şifreli modu otomatik algılar ve arayüzde yeşil **`rclone crypt`** rozeti gösterir.

#### `rclone crypt` Geri Yükleme Adımları
- **Web arayüzünden:** `gdrive_crypt` aynı sunucuda tanımlıysa **Admin Panosu → Yedekleme & Kurtarma → Bulut Yedekleri** sekmesinden ilgili yedeği seçip çift onayla (`GERI YUKLE`) doğrudan geri yükleyebilirsiniz; `rclone` indirme sırasında şifreyi şeffaf olarak çözer.
- **Yeni sunucuda (Felaket Kurtarma) komut satırından:**
  1. Yeni sunucuya `rclone` kurun ve parola yöneticisindeki `rclone.conf` (veya aynı `crypt` parola/salt) ile `gdrive_crypt` bağlantısını tanımlayın.
  2. Son yedekleri yerel `backups/` klasörüne indirin:
     ```powershell
     rclone copy gdrive_crypt:MermerERP_Backups/veri .\backups\veri
     rclone copy gdrive_crypt:MermerERP_Backups/sistem .\backups\sistem
     ```
  3. SHA-256 doğrulamasını kontrol edip geri yükleyin (bkz. Bölüm 3).

---

### Seçenek B — GPG (GnuPG) Şifreleme Kancası (`.gpg`)

Bulut sağlayıcısına (`rclone`) aktarılmadan hemen önce her yedek arşivinin (`*.sql.gz`, `*.zip`) geçici dizinde **GPG** ile şifrelenip (`*.gpg` + `*.gpg.sha256`) buluta yalnızca şifreli kopyanın gönderilmesini sağlar.

#### Kurulum Adımları
1. Sunucuda GnuPG (`gpg`) kurulu olduğundan emin olun (`gpg --version`). Standart dışı bir yoldaysa `.env` içine `GPG_PATH=...` ekleyin.
2. **Yöntem 1 — Simetrik AES-256 Parola ile:**
   `.env` dosyasına güçlü bir parola ekleyin:
   ```dotenv
   BACKUP_CLOUD_ENABLED=true
   BACKUP_RCLONE_REMOTE=gdrive:MermerERP_Backups
   BACKUP_GPG_PASSPHRASE=cok-guclu-uzun-yedek-sifreleme-parolasi
   ```
3. **Yöntem 2 — Asimetrik Alıcı Açık Anahtarı (Public Key) ile (En Yüksek Güvenlik):**
   Sunucuda yalnızca **açık anahtar (public key)** bulunur; özel anahtar (private key) çevrimdışı kurtarma bilgisayarında tutulur. Sunucu ele geçirilse bile geçmiş bulut yedekleri çözülemez:
   ```powershell
   gpg --import yedek_kurtarma_public.asc
   ```
   `.env` içine alıcı kimliğini (e-posta veya parmak izi) yazın:
   ```dotenv
   BACKUP_CLOUD_ENABLED=true
   BACKUP_RCLONE_REMOTE=gdrive:MermerERP_Backups
   BACKUP_GPG_RECIPIENT=felaket-kurtarma@mermererp.local
   ```

> **Güvenli Başarısızlık (Fail-Closed):** `BACKUP_GPG_PASSPHRASE` veya `BACKUP_GPG_RECIPIENT` tanımlı olduğunda `gpg` aracı bulunamazsa ya da şifreleme hata verirse, sistem **asla şifresiz dosyayı buluta yüklemez**; işlemi durdurup hata döner.

#### GPG Şifreli Yedeği Geri Yükleme Adımları
- **Web arayüzünden (Simetrik parola veya yerel özel anahtar mevcutsa):**
  Admin Panosu → **Yedekleme & Kurtarma → Bulut Yedekleri** sekmesinde `.sql.gz.gpg` dosyasının yanındaki **İndir & Geri Yükle** butonuna tıklayın. Sistem önce `.gpg.sha256` özetini doğrular, GPG şifresini geçici dizinde çözer, `pre_restore` güvenlik yedeği alır ve veritabanını geri yükler.
- **Manuel Komut Satırı ile Çözme ve Geri Yükleme:**
  ```powershell
  # 1. Buluttan şifreli yedeği ve checksum dosyasını indirin
  rclone copy gdrive:MermerERP_Backups/veri .\backups\veri

  # 2. SHA-256 bütünlüğünü doğrulayın (PowerShell)
  Get-FileHash .\backups\veri\veri_db_20261223_030000.sql.gz.gpg -Algorithm SHA256

  # 3. GPG şifresini çözün (.sql.gz ve .zip dosyalarını çıkarın)
  gpg --output .\backups\veri\veri_db_20261223_030000.sql.gz --decrypt .\backups\veri\veri_db_20261223_030000.sql.gz.gpg
  gpg --output .\backups\veri\veri_uploads_20261223_030000.zip --decrypt .\backups\veri\veri_uploads_20261223_030000.zip.gpg

  # 4. Yeni sunucuda kurulumu hazırlayın (.env içine kasadaki ERP_SMTP_KEY değerini yazın!)
  powershell -ExecutionPolicy Bypass -File .\kur.ps1

  # 5. Veritabanını geri yükleyin (veya web arayüzünden Yerel Yedekler -> Geri Yükle kullanın)
  gzip -dc .\backups\veri\veri_db_20261223_030000.sql.gz | psql -U postgres -d mermer_erp
  ```

---

## 3. Aylık Geri Yükleme Tatbikatı Kontrol Listesi (15 Dakika)

Test edilmemiş yedek, yedek değildir. Her ayın ilk iş günü **üretim (canlı) veritabanına dokunmadan**, ayrı bir test makinesinde veya geçici `mermer_erp_tatbikat` veritabanında aşağıdaki 7 adımlık kontrol listesini uygulayın:

- [ ] **1. Bulut Erişim ve Güncellik Kontrolü:** Bulut hedefindeki (`rclone lsf <remote>`) en son `veri_db_*`, `veri_uploads_*` ve `sistem_*` dosyalarının son 24 saate ait olduğunu ve boyutlarının `0 B` olmadığını doğrulayın.
- [ ] **2. Bütünlük (SHA-256) Doğrulaması:** Son yedeği ve `.sha256` dosyasını test ortamına indirip özet değerlerinin birebir eşleştiğini doğrulayın.
- [ ] **3. Şifre Çözme Testi (`GPG` / `rclone crypt`):** Parola yöneticisinde kayıtlı kurtarma anahtarını kullanarak şifreli yedeğin hatasız çözüldüğünü doğrulayın.
- [ ] **4. İzole Veritabanına Geri Yükleme:** Geçici boş bir PostgreSQL veritabanı (`createdb mermer_erp_tatbikat`) oluşturup çözülen `.sql.gz` yedeğini `ON_ERROR_STOP=1` ile hatasız yükleyin.
- [ ] **5. Alembic & Uygulama Sağlığı Kontrolü:** Test ortamında `DATABASE_URL` değerini `mermer_erp_tatbikat` veritabanına yönlendirip:
  - `.venv\Scripts\alembic.exe current` çıktısını kontrol edin,
  - Uygulamayı açıp **Admin Panosu → Sistem Sağlığı** (`/sistem/saglik`) ekranında kritik veri tutarsızlığı bulunmadığını görün.
- [ ] **6. `ERP_SMTP_KEY` ve Belge Ekleri Doğrulaması:** Kasadaki `ERP_SMTP_KEY` değeriyle test ortamında kurumsal SMTP parola çözümünün hata vermediğini ve rastgele seçilen 1 gelen fatura / GÇB PDF ekinin (`uploads/`) açıldığını kontrol edin.
- [ ] **7. Temizlik ve Kayıt:** Geçici `mermer_erp_tatbikat` veritabanını ve çözülmüş geçici yedek dosyalarını test makinesinden silin; tatbikat tarihini ve sonucu şirket BT kayıtlarına not edin.
