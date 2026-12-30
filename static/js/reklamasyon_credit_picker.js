/* Paket 5: Proforma & Satis Faturasi formlarinda dinamik Reklamasyon Kredisi Mahsup Secicisi */
(function () {
  "use strict";

  function parseTrNum(str) {
    if (!str) return 0;
    var s = String(str).trim().replace(/\./g, "").replace(",", ".");
    var n = parseFloat(s);
    return Number.isFinite(n) ? n : 0;
  }

  function formatTrNum(num) {
    var fixed = (Number.isFinite(num) ? num : 0).toFixed(2);
    var parts = fixed.split(".");
    parts[0] = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, ".");
    return parts.join(",");
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function initReklamasyonCreditPicker() {
    var section = document.getElementById("reklamasyonCreditSection");
    var listEl = document.getElementById("reklamasyonCreditList");
    var badgeEl = document.getElementById("reklamasyonSelectedTotalBadge");
    if (!section || !listEl) return;

    var cariSelect = document.getElementById("cari_id");
    var pbSelect = document.getElementById("para_birimi");
    var apiUrl = section.getAttribute("data-api-url") || "/reklamasyon/api/cari-kredileri";
    var hedefTip = section.getAttribute("data-hedef-tip") || "PROFORMA";
    var hedefId = section.getAttribute("data-hedef-id") || "";

    function updateTotalBadge() {
      if (!badgeEl) return;
      var total = 0;
      var pb = pbSelect ? pbSelect.value : "USD";
      var rows = listEl.querySelectorAll(".rek-credit-row");
      rows.forEach(function (row) {
        var chk = row.querySelector(".js-rek-credit-check");
        var amt = row.querySelector(".js-rek-credit-amt");
        if (chk && chk.checked && amt) {
          total += parseTrNum(amt.value);
          pb = row.getAttribute("data-pb") || pb;
        }
      });
      badgeEl.textContent = "Seçili İndirim: " + formatTrNum(total) + " " + pb;
    }

    function bindRowEvents(row) {
      var chk = row.querySelector(".js-rek-credit-check");
      var hiddenId = row.querySelector(".js-rek-credit-id-hidden");
      var amtInput = row.querySelector(".js-rek-credit-amt");
      var maxVal = parseFloat(row.getAttribute("data-max") || "0");
      if (!chk || !hiddenId || !amtInput) return;

      chk.addEventListener("change", function () {
        if (chk.checked) {
          hiddenId.disabled = false;
          amtInput.disabled = false;
          if (!amtInput.value.trim()) {
            amtInput.value = formatTrNum(maxVal);
          }
        } else {
          hiddenId.disabled = true;
          amtInput.disabled = true;
          amtInput.value = "";
        }
        updateTotalBadge();
      });

      amtInput.addEventListener("input", function () {
        updateTotalBadge();
      });
    }

    listEl.querySelectorAll(".rek-credit-row").forEach(bindRowEvents);
    updateTotalBadge();

    function fetchCredits() {
      if (!cariSelect || !cariSelect.value) {
        listEl.innerHTML = "";
        section.style.display = "none";
        updateTotalBadge();
        return;
      }
      var params = new URLSearchParams();
      params.set("cari_id", cariSelect.value);
      if (pbSelect && pbSelect.value) {
        params.set("para_birimi", pbSelect.value);
      }
      if (hedefTip) params.set("hedef_tip", hedefTip);
      if (hedefId) params.set("hedef_id", hedefId);

      fetch(apiUrl + "?" + params.toString(), {
        headers: { "X-Requested-With": "XMLHttpRequest" }
      })
        .then(function (r) {
          if (!r.ok) {
            return r.text().then(function (txt) {
              var msg = "Reklamasyon kredileri yüklenemedi (HTTP " + r.status + ").";
              try {
                var parsed = JSON.parse(txt);
                if (parsed && parsed.error) msg = parsed.error;
              } catch (_) {}
              throw new Error(msg);
            });
          }
          return r.json();
        })
        .then(function (data) {
          var credits = (data && data.credits) ? data.credits : [];
          if (!credits.length) {
            listEl.innerHTML = "";
            section.style.display = "none";
            updateTotalBadge();
            return;
          }
          section.style.display = "";
          var html = credits.map(function (c) {
            var checked = c.mevcut_secili_tutar && parseFloat(c.mevcut_secili_tutar) > 0;
            var valStr = checked ? formatTrNum(parseFloat(c.mevcut_secili_tutar)) : "";
            return (
              '<div class="rek-credit-row" data-credit-id="' + escapeHtml(c.id) + '" data-max="' + escapeHtml(c.kalan_tutar) + '" data-pb="' + escapeHtml(c.para_birimi) + '" style="display:flex; align-items:center; justify-content:space-between; gap:0.75rem; flex-wrap:wrap; padding:0.5rem 0.7rem; background:#fffbeb; border:1px solid #fde68a; border-radius:6px;">' +
                '<label style="display:flex; align-items:center; gap:0.5rem; cursor:pointer; flex:1 1 340px; margin:0;">' +
                  '<input type="checkbox" class="js-rek-credit-check" value="' + escapeHtml(c.id) + '"' + (checked ? ' checked' : '') + '>' +
                  '<span style="font-size:0.84rem;"><strong>' + escapeHtml(c.reklamasyon_no) + '</strong> <span style="color:#64748b;">(' + escapeHtml(c.ref_tr) + ')</span> &mdash; Kalan: <strong class="num">' + escapeHtml(formatTrNum(parseFloat(c.kalan_tutar))) + ' ' + escapeHtml(c.para_birimi) + '</strong></span>' +
                '</label>' +
                '<div style="display:flex; align-items:center; gap:0.45rem;">' +
                  '<input type="hidden" name="reklamasyon_mahsup_id[]" class="js-rek-credit-id-hidden" value="' + escapeHtml(c.id) + '"' + (checked ? '' : ' disabled') + '>' +
                  '<input type="text" name="reklamasyon_mahsup_tutar[]" class="fiori-input fiori-input--num js-rek-credit-amt" inputmode="decimal" style="width:130px; height:32px;" placeholder="0,00" value="' + escapeHtml(valStr) + '"' + (checked ? '' : ' disabled') + '>' +
                  '<span style="font-size:0.78rem; color:#64748b; font-weight:600;">' + escapeHtml(c.para_birimi) + '</span>' +
                '</div>' +
              '</div>'
            );
          }).join("");
          listEl.innerHTML = html;
          listEl.querySelectorAll(".rek-credit-row").forEach(bindRowEvents);
          updateTotalBadge();
        })
        .catch(function (err) {
          section.style.display = "";
          var message = (err && err.message) ? err.message : "Reklamasyon kredileri yüklenirken hata oluştu.";
          listEl.innerHTML =
            '<div class="fiori-messagestrip fiori-messagestrip--negative" role="alert" style="margin:0;">' +
              escapeHtml(message) +
            '</div>';
          updateTotalBadge();
        });
    }

    if (cariSelect) {
      cariSelect.addEventListener("change", fetchCredits);
    }
    if (pbSelect) {
      pbSelect.addEventListener("change", fetchCredits);
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initReklamasyonCreditPicker);
  } else {
    initReklamasyonCreditPicker();
  }
})();
