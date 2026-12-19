/* Paket 5: Konsinye Satis / Mutabakat Gir ortak modal pencere kontrolu */
(function () {
  "use strict";

  var MSG_ODENMEDI =
    "Kaynak fatura ödenmediği için fiyat farkı doğrudan bu faturanın borcundan düşülecektir (yeni proformada indirim olarak görünmez; orijinal fatura tutarı değişmez).";
  var MSG_ODENDI =
    "Kaynak fatura ödendiği için fiyat farkı müşterinin sonraki siparişlerinde kullanılabilecek kredi olarak kaydedilecektir.";

  function parseTrNum(val) {
    if (!val) return 0;
    var cleaned = String(val).trim().replace(/\./g, "").replace(",", ".");
    var num = parseFloat(cleaned);
    return Number.isFinite(num) ? num : 0;
  }

  function formatTrMoney(num, pb) {
    var fixed = (Number.isFinite(num) ? num : 0).toFixed(2);
    var parts = fixed.split(".");
    parts[0] = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, ".");
    return parts.join(",") + " " + (pb || "USD");
  }

  function initKonsinyeModal() {
    var modal = document.getElementById("konsinyeSatisModal");
    if (!modal) return;

    var form = document.getElementById("konsinyeSatisForm");
    var summaryEl = document.getElementById("knsModalSummary");
    var tarihInput = document.getElementById("knsModalTarih");
    var miktarInput = document.getElementById("knsModalMiktar");
    var miktarLbl = document.getElementById("knsModalMiktarLabel");
    var fiyatInput = document.getElementById("knsModalFiyat");
    var fiyatLbl = document.getElementById("knsModalFiyatLabel");
    var liveTotalInput = document.getElementById("knsModalLiveTotal");
    var aciklamaInput = document.getElementById("knsModalAciklama");
    var infoNoteEl = document.getElementById("knsModalInfoNote");

    var activePb = "USD";

    function updateLiveTotal() {
      if (!liveTotalInput) return;
      var q = parseTrNum(miktarInput ? miktarInput.value : 0);
      var p = parseTrNum(fiyatInput ? fiyatInput.value : 0);
      liveTotalInput.value = formatTrMoney(q * p, activePb);
    }

    function openModal(btn) {
      var actionUrl = btn.getAttribute("data-action") || "";
      var cari = btn.getAttribute("data-cari") || "-";
      var fatura = btn.getAttribute("data-fatura") || "-";
      var tarih = btn.getAttribute("data-tarih") || "";
      var kalan = btn.getAttribute("data-kalan-miktar") || "0,000";
      var birim = btn.getAttribute("data-birim") || "M2";
      var hedefFiyat = btn.getAttribute("data-birim-fiyat") || "0,00";
      var pb = btn.getAttribute("data-para-birimi") || "USD";
      var odemeDurumu = (btn.getAttribute("data-odeme-durumu") || "ODENMEDI").toUpperCase();

      activePb = pb;
      if (form) form.setAttribute("action", actionUrl);
      if (summaryEl) {
        summaryEl.textContent =
          cari +
          " • " +
          fatura +
          " • Kalan: " +
          kalan +
          " " +
          birim +
          " • Hedef: " +
          hedefFiyat +
          " " +
          pb;
      }
      if (tarihInput) tarihInput.value = tarih;
      if (miktarInput) miktarInput.value = kalan;
      if (miktarLbl) miktarLbl.innerHTML = "Satılan Miktar (" + birim + ') <span class="req">*</span>';
      if (fiyatInput) fiyatInput.value = hedefFiyat;
      if (fiyatLbl) fiyatLbl.innerHTML = "Gerçekleşen Birim Fiyat (" + pb + ') <span class="req">*</span>';
      if (aciklamaInput) aciklamaInput.value = "";

      if (infoNoteEl) {
        if (odemeDurumu === "ODENDI") {
          infoNoteEl.textContent = MSG_ODENDI;
          infoNoteEl.style.background = "#ecfdf5";
          infoNoteEl.style.color = "#065f46";
          infoNoteEl.style.borderColor = "#a7f3d0";
        } else {
          infoNoteEl.textContent = MSG_ODENMEDI;
          infoNoteEl.style.background = "#fffbeb";
          infoNoteEl.style.color = "#92400e";
          infoNoteEl.style.borderColor = "#fde68a";
        }
      }

      updateLiveTotal();
      modal.style.display = "flex";
      modal.setAttribute("aria-hidden", "false");
      if (miktarInput) {
        miktarInput.focus();
        miktarInput.select();
      }
    }

    function closeModal() {
      modal.style.display = "none";
      modal.setAttribute("aria-hidden", "true");
    }

    document.querySelectorAll(".js-open-konsinye-modal").forEach(function (btn) {
      btn.addEventListener("click", function () {
        openModal(btn);
      });
    });

    modal.querySelectorAll(".js-close-konsinye-modal").forEach(function (btn) {
      btn.addEventListener("click", closeModal);
    });

    modal.addEventListener("click", function (ev) {
      if (ev.target === modal) {
        closeModal();
      }
    });

    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape" && modal.style.display === "flex") {
        closeModal();
      }
    });

    if (miktarInput) miktarInput.addEventListener("input", updateLiveTotal);
    if (fiyatInput) fiyatInput.addEventListener("input", updateLiveTotal);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initKonsinyeModal);
  } else {
    initKonsinyeModal();
  }
})();
