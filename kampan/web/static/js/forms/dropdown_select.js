// DaisyUI dropdown แทน <select> (macro dropdown_select ใน base/html-renderer.html)
// hidden input เก็บค่า (name เดิม) · คลิก / คีย์บอร์ด (ลูกศร, Home, End, Enter, Space, Esc, ตัวอักษรแรก) · ปิดเมื่อคลิกนอก
function dropdownOptions(menu) {
  return Array.from(menu.querySelectorAll("[data-value]"));
}

// ข้อความของตัวเลือก ไม่รวมบรรทัดรอง (notes) ใช้ทั้งแสดงในปุ่มและค้นหา
function dropdownOptionText(option) {
  return (option.querySelector("[data-dd-text]") || option).textContent.trim();
}

// ตัวเลือกที่ไม่ถูกช่องค้นหากรองออก
function visibleDropdownOptions(menu) {
  return dropdownOptions(menu).filter(function (option) { return !option.closest("li.hidden"); });
}

function filterDropdownOptions(menu, text) {
  const query = text.trim().toLowerCase();
  dropdownOptions(menu).forEach(function (option) {
    const li = option.closest("li");
    if (li) li.classList.toggle("hidden", !dropdownOptionText(option).toLowerCase().includes(query));
  });
  const empty = menu.querySelector("[data-dd-empty]");
  if (empty) empty.classList.toggle("hidden", !query || visibleDropdownOptions(menu).length > 0);
}

// กล่องที่ตัดเมนูที่ยาวเกิน (modal และ collapse ของ DaisyUI): ยกเมนูขึ้น top layer แล้ววางตามปุ่มเอง
const DROPDOWN_CLIPPERS = "dialog, .collapse";

function placeFloatingDropdown(container) {
  const menu = container.querySelector("[data-dd-menu]");
  const list = menu.querySelector("ul");
  const button = container.querySelector("[data-dd-button]").getBoundingClientRect();
  const height = window.visualViewport ? window.visualViewport.height : window.innerHeight;
  const gap = 4;
  const below = height - button.bottom - gap * 2;
  const above = button.top - gap * 2;
  list.style.maxHeight = "";
  const chrome = menu.offsetHeight - list.offsetHeight;
  const up = menu.offsetHeight > below && above > below;
  list.style.maxHeight = Math.max(80, Math.min(288, (up ? above : below) - chrome)) + "px";
  Object.assign(menu.style, {
    position: "fixed", right: "auto", bottom: "auto", margin: "0",
    left: button.left + "px", width: button.width + "px",
  });
  menu.style.top = (up ? button.top - gap - menu.offsetHeight : button.bottom + gap) + "px";
}

function placeFloatingDropdowns() {
  document.querySelectorAll("[data-dd-menu]:popover-open").forEach(function (menu) {
    placeFloatingDropdown(menu.closest("[data-dropdown-select]"));
  });
}

function closeDropdownSelect(container, returnFocus) {
  const menu = container.querySelector("[data-dd-menu]");
  const button = container.querySelector("[data-dd-button]");
  menu.classList.add("hidden");
  if (menu.popover && menu.matches(":popover-open")) menu.hidePopover();
  button.setAttribute("aria-expanded", "false");
  if (returnFocus) button.focus();
}

