/* Render with local fonts so Chinese and English work without fetching fonts or uploading records. */
async function createVisitSummaryPdf(summary, labels, timeZone) {
  const canvas = document.createElement("canvas");
  canvas.width = 1240;
  canvas.height = 1754;
  const context = canvas.getContext("2d");
  if (!context) throw new Error("浏览器无法生成 PDF。");

  const encoder = new TextEncoder();
  const bytes = [];
  const offsets = [0];
  const pageIds = [];
  let byteLength = 0;
  const manifestDigest = summary.manifest_sha256;
  if (!/^[a-f0-9]{64}$/.test(manifestDigest)) throw new Error("摘要缺少校验信息，请重新生成。");
  function append(value) {
    const data = typeof value === "string" ? encoder.encode(value) : value;
    bytes.push(data);
    byteLength += data.byteLength;
  }
  function object(id, parts) {
    offsets[id] = byteLength;
    append(`${id} 0 obj\n`);
    parts.forEach(append);
    append("\nendobj\n");
  }

  append("%PDF-1.4\n");
  const margin = 92;
  const bottom = 1594;
  let y;
  function startPage() {
    context.fillStyle = "white";
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.fillStyle = "#192720";
    y = 132;
  }
  async function finishPage() {
    context.fillStyle = "#4d5e54";
    context.font = "22px system-ui, sans-serif";
    context.fillText(`PetCare · ${summary.pet_name} · 第 ${pageIds.length + 1} 页`, margin, 1665);
    const jpeg = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.9));
    if (!jpeg) throw new Error("无法生成 PDF 页面。");
    const image = new Uint8Array(await jpeg.arrayBuffer());
    const id = 3 + pageIds.length * 3;
    pageIds.push(id);
    object(id, [`<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /XObject << /PageImage ${id + 1} 0 R >> >> /Contents ${id + 2} 0 R >>`]);
    object(id + 1, [
      `<< /Type /XObject /Subtype /Image /Width ${canvas.width} /Height ${canvas.height} /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length ${image.byteLength} >>\nstream\n`,
      image, "\nendstream",
    ]);
    const paint = "q 595 0 0 842 0 0 cm /PageImage Do Q\n";
    object(id + 2, [`<< /Length ${paint.length} >>\nstream\n${paint}endstream`]);
  }
  async function paragraph(text, size = 27, weight = 400) {
    const lineHeight = Math.ceil(size * 1.55);
    const font = `${weight} ${size}px system-ui, sans-serif`;
    async function line(content) {
      if (y > bottom) {
        await finishPage();
        startPage();
      }
      context.font = font;
      context.fillText(content, margin, y);
      y += lineHeight;
    }
    context.font = font;
    for (const segment of String(text).split(/\r?\n/)) {
      let current = "";
      for (const character of segment) {
        if (current && context.measureText(current + character).width > canvas.width - margin * 2) {
          await line(current);
          current = "";
        }
        current += character;
      }
      await line(current);
    }
    y += 12;
  }

  const format = new Intl.DateTimeFormat("zh-CN", {
    timeZone, dateStyle: "medium", timeStyle: "medium", hourCycle: "h23",
  });
  const time = (value) => format.format(new Date(value));
  startPage();
  await paragraph(`${summary.pet_name} · 就诊摘要`, 48, 700);
  await paragraph(`范围：${time(summary.start)} 至 ${time(summary.end)}`);
  await paragraph(`时区：${timeZone}`);
  await paragraph("来源：当前家庭在 PetCare 保存的护理记录。每条附原始记录 ID。");
  await paragraph(`共 ${summary.total_events} 条 · ${Object.entries(summary.counts_by_type)
    .map(([type, count]) => `${labels[type] || type} ${count} 条`).join(" · ") || "无分类记录"}`, 29, 700);
  const feedingTotals = Object.entries(summary.feeding_quantity_totals || {})
    .map(([unit, value]) => `${value} ${unit}`).join("、");
  if (feedingTotals) await paragraph(`明确记录的喂食量：${feedingTotals}`);
  if (summary.weight_summary) {
    const weight = summary.weight_summary;
    await paragraph(`体重：${weight.first_kg} kg → ${weight.last_kg} kg；变化 ${weight.change_kg} kg；范围 ${weight.min_kg}–${weight.max_kg} kg。`);
  }
  if (summary.truncated) {
    await paragraph(`时间线仅列出前 ${summary.events.length} 条。分类计数覆盖全部记录，喂食量和体重统计仅基于所列记录。`);
  }
  await paragraph("护理记录", 34, 700);
  if (!summary.events.length) await paragraph("此范围内没有已保存的护理记录。");
  for (const [index, event] of summary.events.entries()) {
    await paragraph(`${index + 1}. ${time(event.occurred_at)} · ${labels[event.event_type] || event.event_type}`, 28, 700);
    await paragraph(event.description);
    if (event.quantity) await paragraph(`数量：${event.quantity}`);
    await paragraph(`记录 ID：${event.id}`, 22);
  }
  await finishPage();

  object(1, ["<< /Type /Catalog /Pages 2 0 R >>"]);
  object(2, [`<< /Type /Pages /Count ${pageIds.length} /Kids [${pageIds.map((id) => `${id} 0 R`).join(" ")}] >>`]);
  const infoId = 3 + pageIds.length * 3;
  object(infoId, [`<< /Producer (PetCare) /PetCareManifest (${manifestDigest}) >>`]);
  const xref = byteLength;
  append(`xref\n0 ${offsets.length}\n0000000000 65535 f \n`);
  for (const offset of offsets.slice(1)) append(`${String(offset).padStart(10, "0")} 00000 n \n`);
  append(`trailer\n<< /Size ${offsets.length} /Root 1 0 R /Info ${infoId} 0 R >>\nstartxref\n${xref}\n%%EOF\n`);
  return new Blob(bytes, { type: "application/pdf" });
}
