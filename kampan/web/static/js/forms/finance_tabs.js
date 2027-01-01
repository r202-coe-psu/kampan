// แท็บ "ใบเบิก" / "ประวัติการดำเนินการ" ของหน้าเบิก: สลับในหน้าเดิม ค่าที่พิมพ์ค้างไว้ในฟอร์มจึงไม่หาย
(() => {
  const tabs = [...document.querySelectorAll('[data-role="claim-tabs"] [role="tab"]')];

  const select = (tab) => {
    tabs.forEach((other) => {
      const active = other === tab;
      other.classList.toggle("tab-active", active);
      other.setAttribute("aria-selected", String(active));
      other.tabIndex = active ? 0 : -1;
    });
    document.querySelectorAll("[data-claim-panel]").forEach((panel) => {
      panel.hidden = panel.dataset.claimPanel !== tab.dataset.claimTab;
    });
  };

  tabs.forEach((tab, index) => {
    tab.addEventListener("click", () => select(tab));
    tab.addEventListener("keydown", (event) => {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
      if (!step) return;
      event.preventDefault();
      const next = tabs[(index + step + tabs.length) % tabs.length];
      select(next);
      next.focus();
    });
  });
})();