function openDropdownSelect(container) {
  document.querySelectorAll("[data-dropdown-select]").forEach(function (other) {
    if (other !== container) closeDropdownSelect(other, false);
  });
  const menu = container.querySelector("[data-dd-menu]");
  const button = container.querySelector("[data-dd-button]");
  if (button.disabled) return;
  menu.classList.remove("hidden");
  button.setAttribute("aria-expanded", "true");
  const searchInput = menu.querySelector(".dd-search-input");
  if (searchInput) {
    searchInput.value = "";
    filterDropdownOptions(menu, "");
  }
  if (container.closest(DROPDOWN_CLIPPERS) && menu.showPopover) {
    menu.popover = "manual";
    menu.showPopover();
    placeFloatingDropdown(container);
  } else {
    // เมนูชิดล่างจอ: เปิดขึ้นด้านบนถ้าที่ล่างไม่พอ
    const rect = menu.getBoundingClientRect();
    const flip = rect.bottom > window.innerHeight && button.getBoundingClientRect().top > rect.height + 8;
    menu.classList.toggle("bottom-full", flip);
    menu.classList.toggle("mb-1", flip);
    menu.classList.toggle("top-full", !flip);
    menu.classList.toggle("mt-1", !flip);
  }
  const options = dropdownOptions(menu);
  if (searchInput) {
    setTimeout(function () { searchInput.focus(); }, 30);
  } else {
    const selected = options.find(function (option) { return option.getAttribute("aria-selected") === "true"; });
    if (selected || options[0]) (selected || options[0]).focus();
  }
}

function setDropdownSelectValue(container, value, notify) {
  const input = container.querySelector("input[type=hidden]");
  const label = container.querySelector("[data-dd-label]");
  let text = "";
  dropdownOptions(container).forEach(function (option) {
    const isSelected = option.dataset.value === value;
    option.setAttribute("aria-selected", isSelected ? "true" : "false");
    option.classList.toggle("menu-active", isSelected);
    if (isSelected) text = dropdownOptionText(option);
  });
  input.value = value;
  label.textContent = text || container.dataset.placeholder || "";
  label.classList.toggle("text-base-content/50", !text);
  if (value) showDropdownEmptyError(container, false);
  if (notify) {
    input.dispatchEvent(new Event("change", { bubbles: true }));
    if (container.hasAttribute("data-submit-on-change") && input.form) input.form.requestSubmit();
  }
}

function showDropdownEmptyError(container, show) {
  if (!container.hasAttribute("data-block-empty")) return;
  const button = container.querySelector("[data-dd-button]");
  let note = container.querySelector("[data-dd-error]");
  if (!show && !note) return; // กรอบแดงที่ server ใส่มาไม่ใช่ของฟังก์ชันนี้
  if (show && !note) {
    note = document.createElement("p");
    note.dataset.ddError = "";
    note.id = button.id + "-error";
    note.setAttribute("role", "alert");
    note.className = "text-error text-xs mt-1";
    note.textContent = "กรุณา" + container.dataset.placeholder;
    container.appendChild(note);
    button.setAttribute("aria-describedby", note.id);
  } else if (!show && note) {
    note.remove();
    button.removeAttribute("aria-describedby");
  }
  button.classList.toggle("select-error", show);
}

