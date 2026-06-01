(function () {
  const form = document.getElementById("ask-form");
  if (!form) return;

  const questionEl = document.getElementById("ask-question");
  const submitBtn = document.getElementById("ask-submit");
  const errorEl = document.getElementById("ask-error");
  const metaEl = document.getElementById("ask-meta");
  const resultsEl = document.getElementById("ask-results");
  const sqlEl = document.getElementById("ask-sql");
  const countEl = document.getElementById("ask-count");
  const thead = document.getElementById("ask-thead");
  const tbody = document.getElementById("ask-tbody");

  function showError(msg) {
    errorEl.textContent = msg;
    errorEl.hidden = !msg;
  }

  function setLoading(on) {
    submitBtn.disabled = on;
    submitBtn.textContent = on ? "Thinking…" : "Ask";
  }

  function renderTable(columns, rows) {
    thead.innerHTML = "";
    tbody.innerHTML = "";
    if (!columns.length) {
      tbody.innerHTML = "<tr><td>No rows returned.</td></tr>";
      return;
    }
    const headRow = document.createElement("tr");
    columns.forEach((col) => {
      const th = document.createElement("th");
      th.textContent = col;
      headRow.appendChild(th);
    });
    thead.appendChild(headRow);

    rows.forEach((row) => {
      const tr = document.createElement("tr");
      columns.forEach((col) => {
        const td = document.createElement("td");
        const val = row[col];
        td.textContent = val == null ? "" : String(val);
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
  }

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    showError("");
    metaEl.hidden = true;
    setLoading(true);

    const question = (questionEl.value || "").trim();
    if (!question) {
      showError("Enter a question.");
      setLoading(false);
      return;
    }

    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 200000);

    try {
      const res = await fetch("/api/ask/beta", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question }),
        signal: controller.signal,
      });
      clearTimeout(timeoutId);
      const data = await res.json().catch(() => ({}));

      if (!res.ok) {
        if (res.status === 404) {
          showError(
            "Ask API not found on this server. On dev, run ./restart.sh and use port 8765. " +
              "On production, deploy and restart vote4ohio."
          );
        } else {
          showError(data.error || `Request failed (${res.status}).`);
        }
        if (data.rate_limit) {
          metaEl.textContent = `Rate limit: ${data.rate_limit.remaining} remaining this hour.`;
          metaEl.hidden = false;
        }
        return;
      }

      sqlEl.textContent = data.sql || "";
      const note = data.note ? ` ${data.note}` : "";
      countEl.textContent = `(${data.count} row${data.count === 1 ? "" : "s"}, max ${data.max_rows})${note}`;
      renderTable(data.columns || [], data.rows || []);
      resultsEl.hidden = false;

      if (data.rate_limit) {
        metaEl.textContent = `${data.rate_limit.remaining} question(s) left this hour (limit ${data.rate_limit.limit}).`;
        metaEl.hidden = false;
      }
    } catch (err) {
      clearTimeout(timeoutId);
      if (err && err.name === "AbortError") {
        showError("Request timed out after 3 minutes. Try a simpler question.");
      } else {
        showError(
          "Could not reach the server. Use http://127.0.0.1:8765/ask on this machine, " +
            "or check that ./restart.sh is running and port 8765 is reachable."
        );
      }
    } finally {
      setLoading(false);
    }
  });
})();
