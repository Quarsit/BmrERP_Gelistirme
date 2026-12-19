/**
 * MermerERP — CRM Numune Gönderim Takibi dinamik kalem satırları,
 * satır bazlı + genel çoklu fotoğraf önizleme, satır detay açma/kapama ve büyük önizleme (lightbox) motoru.
 */
(function () {
  "use strict";

  function renderFilePreviews(inputEl, previewContainer, thumbSize) {
    if (!inputEl || !previewContainer) return;
    previewContainer.innerHTML = "";
    const files = Array.from(inputEl.files || []);
    if (!files.length) {
      previewContainer.style.display = "none";
      return;
    }
    previewContainer.style.display = "flex";
    const w = thumbSize && thumbSize.w ? thumbSize.w : 84;
    const h = thumbSize && thumbSize.h ? thumbSize.h : 64;

    files.forEach((file) => {
      if (!file.type.startsWith("image/")) return;
      const card = document.createElement("div");
      card.style.cssText =
        "display:flex; flex-direction:column; align-items:center; gap:2px; padding:3px; border:1px solid var(--fiori-border); border-radius:5px; background:#fff;";
      const img = document.createElement("img");
      img.alt = file.name;
      img.style.cssText = `width:${w}px; height:${h}px; object-fit:cover; border-radius:3px;`;
      const reader = new FileReader();
      reader.onload = (ev) => {
        img.src = String(ev.target && ev.target.result ? ev.target.result : "");
      };
      reader.readAsDataURL(file);

      card.appendChild(img);
      if (w >= 64) {
        const caption = document.createElement("span");
        caption.textContent = file.name.length > 14 ? `${file.name.slice(0, 12)}…` : file.name;
        caption.title = file.name;
        caption.style.cssText =
          "font-size:10px; color:var(--fiori-text-muted); text-align:center; word-break:break-all; max-width:86px;";
        card.appendChild(caption);
      }
      previewContainer.appendChild(card);
    });
  }

  // 1) Dinamik Numune Kalem Satırları (+ Numune Satırı Ekle / Sil + Satır Bazlı Fotoğraf)
  const itemsBody = document.getElementById("numuneItemsBody");
  const itemTpl = document.getElementById("numuneItemRowTpl");
  const addRowBtn = document.getElementById("btnAddNumuneRow");

  function syncRowNumbers() {
    if (!itemsBody) return;
    const rows = itemsBody.querySelectorAll("tr");
    rows.forEach((tr, idx) => {
      const idxCell = tr.querySelector("[data-row-index]");
      if (idxCell) idxCell.textContent = String(idx + 1);
      const hiddenIdx = tr.querySelector("[data-row-idx-input]");
      if (hiddenIdx) hiddenIdx.value = String(idx);
      const photoInp = tr.querySelector(".js-row-photo-input");
      if (photoInp) photoInp.name = `kalem_fotolar_${idx}`;
      const delBtn = tr.querySelector("[data-remove-numune-row]");
      if (delBtn) delBtn.disabled = rows.length <= 1;
    });
  }

  function addNumuneRow() {
    if (!itemsBody || !itemTpl) return;
    const clone = itemTpl.content.cloneNode(true);
    itemsBody.appendChild(clone);
    syncRowNumbers();
    const lastRow = itemsBody.lastElementChild;
    const firstInput = lastRow && lastRow.querySelector('input[name="tas_cinsi[]"]');
    if (firstInput) firstInput.focus();
  }

  if (itemsBody) {
    itemsBody.addEventListener("click", (e) => {
      const delBtn = e.target.closest("[data-remove-numune-row]");
      if (!delBtn) return;
      if (itemsBody.querySelectorAll("tr").length <= 1) return;
      const tr = delBtn.closest("tr");
      if (tr) tr.remove();
      syncRowNumbers();
    });

    itemsBody.addEventListener("change", (e) => {
      const photoInp = e.target.closest(".js-row-photo-input");
      if (!photoInp) return;
      const tr = photoInp.closest("tr");
      const preview = tr && tr.querySelector(".js-row-photo-preview");
      renderFilePreviews(photoInp, preview, { w: 42, h: 32 });
    });

    if (itemsBody.querySelectorAll("tr").length === 0) {
      addNumuneRow();
    } else {
      syncRowNumbers();
    }
  }
  if (addRowBtn) {
    addRowBtn.addEventListener("click", addNumuneRow);
  }

  // 2) Genel / Koli & Kargo Fotoğrafı Canlı Thumbnail Önizleme
  const photoInput = document.getElementById("numunePhotoInput");
  const previewStrip = document.getElementById("numunePhotoPreviewStrip");
  if (photoInput && previewStrip) {
    photoInput.addEventListener("change", () => {
      renderFilePreviews(photoInput, previewStrip, { w: 84, h: 64 });
    });
  }

  // 3) Numune Listesi Detay Paneli Aç / Kapa
  document.querySelectorAll(".js-toggle-numune-detail").forEach((btn) => {
    btn.addEventListener("click", () => {
      const targetId = btn.dataset.target;
      if (!targetId) return;
      const row = document.getElementById(targetId);
      if (!row) return;
      const willOpen = row.style.display === "none";
      row.style.display = willOpen ? "" : "none";
      btn.setAttribute("aria-expanded", willOpen ? "true" : "false");
    });
  });

  // 4) Fotoğraf Lightbox Modalı
  const lightbox = document.getElementById("numuneLightboxModal");
  const lightboxImg = document.getElementById("numuneLightboxImg");
  const lightboxTitle = document.getElementById("numuneLightboxTitle");
  const lightboxDownload = document.getElementById("numuneLightboxDownload");

  if (lightbox && lightboxImg) {
    const closeLightbox = () => {
      lightbox.style.display = "none";
      lightboxImg.src = "";
    };

    document.querySelectorAll(".js-numune-lightbox").forEach((el) => {
      el.addEventListener("click", () => {
        const src = el.dataset.src || "";
        const title = el.dataset.title || "Numune Fotoğrafı";
        const downloadUrl = el.dataset.download || src;
        if (!src) return;
        lightboxImg.src = src;
        lightboxImg.alt = title;
        if (lightboxTitle) lightboxTitle.textContent = title;
        if (lightboxDownload) lightboxDownload.href = downloadUrl;
        lightbox.style.display = "flex";
      });
    });

    lightbox.querySelectorAll("[data-close-lightbox]").forEach((btn) => {
      btn.addEventListener("click", closeLightbox);
    });
    lightbox.addEventListener("click", (e) => {
      if (e.target === lightbox) closeLightbox();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && lightbox.style.display === "flex") closeLightbox();
    });
  }
})();
