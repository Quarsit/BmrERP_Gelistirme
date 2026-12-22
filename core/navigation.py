"""Sistem geneli 6 Ana Hub kataloğu, Shell Bar '← Geri' fallback çözümü ve Modül İçi Hızlı Geçiş Sekme Çubuğu."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from flask import url_for

from core.utils import tr_upper


def _safe_url(endpoint: str, fallback: str, **params: Any) -> str:
    try:
        return url_for(endpoint, **params)
    except Exception:  # noqa: BLE001
        return fallback


@dataclass(frozen=True, slots=True)
class QuickActionSpec:
    """Hub sayfasının üst çubuğundaki sık kullanılan hızlı aksiyon kısayolu."""

    label: str
    endpoint: str
    fallback_url: str
    params: dict[str, str] = field(default_factory=dict)
    permission_key: str | None = None
    action: str = "yazma"
    emphasized: bool = False
    card_key: str | None = None
    variant: str = "blue"  # blue | emerald | amber | indigo
    icon: str = "document"

    def resolve_url(self) -> str:
        return _safe_url(self.endpoint, self.fallback_url, **self.params)


@dataclass(frozen=True, slots=True)
class HubCardSpec:
    """Bir Hub içinde gösterilen alt modül veya Yönetim Panosu kart tanımı."""

    key: str
    title: str
    subtitle: str
    endpoint: str
    fallback_url: str
    icon: str
    accent: str = "blue"
    unit: str = "Kayıt"
    footer: str = ""
    params: dict[str, str] = field(default_factory=dict)
    permission_key: str | None = None
    is_yonetim_card: bool = False

    def resolve_url(self) -> str:
        return _safe_url(self.endpoint, self.fallback_url, **self.params)


@dataclass(frozen=True, slots=True)
class HubSpec:
    """Ana Sayfadaki 6 departman/yönetim Hub kartından birinin tam tanımı."""

    key: str
    title: str
    subtitle: str
    birim: str
    icon: str
    accent: str
    unit: str
    quick_actions: tuple[QuickActionSpec, ...] = ()
    dept_cards: tuple[str, ...] = ()
    yonetim_cards: tuple[str, ...] = ()

    @property
    def all_card_keys(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys((*self.dept_cards, *self.yonetim_cards)))


# ============================================================================
# MERKEZİ KART KATALOĞU (Tek Doğruluk Kaynağı)
# ============================================================================

CARD_CATALOG: dict[str, HubCardSpec] = {
    # --- Muhasebe & Finans ---
    "cari-hareketler": HubCardSpec(
        key="cari-hareketler",
        title="Cari Hareketler",
        subtitle="Tüm carilerin borç/alacak, çek, avans, virman ve mahsup hareketleri",
        endpoint="cari.hareketler_list",
        fallback_url="/cari/hareketler",
        icon="transfer",
        accent="blue",
        unit="Aktif Hareket",
        footer="Çok Yönlü Cari Defteri",
        permission_key="master_data",
    ),
    "cari-kartlari": HubCardSpec(
        key="cari-kartlari",
        title="Cari Kartları",
        subtitle="Müşteri, üretici, tedarikçi ve diğer cariler",
        endpoint="master_data.cariler_list",
        fallback_url="/master-data/cariler",
        icon="users",
        accent="blue",
        unit="Cari",
        footer="Çoklu Rol Yönetimi",
        permission_key="master_data",
    ),
    "doviz-kurlari": HubCardSpec(
        key="doviz-kurlari",
        title="TCMB Döviz Kurları",
        subtitle="TCMB otomatik 2019–bugün USD & EUR kurları",
        endpoint="master_data.doviz_list",
        fallback_url="/master-data/doviz-kurlari",
        icon="currency",
        accent="amber",
        unit="İş Günü",
        footer="4 Ondalık TCMB Arşivi",
        permission_key="doviz",
    ),
    "satis-faturalari": HubCardSpec(
        key="satis-faturalari",
        title="Satış Faturaları",
        subtitle="İhracat (%0 KDV) & yurt içi fatura, otomatik cari borç",
        endpoint="fatura.faturalar_list",
        fallback_url="/fatura/",
        icon="document",
        accent="blue",
        unit="Onaylı Fatura",
        footer="Faturalama & Cari",
        permission_key="finans",
    ),
    "gelen-faturalar": HubCardSpec(
        key="gelen-faturalar",
        title="Gelen Faturalar",
        subtitle="Alış faturaları, KDV/tevkifat, gider onayı & otomatik cari alacak",
        endpoint="gelen_fatura.gelen_faturalar_list",
        fallback_url="/gelen-faturalar/",
        icon="document",
        accent="amber",
        unit="Onaylı Fatura",
        footer="Alış & Gider Onayı",
        permission_key="finans",
    ),
    "tahsilat-odeme": HubCardSpec(
        key="tahsilat-odeme",
        title="Tahsilat & Ödeme",
        subtitle="Kasa/Banka tahsilat, tedarikçi ödemesi & fatura kapama",
        endpoint="finans.hareketler_list",
        fallback_url="/finans/hareketler",
        icon="currency",
        accent="teal",
        unit="Aktif Hareket",
        footer="Nakit & Banka Akışı",
        permission_key="finans",
    ),
    "nakit-akisi": HubCardSpec(
        key="nakit-akisi",
        title="Nakit Akışı & Vade Projeksiyonu",
        subtitle="30/60/90 günlük beklenen tahsilat, ödeme, çek/senet vade & net nakit projeksiyonu",
        endpoint="finans.nakit_akisi",
        fallback_url="/finans/nakit-akisi",
        icon="currency",
        accent="teal",
        unit="Vade Kalemi",
        footer="30 Günlük Vade Projeksiyonu",
        permission_key="finans",
    ),
    "sabit-giderler": HubCardSpec(
        key="sabit-giderler",
        title="Sabit Giderler",
        subtitle="Kira, maaş, enerji, vergi ve aylık tekrarlayan gider tanımları",
        endpoint="finans.sabit_giderler_list",
        fallback_url="/finans/sabit-giderler",
        icon="currency",
        accent="amber",
        unit="Aktif Gider",
        footer="Aylık Sabit Gider Planı",
        permission_key="finans",
    ),
    "nakit-plan": HubCardSpec(
        key="nakit-plan",
        title="Nakit Plan Kalemleri",
        subtitle="Manuel beklenen nakit giriş/çıkış kalemleri ve gerçekleşme takibi",
        endpoint="finans.nakit_plan_list",
        fallback_url="/finans/nakit-plan",
        icon="transfer",
        accent="blue",
        unit="Bekleyen Kalem",
        footer="Manuel Nakit Planlama",
        permission_key="finans",
    ),
    "kdv-iade": HubCardSpec(
        key="kdv-iade",
        title="KDV İade & Aylık Özet",
        subtitle="Aylık Hesaplanan/İndirilecek KDV özeti ve KDV iade dosyaları takibi",
        endpoint="kdv_iade.kdv_iade_list",
        fallback_url="/kdv-iade",
        icon="document",
        accent="indigo",
        unit="Açık Dosya",
        footer="Vergi & KDV İade Takibi",
        permission_key="finans",
    ),
    "cek-senetler": HubCardSpec(
        key="cek-senetler",
        title="Çek & Senetler",
        subtitle="Portföy, vade takibi, banka tahsilat, ciro & karşılıksız",
        endpoint="ceksenet.ceksenet_list",
        fallback_url="/ceksenet/",
        icon="document",
        accent="amber",
        unit="Açık Evrak",
        footer="Portföy & Vade Takibi",
        permission_key="finans",
    ),
    "iade-reklamasyon-konsinye": HubCardSpec(
        key="iade-reklamasyon-konsinye",
        title="İade, Reklamasyon & Konsinye",
        subtitle="Satıştan iade (IADE_GIRIS), Credit Note kredisi ve konsinye mutabakat takibi",
        endpoint="reklamasyon.index",
        fallback_url="/reklamasyon/",
        icon="document",
        accent="amber",
        unit="Açık Kayıt",
        footer="İade • Credit Note • Konsinye",
        permission_key="finans",
    ),
    "stok-maliyetleri": HubCardSpec(
        key="stok-maliyetleri",
        title="Stok Maliyetleri & Gider Dökümü",
        subtitle="Merkezi maliyet dökümü, fatura bazlı düzenleme ve denetim izi",
        endpoint="stok.maliyetler_list",
        fallback_url="/stok/maliyet-dokumu",
        icon="currency",
        accent="amber",
        unit="Maliyet",
        footer="Giydirilmiş Maliyet İzleme",
        permission_key="stok_maliyet",
    ),
    # --- Üretim & Stok Yönetimi ---
    "uretim-fason-imalat": HubCardSpec(
        key="uretim-fason-imalat",
        title="Üretim & Fason İmalat",
        subtitle="Blok kesim emirleri, fason atölye, tekil plaka üretimi & fire takibi",
        endpoint="uretim.uretim_list",
        fallback_url="/uretim/",
        icon="stone",
        accent="amber",
        unit="Kesimde Blok",
        footer="Blok Kesim & Fason İmalat",
        permission_key="uretim",
    ),
    "stok-lot-yonetimi": HubCardSpec(
        key="stok-lot-yonetimi",
        title="Stok & Lot Yönetimi",
        subtitle="Blok, plaka bandılı ve ebatlı kasa takibi",
        endpoint="stok.lotlar_list",
        fallback_url="/stok/lotlar",
        icon="layers",
        accent="teal",
        unit="Aktif Lot",
        footer="Blok / Plaka / Ebatlı Stok",
        permission_key="stok",
    ),
    "stok-hareketleri": HubCardSpec(
        key="stok-hareketleri",
        title="Stok Hareketleri & Transfer",
        subtitle="Giriş, çıkış, depolar arası transfer ve fason hareketleri",
        endpoint="stok.hareketler_list",
        fallback_url="/stok/hareketler",
        icon="transfer",
        accent="blue",
        unit="Hareket",
        footer="Atomik Hareket Kaydı",
        permission_key="stok",
    ),
    # --- Pazarlama & Satış ---
    "siparis-proforma": HubCardSpec(
        key="siparis-proforma",
        title="Sipariş & Proforma",
        subtitle="İhracat Proforma & Kesin Sipariş, lot rezervasyon yönetimi",
        endpoint="siparis.siparisler_list",
        fallback_url="/siparis/",
        icon="document",
        accent="teal",
        unit="Açık Belge",
        footer="Proforma & Kesin Sipariş",
        permission_key="siparis",
    ),
    "crm-formu": HubCardSpec(
        key="crm-formu",
        title="CRM Formu",
        subtitle="Müşteri görüşme, teklif takibi, numune/fırsat ve temas kayıtları",
        endpoint="launchpad.pazarlama_crm",
        fallback_url="/pazarlama/crm",
        icon="users",
        accent="indigo",
        unit="Temas Kaydı",
        footer="Müşteri İlişkileri & Temas",
        permission_key="master_data",
    ),
    "musteri-kartlari": HubCardSpec(
        key="musteri-kartlari",
        title="Müşteri Kartları",
        subtitle="Yalnızca MÜŞTERİ rolündeki carilerin listesi ve hızlı müşteri kaydı",
        endpoint="master_data.cariler_list",
        fallback_url="/master-data/cariler?sadece_musteri=1",
        params={"sadece_musteri": "1"},
        icon="users",
        accent="blue",
        unit="Müşteri",
        footer="Sadece Müşteri Carileri",
        permission_key="master_data",
    ),
    # --- Sevkiyat ---
    "depo-sahalar": HubCardSpec(
        key="depo-sahalar",
        title="Depo & Sahalar",
        subtitle="Merkez fabrika, liman, serbest bölge ve fason depolar",
        endpoint="stok.depolar_list",
        fallback_url="/stok/depolar",
        icon="warehouse",
        accent="indigo",
        unit="Depo",
        footer="Aktif Depo & Saha Listesi",
        permission_key="stok",
    ),
    "sevkiyat-konteyner": HubCardSpec(
        key="sevkiyat-konteyner",
        title="Sevkiyat & Konteyner",
        subtitle="Konteyner yükleme, mühür, kısmi sevkiyat & irsaliye",
        endpoint="sevkiyat.sevkiyat_list",
        fallback_url="/sevkiyat/",
        icon="transfer",
        accent="teal",
        unit="Sevk Edilen",
        footer="Konteyner & Lojistik",
        permission_key="sevkiyat",
    ),
    "ihracat-operasyon": HubCardSpec(
        key="ihracat-operasyon",
        title="İhracat Operasyon & Evrak",
        subtitle="Konşimento (BL), GÇB, ETD/ETA, Free Time risk takibi & dijital gümrük arşivi",
        endpoint="sevkiyat.ihracat_operasyon_list",
        fallback_url="/sevkiyat/ihracat-operasyon",
        icon="document",
        accent="amber",
        unit="Açık Dosya",
        footer="BL, GÇB, Free Time & Packing List",
        permission_key="sevkiyat",
    ),
    "gcb-takip": HubCardSpec(
        key="gcb-takip",
        title="GÇB Takip & İntaç",
        subtitle="Gümrük Çıkış Beyannamesi tescil/intaç takibi, TCMB alış kapanış kuru ve kur farkı",
        endpoint="gcb.gcb_list",
        fallback_url="/gcb/",
        icon="document",
        accent="indigo",
        unit="Kayıtlı GÇB",
        footer="Tescil • İntaç • Kapanış Kuru",
        permission_key="gcb",
    ),
    # --- Yönetim Panosu Kartları (Derin Linkli Tanım & Analiz Kartları) ---
    "tanim-kdv": HubCardSpec(
        key="tanim-kdv",
        title="KDV Oranları",
        subtitle="Yurt içi satış ve faturalar için dinamik KDV oran tanımları",
        endpoint="tanimlamalar.index",
        fallback_url="/tanimlamalar/?tab=kdv",
        params={"tab": "kdv"},
        icon="sparkles",
        accent="indigo",
        unit="Oran",
        footer="Vergi Parametresi",
        permission_key="master_data",
        is_yonetim_card=True,
    ),
    "tanim-tevkifat": HubCardSpec(
        key="tanim-tevkifat",
        title="Tevkifat Oranları",
        subtitle="KDV tevkifat kesir oranları (2/10, 5/10, 7/10 vb.)",
        endpoint="tanimlamalar.index",
        fallback_url="/tanimlamalar/?tab=tevkifat",
        params={"tab": "tevkifat"},
        icon="sparkles",
        accent="indigo",
        unit="Oran",
        footer="Tevkifat Parametresi",
        permission_key="master_data",
        is_yonetim_card=True,
    ),
    "tanim-odeme-sekilleri": HubCardSpec(
        key="tanim-odeme-sekilleri",
        title="Ödeme Şekilleri",
        subtitle="Peşin, CAD, Akreditif (L/C) ve vadeli ödeme koşulları",
        endpoint="tanimlamalar.index",
        fallback_url="/tanimlamalar/?tab=odeme-sekilleri",
        params={"tab": "odeme-sekilleri"},
        icon="currency",
        accent="teal",
        unit="Tanım",
        footer="Ödeme Koşulu",
        permission_key="master_data",
        is_yonetim_card=True,
    ),
    "tanim-sirket-kisaltmalari": HubCardSpec(
        key="tanim-sirket-kisaltmalari",
        title="Şirket Kısaltmaları",
        subtitle="Belge numaralandırma önekleri (ör. MRM, MLS) yönetimi",
        endpoint="tanimlamalar.index",
        fallback_url="/tanimlamalar/?tab=firma-kisaltmalari",
        params={"tab": "firma-kisaltmalari"},
        icon="building",
        accent="blue",
        unit="Firma",
        footer="Belge Önek Tanımı",
        permission_key="master_data",
        is_yonetim_card=True,
    ),
    "tanim-tas-cinsleri": HubCardSpec(
        key="tanim-tas-cinsleri",
        title="Taş Cinsleri",
        subtitle="Dinamik taş cinsi / ürün adı ve özgül ağırlık tanımları",
        endpoint="tanimlamalar.index",
        fallback_url="/tanimlamalar/?tab=tas-cinsleri",
        params={"tab": "tas-cinsleri"},
        icon="stone",
        accent="teal",
        unit="Aktif Cins",
        footer="Doğal Taş Parametresi",
        permission_key="master_data",
        is_yonetim_card=True,
    ),
    "tanim-yuzey-islemleri": HubCardSpec(
        key="tanim-yuzey-islemleri",
        title="Yüzey İşlemleri",
        subtitle="Ham, honlu, cilalı, fırçalı, patlatma ve eskitme tanımları",
        endpoint="tanimlamalar.index",
        fallback_url="/tanimlamalar/?tab=yuzey-islemleri",
        params={"tab": "yuzey-islemleri"},
        icon="sparkles",
        accent="indigo",
        unit="Aktif İşlem",
        footer="Yüzey Parametresi",
        permission_key="master_data",
        is_yonetim_card=True,
    ),
    "tanim-teslim-sekilleri": HubCardSpec(
        key="tanim-teslim-sekilleri",
        title="Teslim Şekilleri",
        subtitle="İhracat Incoterms (FOB, CIF, CFR, EXW, DDP, FCA) tanımları",
        endpoint="tanimlamalar.index",
        fallback_url="/tanimlamalar/?tab=teslim-sekilleri",
        params={"tab": "teslim-sekilleri"},
        icon="transfer",
        accent="blue",
        unit="Incoterms",
        footer="Lojistik Parametresi",
        permission_key="master_data",
        is_yonetim_card=True,
    ),
    "tanim-depolar": HubCardSpec(
        key="tanim-depolar",
        title="Depolar",
        subtitle="Merkez fabrika, ocak sahası, liman ve fason depo tanımları",
        endpoint="tanimlamalar.index",
        fallback_url="/tanimlamalar/?tab=depolar",
        params={"tab": "depolar"},
        icon="warehouse",
        accent="indigo",
        unit="Depo",
        footer="Depo Parametreleri",
        permission_key="master_data",
        is_yonetim_card=True,
    ),
    "tanim-limanlar": HubCardSpec(
        key="tanim-limanlar",
        title="Limanlar",
        subtitle="Yükleme (POL) ve boşaltma (POD) limanları ile ülke eşleştirmeleri",
        endpoint="tanimlamalar.index",
        fallback_url="/tanimlamalar/?tab=limanlar",
        params={"tab": "limanlar"},
        icon="transfer",
        accent="teal",
        unit="Aktif Liman",
        footer="POL / POD Liman Listesi",
        permission_key="master_data",
        is_yonetim_card=True,
    ),
    "tanim-gtip-kodlari": HubCardSpec(
        key="tanim-gtip-kodlari",
        title="GTİP / HS Kodları",
        subtitle="Doğal taş ihracat ve gümrük tarife (GTİP / HS) kod tanımları",
        endpoint="tanimlamalar.index",
        fallback_url="/tanimlamalar/?tab=gtip-kodlari",
        params={"tab": "gtip-kodlari"},
        icon="document",
        accent="blue",
        unit="Aktif Kod",
        footer="Gümrük Tarife Kodları",
        permission_key="master_data",
        is_yonetim_card=True,
    ),
    "karlilik-analizi": HubCardSpec(
        key="karlilik-analizi",
        title="Kârlılık Analizi",
        subtitle="Sipariş & sevkiyat bazlı giydirilmiş maliyet ve brüt kâr marjı",
        endpoint="rapor.karlilik_raporu",
        fallback_url="/rapor/karlilik",
        icon="sparkles",
        accent="amber",
        unit="Sevk Edilen",
        footer="Gerçek Kâr-Zarar",
        permission_key="stok_maliyet",
        is_yonetim_card=True,
    ),
    "ortakliklar": HubCardSpec(
        key="ortakliklar",
        title="İş Ortaklıkları",
        subtitle="Proje ortaklıkları, sermaye katkısı, vergi, pay hesaplaşma ve ekstre",
        endpoint="ortaklik.index",
        fallback_url="/ortaklik",
        icon="users",
        accent="indigo",
        unit="Açık Ortaklık",
        footer="Ortaklık Kâr & Hesaplaşma",
        permission_key="stok_maliyet",
        is_yonetim_card=True,
    ),
    "kasa-banka": HubCardSpec(
        key="kasa-banka",
        title="Kasa / Banka Tanımları",
        subtitle="Nakit kasalar, banka hesapları, IBAN ve KMH limiti",
        endpoint="master_data.kasabanka_list",
        fallback_url="/master-data/kasa-banka",
        icon="bank",
        accent="indigo",
        unit="Hesap",
        footer="KMH & Kullanılabilir Limit",
        permission_key="kasa_banka",
        is_yonetim_card=True,
    ),
    # --- Admin Panosu ---
    "kullanici-yetki": HubCardSpec(
        key="kullanici-yetki",
        title="Kullanıcı & Yetki Yönetimi",
        subtitle="Kullanıcı hesapları, birimler, roller ve Hub/kart yetki matrisi",
        endpoint="auth.kullanicilar_list",
        fallback_url="/auth/kullanicilar",
        icon="shield",
        accent="indigo",
        unit="Aktif Kullanıcı",
        footer="RBAC Yetki Yönetimi",
        permission_key="sistem_yonetimi",
    ),
    "firma-tanimlari": HubCardSpec(
        key="firma-tanimlari",
        title="Firma Tanımları",
        subtitle="Çok firmalı (Multi-Company) şirket ve vergi yönetimi",
        endpoint="auth.firmalar_list",
        fallback_url="/auth/firmalar",
        icon="building",
        accent="blue",
        unit="Aktif Firma",
        footer="Şirket & Vergi Bilgileri",
        permission_key="sistem_yonetimi",
    ),
    "sistem-denetim": HubCardSpec(
        key="sistem-denetim",
        title="Sistem Denetim Kayıtları",
        subtitle="Kritik silme, iptal, maliyet ve yetki işlemlerinin değiştirilemez kaydı",
        endpoint="sistem.denetim_kayitlari",
        fallback_url="/sistem/denetim-kayitlari",
        icon="document",
        accent="indigo",
        unit="Bugünkü İşlem",
        footer="Merkezi Denetim İzi",
        permission_key="sistem_yonetimi",
    ),
    "eposta-ayarlari": HubCardSpec(
        key="eposta-ayarlari",
        title="E-Posta Ayarları",
        subtitle="Firma ortak SMTP/IMAP hesabı, Fernet şifreli parola ve test gönderimi",
        endpoint="eposta.admin_ayarlari",
        fallback_url="/admin/eposta-ayarlari",
        icon="document",
        accent="blue",
        unit="Ortak Hesap",
        footer="SMTP / IMAP Yönetimi",
        permission_key="sistem_yonetimi",
    ),
    "sistem-sagligi": HubCardSpec(
        key="sistem-sagligi",
        title="Sistem Sağlığı",
        subtitle="Cari/kasa-banka bakiye mutabakatı, fatura bağlantıları ve yedek yaşı (salt-okunur)",
        endpoint="sistem.sistem_sagligi",
        fallback_url="/sistem/saglik",
        icon="shield",
        accent="amber",
        unit="Sorun / Uyarı",
        footer="Veri Tutarlılığı Tarayıcısı",
        permission_key="sistem_yonetimi",
    ),
    "veritabani-yedekleme": HubCardSpec(
        key="veritabani-yedekleme",
        title="Yedekleme & Kurtarma",
        subtitle="Sistem + Veri yedekleme, bulut eşitleme (rclone) ve felaket kurtarma",
        endpoint="sistem.admin_yedekleme",
        fallback_url="/admin/yedekleme",
        icon="shield",
        accent="teal",
        unit="Yedek",
        footer="Yerel & Bulut Yedekleme",
        permission_key="sistem_yonetimi",
    ),
}

# ============================================================================
# 6 ANA HUB TANIMI (Ana Sayfa Launchpad + /hub/<hub_kodu>)
# ============================================================================

HUB_SPECS: tuple[HubSpec, ...] = (
    HubSpec(
        key="muhasebe-finans",
        title="MUHASEBE & FİNANS",
        subtitle="Cari hesaplar, faturalama, tahsilat/ödeme, çek/senet, TCMB kurları ve maliyet dökümü",
        birim="MUHASEBE_FINANS",
        icon="bank",
        accent="blue",
        unit="Modül",
        quick_actions=(
            QuickActionSpec(
                label="+ Yeni Cari Kartı",
                endpoint="master_data.cari_create",
                fallback_url="/master-data/cariler/yeni",
                permission_key="master_data",
                action="yazma",
                emphasized=True,
                card_key="cari-kartlari",
                variant="emerald",
                icon="users",
            ),
            QuickActionSpec(
                label="+ Cari Hareket Ekle",
                endpoint="cari.hareketler_list",
                fallback_url="/cari/hareketler?yeni=1",
                params={"yeni": "1"},
                permission_key="master_data",
                action="yazma",
                card_key="cari-hareketler",
                variant="amber",
                icon="transfer",
            ),
            QuickActionSpec(
                label="+ Yeni Satış Faturası",
                endpoint="fatura.fatura_create",
                fallback_url="/fatura/yeni",
                permission_key="finans",
                action="yazma",
                card_key="satis-faturalari",
                variant="blue",
                icon="document",
            ),
            QuickActionSpec(
                label="+ Yeni Gelen Fatura",
                endpoint="gelen_fatura.gelen_fatura_create",
                fallback_url="/gelen-faturalar/yeni",
                permission_key="finans",
                action="yazma",
                card_key="gelen-faturalar",
                variant="amber",
                icon="document",
            ),
            QuickActionSpec(
                label="+ Tahsilat / Ödeme Kaydet",
                endpoint="finans.hareket_create",
                fallback_url="/finans/yeni",
                permission_key="finans",
                action="yazma",
                card_key="tahsilat-odeme",
                variant="emerald",
                icon="currency",
            ),
            QuickActionSpec(
                label="+ Yeni Çek / Senet",
                endpoint="ceksenet.ceksenet_create",
                fallback_url="/ceksenet/yeni",
                permission_key="finans",
                action="yazma",
                card_key="cek-senetler",
                variant="indigo",
                icon="document",
            ),
            QuickActionSpec(
                label="Nakit Akışı & Vade",
                endpoint="finans.nakit_akisi",
                fallback_url="/finans/nakit-akisi",
                permission_key="finans",
                action="okuma",
                card_key="nakit-akisi",
                variant="emerald",
                icon="currency",
            ),
        ),
        dept_cards=(
            "cari-hareketler",
            "cari-kartlari",
            "doviz-kurlari",
            "satis-faturalari",
            "gelen-faturalar",
            "tahsilat-odeme",
            "nakit-akisi",
            "sabit-giderler",
            "nakit-plan",
            "kdv-iade",
            "gcb-takip",
            "cek-senetler",
            "iade-reklamasyon-konsinye",
            "stok-maliyetleri",
        ),
        yonetim_cards=(
            "tanim-kdv",
            "tanim-tevkifat",
            "tanim-odeme-sekilleri",
            "tanim-sirket-kisaltmalari",
            "tanim-teslim-sekilleri",
            "tanim-depolar",
            "karlilik-analizi",
            "ortakliklar",
            "kasa-banka",
        ),
    ),
    HubSpec(
        key="uretim-stok",
        title="ÜRETİM & STOK YÖNETİMİ",
        subtitle="Blok kesim & fason imalat emirleri, blok/plaka/ebatlı lot stoğu ve transferler",
        birim="URETIM_STOK",
        icon="layers",
        accent="teal",
        unit="Aktif Lot",
        quick_actions=(
            QuickActionSpec(
                label="+ Yeni Kesim Emri",
                endpoint="uretim.uretim_create",
                fallback_url="/uretim/yeni",
                permission_key="uretim",
                action="yazma",
                emphasized=True,
                card_key="uretim-fason-imalat",
                variant="blue",
                icon="stone",
            ),
            QuickActionSpec(
                label="+ Excel Toplu Stok İçe Aktar",
                endpoint="stok.excel_import_shortcut",
                fallback_url="/stok/excel-import",
                permission_key="stok",
                action="yazma",
                card_key="stok-lot-yonetimi",
                variant="amber",
                icon="document",
            ),
            QuickActionSpec(
                label="+ Tekil Stok Girişi",
                endpoint="stok.lot_create",
                fallback_url="/stok/lotlar/yeni",
                permission_key="stok",
                action="yazma",
                card_key="stok-lot-yonetimi",
                variant="emerald",
                icon="layers",
            ),
            QuickActionSpec(
                label="+ Stok Transferi",
                endpoint="stok.hareket_create",
                fallback_url="/stok/hareketler/yeni",
                permission_key="stok",
                action="yazma",
                card_key="stok-hareketleri",
                variant="amber",
                icon="transfer",
            ),
        ),
        dept_cards=(
            "uretim-fason-imalat",
            "stok-lot-yonetimi",
            "stok-hareketleri",
        ),
        yonetim_cards=(
            "tanim-tas-cinsleri",
            "tanim-yuzey-islemleri",
        ),
    ),
    HubSpec(
        key="pazarlama-satis",
        title="PAZARLAMA & SATIŞ",
        subtitle="Proforma & kesin siparişler, müşteri ilişkileri (CRM) ve müşteri portföyü",
        birim="PAZARLAMA_SATIS",
        icon="document",
        accent="indigo",
        unit="Açık Belge",
        quick_actions=(
            QuickActionSpec(
                label="+ Yeni Proforma",
                endpoint="siparis.siparis_create",
                fallback_url="/siparis/yeni?belge_tipi=PROFORMA",
                params={"belge_tipi": "PROFORMA"},
                permission_key="siparis",
                action="yazma",
                emphasized=True,
                card_key="siparis-proforma",
                variant="blue",
                icon="document",
            ),
            QuickActionSpec(
                label="+ Yeni Sipariş",
                endpoint="siparis.siparis_create",
                fallback_url="/siparis/yeni?belge_tipi=KES%C4%B0N+S%C4%B0PAR%C4%B0%C5%9E",
                params={"belge_tipi": "KESİN SİPARİŞ"},
                permission_key="siparis",
                action="yazma",
                card_key="siparis-proforma",
                variant="blue",
                icon="document",
            ),
            QuickActionSpec(
                label="+ Yeni Müşteri Kartı",
                endpoint="master_data.cari_create",
                fallback_url="/master-data/cariler/yeni?sadece_musteri=1",
                params={"sadece_musteri": "1"},
                permission_key="master_data",
                action="yazma",
                card_key="musteri-kartlari",
                variant="emerald",
                icon="users",
            ),
            QuickActionSpec(
                label="+ CRM Temas Kaydı",
                endpoint="launchpad.pazarlama_crm",
                fallback_url="/pazarlama/crm?yeni=1",
                params={"yeni": "1"},
                permission_key="master_data",
                action="yazma",
                card_key="crm-formu",
                variant="indigo",
                icon="users",
            ),
        ),
        dept_cards=(
            "siparis-proforma",
            "crm-formu",
            "musteri-kartlari",
        ),
        yonetim_cards=(
            "tanim-tas-cinsleri",
            "tanim-yuzey-islemleri",
            "tanim-teslim-sekilleri",
            "tanim-limanlar",
            "tanim-gtip-kodlari",
        ),
    ),
    HubSpec(
        key="sevkiyat",
        title="SEVKİYAT",
        subtitle="Konteyner yükleme, mühür, kısmi sevkiyat irsaliyeleri ve depo sahaları",
        birim="SEVKIYAT",
        icon="transfer",
        accent="teal",
        unit="Sevk Edilen",
        quick_actions=(
            QuickActionSpec(
                label="+ Yeni Sevkiyat Emri",
                endpoint="sevkiyat.sevkiyat_create",
                fallback_url="/sevkiyat/yeni",
                permission_key="sevkiyat",
                action="yazma",
                emphasized=True,
                card_key="sevkiyat-konteyner",
                variant="blue",
                icon="transfer",
            ),
            QuickActionSpec(
                label="+ Konteyner / İrsaliye Oluştur",
                endpoint="sevkiyat.sevkiyat_create",
                fallback_url="/sevkiyat/yeni?tip=konteyner",
                params={"tip": "konteyner"},
                permission_key="sevkiyat",
                action="yazma",
                card_key="sevkiyat-konteyner",
                variant="amber",
                icon="document",
            ),
            QuickActionSpec(
                label="+ Depo Transferi",
                endpoint="stok.hareket_create",
                fallback_url="/stok/hareketler/yeni?hareket_tipi=TRANSFER",
                params={"hareket_tipi": "TRANSFER"},
                permission_key="stok",
                action="yazma",
                card_key="depo-sahalar",
                variant="amber",
                icon="transfer",
            ),
        ),
        dept_cards=(
            "depo-sahalar",
            "sevkiyat-konteyner",
            "ihracat-operasyon",
            "gcb-takip",
        ),
        yonetim_cards=(
            "tanim-depolar",
            "tanim-limanlar",
        ),
    ),
    HubSpec(
        key="yonetim-panosu",
        title="YÖNETİM PANOSU",
        subtitle="Vergi, taş/yüzey, teslim, ödeme, depo parametreleri, kasa/banka ve kârlılık analizi",
        birim="YONETIM",
        icon="sparkles",
        accent="amber",
        unit="Tanım & Rapor",
        quick_actions=(),
        dept_cards=(
            "tanim-kdv",
            "tanim-tevkifat",
            "tanim-odeme-sekilleri",
            "tanim-sirket-kisaltmalari",
            "tanim-tas-cinsleri",
            "tanim-yuzey-islemleri",
            "tanim-teslim-sekilleri",
            "tanim-limanlar",
            "tanim-gtip-kodlari",
            "tanim-depolar",
            "karlilik-analizi",
            "ortakliklar",
            "kasa-banka",
        ),
        yonetim_cards=(),
    ),
    HubSpec(
        key="admin-panosu",
        title="ADMIN PANOSU",
        subtitle="Kullanıcı hesapları, birim/hub yetki matrisi, firma tanımları ve sistem denetim kayıtları",
        birim="ADMIN",
        icon="shield",
        accent="indigo",
        unit="Aktif Kullanıcı",
        quick_actions=(
            QuickActionSpec(
                label="+ Yeni Kullanıcı Ekle",
                endpoint="auth.kullanici_create",
                fallback_url="/auth/kullanicilar/yeni",
                permission_key="sistem_yonetimi",
                action="yazma",
                emphasized=True,
                card_key="kullanici-yetki",
                variant="emerald",
                icon="users",
            ),
            QuickActionSpec(
                label="Rol & Yetki Matrisi",
                endpoint="auth.kullanicilar_list",
                fallback_url="/auth/kullanicilar",
                permission_key="sistem_yonetimi",
                action="okuma",
                card_key="kullanici-yetki",
                variant="indigo",
                icon="shield",
            ),
            QuickActionSpec(
                label="Denetim Kayıtları",
                endpoint="sistem.denetim_kayitlari",
                fallback_url="/sistem/denetim-kayitlari",
                permission_key="sistem_yonetimi",
                action="okuma",
                card_key="sistem-denetim",
                variant="indigo",
                icon="document",
            ),
            QuickActionSpec(
                label="Veritabanı Yedekleme",
                endpoint="sistem.admin_yedekleme",
                fallback_url="/admin/yedekleme",
                permission_key="sistem_yonetimi",
                action="okuma",
                card_key="veritabani-yedekleme",
                variant="blue",
                icon="shield",
            ),
        ),
        dept_cards=(
            "kullanici-yetki",
            "firma-tanimlari",
            "eposta-ayarlari",
            "sistem-denetim",
            "sistem-sagligi",
            "veritabani-yedekleme",
        ),
        yonetim_cards=(
            "karlilik-analizi",
        ),
    ),
)

HUB_MAP: dict[str, HubSpec] = {h.key: h for h in HUB_SPECS}
ALL_HUB_KEYS: tuple[str, ...] = tuple(h.key for h in HUB_SPECS)
ALL_CARD_KEYS: tuple[str, ...] = tuple(CARD_CATALOG.keys())

HUB_DISPLAY_NAMES: dict[str, str] = {
    "muhasebe-finans": "Muhasebe & Finans",
    "uretim-stok": "Üretim & Stok Yönetimi",
    "pazarlama-satis": "Pazarlama & Satış",
    "sevkiyat": "Sevkiyat",
    "yonetim-panosu": "Yönetim Panosu",
    "admin-panosu": "Admin Panosu",
}

BIRIM_TO_HUB: dict[str, str] = {h.birim: h.key for h in HUB_SPECS}

# Tanimlamalar sekme kodu -> Kart anahtarı eşlemesi
TANIM_TAB_TO_CARD_KEY: dict[str, str] = {
    "kdv": "tanim-kdv",
    "tevkifat": "tanim-tevkifat",
    "odeme-sekilleri": "tanim-odeme-sekilleri",
    "firma-kisaltmalari": "tanim-sirket-kisaltmalari",
    "tas-cinsleri": "tanim-tas-cinsleri",
    "yuzey-islemleri": "tanim-yuzey-islemleri",
    "teslim-sekilleri": "tanim-teslim-sekilleri",
    "limanlar": "tanim-limanlar",
    "gtip-kodlari": "tanim-gtip-kodlari",
    "depolar": "tanim-depolar",
}

# Alt Kart -> Otomatik senkronize edilecek backend modül yetkileri eşlemesi
CARD_TO_MODULE_PERMS: dict[str, tuple[str, ...]] = {
    "cari-hareketler": ("master_data", "finans"),
    "cari-kartlari": ("master_data",),
    "doviz-kurlari": ("doviz",),
    "satis-faturalari": ("finans", "master_data", "stok"),
    "gelen-faturalar": ("finans", "master_data"),
    "tahsilat-odeme": ("finans", "kasa_banka", "master_data"),
    "nakit-akisi": ("finans", "kasa_banka", "master_data"),
    "cek-senetler": ("finans", "kasa_banka", "master_data"),
    "stok-maliyetleri": ("stok_maliyet", "stok", "master_data"),
    "uretim-fason-imalat": ("uretim", "stok", "master_data"),
    "stok-lot-yonetimi": ("stok", "master_data"),
    "stok-hareketleri": ("stok", "master_data"),
    "siparis-proforma": ("siparis", "master_data", "stok"),
    "crm-formu": ("master_data",),
    "musteri-kartlari": ("master_data",),
    "depo-sahalar": ("stok",),
    "sevkiyat-konteyner": ("sevkiyat", "siparis", "stok"),
    "ihracat-operasyon": ("sevkiyat", "siparis", "stok"),
    "gcb-takip": ("finans", "sevkiyat"),
    "tanim-kdv": ("master_data",),
    "tanim-tevkifat": ("master_data",),
    "tanim-odeme-sekilleri": ("master_data",),
    "tanim-sirket-kisaltmalari": ("master_data",),
    "tanim-tas-cinsleri": ("master_data",),
    "tanim-yuzey-islemleri": ("master_data",),
    "tanim-teslim-sekilleri": ("master_data",),
    "tanim-limanlar": ("master_data",),
    "tanim-gtip-kodlari": ("master_data",),
    "tanim-depolar": ("master_data", "stok"),
    "karlilik-analizi": ("raporlar", "stok_maliyet"),
    "ortakliklar": ("raporlar", "stok_maliyet"),
    "kasa-banka": ("kasa_banka", "finans"),
    "kullanici-yetki": ("sistem_yonetimi",),
    "firma-tanimlari": ("sistem_yonetimi",),
    "eposta-ayarlari": ("sistem_yonetimi",),
    "sistem-denetim": ("denetim", "sistem_yonetimi"),
    "veritabani-yedekleme": ("sistem_yonetimi",),
    "sistem-sagligi": ("sistem_yonetimi",),
}


def derive_module_permissions_from_cards(
    card_keys: list[str] | tuple[str, ...],
    *,
    can_write: bool = True,
) -> dict[str, dict[str, bool]]:
    """İşaretlenen alt kartlardan backend modül okuma/yazma yetki sözlüğünü otomatik türetir."""
    from core.models import YETKI_MODUL_ANAHTARLARI

    perms: dict[str, dict[str, bool]] = {
        key: {"okuma": False, "yazma": False} for key in YETKI_MODUL_ANAHTARLARI
    }
    for ck in card_keys:
        for mod_key in CARD_TO_MODULE_PERMS.get(ck, ()):
            if mod_key in perms:
                perms[mod_key] = {"okuma": True, "yazma": bool(can_write)}
    return perms


def cards_grant_module_permission(
    card_keys: list[str] | tuple[str, ...] | None,
    module_key: str,
) -> bool:
    """Kullanıcının izinli alt kartları belirtilen backend modül iznini kapsıyor mu kontrol eder."""
    if not card_keys:
        return False
    return any(module_key in CARD_TO_MODULE_PERMS.get(ck, ()) for ck in card_keys)


def get_hub_spec(hub_key: str | None) -> HubSpec | None:
    if not hub_key:
        return None
    return HUB_MAP.get(hub_key.strip().lower())


def build_default_hub_card_permissions(
    birim: str | None,
    rol_adi: str | None = None,
) -> tuple[list[str], list[str]]:
    """Birim ve rol seçimine göre varsayılan izinli Hub ve alt kart anahtarlarını önerir."""
    b = (birim or "").strip().upper()
    r = tr_upper((rol_adi or "").strip())

    if b == "ADMIN" or r == "YÖNETİCİ":
        return list(ALL_HUB_KEYS), list(ALL_CARD_KEYS)

    target_hub_key = BIRIM_TO_HUB.get(b)
    if target_hub_key and target_hub_key in HUB_MAP:
        hub = HUB_MAP[target_hub_key]
        return [hub.key], list(hub.all_card_keys)

    # Birim seçilmediyse rol şablonundan öner
    if r == "MUHASEBE":
        hub = HUB_MAP["muhasebe-finans"]
        return [hub.key], list(hub.all_card_keys)
    if r == "DEPO":
        hubs = [HUB_MAP["uretim-stok"], HUB_MAP["sevkiyat"]]
        cards = list(dict.fromkeys(c for h in hubs for c in h.all_card_keys))
        return [h.key for h in hubs], cards
    if r == "OPERASYON":
        hubs = [HUB_MAP["uretim-stok"], HUB_MAP["pazarlama-satis"], HUB_MAP["sevkiyat"]]
        cards = list(dict.fromkeys(c for h in hubs for c in h.all_card_keys))
        return [h.key for h in hubs], cards

    # Varsayılan (İZLEYİCİ vb.): Yönetim Panosu hariç temel operasyon veya sadece okuma
    return ["muhasebe-finans", "uretim-stok", "pazarlama-satis", "sevkiyat"], list(
        dict.fromkeys(
            c
            for k in ("muhasebe-finans", "uretim-stok", "pazarlama-satis", "sevkiyat")
            for c in HUB_MAP[k].all_card_keys
        )
    )


def resolve_endpoint_card_key(endpoint: str | None, args: dict[str, Any] | None = None) -> str | None:
    """Aktif Flask endpoint ve sorgu parametrelerinden ilgili kart anahtarını çözümler."""
    ep = (endpoint or "").strip()
    if not ep:
        return None
    qargs = args or {}

    if ep == "tanimlamalar.index":
        tab = str(qargs.get("tab") or "kdv").strip().lower()
        return TANIM_TAB_TO_CARD_KEY.get(tab, "tanim-kdv")
    if ep.startswith("launchpad.pazarlama_crm") or ep.startswith("cari.crm"):
        return "crm-formu"
    if ep == "launchpad.pazarlama_musteriler_redirect":
        return "musteri-kartlari"
    if ep.startswith("cari."):
        return "cari-hareketler"
    if ep in ("master_data.cariler_list", "master_data.cari_create", "master_data.cari_edit"):
        if str(qargs.get("sadece_musteri") or "") == "1":
            return "musteri-kartlari"
        return "cari-kartlari"
    if ep.startswith("master_data.doviz"):
        return "doviz-kurlari"
    if ep.startswith("master_data.kasabanka"):
        return "kasa-banka"
    if ep.startswith("master_data.tas_cins"):
        return "tanim-tas-cinsleri"
    if ep.startswith("master_data.yuzey_islem"):
        return "tanim-yuzey-islemleri"
    if ep.startswith("fatura."):
        return "satis-faturalari"
    if ep.startswith("gcb."):
        return "gcb-takip"
    if ep.startswith("gelen_fatura."):
        return "gelen-faturalar"
    if ep in ("finans.nakit_akisi", "finans.nakit_akisi_export"):
        return "nakit-akisi"
    if ep.startswith("finans.sabit_gider"):
        return "sabit-giderler"
    if ep.startswith("finans.nakit_plan"):
        return "nakit-plan"
    if ep.startswith("kdv_iade."):
        return "kdv-iade"
    if ep.startswith("finans."):
        return "tahsilat-odeme"
    if ep.startswith("ceksenet."):
        return "cek-senetler"
    if ep.startswith("stok.maliyet"):
        return "stok-maliyetleri"
    if ep.startswith("stok.depo"):
        return "depo-sahalar"
    if ep.startswith("stok.hareket"):
        return "stok-hareketleri"
    if ep.startswith("stok."):
        return "stok-lot-yonetimi"
    if ep.startswith("uretim."):
        return "uretim-fason-imalat"
    if ep.startswith("siparis."):
        return "siparis-proforma"
    if ep == "sevkiyat.ihracat_operasyon_list":
        return "ihracat-operasyon"
    if ep.startswith("sevkiyat."):
        return "sevkiyat-konteyner"
    if ep.startswith("rapor."):
        return "karlilik-analizi"
    if ep.startswith("ortaklik."):
        return "ortakliklar"
    if ep.startswith("auth.kullanici"):
        return "kullanici-yetki"
    if ep.startswith("auth.firma"):
        return "firma-tanimlari"
    if ep == "sistem.sistem_sagligi":
        return "sistem-sagligi"
    if ep.startswith("sistem.admin_yedekleme"):
        return "veritabani-yedekleme"
    if ep.startswith("sistem."):
        return "sistem-denetim"
    if ep == "eposta.admin_ayarlari":
        return "eposta-ayarlari"
    return None


def resolve_parent_hub(
    endpoint: str | None,
    *,
    request_args: dict[str, Any] | None = None,
    referrer: str | None = None,
) -> dict[str, str] | None:
    """Alt sayfalar için üst Hub bilgisini (key, title, url) referrer veya endpoint üzerinden çözümler.

    Ana sayfa (/), Hub sayfaları (/hub/<hub_kodu>) ve oturum/firma seçim ekranları için None döndürür.
    """
    ep = (endpoint or "").strip()
    if not ep or ep in (
        "launchpad.index",
        "launchpad.hub_view",
        "launchpad.search",
        "auth.login",
        "auth.logout",
        "auth.firma_sec",
        "auth.firma_degistir",
        "auth.sifre_degistir",
    ):
        return None

    # 1) Kullanıcı doğrudan bir Hub sayfasından (/hub/<hub_kodu>) geldiyse o Hub'ı koru
    if referrer:
        from urllib.parse import urlparse

        ref_path = urlparse(referrer).path or ""
        if ref_path.startswith("/hub/"):
            slug = ref_path[len("/hub/") :].strip("/").lower()
            if slug in HUB_MAP:
                return {
                    "key": slug,
                    "title": HUB_DISPLAY_NAMES.get(slug, HUB_MAP[slug].title),
                    "url": _safe_url("launchpad.hub_view", f"/hub/{slug}", hub_kodu=slug),
                }

    # 2) Endpoint + sorgu parametrelerinden varsayılan üst Hub'ı belirle
    args = request_args or {}
    hub_slug: str | None = None

    if (
        ep.startswith("launchpad.pazarlama_crm")
        or ep == "launchpad.pazarlama_musteriler_redirect"
        or ep.startswith("siparis.")
        or (
            ep in ("master_data.cariler_list", "master_data.cari_create", "master_data.cari_edit")
            and str(args.get("sadece_musteri") or "") == "1"
        )
    ):
        hub_slug = "pazarlama-satis"
    elif (
        ep.startswith("cari.")
        or ep.startswith("fatura.")
        or ep.startswith("gcb.")
        or ep.startswith("gelen_fatura.")
        or ep.startswith("finans.")
        or ep.startswith("kdv_iade.")
        or ep.startswith("ceksenet.")
        or ep.startswith("stok.maliyet")
        or ep.startswith("master_data.cari")
        or ep.startswith("master_data.doviz")
    ):
        hub_slug = "muhasebe-finans"
    elif ep.startswith("sevkiyat.") or ep.startswith("stok.depo"):
        hub_slug = "sevkiyat"
    elif ep.startswith("uretim.") or ep.startswith("stok."):
        hub_slug = "uretim-stok"
    elif (
        ep.startswith("tanimlamalar.")
        or ep.startswith("rapor.")
        or ep.startswith("ortaklik.")
        or ep.startswith("master_data.kasabanka")
        or ep.startswith("master_data.tas_cins")
        or ep.startswith("master_data.yuzey_islem")
        or ep.startswith("master_data.")
    ):
        hub_slug = "yonetim-panosu"
    elif ep.startswith("auth.") or ep.startswith("sistem.") or ep == "eposta.admin_ayarlari":
        hub_slug = "admin-panosu"

    if hub_slug and hub_slug in HUB_MAP:
        return {
            "key": hub_slug,
            "title": HUB_DISPLAY_NAMES.get(hub_slug, HUB_MAP[hub_slug].title),
            "url": _safe_url("launchpad.hub_view", f"/hub/{hub_slug}", hub_kodu=hub_slug),
        }
    return None


def resolve_back_fallback_url(endpoint: str | None) -> str:
    """Doğrudan açılan sayfalarda '← Geri' butonu için aktif modülün ana liste/hub URL'sini döndürür."""
    ep = (endpoint or "").strip()
    if not ep or ep in ("launchpad.index", "launchpad.search", "launchpad.hub_view"):
        return _safe_url("launchpad.index", "/")

    # CRM / Pazarlama
    if ep.startswith("launchpad.pazarlama_crm") or ep.startswith("cari.crm"):
        return _safe_url("launchpad.hub_view", "/hub/pazarlama-satis", hub_kodu="pazarlama-satis")

    # Cari & Ana Veriler
    if ep.startswith("cari."):
        return _safe_url("master_data.cariler_list", "/master-data/cariler")
    if ep in ("master_data.cari_create", "master_data.cari_edit"):
        return _safe_url("master_data.cariler_list", "/master-data/cariler")
    if ep in ("master_data.kasabanka_create", "master_data.kasabanka_edit"):
        return _safe_url("master_data.kasabanka_list", "/master-data/kasa-banka")
    if ep in ("master_data.urun_create", "master_data.urun_edit"):
        return _safe_url("master_data.urunler_list", "/master-data/urunler")
    if ep in ("master_data.doviz_create", "master_data.doviz_edit"):
        return _safe_url("master_data.doviz_list", "/master-data/doviz-kurlari")
    if ep.startswith("master_data."):
        return _safe_url("launchpad.hub_view", "/hub/muhasebe-finans", hub_kodu="muhasebe-finans")

    # Stok & Maliyet
    if ep.startswith("stok."):
        if ep == "stok.lotlar_list":
            return _safe_url("launchpad.hub_view", "/hub/uretim-stok", hub_kodu="uretim-stok")
        if ep in ("stok.depo_create", "stok.depo_edit"):
            return _safe_url("stok.depolar_list", "/stok/depolar")
        if ep == "stok.hareket_create":
            return _safe_url("stok.hareketler_list", "/stok/hareketler")
        if ep == "stok.maliyetler_list":
            return _safe_url("launchpad.hub_view", "/hub/muhasebe-finans", hub_kodu="muhasebe-finans")
        return _safe_url("stok.lotlar_list", "/stok/lotlar")

    # Üretim
    if ep.startswith("uretim."):
        if ep == "uretim.uretim_list":
            return _safe_url("launchpad.hub_view", "/hub/uretim-stok", hub_kodu="uretim-stok")
        return _safe_url("uretim.uretim_list", "/uretim/")

    # Satış & Lojistik
    if ep.startswith("siparis."):
        if ep == "siparis.siparisler_list":
            return _safe_url("launchpad.hub_view", "/hub/pazarlama-satis", hub_kodu="pazarlama-satis")
        return _safe_url("siparis.siparisler_list", "/siparis/")
    if ep.startswith("sevkiyat."):
        if ep in ("sevkiyat.sevkiyat_list", "sevkiyat.ihracat_operasyon_list"):
            return _safe_url("launchpad.hub_view", "/hub/sevkiyat", hub_kodu="sevkiyat")
        return _safe_url("sevkiyat.sevkiyat_list", "/sevkiyat/")
    if ep.startswith("fatura."):
        if ep == "fatura.faturalar_list":
            return _safe_url("launchpad.hub_view", "/hub/muhasebe-finans", hub_kodu="muhasebe-finans")
        return _safe_url("fatura.faturalar_list", "/fatura/")
    if ep.startswith("gcb."):
        if ep == "gcb.gcb_list":
            return _safe_url("launchpad.hub_view", "/hub/muhasebe-finans", hub_kodu="muhasebe-finans")
        return _safe_url("gcb.gcb_list", "/gcb/")
    if ep.startswith("gelen_fatura."):
        if ep == "gelen_fatura.gelen_faturalar_list":
            return _safe_url("launchpad.hub_view", "/hub/muhasebe-finans", hub_kodu="muhasebe-finans")
        return _safe_url("gelen_fatura.gelen_faturalar_list", "/gelen-faturalar/")

    # Finans & Rapor
    if ep.startswith("finans."):
        if ep in (
            "finans.hareketler_list",
            "finans.nakit_akisi",
            "finans.nakit_akisi_export",
            "finans.sabit_giderler_list",
            "finans.nakit_plan_list",
        ):
            return _safe_url("launchpad.hub_view", "/hub/muhasebe-finans", hub_kodu="muhasebe-finans")
        return _safe_url("finans.hareketler_list", "/finans/")
    if ep.startswith("kdv_iade."):
        return _safe_url("launchpad.hub_view", "/hub/muhasebe-finans", hub_kodu="muhasebe-finans")
    if ep.startswith("ceksenet."):
        if ep == "ceksenet.ceksenet_list":
            return _safe_url("launchpad.hub_view", "/hub/muhasebe-finans", hub_kodu="muhasebe-finans")
        return _safe_url("ceksenet.ceksenet_list", "/ceksenet/")
    if ep.startswith("rapor.") or ep.startswith("ortaklik."):
        return _safe_url("launchpad.hub_view", "/hub/yonetim-panosu", hub_kodu="yonetim-panosu")
    if ep.startswith("tanimlamalar."):
        return _safe_url("launchpad.hub_view", "/hub/yonetim-panosu", hub_kodu="yonetim-panosu")

    # Sistem / Yetki
    if ep in ("auth.firma_create", "auth.firma_edit"):
        return _safe_url("auth.firmalar_list", "/auth/firmalar")
    if ep in ("auth.kullanici_create", "auth.kullanici_edit", "auth.kullanici_yetkiler"):
        return _safe_url("auth.kullanicilar_list", "/auth/kullanicilar")
    if ep.startswith("auth.") or ep.startswith("sistem."):
        return _safe_url("launchpad.hub_view", "/hub/admin-panosu", hub_kodu="admin-panosu")

    return _safe_url("launchpad.index", "/")


