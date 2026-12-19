/**
 * MermerERP — Nakit Akışı & Vade Projeksiyonu İstemci Etkileşimleri
 * Zaman ufku preset geçişi, özel tarih aralığı koşullu görünürlüğü ve satır tıklama navigasyonu.
 */
(function () {
  "use strict";

  function initCashflowPage() {
    var form = document.getElementById("cashflowFilterForm");
    if (!form) {
      return;
    }

    var ufukInput = document.getElementById("cfUfukInput");
    var customDateFields = form.querySelectorAll("[data-custom-date-field]");
    var horizonButtons = form.querySelectorAll("[data-horizon-btn]");
    var viewInput = document.getElementById("cfGorunumInput");
    var viewButtons = form.querySelectorAll("[data-view-btn]");

    function toggleCustomDates(ufukVal) {
      var isCustom = ufukVal === "ozel";
      customDateFields.forEach(function (el) {
        el.hidden = !isCustom;
        var inp = el.querySelector("input");
        if (inp) {
          inp.disabled = !isCustom;
        }
      });
    }

    if (ufukInput) {
      toggleCustomDates(ufukInput.value);
    }

    horizonButtons.forEach(function (btn) {
      btn.addEventListener("click", function () {
        var val = btn.getAttribute("data-horizon-btn") || "30";
        if (ufukInput) {
          ufukInput.value = val;
        }
        horizonButtons.forEach(function (b) {
          b.classList.toggle("is-active", b === btn);
        });
        toggleCustomDates(val);
        if (val !== "ozel") {
          form.submit();
        }
      });
    });

    viewButtons.forEach(function (btn) {
      btn.addEventListener("click", function () {
        var val = btn.getAttribute("data-view-btn") || "gunluk";
        if (viewInput) {
          viewInput.value = val;
        }
        form.submit();
      });
    });

    var autoSubmitControls = form.querySelectorAll("[data-cf-autosubmit]");
    autoSubmitControls.forEach(function (ctrl) {
      ctrl.addEventListener("change", function () {
        form.submit();
      });
    });

    // Tıklanabilir belge satırları: link veya buton dışındaki tıklamalarda ilgili belgeye git
    document.querySelectorAll("tr[data-href]").forEach(function (row) {
      row.addEventListener("click", function (ev) {
        if (ev.target && ev.target.closest("a, button, input, select")) {
          return;
        }
        var href = row.getAttribute("data-href");
        if (href) {
          window.location.href = href;
        }
      });
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initCashflowPage);
  } else {
    initCashflowPage();
  }
})();
