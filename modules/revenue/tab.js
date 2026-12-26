(function () {
  const { escapeHtml, toast: showToast, $ } = window.CC;
  const apiGet = (r) => window.CC.get("revenue", r);
  const apiPost = (r, b) => window.CC.post("revenue", r, b);

async function renderRevenue(area) {
  const data = await apiGet("entries");
  const entries = data.entries || [];
  const total = entries.reduce((sum, e) => sum + Number(e.amount || 0), 0);
  const target = Number(data.monthlyTarget || 3000);
  const pct = target > 0 ? Math.min(100, Math.round((total / target) * 100)) : 0;

  area.innerHTML = `
    <div class="grid-2">
      <div class="card">
        <div class="card-header">
          <div class="card-title">Revenue &amp; Earnings Progress</div>
          <span class="pill pill-ok">${pct}% of $${target.toLocaleString()}</span>
        </div>
        <div class="stat-value">$${total.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</div>
        <div class="meter-bar"><div class="meter-fill" style="width:${pct}%"></div></div>
        <form id="revForm" class="stack" style="margin-top:8px">
          <div class="form-grid">
            <input type="number" step="0.01" id="revAmt" placeholder="Amount (USD)" required />
            <input type="text" id="revSource" placeholder="Source (Web Client, Delivery...)" required />
          </div>
          <input type="text" id="revNote" placeholder="Optional note" />
          <button type="submit" class="btn btn-primary">Log Revenue</button>
        </form>
      </div>

      <div class="card">
        <div class="card-title">Recent Entries</div>
        <div class="stack">
          ${entries.length ? entries.slice(0, 12).map((e) => `
            <div class="row" style="border-bottom:1px solid var(--border);padding-bottom:6px">
              <div><strong>${escapeHtml(e.source)}</strong> <span class="muted">${escapeHtml(e.date)} ${escapeHtml(e.note)}</span></div>
              <span class="pill pill-ok">+$${Number(e.amount).toFixed(2)}</span>
            </div>
          `).join("") : `<div class="muted">No revenue logged yet — log your first win on the left!</div>`}
        </div>
      </div>
    </div>
  `;

  $("#revForm").onsubmit = async (e) => {
    e.preventDefault();
    await apiPost("entries", {
      amount: $("#revAmt").value,
      source: $("#revSource").value,
      note: $("#revNote").value
    });
    showToast("Revenue entry logged!");
    renderRevenue(area);
  };
}

  window.CC.register("revenue", { render: renderRevenue });
})();
