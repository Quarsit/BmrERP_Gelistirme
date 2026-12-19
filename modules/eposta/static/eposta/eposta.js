/**
 * MermerERP Kurumsal E-Posta Yönetimi (Ortak & Kişisel SMTP Kaydet / Test + Belge Gönderim Modalı).
 */
(function () {
  "use strict";

  async function postJson(url, payload, method) {
    const resp = await fetch(url, {
      method: method || "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(payload || {}),
    });
    const data = await resp.json().catch(() => ({}));
    return { ok: resp.ok, status: resp.status, data };
  }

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
    if (kopya && (kopya.durum === "denenmedi" || kopya.durum === "basarili")) {
      return "";
    }
    return (data && data.warnings ? data.warnings : []).join(" ");
  }

  // 1) Admin Panosu Ortak SMTP Formu
  const firmaForm = document.getElementById("firmaSmtpForm");
  const alertBox = document.getElementById("smtpAlertBox");
  if (firmaForm) {
    firmaForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const payload = Object.fromEntries(new FormData(firmaForm).entries());
      const res = await postJson("/api/ayarlar/smtp", payload, "POST");
      if (!res.ok) {
        showStrip(alertBox, "negative", res.data.error || "Ayarlar kaydedilemedi.");
        return;
      }
      const pInput = document.getElementById("smtp_parola");
      if (pInput) {
        pInput.value = "";
        if (res.data.parola_kayitli) {
          pInput.placeholder = "kayıtlı — değiştirmek için yeni şifre girin";
        }
      }
      showStrip(alertBox, "positive", "Firma ortak e-posta ayarları başarıyla kaydedildi.");
    });
  }

  // 2) Admin Panosu Ortak SMTP Test Formu
  const testForm = document.getElementById("firmaSmtpTestForm");
  if (testForm) {
    testForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const payload = Object.fromEntries(new FormData(testForm).entries());
      const res = await postJson("/api/ayarlar/smtp/test", payload, "POST");
      if (!res.ok) {
        showStrip(alertBox, "negative", res.data.error || "Test e-postası gönderilemedi.");
        return;
      }
      const warn = formatCopyWarning(res.data);
      showStrip(
        alertBox,
        warn ? "critical" : "positive",
        `Test e-postası '${res.data.to}' adresine gönderildi.${warn ? " " + warn : ""}`
      );
    });
  }

  // 3) Kullanıcı Düzenleme Sayfası — Kişisel SMTP Test & Kaydet
  const userTestBtn = document.getElementById("testUserSmtpBtn");
  const userSmtpAlert = document.getElementById("userSmtpAlert");
  if (userTestBtn) {
    userTestBtn.addEventListener("click", async () => {
      const uid = userTestBtn.dataset.userId;
      const toInput = document.getElementById("user_smtp_test_alici");
      const alici = toInput ? toInput.value.trim() : "";
      const res = await postJson(`/api/ayarlar/kullanici/${uid}/eposta/test`, { alici }, "POST");
      if (!res.ok) {
        showStrip(userSmtpAlert, "negative", res.data.error || "Kişisel e-posta testi başarısız.");
        return;
      }
      const warn = formatCopyWarning(res.data);
      showStrip(
        userSmtpAlert,
        warn ? "critical" : "positive",
        `Kişisel test e-postası '${res.data.to}' adresine gönderildi.${warn ? " " + warn : ""}`
      );
    });
  }

  // 4) Belge E-Posta Gönderim Modalı (Proforma / Fatura / Cari Ekstre)
  const docModal = document.getElementById("docEmailModal");
  const docForm = document.getElementById("docEmailForm");
  const docAlert = document.getElementById("docEmailAlert");

  document.querySelectorAll(".js-open-doc-email-modal").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (!docModal || !docForm) return;
      docForm.dataset.endpoint = btn.dataset.endpoint || "";
      const toEl = document.getElementById("de_alici");
      const subEl = document.getElementById("de_konu");
      const bodyEl = document.getElementById("de_metin");
      const attEl = document.getElementById("de_ek_bilgi");
      const langBadgeEl = document.getElementById("de_lang_badge");
      if (toEl) toEl.value = btn.dataset.defaultTo || "";
      if (subEl) subEl.value = btn.dataset.defaultSubject || "";
      if (bodyEl) bodyEl.value = btn.dataset.defaultBody || "";
      if (attEl) attEl.textContent = btn.dataset.attachmentLabel || "Otomatik PDF eki";
      if (langBadgeEl) {
        const langCode = (btn.dataset.defaultLang || "").toUpperCase();
        if (langCode === "EN" || langCode === "TR") {
          langBadgeEl.textContent = langCode === "EN" ? "EN (English)" : "TR (Türkçe)";
          langBadgeEl.className = `fiori-status ${langCode === "EN" ? "fiori-status--info" : "fiori-status--neutral"}`;
          langBadgeEl.hidden = false;
        } else {
          langBadgeEl.hidden = true;
        }
      }
      if (docAlert) docAlert.hidden = true;
      docModal.hidden = false;
    });
  });

  document.querySelectorAll(".js-close-doc-email-modal").forEach((el) => {
    el.addEventListener("click", () => {
      if (docModal) docModal.hidden = true;
    });
  });

  if (docForm) {
    docForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const endpoint = docForm.dataset.endpoint;
      if (!endpoint) return;
      const payload = Object.fromEntries(new FormData(docForm).entries());
      const res = await postJson(endpoint, payload, "POST");
      if (!res.ok) {
        showStrip(docAlert, "negative", res.data.error || "E-posta gönderilemedi.");
        return;
      }
      const warn = formatCopyWarning(res.data);
      showStrip(
        docAlert,
        warn ? "critical" : "positive",
        `E-posta başarıyla gönderildi.${warn ? " " + warn : ""}`
      );
      window.setTimeout(() => window.location.reload(), 900);
    });
  }
})();
