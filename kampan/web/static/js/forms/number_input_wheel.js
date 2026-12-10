// กันเมาส์ล้อ (scroll) เปลี่ยนค่าใน input type=number ที่โฟกัสอยู่
// หลักการ: ถ้ากำลังโฟกัส number input แล้วหมุนล้อ ให้ blur ออกก่อน หน้าจึงเลื่อนต่อได้ตามปกติ
document.addEventListener(
  "wheel",
  function (event) {
    const el = document.activeElement;
    if (el instanceof HTMLInputElement && el.type === "number" && event.target === el) {
      el.blur();
    }
  },
  { passive: true }
);
