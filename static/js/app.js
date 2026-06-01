(function () {
  const views = {
    search: document.getElementById("view-search"),
    results: document.getElementById("view-results"),
    detail: document.getElementById("view-detail"),
  };

  const form = document.getElementById("search-form");
  const searchError = document.getElementById("search-error");
  const resultsList = document.getElementById("results-list");
  const resultsSummary = document.getElementById("results-summary");
  const resultsError = document.getElementById("results-error");
  const btnSubmit = document.getElementById("btn-submit");

  const detailLoading = document.getElementById("detail-loading");
  const detailError = document.getElementById("detail-error");
  const detailContent = document.getElementById("detail-content");
  const detailPartyIcon = document.getElementById("detail-party-icon");
  const votingHistoryEl = document.getElementById("voting-history");
  const btnShowHistory = document.getElementById("btn-show-history");

  const HISTORY_MARKS = {
    none: "/static/img/didnotvote.jpg",
    dem: "/static/img/dvote.jpg",
    rep: "/static/img/rvote.jpg",
    vote: "/static/img/voted.jpg",
  };

  const MONTH_LABELS = ["J", "F", "M", "A", "M", "J", "J", "A", "S", "O", "N", "D"];

  const PARTY_ICONS = {
    D: { src: "/static/img/demicon.jpg", alt: "Democrat" },
    R: { src: "/static/img/repicon.jpg", alt: "Republican" },
    L: { src: "/static/img/libicon.png", alt: "Libertarian" },
    G: { src: "/static/img/grnicon.png", alt: "Green" },
  };

  const SEARCH_KEYS = [
    "firstname",
    "lastname",
    "streetaddress",
    "city",
    "zip",
    "birthdate",
  ];

  let lastSearchParams = "";

  function showView(name) {
    Object.values(views).forEach((el) => el.classList.remove("active"));
    views[name].classList.add("active");
    document.body.classList.toggle("detail-active", name === "detail");
  }

  function hasSearchParams(params) {
    return SEARCH_KEYS.some((key) => (params.get(key) || "").trim());
  }

  function syncSearchParamsFromUrl() {
    const params = new URLSearchParams(location.search);
    params.delete("voter");
    lastSearchParams = params.toString();
  }

  function buildUrl(view, voterId) {
    const url = new URL(location.pathname, location.origin);
    if (view === "search") return url.pathname;

    const params = new URLSearchParams(lastSearchParams);
    if (view === "detail" && voterId) {
      params.set("voter", voterId);
    } else {
      params.delete("voter");
    }
    const qs = params.toString();
    return qs ? `${url.pathname}?${qs}` : url.pathname;
  }

  function parseLocation() {
    const params = new URLSearchParams(location.search);
    const voterId = (params.get("voter") || "").trim();
    if (voterId) return { view: "detail", voterId };
    if (hasSearchParams(params)) return { view: "results" };
    return { view: "search" };
  }

  function pushHistory(view, voterId) {
    const state = { view, voterId: voterId || null };
    history.pushState(state, "", buildUrl(view, voterId));
  }

  async function handleRoute(state) {
    if (state.view === "search") {
      showView("search");
      return;
    }

    syncSearchParamsFromUrl();

    if (state.view === "results") {
      showView("results");
      if (!resultsList.children.length && lastSearchParams) {
        await runSearch(lastSearchParams, { history: false });
      }
      return;
    }

    if (state.view === "detail" && state.voterId) {
      await loadVoterDetail(state.voterId, { history: false });
    }
  }

  function isConfirmationVoter(v) {
    if (v.is_confirmation) return true;
    return String(v.voter_status || "").trim().toUpperCase() === "CONFIRMATION";
  }

  function confirmationBadge() {
    const badge = document.createElement("span");
    badge.className = "tile-confirmation";
    badge.textContent = "CONFIRMATION";
    badge.setAttribute("aria-label", "Voter status: confirmation");
    return badge;
  }

  function partyBadge(party, size) {
    const wrap = document.createElement("div");
    wrap.className = size === "large" ? "detail-party-icon" : "party-badge";
    const icon = PARTY_ICONS[party];
    if (icon) {
      wrap.innerHTML = `<img src="${icon.src}" alt="${icon.alt}">`;
    } else {
      wrap.classList.add("unaffiliated");
      wrap.textContent = "U";
      wrap.setAttribute("aria-label", "Other or unaffiliated");
    }
    return wrap;
  }

  function renderResults(data) {
    resultsList.innerHTML = "";
    resultsError.hidden = true;

    const count = data.count || 0;
    const max = data.max || 1000;
    let summary = count === 0 ? "No matches" : `${count} match${count === 1 ? "" : "es"}`;
    if (count >= max) {
      summary += ` (showing first ${max})`;
    }
    resultsSummary.textContent = summary;

    (data.voters || []).forEach((v) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "voter-tile";
      btn.appendChild(partyBadge(v.party));

      const body = document.createElement("div");
      body.className = "tile-body";
      body.innerHTML = `
        <p class="tile-name"></p>
        <p class="tile-address"></p>
        <p class="tile-address2" hidden></p>
        <p class="tile-location"></p>
      `;
      const nameEl = body.querySelector(".tile-name");
      let nameText = v.name || "";
      if (v.age != null && v.age !== "") {
        nameText += ` age: ${v.age}`;
      }
      nameEl.textContent = nameText;
      body.querySelector(".tile-address").textContent = v.address || "";
      const addr2El = body.querySelector(".tile-address2");
      const addr2 = (v.address2 || "").trim();
      if (addr2) {
        addr2El.textContent = addr2;
        addr2El.hidden = false;
      }
      body.querySelector(".tile-location").textContent = v.location || "";
      if (isConfirmationVoter(v)) {
        body.appendChild(confirmationBadge());
      }
      btn.appendChild(body);

      btn.addEventListener("click", () => loadVoterDetail(v.id));

      const li = document.createElement("li");
      li.appendChild(btn);
      resultsList.appendChild(li);
    });
  }

  function setDetailText(id, value) {
    const el = document.getElementById(id);
    if (el) el.textContent = value ?? "";
  }

  function formatBirthdate(v) {
    if (v.birthdate) return v.birthdate;
    const iso = v.date_of_birth;
    if (!iso) return "";
    const d = new Date(iso + "T12:00:00");
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleDateString("en-US", {
      month: "long",
      day: "numeric",
      year: "numeric",
    });
  }

  function appendHistoryCell(rowEl, cell) {
    const slot = document.createElement("span");
    slot.className = "vh-cell";
    const img = document.createElement("img");
    img.src = HISTORY_MARKS[cell.mark] || HISTORY_MARKS.none;
    img.alt = cell.mark;
    rowEl.appendChild(slot);
    slot.appendChild(img);
  }

  function renderVotingHistory(rows) {
    votingHistoryEl.innerHTML = "";
    const chart = document.createElement("div");
    chart.className = "vh-chart";

    const header = document.createElement("div");
    header.className = "vh-row vh-header";
    header.setAttribute("role", "row");
    const corner = document.createElement("span");
    corner.className = "vh-year-label vh-corner";
    corner.setAttribute("aria-hidden", "true");
    header.appendChild(corner);
    MONTH_LABELS.forEach((letter) => {
      const month = document.createElement("span");
      month.className = "vh-month";
      month.setAttribute("role", "columnheader");
      month.textContent = letter;
      header.appendChild(month);
    });
    chart.appendChild(header);

    (rows || []).forEach((row) => {
      const line = document.createElement("div");
      line.className = "vh-row";
      line.setAttribute("role", "row");

      const label = document.createElement("span");
      label.className = "vh-year-label";
      label.setAttribute("role", "rowheader");
      label.textContent = String(row.year);
      line.appendChild(label);

      const cells = (row.cells || []).slice(0, 12);
      for (let i = 0; i < 12; i += 1) {
        appendHistoryCell(line, cells[i] || { mark: "none" });
      }
      chart.appendChild(line);
    });

    votingHistoryEl.appendChild(chart);
  }

  function renderVoterDetail(v) {
    detailPartyIcon.replaceChildren();
    detailPartyIcon.appendChild(partyBadge(v.party, "large"));

    setDetailText("detail-name", v.name);
    setDetailText("detail-address", v.address);
    const addr2 = document.getElementById("detail-address2");
    if (v.address2) {
      addr2.textContent = v.address2;
      addr2.hidden = false;
    } else {
      addr2.hidden = true;
    }
    setDetailText("detail-city-line", v.city_line);
    setDetailText("detail-state-id", v.state_voter_id);
    setDetailText("detail-party-label", v.party_label);
    const birthValue = formatBirthdate(v);
    const birthDd =
      document.getElementById("detail-birthdate") ||
      document.getElementById("detail-age");
    if (birthDd) {
      birthDd.id = "detail-birthdate";
      birthDd.textContent = birthValue;
      const birthDt = birthDd.closest(".detail-field")?.querySelector("dt");
      if (birthDt) birthDt.textContent = "birthdate:";
    }
    setDetailText("detail-registration", v.registration_date);
    setDetailText("detail-lastvote", v.last_vote);
    setDetailText("detail-county", v.county);
    setDetailText("detail-precinct", v.precinct);

    const statusEl = document.getElementById("detail-status");
    statusEl.innerHTML = "";
    if (v.voter_status) {
      const badge = document.createElement("span");
      badge.className = "status-badge";
      badge.textContent = v.voter_status;
      statusEl.appendChild(badge);
    }

    const d = v.districts || {};
    setDetailText("detail-us-house", d.us_house);
    setDetailText("detail-oh-house", d.oh_house);
    setDetailText("detail-oh-senate", d.oh_senate);

    renderVotingHistory(v.voting_history);
    votingHistoryEl.hidden = true;
    btnShowHistory.textContent = "SHOW";

    detailContent.hidden = false;
    detailLoading.hidden = true;
    detailError.hidden = true;
  }

  async function loadVoterDetail(voterId, options = {}) {
    if (!voterId) return;

    const { history: useHistory = true } = options;
    showView("detail");
    if (useHistory) pushHistory("detail", voterId);
    detailContent.hidden = true;
    detailLoading.hidden = false;
    detailError.hidden = true;

    try {
      const res = await fetch(`/api/voter/${encodeURIComponent(voterId)}`);
      const data = await res.json();
      if (!res.ok) {
        detailLoading.hidden = true;
        detailError.textContent = data.error || "Could not load voter.";
        detailError.hidden = false;
        return;
      }
      renderVoterDetail(data);
    } catch (err) {
      detailLoading.hidden = true;
      detailError.textContent = "Network error. Please try again.";
      detailError.hidden = false;
    }
  }

  async function runSearch(params, options = {}) {
    const { history: useHistory = true } = options;
    btnSubmit.disabled = true;
    searchError.hidden = true;
    resultsError.hidden = true;

    try {
      const res = await fetch(`/api/search?${params}`);
      const data = await res.json();
      if (!res.ok) {
        const msg = data.error || "Search failed";
        if (views.results.classList.contains("active")) {
          resultsError.textContent = msg;
          resultsError.hidden = false;
        } else {
          searchError.textContent = msg;
          searchError.hidden = false;
        }
        return;
      }
      renderResults(data);
      showView("results");
      if (useHistory) pushHistory("results");
    } catch (err) {
      searchError.textContent = "Network error. Please try again.";
      searchError.hidden = false;
    } finally {
      btnSubmit.disabled = false;
    }
  }

  const FIELD_IDS = ["firstname", "lastname", "streetaddress", "city", "zip", "birthdate"];

  function formatBirthdateInput(input) {
    const digits = input.value.replace(/\D/g, "").slice(0, 8);
    let formatted = "";
    if (digits.length > 0) {
      formatted = digits.slice(0, Math.min(2, digits.length));
    }
    if (digits.length >= 2) {
      formatted += "/";
      if (digits.length > 2) {
        formatted += digits.slice(2, Math.min(4, digits.length));
      }
    }
    if (digits.length >= 4) {
      formatted += "/";
      if (digits.length > 4) {
        formatted += digits.slice(4);
      }
    }
    input.value = formatted;
  }

  function updateFieldClearButtons() {
    document.querySelectorAll(".field-clear").forEach((btn) => {
      const input = document.getElementById(btn.dataset.for || "");
      const hasValue = input && String(input.value || "").length > 0;
      btn.hidden = !hasValue;
    });
  }

  document.querySelectorAll(".field-clear").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.preventDefault();
      const input = document.getElementById(btn.dataset.for || "");
      if (!input) return;
      input.value = "";
      input.focus();
      updateFieldClearButtons();
      searchError.hidden = true;
    });
  });

  FIELD_IDS.forEach((id) => {
    const input = document.getElementById(id);
    if (input) {
      input.addEventListener("input", updateFieldClearButtons);
    }
  });

  const birthdateInput = document.getElementById("birthdate");
  if (birthdateInput) {
    birthdateInput.addEventListener("input", () => {
      formatBirthdateInput(birthdateInput);
      updateFieldClearButtons();
    });
  }

  updateFieldClearButtons();

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const fd = new FormData(form);
    const params = new URLSearchParams();
    ["firstname", "lastname", "streetaddress", "city", "zip", "birthdate"].forEach(
      (key) => {
        const val = (fd.get(key) || "").toString().trim();
        if (val) params.set(key, val);
      }
    );
    if ([...params.keys()].length === 0) {
      searchError.textContent = "Enter at least one search field.";
      searchError.hidden = false;
      return;
    }
    lastSearchParams = params.toString();
    runSearch(lastSearchParams);
  });

  document.getElementById("btn-clear").addEventListener("click", () => {
    form.reset();
    searchError.hidden = true;
    updateFieldClearButtons();
  });

  document.getElementById("btn-back").addEventListener("click", () => {
    history.back();
  });

  document.getElementById("btn-back-detail").addEventListener("click", () => {
    history.back();
  });

  window.addEventListener("popstate", (event) => {
    handleRoute(event.state || parseLocation());
  });

  const initial = parseLocation();
  if (initial.view !== "search") syncSearchParamsFromUrl();
  history.replaceState(initial, "", location.href);
  handleRoute(initial);

  btnShowHistory.addEventListener("click", () => {
    const show = votingHistoryEl.hidden;
    votingHistoryEl.hidden = !show;
    btnShowHistory.textContent = show ? "HIDE" : "SHOW";
  });
})();
