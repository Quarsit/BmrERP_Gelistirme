/**
 * MermerERP İş Ortaklıkları — Sağ Çekmece, İş Bağla Modalı, Dinamik Hesaplaşma ve Cariye İşle/Geri Al.
 */
(function () {
  "use strict";

  const drawer = document.getElementById("ortaklikDrawer");
  const drawerTitle = document.getElementById("drawerTitle");
  const drawerSub = document.getElementById("drawerSub");
  const drawerBody = document.getElementById("drawerBody");
  const drawerEkstreLink = document.getElementById("drawerEkstreLink");
  const drawerDeleteBtn = document.getElementById("drawerDeleteBtn");

  const newModal = document.getElementById("newOrtaklikModal");
  const newForm = document.getElementById("newOrtaklikForm");
  const newError = document.getElementById("newOrtaklikError");
  const openNewBtn = document.getElementById("openNewOrtaklikBtn");
  const noCariSelect = document.getElementById("no_cari");
  const noSerbestWrap = document.getElementById("no_serbest_wrap");

  const linkModal = document.getElementById("linkJobsModal");
  const linkCandidatesWrap = document.getElementById("linkCandidatesWrap");
  const linkSearchInput = document.getElementById("linkSearchInput");
  const linkSelectedBadge = document.getElementById("linkSelectedBadge");
  const linkErrorBox = document.getElementById("linkErrorBox");
  const confirmLinkBtn = document.getElementById("confirmLinkJobsBtn");

  const sermayeModal = document.getElementById("sermayeModal");
  const sermayeModalForm = document.getElementById("sermayeModalForm");
  const sermayeModalError = document.getElementById("sermayeModalError");
  const smKaynakTip = document.getElementById("sm_kaynak_tip");
  const smMaliyetWrap = document.getElementById("sm_maliyet_wrap");
  const smMaliyetSel = document.getElementById("sm_maliyet_sel");
  const smTutar = document.getElementById("sm_tutar");
  const smDoviz = document.getElementById("sm_doviz");
  const smTarih = document.getElementById("sm_tarih");
  const smTaraf = document.getElementById("sm_taraf");
  const smYon = document.getElementById("sm_yon");
  const smAciklama = document.getElementById("sm_aciklama");

  const canWrite = drawer && drawer.dataset.canWrite === "1";
  const canCari = drawer && drawer.dataset.canCari === "1";
  const todayIso = (drawer && drawer.dataset.today) || "";

  let activeOrtaklikId = null;
  let activeDetail = null;
  let activeLinkTab = "SIPARIS";
  const selectedLinkMap = new Map();

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  async function apiRequest(url, options) {
    const resp = await fetch(url, {
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      ...options,
    });
    const data = await resp.json().catch(() => ({}));
    return { ok: resp.ok, status: resp.status, data };
  }

  function toggleFreePartnerField() {
    if (!noCariSelect || !noSerbestWrap) return;
    noSerbestWrap.hidden = Boolean(noCariSelect.value);
  }

  if (noCariSelect) {
    noCariSelect.addEventListener("change", toggleFreePartnerField);
    toggleFreePartnerField();
  }

  if (openNewBtn && newModal) {
    openNewBtn.addEventListener("click", () => {
      if (newError) newError.hidden = true;
      newModal.hidden = false;
    });
  }

  document.querySelectorAll(".js-close-new-modal").forEach((el) => {
    el.addEventListener("click", () => {
      if (newModal) newModal.hidden = true;
    });
  });

  if (newForm) {
    newForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (newError) newError.hidden = true;
      const fd = new FormData(newForm);
      const payload = Object.fromEntries(fd.entries());
      const res = await apiRequest("/api/ortaklik", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        if (newError) {
          newError.textContent = res.data.error || "Ortaklık oluşturulamadı.";
          newError.hidden = false;
        }
        return;
      }
      window.location.reload();
    });
  }

  function closeDrawer() {
    if (drawer) drawer.hidden = true;
    activeOrtaklikId = null;
  }

  document.querySelectorAll(".js-close-drawer").forEach((el) => {
    el.addEventListener("click", closeDrawer);
  });

  async function openDrawer(ortaklikId) {
    activeOrtaklikId = ortaklikId;
    if (drawer) drawer.hidden = false;
    if (drawerBody) drawerBody.innerHTML = '<p class="muted-cell">Yükleniyor...</p>';
    const res = await apiRequest(`/api/ortaklik/${ortaklikId}`, { method: "GET" });
    if (!res.ok) {
      if (drawerBody) {
        drawerBody.innerHTML = `<div class="fiori-messagestrip fiori-messagestrip--negative">${escapeHtml(res.data.error || "Yüklenemedi")}</div>`;
      }
      return;
    }
    activeDetail = res.data;
    renderDrawer(res.data);
  }

  function renderDrawer(payload) {
    const o = payload.ortaklik;
    const h = payload.hesap;
    const pb = escapeHtml(o.doviz);

    if (drawerTitle) drawerTitle.textContent = o.ad;
    if (drawerSub) {
      drawerSub.textContent = `${o.ortak_gorunen_ad} • %${o.bizim_pay} / %${o.ortak_pay} • ${o.doviz} • ${o.durum === "Acik" ? "Açık" : "Kapandı"}`;
    }
    if (drawerEkstreLink) drawerEkstreLink.href = `/ortaklik/${o.id}/ekstre`;

    const alertsHtml = (h.uyarilar || [])
      .map(
        (u) =>
          `<div class="fiori-messagestrip fiori-messagestrip--critical" style="margin-bottom:0.5rem;">${escapeHtml(u)}</div>`
      )
      .join("");

    const jobsRows = (h.isler || [])
      .map(
        (j) => `
      <tr>
        <td><span class="fiori-status fiori-status--info">${escapeHtml(j.kaynak_tip)}</span></td>
        <td class="code-cell">${escapeHtml(j.kod)}</td>
        <td class="num">${escapeHtml(j.ciro_tr)}</td>
        <td class="num">${escapeHtml(j.maliyet_tr)}</td>
        <td class="actions-col">
          ${canWrite ? `<button type="button" class="fiori-btn fiori-btn--danger-ghost fiori-btn--sm js-unlink-job" data-is-id="${j.id}">Çıkar</button>` : ""}
        </td>
      </tr>`
      )
      .join("");

    const sermayeRows = (h.sermayeler || [])
      .map((s) => {
        const fxNote =
          s.doviz !== o.doviz
            ? `<div class="cell-sub">&middot; Girilen: ${escapeHtml(s.tutar_tr)} ${escapeHtml(s.doviz)} @ ${escapeHtml(s.kur_tr || s.kur)}</div>`
            : "";
        return `
      <tr>
        <td>${escapeHtml(s.tarih_tr)}</td>
        <td>${s.taraf === "biz" ? "Biz (Milestone)" : "Ortak"} / ${s.yon === "koydu" ? "Koydu" : "Geri aldı"}</td>
        <td>${escapeHtml(s.kaynak_tip)}</td>
        <td class="num"><strong>${escapeHtml(s.cevrilen_tutar_tr)} ${pb}</strong>${fxNote}</td>
        <td class="actions-col">
          ${canWrite ? `<button type="button" class="fiori-btn fiori-btn--danger-ghost fiori-btn--sm js-del-sermaye" data-id="${s.id}">Sil</button>` : ""}
        </td>
      </tr>`;
      })
      .join("");

    const vergiRows = (h.vergiler || [])
      .map(
        (v) => `
      <tr>
        <td>${escapeHtml(v.ad)} <span class="muted-cell">(${escapeHtml(v.matrah_tipi)})</span></td>
        <td class="num">${escapeHtml(v.hesaplanan_tr)} ${pb}</td>
        <td>
          ${
            canWrite
              ? `<select class="fiori-select js-vergi-durum" data-id="${v.id}" style="height:26px;font-size:0.76rem;">
                  <option value="tahmini" ${v.durum === "tahmini" ? "selected" : ""}>Tahmini</option>
                  <option value="kesinlesti" ${v.durum === "kesinlesti" ? "selected" : ""}>Kesinleşti</option>
                  <option value="odendi" ${v.durum === "odendi" ? "selected" : ""}>Ödendi</option>
                </select>`
              : escapeHtml(v.durum)
          }
        </td>
        <td class="actions-col">
          ${canWrite ? `<button type="button" class="fiori-btn fiori-btn--danger-ghost fiori-btn--sm js-del-vergi" data-id="${v.id}">Sil</button>` : ""}
        </td>
      </tr>`
      )
      .join("");

    const dagitimRows = (h.dagitimlar || [])
      .map((d) => {
        const fxNote =
          d.doviz !== o.doviz
            ? `<div class="cell-sub">&middot; Girilen: ${escapeHtml(d.tutar_tr)} ${escapeHtml(d.doviz)} @ ${escapeHtml(d.kur_tr || d.kur)}</div>`
            : "";
        return `
      <tr>
        <td>${escapeHtml(d.tarih_tr)}</td>
        <td>${d.taraf === "biz" ? "Biz (Milestone)" : "Ortak"}</td>
        <td class="num"><strong>${escapeHtml(d.cevrilen_tutar_tr)} ${pb}</strong>${fxNote}</td>
        <td class="actions-col" style="white-space:nowrap;">
          ${
            d.cari_hareket_id
              ? canCari
                ? `<button type="button" class="fiori-btn fiori-btn--negative fiori-btn--sm js-cari-revert" data-id="${d.id}">Geri Al</button>`
                : '<span class="fiori-status fiori-status--positive">Cariye İşli</span>'
              : `${
                  canCari && o.ortak_cari_id
                    ? `<button type="button" class="fiori-btn fiori-btn--sm js-cari-post" data-id="${d.id}">Cariye İşle</button>`
                    : ""
                } ${
                  canWrite
                    ? `<button type="button" class="fiori-btn fiori-btn--danger-ghost fiori-btn--sm js-del-dagitim" data-id="${d.id}">Sil</button>`
                    : ""
                }`
          }
        </td>
      </tr>`;
      })
      .join("");

    const maliyetOptions = (payload.aday_maliyetler || [])
      .map(
        (m) =>
          `<option value="${m.id}" data-tutar="${escapeHtml(m.tutar)}" data-pb="${escapeHtml(m.para_birimi)}" data-tarih="${escapeHtml(m.tarih)}">${escapeHtml(m.maliyet_turu)} ${escapeHtml(m.belge_no)} (${escapeHtml(m.tutar)} ${escapeHtml(m.para_birimi)})</option>`
      )
      .join("");

    drawerBody.innerHTML = `
      <div id="drawerError" class="fiori-messagestrip fiori-messagestrip--negative" hidden style="margin-bottom:0.65rem;"></div>
      ${alertsHtml}

      <!-- Adım Adım Hesaplaşma Zinciri -->
      <section class="fiori-card fiori-object-section" style="margin-bottom:0.75rem;">
        <div style="display:flex; justify-content:space-between; align-items:center; gap:0.5rem; margin-bottom:0.5rem;">
          <h3 class="fiori-section-heading" style="margin:0;">Hesaplaşma Özeti (${pb})</h3>
          ${
            canWrite
              ? `<select id="drawerYontemSelect" class="fiori-select" style="width:auto; height:28px; font-size:0.78rem;">
                  <option value="once_iade" ${o.anapara_yontemi === "once_iade" ? "selected" : ""}>Önce Anapara İadesi</option>
                  <option value="ayri" ${o.anapara_yontemi === "ayri" ? "selected" : ""}>Anapara Ayrı</option>
                </select>`
              : ""
          }
        </div>
        <table class="fiori-table fiori-table--compact">
          <tbody>
            <tr><td>Ciro</td><td class="num"><strong>${escapeHtml(h.ciro_tr)} ${pb}</strong></td></tr>
            <tr><td>Maliyet</td><td class="num">-${escapeHtml(h.maliyet_tr)} ${pb}</td></tr>
            <tr><td>Brüt Kâr</td><td class="num"><strong>${escapeHtml(h.brut_kar_tr)} ${pb}</strong></td></tr>
            <tr><td>Vergiler</td><td class="num">-${escapeHtml(h.toplam_vergi_tr)} ${pb}</td></tr>
            <tr><td><strong>Net Kâr</strong></td><td class="num"><strong>${escapeHtml(h.net_kar_tr)} ${pb}</strong></td></tr>
            <tr><td>Ortak Payı (%${escapeHtml(h.ortak_pay)}) / Kalan Anapara</td><td class="num">${escapeHtml(h.ortak_kar_payi_tr)} / ${escapeHtml(h.ortak_kalan_anapara_tr)} ${pb}</td></tr>
            <tr><td><strong>Ortağa Ödenecek</strong></td><td class="num"><strong>${escapeHtml(h.ortak_odenecek_tr)} ${pb}</strong></td></tr>
            <tr><td>Ortağa Dağıtılan</td><td class="num">${escapeHtml(h.ortak_dagitilan_tr)} ${pb}</td></tr>
            <tr><td><strong>Ortak Kalan Bakiye</strong></td><td class="num"><strong>${escapeHtml(h.ortak_bakiye_tr)} ${pb}</strong></td></tr>
          </tbody>
        </table>
      </section>

      <!-- Bağlı İşler -->
      <section class="fiori-card fiori-object-section" style="margin-bottom:0.75rem;">
        <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:0.5rem;">
          <h3 class="fiori-section-heading" style="margin:0;">Bağlı İşler (${h.is_sayisi})</h3>
          ${canWrite ? '<button type="button" id="openLinkModalBtn" class="fiori-btn fiori-btn--emphasized fiori-btn--sm">+ İş Bağla</button>' : ""}
        </div>
        ${
          jobsRows
            ? `<table class="fiori-table fiori-table--compact"><thead><tr><th>Tip</th><th>Kod</th><th class="num">Ciro</th><th class="num">Maliyet</th><th></th></tr></thead><tbody>${jobsRows}</tbody></table>`
            : '<p class="muted-cell" style="margin:0;">Henüz bağlı iş yok.</p>'
        }
      </section>

      <!-- Katkılar — Sermaye ve Ödenen Giderler -->
      <section class="fiori-card fiori-object-section" style="margin-bottom:0.75rem;">
        <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:0.4rem; margin-bottom:0.4rem;">
          <h3 class="fiori-section-heading" style="margin:0;">KATKILAR — SERMAYE VE ÖDENEN GİDERLER</h3>
          ${
            canWrite
              ? `<div style="display:flex; gap:0.35rem;">
                  <button type="button" id="openSermayeCostBtn" class="fiori-btn fiori-btn--sm">Maliyetlerden ekle</button>
                  <button type="button" id="openSermayeManualBtn" class="fiori-btn fiori-btn--emphasized fiori-btn--sm">+ Elle</button>
                </div>`
              : ""
          }
        </div>
        <p class="fiori-help" style="margin:0 0 0.6rem; line-height:1.45;">
          Bu bölüm kârdan İKİNCİ bir indirim değil — işe harcanan paranın <strong>kimden çıktığını</strong> tutuyor. Fason gibi giderler maliyet kaydı üzerinden brüt kârı <strong>zaten düşürmüş</strong> durumda; burada görünmeleri, dağıtımda o parayı ödeyene geri dönmesi içindir.
        </p>
        ${
          sermayeRows
            ? `<table class="fiori-table fiori-table--compact"><thead><tr><th>Tarih</th><th>Taraf / Yön</th><th>Kaynak</th><th class="num">${pb}</th><th></th></tr></thead><tbody>${sermayeRows}</tbody></table>`
            : '<p class="muted-cell" style="margin:0;">Henüz sermaye hareketi yok</p>'
        }
      </section>

      <!-- Vergi Kalemleri -->
      <section class="fiori-card fiori-object-section" style="margin-bottom:0.75rem;">
        <h3 class="fiori-section-heading">Vergi Kalemleri</h3>
        ${
          vergiRows
            ? `<table class="fiori-table fiori-table--compact" style="margin-bottom:0.6rem;"><thead><tr><th>Vergi</th><th class="num">Tutar</th><th>Durum</th><th></th></tr></thead><tbody>${vergiRows}</tbody></table>`
            : '<p class="muted-cell" style="margin-bottom:0.6rem;">Henüz vergi kalemi yok.</p>'
        }
        ${
          canWrite
            ? `<form id="addVergiForm" class="fiori-form-grid fiori-form-grid--3">
                <input name="ad" type="text" class="fiori-input" placeholder="Vergi adı" required>
                <select name="matrah_tipi" id="vergiMatrahSel" class="fiori-select"><option value="kar">Brüt Kâr %</option><option value="ciro">Ciro %</option><option value="sabit">Sabit Tutar</option></select>
                <input name="oran" id="vergiOranInp" type="text" inputmode="decimal" class="fiori-input fiori-input--num" placeholder="Oran % (ör. 25)">
                <input name="tutar" id="vergiTutarInp" type="text" inputmode="decimal" class="fiori-input fiori-input--num" placeholder="Sabit Tutar" hidden>
                <select name="durum" class="fiori-select"><option value="tahmini">Tahmini</option><option value="kesinlesti">Kesinleşti</option><option value="odendi">Ödendi</option></select>
                <button type="submit" class="fiori-btn fiori-btn--sm fiori-btn--emphasized">+ Vergi Ekle</button>
              </form>`
            : ""
        }
      </section>

      <!-- Dağıtımlar -->
      <section class="fiori-card fiori-object-section">
        <h3 class="fiori-section-heading">Dağıtımlar</h3>
        ${
          dagitimRows
            ? `<table class="fiori-table fiori-table--compact" style="margin-bottom:0.6rem;"><thead><tr><th>Tarih</th><th>Taraf</th><th class="num">${pb}</th><th>İşlem</th></tr></thead><tbody>${dagitimRows}</tbody></table>`
            : '<p class="muted-cell" style="margin-bottom:0.6rem;">Henüz dağıtım yok.</p>'
        }
        ${
          canWrite
            ? `<form id="addDagitimForm" class="fiori-form-grid fiori-form-grid--3">
                <select name="taraf" class="fiori-select"><option value="ortak">Ortak</option><option value="biz">Biz</option></select>
                <input name="tutar" type="text" inputmode="decimal" class="fiori-input fiori-input--num" placeholder="Tutar (0,00)" required>
                <select name="doviz" class="fiori-select"><option value="USD" ${o.doviz === "USD" ? "selected" : ""}>USD</option><option value="EUR" ${o.doviz === "EUR" ? "selected" : ""}>EUR</option><option value="TRY" ${o.doviz === "TRY" ? "selected" : ""}>TRY</option></select>
                <input name="tarih" type="date" class="fiori-input" value="${escapeHtml(todayIso)}">
                <input name="aciklama" type="text" class="fiori-input" placeholder="Açıklama">
                <button type="submit" class="fiori-btn fiori-btn--sm fiori-btn--emphasized">+ Dağıtım Ekle</button>
              </form>`
            : ""
        }
      </section>
    `;

    bindDrawerEvents();
  }

  function showDrawerError(msg) {
    const box = document.getElementById("drawerError");
    if (!box) return;
    box.textContent = msg;
    box.hidden = false;
  }

  function bindDrawerEvents() {
    const yontemSel = document.getElementById("drawerYontemSelect");
    if (yontemSel) {
      yontemSel.addEventListener("change", async () => {
        const res = await apiRequest(`/api/ortaklik/${activeOrtaklikId}`, {
          method: "PATCH",
          body: JSON.stringify({ anapara_yontemi: yontemSel.value }),
        });
        if (!res.ok) return showDrawerError(res.data.error || "Yöntem güncellenemedi.");
        await openDrawer(activeOrtaklikId);
      });
    }

    const openLinkBtn = document.getElementById("openLinkModalBtn");
    if (openLinkBtn && linkModal) {
      openLinkBtn.addEventListener("click", () => {
        selectedLinkMap.clear();
        updateLinkBadge();
        if (linkErrorBox) linkErrorBox.hidden = true;
        linkModal.hidden = false;
        loadLinkCandidates();
      });
    }

    const openSermayeCostBtn = document.getElementById("openSermayeCostBtn");
    const openSermayeManualBtn = document.getElementById("openSermayeManualBtn");
    if (openSermayeCostBtn) {
      openSermayeCostBtn.addEventListener("click", () => openSermayeModal("MALIYET"));
    }
    if (openSermayeManualBtn) {
      openSermayeManualBtn.addEventListener("click", () => openSermayeModal("ELLE"));
    }

    const vergiMatrah = document.getElementById("vergiMatrahSel");
    const vergiOran = document.getElementById("vergiOranInp");
    const vergiTutar = document.getElementById("vergiTutarInp");
    if (vergiMatrah && vergiOran && vergiTutar) {
      vergiMatrah.addEventListener("change", () => {
        const isSabit = vergiMatrah.value === "sabit";
        vergiOran.hidden = isSabit;
        vergiTutar.hidden = !isSabit;
      });
    }

    const addVergiForm = document.getElementById("addVergiForm");
    if (addVergiForm) {
      addVergiForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const payload = Object.fromEntries(new FormData(addVergiForm).entries());
        const res = await apiRequest(`/api/ortaklik/${activeOrtaklikId}/vergi`, {
          method: "POST",
          body: JSON.stringify(payload),
        });
        if (!res.ok) return showDrawerError(res.data.error || "Vergi eklenemedi.");
        await openDrawer(activeOrtaklikId);
      });
    }

    const addDagitimForm = document.getElementById("addDagitimForm");
    if (addDagitimForm) {
      addDagitimForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const payload = Object.fromEntries(new FormData(addDagitimForm).entries());
        const res = await apiRequest(`/api/ortaklik/${activeOrtaklikId}/dagitim`, {
          method: "POST",
          body: JSON.stringify(payload),
        });
        if (!res.ok) return showDrawerError(res.data.error || "Dağıtım eklenemedi.");
        await openDrawer(activeOrtaklikId);
      });
    }

    drawerBody.querySelectorAll(".js-unlink-job").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const res = await apiRequest(`/api/ortaklik/${activeOrtaklikId}/is/${btn.dataset.isId}`, { method: "DELETE" });
        if (!res.ok) return showDrawerError(res.data.error || "İş çıkarılamadı.");
        await openDrawer(activeOrtaklikId);
      });
    });

    drawerBody.querySelectorAll(".js-del-sermaye").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const res = await apiRequest(`/api/ortaklik/${activeOrtaklikId}/sermaye/${btn.dataset.id}`, { method: "DELETE" });
        if (!res.ok) return showDrawerError(res.data.error || "Sermaye silinemedi.");
        await openDrawer(activeOrtaklikId);
      });
    });

    drawerBody.querySelectorAll(".js-vergi-durum").forEach((sel) => {
      sel.addEventListener("change", async () => {
        const res = await apiRequest(`/api/ortaklik/${activeOrtaklikId}/vergi/${sel.dataset.id}`, {
          method: "PATCH",
          body: JSON.stringify({ durum: sel.value }),
        });
        if (!res.ok) return showDrawerError(res.data.error || "Vergi durumu güncellenemedi.");
        await openDrawer(activeOrtaklikId);
      });
    });

    drawerBody.querySelectorAll(".js-del-vergi").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const res = await apiRequest(`/api/ortaklik/${activeOrtaklikId}/vergi/${btn.dataset.id}`, { method: "DELETE" });
        if (!res.ok) return showDrawerError(res.data.error || "Vergi silinemedi.");
        await openDrawer(activeOrtaklikId);
      });
    });

    drawerBody.querySelectorAll(".js-del-dagitim").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const res = await apiRequest(`/api/ortaklik/${activeOrtaklikId}/dagitim/${btn.dataset.id}`, { method: "DELETE" });
        if (!res.ok) return showDrawerError(res.data.error || "Dağıtım silinemedi.");
        await openDrawer(activeOrtaklikId);
      });
    });

    drawerBody.querySelectorAll(".js-cari-post").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const res = await apiRequest(`/api/ortaklik/${activeOrtaklikId}/dagitim/${btn.dataset.id}/cariye-isle`, { method: "POST" });
        if (!res.ok) return showDrawerError(res.data.error || "Cariye işlenemedi.");
        await openDrawer(activeOrtaklikId);
      });
    });

    drawerBody.querySelectorAll(".js-cari-revert").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!window.confirm("Bu dağıtıma ait cari hareket kalıcı olarak silinip bakiye geri alınacak. Onaylıyor musunuz?")) {
          return;
        }
        const res = await apiRequest(`/api/ortaklik/${activeOrtaklikId}/dagitim/${btn.dataset.id}/cari-geri-al`, { method: "POST" });
        if (!res.ok) return showDrawerError(res.data.error || "Cari kaydı geri alınamadı.");
        await openDrawer(activeOrtaklikId);
      });
    });
  }

  if (drawerDeleteBtn) {
    drawerDeleteBtn.addEventListener("click", async () => {
      if (!activeOrtaklikId) return;
      if (!window.confirm("Bu ortaklık kaydı silinecek, onaylıyor musunuz?")) return;
      const res = await apiRequest(`/api/ortaklik/${activeOrtaklikId}`, { method: "DELETE" });
      if (!res.ok) {
        showDrawerError(res.data.error || "Ortaklık silinemedi.");
        return;
      }
      window.location.reload();
    });
  }

  // İş Bağla Modalı
  function updateLinkBadge() {
    if (linkSelectedBadge) linkSelectedBadge.textContent = `${selectedLinkMap.size} seçili`;
  }

  async function loadLinkCandidates() {
    if (!linkCandidatesWrap) return;
    const q = (linkSearchInput && linkSearchInput.value) || "";
    const res = await apiRequest(
      `/api/ortaklik/aday-isler?tab=${encodeURIComponent(activeLinkTab)}&q=${encodeURIComponent(q)}`,
      { method: "GET" }
    );
    const items = (res.data && res.data.items) || [];
    if (!items.length) {
      linkCandidatesWrap.innerHTML = '<p class="muted-cell" style="padding:0.75rem;">Uygun kayıt bulunamadı.</p>';
      return;
    }
    const rows = items
      .map((item) => {
        const key = `${item.kaynak_tip}:${item.kaynak_id}`;
        const checked = selectedLinkMap.has(key) ? "checked" : "";
        const disabled = item.bagli_ortaklik_id ? "disabled" : "";
        return `
          <tr>
            <td style="width:32px; text-align:center;">
              <input type="checkbox" class="js-link-check" data-tip="${escapeHtml(item.kaynak_tip)}" data-id="${item.kaynak_id}" ${checked} ${disabled}>
            </td>
            <td class="code-cell">${escapeHtml(item.kod)}</td>
            <td>${escapeHtml(item.baslik)}</td>
            <td>${item.bagli_ortaklik_id ? '<span class="fiori-status fiori-status--critical">Başka Ortaklıkta</span>' : escapeHtml(item.durum)}</td>
            <td class="num">${escapeHtml(item.tutar)} ${escapeHtml(item.doviz)}</td>
          </tr>`;
      })
      .join("");
    linkCandidatesWrap.innerHTML = `<table class="fiori-table fiori-table--compact"><tbody>${rows}</tbody></table>`;
    linkCandidatesWrap.querySelectorAll(".js-link-check").forEach((box) => {
      box.addEventListener("change", () => {
        const key = `${box.dataset.tip}:${box.dataset.id}`;
        if (box.checked) {
          selectedLinkMap.set(key, { kaynak_tip: box.dataset.tip, kaynak_id: Number(box.dataset.id) });
        } else {
          selectedLinkMap.delete(key);
        }
        updateLinkBadge();
      });
    });
  }

  document.querySelectorAll(".js-link-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".js-link-tab").forEach((b) => b.classList.remove("is-active"));
      btn.classList.add("is-active");
      activeLinkTab = btn.dataset.tab;
      loadLinkCandidates();
    });
  });

  if (linkSearchInput) {
    linkSearchInput.addEventListener("input", loadLinkCandidates);
  }

  document.querySelectorAll(".js-close-link-modal").forEach((el) => {
    el.addEventListener("click", () => {
      if (linkModal) linkModal.hidden = true;
    });
  });

  if (confirmLinkBtn) {
    confirmLinkBtn.addEventListener("click", async () => {
      if (!activeOrtaklikId || selectedLinkMap.size === 0) return;
      if (linkErrorBox) linkErrorBox.hidden = true;
      const items = Array.from(selectedLinkMap.values());
      const res = await apiRequest(`/api/ortaklik/${activeOrtaklikId}/is`, {
        method: "POST",
        body: JSON.stringify({ items }),
      });
      if (!res.ok) {
        const problems = res.data.sorunlular || [];
        if (linkErrorBox) {
          const listHtml = problems
            .map((p) => `<li>${escapeHtml(p.kaynak_tip || "")}#${escapeHtml(p.kaynak_id || "")}: ${escapeHtml(p.sebep || p.error || "")}</li>`)
            .join("");
          linkErrorBox.innerHTML = `
            <div>
              <strong>Bağlama iptal edildi (atomik koruma):</strong>
              <ul style="margin:0.35rem 0 0.5rem 1.2rem;">${listHtml}</ul>
              <button type="button" id="removeProblemJobsBtn" class="fiori-btn fiori-btn--sm">Sorunluları seçimden çıkar</button>
            </div>`;
          linkErrorBox.hidden = false;
          const rmBtn = document.getElementById("removeProblemJobsBtn");
          if (rmBtn) {
            rmBtn.addEventListener("click", () => {
              problems.forEach((p) => {
                selectedLinkMap.delete(`${p.kaynak_tip}:${p.kaynak_id}`);
              });
              updateLinkBadge();
              linkErrorBox.hidden = true;
              loadLinkCandidates();
            });
          }
        }
        return;
      }
      if (linkModal) linkModal.hidden = true;
      await openDrawer(activeOrtaklikId);
    });
  }

  function openSermayeModal(mode) {
    if (!sermayeModal || !activeDetail) return;
    if (sermayeModalError) sermayeModalError.hidden = true;
    const isCost = mode === "MALIYET";
    if (smKaynakTip) smKaynakTip.value = isCost ? "MALIYET" : "ELLE";
    if (smMaliyetWrap) smMaliyetWrap.hidden = !isCost;
    if (smMaliyetSel) {
      const opts = (activeDetail.aday_maliyetler || [])
        .map(
          (m) =>
            `<option value="${m.id}" data-tutar="${escapeHtml(m.tutar)}" data-pb="${escapeHtml(m.para_birimi)}" data-tarih="${escapeHtml(m.tarih)}" data-aciklama="${escapeHtml(`${m.maliyet_turu} ${m.belge_no}`.trim())}">${escapeHtml(m.maliyet_turu)} ${escapeHtml(m.belge_no)} (${escapeHtml(m.tutar)} ${escapeHtml(m.para_birimi)})</option>`
        )
        .join("");
      smMaliyetSel.innerHTML = `<option value="">— Maliyet kalemi seçiniz —</option>${opts}`;
    }
    if (smTaraf) smTaraf.value = isCost ? "biz" : "ortak";
    if (smYon) smYon.value = "koydu";
    if (smTutar) smTutar.value = "";
    if (smDoviz) smDoviz.value = activeDetail.ortaklik.doviz || "USD";
    if (smTarih) smTarih.value = todayIso;
    if (smAciklama) smAciklama.value = "";
    sermayeModal.hidden = false;
  }

  document.querySelectorAll(".js-close-sermaye-modal").forEach((el) => {
    el.addEventListener("click", () => {
      if (sermayeModal) sermayeModal.hidden = true;
    });
  });

  if (smMaliyetSel) {
    smMaliyetSel.addEventListener("change", () => {
      const opt = smMaliyetSel.options[smMaliyetSel.selectedIndex];
      if (!opt || !opt.value) return;
      if (smTutar) smTutar.value = opt.dataset.tutar || "";
      if (smDoviz && opt.dataset.pb) smDoviz.value = opt.dataset.pb;
      if (smTarih && opt.dataset.tarih) smTarih.value = opt.dataset.tarih;
      if (smAciklama && opt.dataset.aciklama) smAciklama.value = opt.dataset.aciklama;
    });
  }

  if (sermayeModalForm) {
    sermayeModalForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!activeOrtaklikId) return;
      if (sermayeModalError) sermayeModalError.hidden = true;
      const payload = Object.fromEntries(new FormData(sermayeModalForm).entries());
      const res = await apiRequest(`/api/ortaklik/${activeOrtaklikId}/sermaye`, {
        method: "POST",
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        if (sermayeModalError) {
          sermayeModalError.textContent = res.data.error || "Sermaye hareketi kaydedilemedi.";
          sermayeModalError.hidden = false;
        }
        return;
      }
      if (sermayeModal) sermayeModal.hidden = true;
      await openDrawer(activeOrtaklikId);
    });
  }

  document.querySelectorAll(".js-open-ortaklik-drawer").forEach((btn) => {
    btn.addEventListener("click", () => openDrawer(Number(btn.dataset.ortaklikId)));
  });
})();
