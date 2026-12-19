/**
 * Cari Ekstre Seçenekleri Modalı (Para Birimi, Belge Dili, Hızlı Tarih Çipleri, İşlem Türü, Excel/Aç).
 */
(function () {
  "use strict";

  const modal = document.getElementById("cariEkstreModal");
  const form = document.getElementById("cariEkstreOptionsForm");
  if (!modal || !form) return;

  const langInput = document.getElementById("eks_lang");
  const startInput = document.getElementById("eks_baslangic");
  const endInput = document.getElementById("eks_bitis");

  function openModal() {
    modal.style.display = "flex";
  }

  function closeModal() {
    modal.style.display = "none";
  }

  document.querySelectorAll(".js-open-ekstre-modal").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.preventDefault();
      openModal();
    });
  });

  document.querySelectorAll(".js-close-ekstre-modal").forEach((btn) => {
    btn.addEventListener("click", closeModal);
  });

  modal.addEventListener("click", (e) => {
    if (e.target === modal) closeModal();
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && modal.style.display !== "none") {
      closeModal();
    }
  });

  // Para Birimi segmented radio pills
  const pbPills = form.querySelectorAll(".js-eks-pb-pill");
  pbPills.forEach((pill) => {
    const radio = pill.querySelector('input[type="radio"]');
    if (!radio) return;
    pill.addEventListener("click", () => {
      radio.checked = true;
      pbPills.forEach((p) => {
        const r = p.querySelector('input[type="radio"]');
        const active = !!(r && r.checked);
        p.classList.toggle("doc-lang-btn--active", active);
        p.classList.toggle("doc-lang-btn--inactive", !active);
      });
    });
  });

  // Belge Dili segmented toggle (TR | EN)
  const langBtns = form.querySelectorAll(".js-eks-lang-btn");
  langBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      const selected = (btn.dataset.eksLang || "tr").toLowerCase();
      if (langInput) langInput.value = selected;
      langBtns.forEach((b) => {
        const active = b.dataset.eksLang === selected;
        b.classList.toggle("doc-lang-btn--active", active);
        b.classList.toggle("doc-lang-btn--inactive", !active);
      });
    });
  });

  // Hızlı tarih çipleri (Bu ay, Geçen ay, Bu yıl, Tümü)
  function fmtIso(d) {
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  form.querySelectorAll(".js-eks-date-preset").forEach((btn) => {
    btn.addEventListener("click", () => {
      const preset = btn.dataset.datePreset;
      const now = new Date();
      if (preset === "this_month") {
        const first = new Date(now.getFullYear(), now.getMonth(), 1);
        const last = new Date(now.getFullYear(), now.getMonth() + 1, 0);
        if (startInput) startInput.value = fmtIso(first);
        if (endInput) endInput.value = fmtIso(last);
      } else if (preset === "last_month") {
        const first = new Date(now.getFullYear(), now.getMonth() - 1, 1);
        const last = new Date(now.getFullYear(), now.getMonth(), 0);
        if (startInput) startInput.value = fmtIso(first);
        if (endInput) endInput.value = fmtIso(last);
      } else if (preset === "this_year") {
        const first = new Date(now.getFullYear(), 0, 1);
        const last = new Date(now.getFullYear(), 11, 31);
        if (startInput) startInput.value = fmtIso(first);
        if (endInput) endInput.value = fmtIso(last);
      } else {
        if (startInput) startInput.value = "";
        if (endInput) endInput.value = "";
      }
    });
  });

  // İşlem türü Tümünü seç / Temizle
  const selectAllBtn = document.getElementById("jsEkstreSelectAllTypes");
  const clearAllBtn = document.getElementById("jsEkstreClearTypes");
  const typeCheckboxes = () => form.querySelectorAll(".js-eks-type-cb");

  if (selectAllBtn) {
    selectAllBtn.addEventListener("click", () => {
      typeCheckboxes().forEach((cb) => {
        cb.checked = true;
      });
    });
  }
  if (clearAllBtn) {
    clearAllBtn.addEventListener("click", () => {
      typeCheckboxes().forEach((cb) => {
        cb.checked = false;
      });
    });
  }

  // Excel indir
  const excelBtn = document.getElementById("jsEkstreDownloadExcel");
  if (excelBtn) {
    excelBtn.addEventListener("click", () => {
      const base = form.dataset.excelUrl;
      if (!base) return;
      const params = new URLSearchParams();
      params.set("format", "excel");
      params.set("convert", "1");
      const pbChecked = form.querySelector('input[name="para_birimi"]:checked');
      if (pbChecked && pbChecked.value) params.set("para_birimi", pbChecked.value);
      if (langInput && langInput.value) params.set("lang", langInput.value);
      if (startInput && startInput.value) params.set("baslangic", startInput.value);
      if (endInput && endInput.value) params.set("bitis", endInput.value);
      typeCheckboxes().forEach((cb) => {
        if (cb.checked) params.append("hareket_tipi", cb.value);
      });
      window.location.href = `${base}?${params.toString()}`;
    });
  }
})();