def build_hub_nav_groups(
    *,
    can_access_hub_fn: Callable[[str], bool] | None = None,
    can_access_card_fn: Callable[[str], bool] | None = None,
) -> list[dict[str, Any]]:
    """Shell Bar üst açılır menüsü için 6 Hub ve yetkili alt kartlarını üretir."""
    groups: list[dict[str, Any]] = []
    for hub in HUB_SPECS:
        if can_access_hub_fn is not None and not can_access_hub_fn(hub.key):
            continue
        items: list[dict[str, Any]] = []
        for card_key in hub.all_card_keys:
            card = CARD_CATALOG.get(card_key)
            if card is None:
                continue
            if can_access_card_fn is not None and not can_access_card_fn(card.key):
                continue
            items.append(
                {
                    "key": card.key,
                    "title": card.title,
                    "endpoint": card.endpoint,
                    "url": card.resolve_url(),
                }
            )
        groups.append(
            {
                "key": hub.key,
                "name": hub.title,
                "url": _safe_url("launchpad.hub_view", f"/hub/{hub.key}", hub_kodu=hub.key),
                "tiles": items,
            }
        )
    return groups


def build_context_subnav(
    endpoint: str | None,
    *,
    request_args: dict[str, str] | None = None,
    can_read_fn: Callable[[str], bool] | None = None,
    can_write_fn: Callable[[str], bool] | None = None,
    can_view_cost_fn: Callable[[], bool] | None = None,
) -> dict[str, Any] | None:
    """Aktif ekranın ait olduğu modül grubu için kompakt hızlı geçiş sekme çubuğunu üretir."""
    ep = (endpoint or "").strip()
    if not ep:
        return None
    args = request_args or {}

    def _allow_read(perm: str | None) -> bool:
        if perm is None or can_read_fn is None:
            return True
        return bool(can_read_fn(perm))

    def _allow_write(perm: str | None) -> bool:
        if perm is None or can_write_fn is None:
            return True
        return bool(can_write_fn(perm))

    group_label = ""
    raw_tabs: list[dict[str, Any]] = []

    # 0) Pazarlama & CRM Grubu
    if (
        ep.startswith("launchpad.pazarlama_crm")
        or ep.startswith("cari.crm")
        or (
            ep in ("master_data.cariler_list", "master_data.cari_create")
            and str(args.get("sadece_musteri") or "") == "1"
        )
    ):
        group_label = "Pazarlama & Satış"
        raw_tabs = [
            {
                "label": "Sipariş & Proforma",
                "url": _safe_url("siparis.siparisler_list", "/siparis/"),
                "active": ep.startswith("siparis."),
                "visible": _allow_read("siparis"),
            },
            {
                "label": "CRM Formu",
                "url": _safe_url("launchpad.pazarlama_crm", "/pazarlama/crm"),
                "active": ep.startswith("launchpad.pazarlama_crm"),
                "visible": _allow_read("master_data"),
            },
            {
                "label": "Müşteri Kartları",
                "url": _safe_url(
                    "master_data.cariler_list",
                    "/master-data/cariler?sadece_musteri=1",
                    sadece_musteri="1",
                ),
                "active": ep in ("master_data.cariler_list", "master_data.cari_create"),
                "visible": _allow_read("master_data"),
            },
        ]

    # 1) Cari Grubu
    elif ep.startswith("cari.") or ep in (
        "master_data.cariler_list",
        "master_data.cari_create",
        "master_data.cari_edit",
    ):
        group_label = "Cari"
        raw_tabs = [
            {
                "label": "Cari Kartları",
                "url": _safe_url("master_data.cariler_list", "/master-data/cariler"),
                "active": ep in (
                    "master_data.cariler_list",
                    "master_data.cari_create",
                    "master_data.cari_edit",
                    "cari.cari_detail",
                    "cari.cari_ekstre",
                    "cari.cari_siparis_ekstresi",
                ),
                "visible": _allow_read("master_data"),
            },
            {
                "label": "Tüm Cari Hareketler",
                "url": _safe_url("cari.hareketler_list", "/cari/hareketler"),
                "active": ep == "cari.hareketler_list",
                "visible": _allow_read("master_data"),
            },
            {
                "label": "Kur Farkı Hesapla",
                "url": _safe_url("cari.kur_farki_index", "/cari/kur-farki"),
                "active": ep in ("cari.kur_farki_index", "cari.cari_kur_farki"),
                "visible": _allow_read("finans"),
            },
        ]

    # 2) Stok & Maliyet Grubu
    elif ep.startswith("stok."):
        group_label = "Stok & Maliyet"
        excel_open = ep == "stok.lotlar_list" and args.get("open_excel") == "1"
        raw_tabs = [
            {
                "label": "Stok & Lot Listesi",
                "url": _safe_url("stok.lotlar_list", "/stok/lotlar"),
                "active": (
                    ep in ("stok.lotlar_list", "stok.lot_create", "stok.lot_edit", "stok.lot_detail")
                    and not excel_open
                ),
                "visible": _allow_read("stok"),
            },
            {
                "label": "Excel İçe Aktar",
                "url": _safe_url("stok.excel_import_shortcut", "/stok/excel-import"),
                "active": excel_open or ep == "stok.excel_import_shortcut",
                "visible": _allow_write("stok"),
            },
            {
                "label": "Merkezi Maliyet Dökümü",
                "url": "/stok/maliyet-dokumu",
                "active": ep == "stok.maliyetler_list",
                "visible": (can_view_cost_fn() if can_view_cost_fn is not None else True),
            },
            {
                "label": "Stok Hareketleri",
                "url": _safe_url("stok.hareketler_list", "/stok/hareketler"),
                "active": ep in ("stok.hareketler_list", "stok.hareket_create"),
                "visible": _allow_read("stok"),
            },
            {
                "label": "Depolar",
                "url": _safe_url("stok.depolar_list", "/stok/depolar"),
                "active": ep in ("stok.depolar_list", "stok.depo_create", "stok.depo_edit"),
                "visible": _allow_read("stok"),
            },
        ]

    # 3) Üretim Grubu
    elif ep.startswith("uretim."):
        group_label = "Üretim & Fason İmalat"
        raw_tabs = [
            {
                "label": "Kesim Emirleri",
                "url": _safe_url("uretim.uretim_list", "/uretim/"),
                "active": ep in ("uretim.uretim_list", "uretim.uretim_detail"),
                "visible": _allow_read("uretim"),
            },
            {
                "label": "Yeni Kesim Emri",
                "url": _safe_url("uretim.uretim_create", "/uretim/yeni"),
                "active": ep == "uretim.uretim_create",
                "visible": _allow_write("uretim"),
            },
        ]

    # 4) Satış & Lojistik Grubu
    elif (
        ep.startswith("siparis.")
        or ep.startswith("sevkiyat.")
        or ep.startswith("fatura.")
        or ep.startswith("gcb.")
    ):
        group_label = "Satış & Lojistik"
        raw_tabs = [
            {
                "label": "Proforma & Siparişler",
                "url": _safe_url("siparis.siparisler_list", "/siparis/"),
                "active": ep.startswith("siparis."),
                "visible": _allow_read("siparis"),
            },
            {
                "label": "Sevkiyat & Konteyner",
                "url": _safe_url("sevkiyat.sevkiyat_list", "/sevkiyat/"),
                "active": ep.startswith("sevkiyat.") and ep != "sevkiyat.ihracat_operasyon_list",
                "visible": _allow_read("sevkiyat"),
            },
            {
                "label": "İhracat Operasyon & Evrak",
                "url": _safe_url("sevkiyat.ihracat_operasyon_list", "/sevkiyat/ihracat-operasyon"),
                "active": ep == "sevkiyat.ihracat_operasyon_list",
                "visible": _allow_read("sevkiyat"),
            },
            {
                "label": "GÇB Takip & İntaç",
                "url": _safe_url("gcb.gcb_list", "/gcb/"),
                "active": ep.startswith("gcb."),
                "visible": _allow_read("gcb"),
            },
            {
                "label": "Satış Faturaları",
                "url": _safe_url("fatura.faturalar_list", "/fatura/"),
                "active": ep.startswith("fatura."),
                "visible": _allow_read("finans"),
            },
        ]

    # 5) Finans & Rapor Grubu
    elif (
        ep.startswith("finans.")
        or ep.startswith("kdv_iade.")
        or ep.startswith("gelen_fatura.")
        or ep.startswith("ceksenet.")
        or ep.startswith("rapor.")
        or ep
        in (
            "master_data.kasabanka_list",
            "master_data.kasabanka_create",
            "master_data.kasabanka_edit",
        )
    ):
        group_label = "Finans & Rapor"
        raw_tabs = [
            {
                "label": "Gelen Faturalar",
                "url": _safe_url("gelen_fatura.gelen_faturalar_list", "/gelen-faturalar/"),
                "active": ep.startswith("gelen_fatura."),
                "visible": _allow_read("finans"),
            },
            {
                "label": "Kasa & Banka",
                "url": _safe_url("master_data.kasabanka_list", "/master-data/kasa-banka"),
                "active": ep in (
                    "master_data.kasabanka_list",
                    "master_data.kasabanka_create",
                    "master_data.kasabanka_edit",
                ),
                "visible": _allow_read("master_data"),
            },
            {
                "label": "Tahsilat & Ödeme",
                "url": "/finans/hareketler",
                "active": ep.startswith("finans.")
                and ep
                not in (
                    "finans.nakit_akisi",
                    "finans.nakit_akisi_export",
                    "finans.sabit_giderler_list",
                    "finans.sabit_gider_create",
                    "finans.sabit_gider_update",
                    "finans.sabit_gider_toggle",
                    "finans.sabit_gider_delete",
                    "finans.nakit_plan_list",
                    "finans.nakit_plan_create",
                    "finans.nakit_plan_update",
                    "finans.nakit_plan_toggle",
                    "finans.nakit_plan_delete",
                ),
                "visible": _allow_read("finans"),
            },
            {
                "label": "Nakit Akışı",
                "url": _safe_url("finans.nakit_akisi", "/finans/nakit-akisi"),
                "active": ep in ("finans.nakit_akisi", "finans.nakit_akisi_export"),
                "visible": _allow_read("finans"),
            },
            {
                "label": "Sabit Giderler",
                "url": _safe_url("finans.sabit_giderler_list", "/finans/sabit-giderler"),
                "active": ep.startswith("finans.sabit_gider"),
                "visible": _allow_read("finans"),
            },
            {
                "label": "Nakit Planı",
                "url": _safe_url("finans.nakit_plan_list", "/finans/nakit-plan"),
                "active": ep.startswith("finans.nakit_plan"),
                "visible": _allow_read("finans"),
            },
            {
                "label": "KDV İade",
                "url": _safe_url("kdv_iade.kdv_iade_list", "/kdv-iade"),
                "active": ep.startswith("kdv_iade."),
                "visible": _allow_read("finans"),
            },
            {
                "label": "Çek & Senetler",
                "url": _safe_url("ceksenet.ceksenet_list", "/ceksenet/"),
                "active": ep.startswith("ceksenet.") and ep not in ("ceksenet.kocanlar_list", "ceksenet.kocan_detail"),
                "visible": _allow_read("finans"),
            },
            {
                "label": "Çek Koçanları",
                "url": _safe_url("ceksenet.kocanlar_list", "/ceksenet/kocanlar"),
                "active": ep in ("ceksenet.kocanlar_list", "ceksenet.kocan_detail"),
                "visible": _allow_read("finans"),
            },
            {
                "label": "Kârlılık Analizi",
                "url": _safe_url("rapor.karlilik_raporu", "/rapor/karlilik"),
                "active": ep.startswith("rapor."),
                "visible": _allow_read("rapor"),
            },
        ]

    tabs = [
        {"label": t["label"], "url": t["url"], "active": bool(t["active"])}
        for t in raw_tabs
        if t.get("visible", True)
    ]
    if not tabs:
        return None
    return {"group_label": group_label, "tabs": tabs}