function initDropdownSelectsIn(root) {
  (root || document).querySelectorAll("[data-dropdown-select]").forEach(function (container) {
    if (container.dataset.ddInit) return;
    container.dataset.ddInit = "1";
    const button = container.querySelector("[data-dd-button]");
    const menu = container.querySelector("[data-dd-menu]");

    const searchInput = menu.querySelector(".dd-search-input");
    if (searchInput) {
      searchInput.addEventListener("input", function () {
        filterDropdownOptions(menu, searchInput.value);
        placeFloatingDropdowns();
      });
      searchInput.addEventListener("keydown", function (e) {
        if (e.isComposing) return;
        const visible = visibleDropdownOptions(menu);
        if (e.key === "Escape") {
          e.preventDefault(); // ไม่ให้ Esc ปิด modal ที่ช่องนี้อยู่ไปด้วย
          e.stopPropagation();
          closeDropdownSelect(container, true);
        } else if (e.key === "Enter") {
          e.preventDefault(); // Enter ในช่องค้นหาต้องไม่ส่งฟอร์ม: เลือกให้เมื่อค้นแล้วเหลือคนเดียว
          if (searchInput.value.trim() && visible.length === 1) visible[0].click();
        } else if (e.key === "ArrowDown") {
          e.preventDefault();
          if (visible.length) visible[0].focus();
        } else if (e.key === "Tab" && !visible.length) closeDropdownSelect(container, false);
      });
    }

    button.addEventListener("click", function () {
      if (menu.classList.contains("hidden")) openDropdownSelect(container);
      else closeDropdownSelect(container, false);
    });
    button.addEventListener("keydown", function (event) {
      if (["ArrowDown", "ArrowUp"].includes(event.key)) {
        event.preventDefault();
        openDropdownSelect(container);
      }
    });
    menu.addEventListener("click", function (event) {
      const option = event.target.closest("[data-value]");
      if (!option) return;
      setDropdownSelectValue(container, option.dataset.value, true);
      closeDropdownSelect(container, true);
    });
    menu.addEventListener("keydown", function (event) {
      // ช่องค้นหาอยู่ในเมนู: ปุ่มที่พิมพ์ลงช่องค้นหา (รวมภาษาไทยและ IME) ต้องไม่ถูกดึงไปกระโดดหาตัวเลือก
      if (event.target === searchInput || event.isComposing) return;
      const options = visibleDropdownOptions(menu);
      const index = options.indexOf(document.activeElement);
      const move = function (target) { event.preventDefault(); options[(target + options.length) % options.length].focus(); };
      if (event.key === "ArrowDown") move(index + 1);
      else if (event.key === "ArrowUp") move(index - 1);
      else if (event.key === "Home") move(0);
      else if (event.key === "End") move(options.length - 1);
      else if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        closeDropdownSelect(container, true);
      } else if (event.key === "Tab") closeDropdownSelect(container, false);
      else if (event.key.length === 1 && /\S/.test(event.key)) {
        const typed = event.key.toLowerCase();
        const ordered = options.slice(index + 1).concat(options.slice(0, index + 1));
        const match = ordered.find(function (option) { return dropdownOptionText(option).toLowerCase().startsWith(typed); });
        if (match) match.focus();
      }
    });
  });
}

// ช่องที่บังคับเลือกแต่ยังว่าง: หยุดก่อน handler อื่นของหน้า (capture) แล้วบอกใต้ช่อง
document.addEventListener("submit", function (event) {
  if (event.submitter && event.submitter.formNoValidate) return;
  const empty = Array.from(event.target.querySelectorAll("[data-dropdown-select][data-block-empty]")).filter(function (container) {
    const input = container.querySelector("input[type=hidden]");
    return !input.disabled && !input.value;
  });
  if (!empty.length) return;
  event.preventDefault();
  event.stopImmediatePropagation();
  empty.forEach(function (container) { showDropdownEmptyError(container, true); });
  empty[0].querySelector("[data-dd-button]").focus();
}, true);
window.addEventListener("resize", placeFloatingDropdowns);
document.addEventListener("scroll", placeFloatingDropdowns, true);
document.addEventListener("transitionend", placeFloatingDropdowns, true); // modal ที่ยังเลื่อนเข้าไม่สุดตอนเปิดเมนู

document.addEventListener("click", function (event) {
  document.querySelectorAll("[data-dropdown-select]").forEach(function (container) {
    if (!container.contains(event.target)) closeDropdownSelect(container, false);
  });
});
document.addEventListener("DOMContentLoaded", function () { initDropdownSelectsIn(document); });
// ย้อนกลับ/รีโหลด: เบราว์เซอร์คืนค่า hidden input แต่ไม่คืนข้อความในช่อง จึงแสดงให้ตรงกับค่าที่จะส่งจริง
window.addEventListener("pageshow", function () {
  document.querySelectorAll("[data-dropdown-select]").forEach(function (container) {
    const value = container.querySelector("input[type=hidden]").value;
    const known = dropdownOptions(container).some(function (option) { return option.dataset.value === value; });
    if (known || !value) setDropdownSelectValue(container, value, false);
  });
});
