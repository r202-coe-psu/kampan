// คำนวณเงินฝั่งหน้าเว็บแบบจำนวนเต็ม "สตางค์" ไม่ใช้ float (parseFloat / toFixed)
// กติกาตรงกับ kampan/utils/money.py: ปัดทศนิยม 2 ตำแหน่งแบบ half-even
// ค่าที่ส่งเข้ามาเป็นข้อความหรือตัวเลขก็ได้ ค่าที่อ่านไม่ได้นับเป็น 0
(function (global) {
  "use strict";

  const NUMBER_RE = /^([+-]?)(\d*)(?:\.(\d*))?$/;

  // แปลงข้อความทศนิยมเป็น BigInt ที่คูณ 10^scale แล้ว (ปัดแบบ half-even เมื่อมีทศนิยมเกิน scale)
  function toScaled(value, scale) {
    if (value === null || value === undefined) return 0n;
    const text = String(value).trim().replace(/,/g, "");
    const match = NUMBER_RE.exec(text);
    if (!match || (match[2] === "" && (match[3] === undefined || match[3] === ""))) return 0n;
    const negative = match[1] === "-";
    const whole = match[2] || "0";
    const frac = match[3] || "";
    const kept = frac.slice(0, scale).padEnd(scale, "0");
    let result = BigInt(whole + kept);
    const rest = frac.slice(scale);
    if (rest) {
      const head = Number(rest[0]);
      const tailNonZero = /[1-9]/.test(rest.slice(1));
      const odd = result % 2n === 1n;
      if (head > 5 || (head === 5 && (tailNonZero || odd))) result += 1n;
    }
    return negative ? -result : result;
  }

  function toSatang(value) {
    return Number(toScaled(value, 2));
  }

  function sum(values) {
    let total = 0;
    for (const value of values) total += toSatang(value);
    return total;
  }

  // ราคา x จำนวน (ทั้งสองค่ามีทศนิยมได้ถึง 4 ตำแหน่ง) คูณแบบเต็มแล้วปัดเป็นสตางค์ครั้งเดียวแบบ half-even
  function multiply(price, quantity) {
    const priceScaled = toScaled(price, 4);
    const qtyScaled = toScaled(quantity, 4);
    const product = priceScaled * qtyScaled;
    const divisor = 1000000n;
    let quotient = product / divisor;
    const remainder = product % divisor;
    const twice = (remainder < 0n ? -remainder : remainder) * 2n;
    if (twice > divisor || (twice === divisor && quotient % 2n !== 0n)) {
      quotient += product < 0n ? -1n : 1n;
    }
    return Number(quotient);
  }

  // สตางค์ -> "1234.50" (ไม่มี comma ใช้ใส่ค่า input)
  function format(satang) {
    const negative = satang < 0;
    const abs = Math.abs(Math.round(satang));
    const text = String(Math.floor(abs / 100)) + "." + String(abs % 100).padStart(2, "0");
    return negative ? "-" + text : text;
  }

  // สตางค์ -> "1,234.50" ใช้แสดงผล
  function formatDisplay(satang) {
    const [whole, frac] = format(satang).split(".");
    return whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",") + "." + frac;
  }

  global.Money = { toSatang, sum, multiply, format, formatDisplay };
})(window);
