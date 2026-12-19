/**
 * MermerERP İhracat Operasyon & Gümrük Evrakları — E-Posta Gönderim Modalı ve Dosya Boyut Doğrulaması.
 */
(function () {
  "use strict";

  const MAX_BYTES = 15 * 1024 * 1024;

  function showStrip(el, kind, message) {
    if (!el) return;
    el.className = `fiori-messagestrip fiori-messagestrip--${kind}`;
    el.textContent = message;
    el.hidden = false;
  }

  function formatCopyWarning(data) {
    const kopya = data && data.gonderilmis_kopya;
    if (kopya && kopya.durum === "basarisiz") {
      const detail = kopya.mesaj || "Gönderilmiş klasörüne kopyalanamadı";
      return detail.startsWith("Gönderilmiş klasörüne kopyalanamadı")
        ? detail
        : `Gönderilmiş klasörüne kopyalanamadı: ${detail}`;
    }
    return (data && Array.isArray(data.warnings) ? data.warnings : []).join(" ");
  }

  // 1) Evrak yükleme formu istemci tarafı boyut (15 MB) ve uzantı kontrolü
  const uploadForm = document.getElementById("sevkiyatEvrakUploadForm");
  const fileInput = document.getElementById("evrak_dosya");
  if (uploadForm && fileInput) {
    uploadForm.addEventListener("submit", (e) => {
      const file = fileInput.files && fileInput.files[0];
      if (!file) return;
      if (file.size > MAX_BYTES) {
        e.preventDefault();
        window.alert("Seçilen dosya 15 MB sınırını aşıyor. Lütfen daha küçük bir dosya seçiniz.");
      }
    });
  }

  // 2) Sevkiyat Packing List + Evrak E-Posta Gönderim Modalı
  const modal = document.getElementById("shipmentEmailModal");
  const form = document.getElementById("shipmentEmailForm");
  const alertEl = document.getElementById("shipmentEmailAlert");

  document.querySelectorAll(".js-open-shipment-email-modal").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (!modal) return;
      if (alertEl) alertEl.hidden = true;
      modal.hidden = false;
    });
  });

  document.querySelectorAll(".js-close-shipment-email-modal").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (modal) modal.hidden = true;
    });
  });

  if (form) {
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const endpoint = form.dataset.endpoint;
      if (!endpoint) return;

      const submitBtn = form.querySelector('button[type="submit"]');
      if (submitBtn) submitBtn.disabled = true;

      const fd = new FormData(form);
      const belgeIds = [];
      form.querySelectorAll('input[name="belge_ids"]:checked').forEach((cb) => {
        if (cb.value) belgeIds.push(cb.value);
      });

      const includePl = Boolean(
        form.querySelector('input[name="include_packing_list"]')?.checked
      );
      const payload = {
        alici: String(fd.get("alici") || "").trim(),
        konu: String(fd.get("konu") || "").trim(),
        metin: String(fd.get("metin") || "").trim(),
        include_packing_list: includePl,
        packing_list_lang: String(fd.get("packing_list_lang") || "en"),
        belge_ids: belgeIds,
      };

      try {
        const resp = await fetch(endpoint, {
          method: "POST",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify(payload),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) {
          showStrip(alertEl, "negative", data.error || "E-posta gönderilemedi.");
          return;
        }
        const warn = formatCopyWarning(data);
        const ekBilgi = data.ek_sayisi ? ` (${data.ek_sayisi} ek)` : "";
        showStrip(
          alertEl,
          warn ? "critical" : "positive",
          `E-posta başarıyla gönderildi${ekBilgi}.${warn ? " " + warn : ""}`
        );
        window.setTimeout(() => {
          if (modal) modal.hidden = true;
        }, 1200);
      } catch (_err) {
        showStrip(alertEl, "negative", "Sunucu ile bağlantı kurulurken hata oluştu.");
      } finally {
        if (submitBtn) submitBtn.disabled = false;
      }
    });
  }
})();
