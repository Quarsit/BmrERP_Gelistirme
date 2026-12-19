/**
 * MermerERP Kullanıcı Birim / Rol -> 6 Hub & Alt Kart Yetki Matrisi Otomatik Öneri ve Çoklu Hub Senkronizasyonu.
 */
(function () {
  "use strict";

  const presetsEl = document.getElementById("rbacPresetsJson");
  if (!presetsEl) return;

  let presets = { birimler: {}, roller: {} };
  try {
    presets = JSON.parse(presetsEl.textContent || "{}");
  } catch {
    return;
  }

  const birimSelect = document.getElementById("birim");
  const rolHintSelect = document.getElementById("rol_oneri");
  const applyPresetBtn = document.getElementById("applyBirimPresetBtn");
  const selectAllBtn = document.getElementById("rbacSelectAllBtn");
  const clearAllBtn = document.getElementById("rbacClearAllBtn");

  function syncCardAcrossHubs(cardKey, checked) {
    document
      .querySelectorAll(`input[name="izinli_kartlar"][value="${cardKey}"]`)
      .forEach((box) => {
        box.checked = checked;
      });
  }

  function isCardCoveredByAnotherCheckedHub(cardKey, excludedHubKey) {
    const boxes = document.querySelectorAll(
      `input[name="izinli_kartlar"][value="${cardKey}"]`
    );
    for (const box of boxes) {
      const parentHub = box.dataset.parentHub;
      if (!parentHub || parentHub === excludedHubKey) continue;
      const hubBox = document.querySelector(
        `input[name="izinli_hublar"][value="${parentHub}"]`
      );
      if (hubBox && hubBox.checked) {
        return true;
      }
    }
    return false;
  }

  function setSelections(hubKeys, cardKeys) {
    const hubSet = new Set(hubKeys || []);
    const cardSet = new Set(cardKeys || []);

    document.querySelectorAll('input[name="izinli_hublar"]').forEach((box) => {
      box.checked = hubSet.has(box.value);
    });
    document.querySelectorAll('input[name="izinli_kartlar"]').forEach((box) => {
      box.checked = cardSet.has(box.value);
    });
  }

  function applySuggestedPreset() {
    const birimVal = birimSelect ? birimSelect.value : "";
    const rolVal = rolHintSelect ? rolHintSelect.value : "";

    if (birimVal && presets.birimler && presets.birimler[birimVal]) {
      const p = presets.birimler[birimVal];
      setSelections(p.hubs, p.cards);
      return;
    }
    if (rolVal && presets.roller && presets.roller[rolVal]) {
      const p = presets.roller[rolVal];
      setSelections(p.hubs, p.cards);
    }
  }

  if (birimSelect) {
    birimSelect.addEventListener("change", () => {
      if (birimSelect.value) {
        applySuggestedPreset();
      }
    });
  }

  if (applyPresetBtn) {
    applyPresetBtn.addEventListener("click", applySuggestedPreset);
  }

  if (selectAllBtn) {
    selectAllBtn.addEventListener("click", () => {
      document
        .querySelectorAll('input[name="izinli_hublar"], input[name="izinli_kartlar"]')
        .forEach((box) => {
          box.checked = true;
        });
    });
  }

  if (clearAllBtn) {
    clearAllBtn.addEventListener("click", () => {
      document
        .querySelectorAll('input[name="izinli_hublar"], input[name="izinli_kartlar"]')
        .forEach((box) => {
          box.checked = false;
        });
    });
  }

  // Bir Hub işaretlenince kendi kartlarını seç; kaldırılınca başka seçili Hub'da olmayan kartlarını kaldır
  document.querySelectorAll('input[name="izinli_hublar"]').forEach((hubBox) => {
    hubBox.addEventListener("change", () => {
      const hubKey = hubBox.value;
      const cardBoxes = document.querySelectorAll(
        `input[name="izinli_kartlar"][data-parent-hub="${hubKey}"]`
      );
      cardBoxes.forEach((cBox) => {
        if (hubBox.checked) {
          syncCardAcrossHubs(cBox.value, true);
        } else if (!isCardCoveredByAnotherCheckedHub(cBox.value, hubKey)) {
          syncCardAcrossHubs(cBox.value, false);
        }
      });
    });
  });

  // Alt kart değişince diğer Hub'lardaki aynı kart checkbox'ını senkronize et; ancak YALNIZCA tıklanan kartın kendi Hub'ını işaretle
  document.querySelectorAll('input[name="izinli_kartlar"]').forEach((cardBox) => {
    cardBox.addEventListener("change", () => {
      const checked = cardBox.checked;
      syncCardAcrossHubs(cardBox.value, checked);
      if (checked) {
        const parentHub = cardBox.dataset.parentHub;
        if (parentHub) {
          const hubBox = document.querySelector(
            `input[name="izinli_hublar"][value="${parentHub}"]`
          );
          if (hubBox) hubBox.checked = true;
        }
      }
    });
  });
})();
