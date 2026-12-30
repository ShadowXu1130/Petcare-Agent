const form = document.querySelector("#chat-form");
const apiKeyInput = document.querySelector("#api-key");
const messageInput = document.querySelector("#message-input");
const messages = document.querySelector("#messages");
const intro = document.querySelector("#intro");
const sendButton = document.querySelector("#send-button");
const stopButton = document.querySelector("#stop-button");
const toolStatus = document.querySelector("#tool-status");
const reminderPanel = document.querySelector("#reminder-panel");
const reminderForm = document.querySelector("#reminder-form");
const reminderFeedback = document.querySelector("#reminder-feedback");
const reminderList = document.querySelector("#reminder-list");
const reminderPetFilter = document.querySelector("#reminder-pet-filter");
const reminderSearchInput = document.querySelector("#reminder-search-input");
const reminderShowCancelled = document.querySelector("#reminder-show-cancelled");
const reminderStatusFilter = document.querySelector("#reminder-status-filter");
const reminderSort = document.querySelector("#reminder-sort");
const reminderSummary = document.querySelector("#reminder-summary");
const reminderExport = document.querySelector("#reminder-export");
const reminderDueInput = document.querySelector("#reminder-due-at");
const remindersToggle = document.querySelector("#reminders-toggle");
const notificationToggle = document.querySelector("#notification-toggle");
const notificationTest = document.querySelector("#notification-test");
const notificationDisable = document.querySelector("#notification-disable");
const careEventsToggle = document.querySelector("#care-events-toggle");
const careEventsPanel = document.querySelector("#care-events-panel");
const careEventEntryForm = document.querySelector("#care-event-entry-form");
const careEventEntryPet = document.querySelector("#care-event-entry-pet");
const careEventEntryType = document.querySelector("#care-event-entry-type");
const careEventEntryTime = document.querySelector("#care-event-entry-time");
const careEventEntryQuantity = document.querySelector("#care-event-entry-quantity");
const careEventEntryDescription = document.querySelector("#care-event-entry-description");
const careEventEntryFeedback = document.querySelector("#care-event-entry-feedback");
const careEventEntrySubmit = document.querySelector("#care-event-entry-submit");
const careEventsForm = document.querySelector("#care-events-form");
const careEventsPet = document.querySelector("#care-events-pet");
const careEventsType = document.querySelector("#care-events-type");
const careEventsStart = document.querySelector("#care-events-start");
const careEventsEnd = document.querySelector("#care-events-end");
const careEventsQuery = document.querySelector("#care-events-query");
const careEventsSort = document.querySelector("#care-events-sort");
const careEventsFeedback = document.querySelector("#care-events-feedback");
const careEventsList = document.querySelector("#care-events-list");
const careEventsSubmit = document.querySelector("#care-events-submit");
const careEventsExport = document.querySelector("#care-events-export");
const careEventsPrevious = document.querySelector("#care-events-previous");
const careEventsNext = document.querySelector("#care-events-next");
const careEventsPage = document.querySelector("#care-events-page");
const visitSummaryToggle = document.querySelector("#visit-summary-toggle");
const visitSummaryPanel = document.querySelector("#visit-summary-panel");
const visitSummaryForm = document.querySelector("#visit-summary-form");
const visitSummaryFeedback = document.querySelector("#visit-summary-feedback");
const visitSummaryResult = document.querySelector("#visit-summary-result");
const visitSummarySubmit = document.querySelector("#summary-submit");
const summaryStartInput = document.querySelector("#summary-start");
const summaryEndInput = document.querySelector("#summary-end");
const knowledgeToggle = document.querySelector("#knowledge-toggle");
const knowledgePanel = document.querySelector("#knowledge-panel");
const knowledgeForm = document.querySelector("#knowledge-form");
const knowledgeFeedback = document.querySelector("#knowledge-feedback");
const knowledgeSubmit = document.querySelector("#knowledge-submit");
const knowledgeList = document.querySelector("#knowledge-list");
const knowledgeFileInput = document.querySelector("#knowledge-file");
const petsToggle = document.querySelector("#pets-toggle");
const petsPanel = document.querySelector("#pets-panel");
const petsForm = document.querySelector("#pets-form");
const petsFeedback = document.querySelector("#pets-feedback");
const petsList = document.querySelector("#pets-list");
const petSubmit = document.querySelector("#pet-submit");

let activeController = null;
let currentPets = [];
let currentReminders = [];
const reminderHistoryCache = new Map();
const expandedReminderHistory = new Set();
let currentCareEvents = [];
let careEventsOffset = 0;
let careEventsHasMore = false;
let careEventSubmission = { signature: null, key: null };
const CARE_EVENTS_PAGE_SIZE = 50;
const CARE_EVENTS_EXPORT_LIMIT = 5000;
const CARE_CONVERSATION_STORAGE_KEY = "pet-care-agent.active-care-conversation";
let activeCareConversationId = null;
const recoveredCareApprovals = new Set();

const API_KEY_STORAGE_KEY = "pet-care-agent.household-api-key";
const pendingReminderNotifications = new Set();
let serverPushReady = false;

function localDateTimeValue(date) {
  const pad = (value) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

const summaryEndDefault = new Date();
const summaryStartDefault = new Date(summaryEndDefault.getTime() - 30 * 24 * 60 * 60 * 1000);
summaryStartInput.value = localDateTimeValue(summaryStartDefault);
summaryEndInput.value = localDateTimeValue(summaryEndDefault);
careEventEntryTime.value = localDateTimeValue(new Date());

try {
  apiKeyInput.value = sessionStorage.getItem(API_KEY_STORAGE_KEY) || "";
} catch {
  // The app still works when browser storage is unavailable; the key stays in the field.
}

try {
  activeCareConversationId = sessionStorage.getItem(CARE_CONVERSATION_STORAGE_KEY);
} catch {
  // The current care flow can still proceed until the page is refreshed.
}

apiKeyInput.addEventListener("input", () => {
  try {
    if (apiKeyInput.value) {
      sessionStorage.setItem(API_KEY_STORAGE_KEY, apiKeyInput.value);
    } else {
      sessionStorage.removeItem(API_KEY_STORAGE_KEY);
    }
  } catch {
    // Storage can be disabled by browser settings or private browsing policies.
  }
});
apiKeyInput.addEventListener("change", () => {
  void refreshRegisteredPetNames();
  void loadPendingAgentActions();
});

function addMessage(role, text = "") {
  intro.hidden = true;
  const wrapper = document.createElement("article");
  wrapper.className = `message ${role}`;
  const label = document.createElement("div");
  label.className = "message-label";
  label.textContent = role === "user" ? "你" : "PetCare Agent";
  const content = document.createElement("div");
  content.className = "message-content";
  content.textContent = text;
  const actions = document.createElement("div");
  actions.className = "message-actions";
  const sources = document.createElement("div");
  sources.className = "message-sources";
  sources.hidden = true;
  wrapper.append(label, content, sources, actions);
  messages.append(wrapper);
  wrapper.scrollIntoView({ behavior: "smooth", block: "end" });
  return { wrapper, content, sources, actions, rawText: text };
}

function appendToolArtifactDownloads(container, artifactIds, apiKey) {
  if (!Array.isArray(artifactIds)) return;
  for (const id of artifactIds) {
    if (typeof id !== "string" || !/^[a-f0-9]{32}$/.test(id)) continue;
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = "下载完整工具结果";
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        const response = await fetch(`/api/v1/agent/tool-artifacts/${id}`, {
          headers: { "X-API-Key": apiKey },
        });
        if (!response.ok) throw new Error("工具结果已过期或无法读取。");
        const url = URL.createObjectURL(await response.blob());
        const link = document.createElement("a");
        link.href = url;
        link.download = `petcare-tool-result-${id}.json`;
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      } catch (error) {
        button.textContent = error.message;
      } finally {
        button.disabled = false;
      }
    });
    container.append(button);
  }
}

function renderMessageSources(assistantMessage, sources) {
  const panel = assistantMessage.sources;
  panel.replaceChildren();
  if (!Array.isArray(sources) || !sources.length) {
    panel.hidden = true;
    return;
  }

  const heading = document.createElement("div");
  heading.className = "message-sources-heading";
  heading.textContent = "参考资料";
  const list = document.createElement("ul");
  for (const source of sources) {
    if (!source || typeof source.citation !== "string" || !source.citation.trim()) continue;
    const item = document.createElement("li");
    const url = typeof source.source_url === "string" ? source.source_url : "";
    let safeUrl = "";
    try {
      const parsedUrl = new URL(url, window.location.href);
      if (["http:", "https:"].includes(parsedUrl.protocol)) safeUrl = parsedUrl.href;
    } catch {
      // Keep the citation as plain text when its URL is malformed.
    }

    if (safeUrl) {
      const link = document.createElement("a");
      link.href = safeUrl;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = source.citation;
      item.append(link);
    } else {
      const title = document.createElement("span");
      title.textContent = source.citation;
      item.append(title);
    }

    if (typeof source.trust_level === "string" && source.trust_level) {
      const trust = document.createElement("span");
      trust.className = "message-source-trust";
      trust.textContent = source.trust_level === "owner_document" ? "用户资料" : source.trust_level;
      item.append(trust);
    }
    list.append(item);
  }
  if (!list.children.length) {
    panel.hidden = true;
    return;
  }
  panel.append(heading, list);
  panel.hidden = false;
}

const CALENDAR_ACTION_KIND = "calendar_appointment";

function calendarSummary(draft) {
  const reminder = draft.reminder_minutes === null
    ? "无提醒"
    : `提前 ${draft.reminder_minutes} 分钟提醒`;
  return `${draft.title} · ${draft.calendar_name}\n预约时间：${draft.starts_at} · ${draft.duration_minutes} 分钟 · ${reminder}`;
}

function appendCalendarLink(parent, draft) {
  if (draft.external_calendar_url) {
    const link = document.createElement("a");
    link.className = "suggestion";
    link.href = draft.external_calendar_url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = "在 Google 日历中打开";
    parent.append(link);
    return;
  }
  if (!draft.calendar_url) return;
  const button = document.createElement("button");
  button.type = "button";
  button.className = "suggestion";
  button.textContent = "下载日历预约 (.ics)";
  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      const response = await fetch(draft.calendar_url, {
        headers: { "X-API-Key": apiKeyInput.value.trim() },
      });
      if (!response.ok) throw new Error("无法下载预约，请检查家庭 API key。");
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = "petcare-appointment.ics";
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) {
      toolStatus.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
  parent.append(button);
}

function calendarTimeFromMessage(message, now = new Date()) {
  const explicitOffset = message.match(/(?:北京时间|新加坡时间)/)
    ? "+08:00"
    : message.match(/(?:UTC|GMT)?([+-](?:0\d|1[0-4]):[0-5]\d)(?!\d)/i)?.[1];
  const offsetMinutes = explicitOffset
    ? (explicitOffset[0] === "-" ? -1 : 1) *
      (Number(explicitOffset.slice(1, 3)) * 60 + Number(explicitOffset.slice(4)))
    : -now.getTimezoneOffset();
  const localNow = new Date(now.getTime() + offsetMinutes * 60000);
  const day = new Date(Date.UTC(localNow.getUTCFullYear(), localNow.getUTCMonth(), localNow.getUTCDate()));
  const fullDate = message.match(/(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})(?:日|号)?/);
  const monthDay = message.match(/(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]/);
  const weekday = message.match(/(下下|下|这|本)(?:周|星期)([一二三四五六日天])/);
  const relativeDay = message.match(/今天|明天|后天/);
  let year = day.getUTCFullYear();
  if (fullDate || monthDay) {
    const [, month, date] = fullDate ? fullDate.slice(1) : [year, ...monthDay.slice(1)];
    if (fullDate) year = Number(fullDate[1]);
    day.setUTCFullYear(year, Number(month) - 1, Number(date));
    if (day.getUTCMonth() !== Number(month) - 1 || day.getUTCDate() !== Number(date)) {
      return { value: "", explicitOffset };
    }
  } else if (weekday) {
    const weekdayIndex = "一二三四五六日".indexOf(weekday[2].replace("天", "日"));
    const currentWeekday = (day.getUTCDay() + 6) % 7;
    const weeks = { 下下: 2, 下: 1, 这: 0, 本: 0 };
    day.setUTCDate(day.getUTCDate() + weeks[weekday[1]] * 7 + weekdayIndex - currentWeekday);
  } else if (relativeDay) {
    day.setUTCDate(day.getUTCDate() + { 今天: 0, 明天: 1, 后天: 2 }[relativeDay[0]]);
  } else {
    return { value: "", explicitOffset };
  }

  const clock = message.match(/(凌晨|早上|上午|中午|下午|傍晚|晚上)?\s*(\d{1,2}):([0-5]\d)(?![\d:])/);
  const spoken = message.match(/(凌晨|早上|上午|中午|下午|傍晚|晚上)?\s*(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*[点時时](?:\s*(半|\d{1,2}\s*分))?/);
  const match = [clock, spoken].filter(Boolean).sort((a, b) => a.index - b.index)[0];
  if (!match || /或者|或是|二选一|几点|[点时]左右/.test(message)) {
    return { value: "", explicitOffset };
  }
  // A timezone offset is not an appointment time.
  if (clock === match && /[+-]/.test(message[match.index - 1] || "")) {
    return { value: "", explicitOffset };
  }
  const [, period, hourText, minuteText] = match;
  const digits = { 一: 1, 二: 2, 两: 2, 三: 3, 四: 4, 五: 5, 六: 6, 七: 7, 八: 8, 九: 9 };
  const [tens, units] = hourText.split("十");
  let hour = /^\d+$/.test(hourText) ? Number(hourText)
    : units === undefined ? digits[tens] : (digits[tens] || 1) * 10 + (digits[units] || 0);
  const minute = minuteText === "半" ? 30 : parseInt(minuteText || "0", 10);
  if (!Number.isInteger(hour) || hour > 23 || minute > 59 ||
      (period && (hour < 1 || hour > 12)) || (match === spoken && !period && hour < 12)) {
    return { value: "", explicitOffset };
  }
  if (["下午", "傍晚", "晚上"].includes(period) || (period === "中午" && hour < 12)) hour = hour % 12 + 12;
  if (["凌晨", "早上", "上午"].includes(period) && hour === 12) hour = 0;
  day.setUTCHours(hour, minute);
  return { value: day.toISOString().slice(0, 16), explicitOffset };
}

async function showCalendarAppointmentForm(message, apiKey, assistantMessage) {
  assistantMessage.actions.dataset.calendar = "true";
  const response = await fetch("/api/v1/pets", {
    headers: { "X-API-Key": apiKey },
    signal: activeController?.signal,
  });
  if (!response.ok) throw new Error("无法读取宠物档案。");
  const pets = await response.json();
  if (!pets.length) throw new Error("请先在宠物档案登记宠物。");
  const parsedTime = calendarTimeFromMessage(message);
  assistantMessage.content.textContent = parsedTime.value
    ? "已根据你的消息填入预约时间。请核对日期、时间和时区。"
    : "请补充预约日期与时间，核对后我会生成审批卡片。";
  const form = document.createElement("form");
  form.className = "calendar-appointment-form";
  const status = document.createElement("p");
  status.setAttribute("role", "status");
  function field(label, input) {
    const wrapper = document.createElement("label");
    wrapper.append(document.createTextNode(label), input);
    form.append(wrapper);
    return input;
  }
  function input(type, value, options = {}) {
    return Object.assign(document.createElement("input"), { type, value, required: true }, options);
  }
  const pet = field("宠物", document.createElement("select"));
  for (const record of pets) pet.add(new Option(record.name, record.name));
  const matched = pets.filter((record) => message.toLowerCase().includes(record.name.toLowerCase()));
  pet.required = true;
  if (matched.length === 1) pet.value = matched[0].name;
  else if (pets.length > 1) {
    pet.add(new Option("请选择宠物", ""), 0);
    pet.value = "";
  }
  const time = field("预约日期和时间", input("datetime-local", parsedTime.value));
  const offset = -new Date(time.value || Date.now()).getTimezoneOffset();
  const offsetText = `${offset < 0 ? "-" : "+"}${String(Math.floor(Math.abs(offset) / 60)).padStart(2, "0")}:${String(Math.abs(offset) % 60).padStart(2, "0")}`;
  const timezone = field("时区偏移，例如 +08:00", input("text", parsedTime.explicitOffset || offsetText, {
    pattern: "[+-][0-9]{2}:[0-9]{2}",
  }));
  const duration = field("时长（分钟）", input("number", "30", { min: "5", max: "480" }));
  const reminder = field("提前提醒（分钟，留空则关闭）", input("number",
    /提前\s*(?:一|1)\s*天|提醒/.test(message) ? "1440" : "", {
      required: false, min: "1", max: "10080",
    }));
  const calendar = document.createElement("p");
  calendar.textContent = "目标日历会显示在审批卡片上。";
  const submit = document.createElement("button");
  submit.className = "send-button";
  submit.textContent = "预览预约";
  form.append(calendar, submit, status);
  assistantMessage.actions.replaceChildren(form);
  let lastPreview = null;
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    submit.disabled = true;
    status.textContent = "";
    try {
      if (apiKeyInput.value.trim() !== apiKey) throw new Error("家庭已切换，请重新发起预约。");
      const requestBody = JSON.stringify({
        message, pet_name: pet.value, starts_at: `${time.value}${timezone.value}`,
        duration_minutes: Number(duration.value),
        reminder_minutes: reminder.value ? Number(reminder.value) : null,
      });
      if (lastPreview?.body !== requestBody) {
        lastPreview = { body: requestBody, key: crypto.randomUUID() };
      }
      const response = await fetch("/api/v1/agent/actions/calendar", {
        method: "POST",
        headers: {
          "X-API-Key": apiKey,
          "Content-Type": "application/json",
          "Idempotency-Key": lastPreview.key,
        },
        body: requestBody,
      });
      const result = await response.json();
      if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "请核对预约时间和时区。");
      assistantMessage.content.textContent = calendarSummary(result.draft);
      recoveredCareApprovals.add(result.conversation_id);
      renderCareActions(assistantMessage, result.status, result.conversation_id, result.draft);
    } catch (error) {
      status.textContent = error.message;
    } finally {
      submit.disabled = false;
    }
  });
}

const SUMMARY_EMAIL_KIND = "visit_summary_email";
let lastVisitSummary = null;
apiKeyInput.addEventListener("input", () => { lastVisitSummary = null; });

function summaryEmailText(draft) {
  const state = {
    accepted: "邮件服务器已接收",
    submitting: "发送已开始，结果待确认",
    unknown: "发送结果未知，请先核对收件方",
    confirmed_sent: "已人工核对：邮件已送出",
    confirmed_not_sent: "已人工核对：邮件未送出",
  }[draft.delivery_status];
  const messageId = draft.delivery_status === "unknown" && draft.message_id ? `Message-ID：${draft.message_id}\n` : "";
  return `${messageId}${state ? state + "\n" : ""}收件人：${draft.recipient}\n主题：${draft.subject}\n附件：${draft.attachment_name}（${Math.ceil(draft.attachment_bytes / 1024)} KB）\n\n${draft.body}`;
}

function appendEmailAttachment(parent, draft) {
  if (!draft.attachment_url) return;
  const button = document.createElement("button");
  button.type = "button";
  button.className = "suggestion";
  button.textContent = "下载核对附件";
  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      const response = await fetch(draft.attachment_url, {
        headers: { "X-API-Key": apiKeyInput.value.trim() },
      });
      if (!response.ok) throw new Error("无法读取邮件附件。");
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = draft.attachment_name;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 30_000);
    } catch (error) {
      toolStatus.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
  parent.append(button);
}

function showSummaryEmailForm(assistantMessage) {
  const recent = lastVisitSummary;
  const apiKey = apiKeyInput.value.trim();
  if (!recent || recent.apiKey !== apiKey) {
    assistantMessage.content.textContent = "请先生成就诊摘要，再发起邮件发送。";
    return;
  }
  assistantMessage.actions.dataset.calendar = "true";
  assistantMessage.content.textContent = `准备发送 ${recent.summary.pet_name} 的就诊摘要 PDF。请填写收件人并核对正文。`;
  const form = document.createElement("form");
  form.className = "calendar-appointment-form";
  function field(label, element) {
    const wrapper = document.createElement("label");
    element.required = true;
    wrapper.append(document.createTextNode(label), element);
    form.append(wrapper);
    return element;
  }
  const recipient = field("兽医邮箱", Object.assign(document.createElement("input"), {
    type: "email", maxLength: 254,
  }));
  const subject = field("主题", Object.assign(document.createElement("input"), {
    maxLength: 200, value: `${recent.summary.pet_name} 的就诊摘要`,
  }));
  const body = field("正文", Object.assign(document.createElement("textarea"), {
    maxLength: 10000, rows: 4,
    value: `您好，附件是 ${recent.summary.pet_name} 的护理记录和就诊摘要，供就诊时参考。谢谢！`,
  }));
  const submit = document.createElement("button");
  submit.className = "send-button";
  submit.textContent = "预览邮件";
  const feedback = document.createElement("p");
  feedback.setAttribute("role", "status");
  form.append(submit, feedback);
  assistantMessage.actions.replaceChildren(form);
  let lastPreview = null;
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    submit.disabled = true;
    feedback.textContent = "正在准备 PDF 附件…";
    try {
      if (apiKeyInput.value.trim() !== apiKey) throw new Error("家庭已切换，请重新生成摘要。");
      const pdf = await recent.getPdf();
      if (pdf.size > 8 * 1024 * 1024) throw new Error("附件超过 8 MB，请缩小摘要日期范围。");
      const encoded = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result).split(",")[1]);
        reader.onerror = reject;
        reader.readAsDataURL(pdf);
      });
      if (apiKeyInput.value.trim() !== apiKey) throw new Error("家庭已切换，请重新生成摘要。");
      const requestBody = JSON.stringify({
        recipient: recipient.value.trim(), subject: subject.value.trim(),
        body: body.value.trim(), pdf_base64: encoded,
        summary_pet_name: recent.summary.pet_name,
        summary_start: recent.summary.start,
        summary_end: recent.summary.end,
        summary_event_ids: recent.summary.events.map((item) => item.id),
        summary_manifest_sha256: recent.summary.manifest_sha256,
      });
      if (lastPreview?.body !== requestBody) {
        lastPreview = { body: requestBody, key: crypto.randomUUID() };
      }
      const response = await fetch("/api/v1/agent/actions/summary-email", {
        method: "POST",
        headers: {
          "X-API-Key": apiKey,
          "Content-Type": "application/json",
          "Idempotency-Key": lastPreview.key,
        },
        body: requestBody,
      });
      const result = await response.json();
      if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "请核对邮件字段。");
      if (apiKeyInput.value.trim() !== apiKey) return;
      assistantMessage.content.textContent = summaryEmailText(result.draft);
      recoveredCareApprovals.add(result.conversation_id);
      renderCareActions(assistantMessage, result.status, result.conversation_id, result.draft);
    } catch (error) {
      feedback.textContent = error.message || "无法准备邮件。";
    } finally {
      submit.disabled = false;
    }
  });
}

function appendExternalResolution(assistantMessage, label, path, payload, confirmation) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "suggestion";
  button.textContent = label;
  const apiKey = apiKeyInput.value.trim();
  button.addEventListener("click", async () => {
    if (apiKeyInput.value.trim() !== apiKey || !window.confirm(confirmation)) return;
    button.disabled = true;
    try {
      const response = await fetch(path, {
        method: "POST",
        headers: { "X-API-Key": apiKey, "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const result = await response.json();
      if (apiKeyInput.value.trim() !== apiKey) return;
      if (!response.ok) throw new Error(result.detail || "操作未完成，请刷新查看状态。");
      assistantMessage.content.textContent = result.reply;
      renderCareActions(assistantMessage, result.status, result.conversation_id, result.draft);
      if (agentHistory.open) void loadAgentHistory();
    } catch (error) {
      toolStatus.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
  assistantMessage.actions.append(button);
}

function renderVisitPlan(parent, planId, initial = null) {
  const panel = document.createElement("div");
  const status = document.createElement("p");
  status.setAttribute("role", "status");
  status.style.whiteSpace = "pre-wrap";
  const refresh = document.createElement("button");
  const advance = document.createElement("button");
  for (const button of [refresh, advance]) {
    button.type = "button";
    button.className = "suggestion";
  }
  refresh.textContent = "刷新计划状态";
  advance.textContent = "确认执行或继续计划";
  const apiKey = apiKeyInput.value.trim();
  const path = `/api/v1/agent/actions/visit-plans/${planId}`;
  const labels = { SUCCESS: "已完成", FAILED: "未完成", UNKNOWN: "待核对",
    SKIPPED: "未执行", STALE: "资料已更新", PENDING: "待执行", COMPENSATED: "已取消" };
  function display(result) {
    const { report, calendar, email } = result.steps;
    const calendarLabel = calendar === "SUCCESS" && result.calendar_provider === "simulated"
      ? "已生成预约文件" : labels[calendar];
    const emailLabel = result.email_delivery_status === "accepted" ? "邮件服务器已接收" : labels[email];
    const next = {
      APPROVE_REMAINING_STEPS: "待确认剩余步骤",
      WAIT_FOR_EXECUTION: "计划正在执行",
      WAIT_FOR_RECOVERY: "计划已排队恢复",
      RECONCILE_RECEIPT: "请先核对日历或邮件回执",
      REGENERATE_SUMMARY: calendar === "SUCCESS"
        ? "预约已创建，请重新生成摘要并单独确认邮件"
        : "请重新生成摘要并创建新的就诊计划",
    }[result.next_action];
    status.textContent = [
      `摘要 PDF：${labels[report]}`, `日历：${calendarLabel}`,
      `邮件：${emailLabel}`, result.detail || next,
    ].filter(Boolean).join("\n");
    advance.hidden = result.status === "SUCCESS" || calendar === "COMPENSATED"
      || result.next_action === "REGENERATE_SUMMARY";
  }
  async function load(execute = false) {
    if (apiKey !== apiKeyInput.value.trim()) return;
    if (execute && !window.confirm("确认执行计划中尚未完成的预约和邮件操作？如已选择取消策略，该策略也会生效。")) return;
    refresh.disabled = advance.disabled = true;
    try {
      const response = await fetch(execute ? path + "/advance" : path, {
        method: execute ? "POST" : "GET",
        headers: { "X-API-Key": apiKey, "Content-Type": "application/json" },
        ...(execute ? { body: JSON.stringify({ confirmed: true }) } : {}),
      });
      const result = await response.json();
      if (apiKey !== apiKeyInput.value.trim()) return;
      if (!response.ok) throw new Error(result.detail || "无法读取就诊计划。");
      display(result);
    } catch (error) {
      status.textContent = error.message;
    } finally {
      refresh.disabled = advance.disabled = false;
    }
  }
  refresh.addEventListener("click", () => void load());
  advance.addEventListener("click", () => void load(true));
  panel.append(status, refresh, advance);
  parent.append(panel);
  if (initial) display(initial);
  else void load();
}

function appendVisitPlanOption(parent, emailId, petName) {
  const open = document.createElement("button");
  open.type = "button";
  open.className = "suggestion";
  open.textContent = "与待确认预约合并为就诊计划";
  open.addEventListener("click", async () => {
    const apiKey = apiKeyInput.value.trim();
    open.disabled = true;
    try {
      const response = await fetch("/api/v1/agent/actions/pending", { headers: { "X-API-Key": apiKey } });
      if (!response.ok) throw new Error("无法读取待确认预约。");
      const actions = await response.json();
      if (apiKey !== apiKeyInput.value.trim()) return;
      const calendars = actions.filter(({ draft }) => draft?.kind === CALENDAR_ACTION_KIND &&
        draft.pet_name?.toLowerCase() === petName?.toLowerCase() && !draft.google_approval_started && !draft.visit_plan_id);
      if (!calendars.length) throw new Error("请先预览同一只宠物的预约。");
      const form = document.createElement("form");
      const select = document.createElement("select");
      select.setAttribute("aria-label", "选择预约");
      for (const item of calendars) select.add(new Option(calendarSummary(item.draft), item.conversation_id));
      const rollback = document.createElement("input");
      rollback.type = "checkbox";
      const label = document.createElement("label");
      label.append(rollback, "明确确认邮件未发出时，允许取消 Google 日历预约");
      const submit = document.createElement("button");
      submit.textContent = "创建计划";
      form.append(select, label, submit);
      open.replaceWith(form);
      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (apiKey !== apiKeyInput.value.trim()) return;
        submit.disabled = true;
        try {
          const created = await fetch("/api/v1/agent/actions/visit-plans", {
            method: "POST", headers: { "X-API-Key": apiKey, "Content-Type": "application/json" },
            body: JSON.stringify({ calendar_operation_id: select.value, email_operation_id: emailId,
              compensate_on_email_rejection: rollback.checked }),
          });
          const result = await created.json();
          if (apiKey !== apiKeyInput.value.trim()) return;
          if (!created.ok) throw new Error(result.detail || "无法创建就诊计划。");
          parent.replaceChildren();
          renderVisitPlan(parent, result.operation_id, result);
          if (agentHistory.open) void loadAgentHistory();
        } catch (error) {
          toolStatus.textContent = error.message;
          submit.disabled = false;
        }
      });
    } catch (error) {
      toolStatus.textContent = error.message;
      open.disabled = false;
    }
  });
  parent.append(open);
}

function appendEmailReconciliation(assistantMessage, draft, conversationId) {
  if (draft.delivery_status !== "unknown") return;
  const endpoint = `/api/v1/agent/actions/summary-email/${conversationId}/reconcile`;
  for (const [label, outcome] of [
    ["已核对，邮件发出", "confirmed_sent"], ["已核对，邮件未发出", "confirmed_not_sent"],
  ]) {
    appendExternalResolution(
      assistantMessage, label, endpoint, { outcome }, `确认记录核对结果「${label}」？`,
    );
  }
}

function renderCareActions(assistantMessage, status, conversationId = activeCareConversationId, draft = {}) {
  assistantMessage.actions.replaceChildren();
  if (draft.kind === CALENDAR_ACTION_KIND) {
    assistantMessage.actions.dataset.calendar = "true";
    appendCalendarLink(assistantMessage.actions, draft);
    if (status === "completed" && draft.calendar_provider === "google") {
      appendExternalResolution(
        assistantMessage, "取消 Google 日历预约",
        `/api/v1/agent/actions/calendar/${conversationId}/compensate`,
        { confirmed: true }, "确认从 Google 日历取消这条预约？",
      );
    }
    if (draft.calendar_outcome === "time_conflict") {
      const reschedule = document.createElement("button");
      reschedule.type = "button";
      reschedule.className = "suggestion";
      reschedule.textContent = "重新选时间";
      reschedule.addEventListener("click", async () => {
        reschedule.disabled = true;
        try {
          await showCalendarAppointmentForm(
            `给 ${draft.pet_name} 安排复诊`,
            apiKeyInput.value.trim(),
            assistantMessage,
          );
        } catch (error) {
          toolStatus.textContent = error.message || "无法打开预约表单。";
          reschedule.disabled = false;
        }
      });
      assistantMessage.actions.append(reschedule);
    }
  }
  if (draft.kind === SUMMARY_EMAIL_KIND) {
    assistantMessage.actions.dataset.calendar = "true";
    appendEmailAttachment(assistantMessage.actions, draft);
    if (status === "awaiting_confirmation" && !draft.delivery_status && !draft.visit_plan_id) {
      appendVisitPlanOption(assistantMessage.actions, conversationId, draft.summary_pet_name);
    }
    appendEmailReconciliation(assistantMessage, draft, conversationId);
  }
  const choices = status === "awaiting_confirmation" && !draft.visit_plan_id
    ? (draft.kind === SUMMARY_EMAIL_KIND ? (draft.delivery_status ? [] : ["确认发送", "取消"]) : draft.google_approval_started ? ["重试确认"] : [draft.kind === CALENDAR_ACTION_KIND ? "确认预约" : "确认保存", "取消"])
    : status === "duplicate_warning"
      ? ["仍然保存", "取消"]
      : [];

  if (choices.length) assistantMessage.actions.dataset.persistent = "true";
  for (const label of choices) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = label === "取消" ? "suggestion" : "send-button";
    button.textContent = label;
    button.addEventListener("click", () => {
      assistantMessage.actions.replaceChildren();
      addMessage("user", label);
      void resolveCareAction(conversationId, label, status, assistantMessage, draft);
    });
    assistantMessage.actions.append(button);
  }
}

function appendInlineMarkdown(parent, text) {
  const pattern = /(\*\*[^*]+\*\*|`[^`]+`)/g;
  let cursor = 0;
  for (const match of text.matchAll(pattern)) {
    const start = match.index;
    if (start > cursor) parent.append(document.createTextNode(text.slice(cursor, start)));

    const token = match[0];
    const element = token.startsWith("**") ? document.createElement("strong") : document.createElement("code");
    element.textContent = token.startsWith("**") ? token.slice(2, -2) : token.slice(1, -1);
    parent.append(element);
    cursor = start + token.length;
  }
  if (cursor < text.length) parent.append(document.createTextNode(text.slice(cursor)));
}

function renderAssistantMarkdown(target, markdown) {
  target.replaceChildren();
  const lines = markdown.split(/\r?\n/);
  let index = 0;

  while (index < lines.length) {
    if (!lines[index].trim()) {
      index += 1;
      continue;
    }

    const heading = lines[index].match(/^\s{0,3}(#{1,3})\s+(.+)$/);
    if (heading) {
      const element = document.createElement(`h${heading[1].length + 2}`);
      appendInlineMarkdown(element, heading[2]);
      target.append(element);
      index += 1;
      continue;
    }

    if (/^\s*[-*]\s+/.test(lines[index])) {
      const list = document.createElement("ul");
      while (index < lines.length && /^\s*[-*]\s+/.test(lines[index])) {
        const item = document.createElement("li");
        appendInlineMarkdown(item, lines[index].replace(/^\s*[-*]\s+/, ""));
        list.append(item);
        index += 1;
      }
      target.append(list);
      continue;
    }

    const paragraphLines = [];
    while (
      index < lines.length &&
      lines[index].trim() &&
      !/^\s*[-*]\s+/.test(lines[index]) &&
      !/^\s{0,3}#{1,3}\s+/.test(lines[index])
    ) {
      paragraphLines.push(lines[index].trim());
      index += 1;
    }
    const paragraph = document.createElement("p");
    appendInlineMarkdown(paragraph, paragraphLines.join(" "));
    target.append(paragraph);
  }
}

function parseSseFrame(frame) {
  let event = "message";
  let id = null;
  const data = [];
  for (const line of frame.split("\n")) {
    if (line.startsWith("event:")) event = line.slice(6).trim();
    else if (line.startsWith("id:")) {
      const value = Number(line.slice(3).trim());
      if (Number.isSafeInteger(value) && value > 0) id = value;
    }
    else if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
  }
  if (!data.length) return null;
  try {
    return { event, id, data: JSON.parse(data.join("\n")) };
  } catch {
    throw new Error("服务器返回了无法解析的流式数据。");
  }
}

async function sendCareFlowMessage(message, apiKey, assistantMessage, { continueDraft = true, draftOnly = false } = {}) {
  const previousConversationId = continueDraft ? activeCareConversationId : null;
  const payload = { message };
  if (previousConversationId) {
    payload.conversation_id = previousConversationId;
    payload.draft_only = draftOnly;
  }

  const endpoint = previousConversationId
    ? "/api/v1/chat"
    : "/api/v1/agent/actions";
  const response = await fetch(endpoint, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-API-Key": apiKey,
    },
    body: JSON.stringify(payload),
    signal: activeController.signal,
  });

  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(result.detail || `请求失败（HTTP ${response.status}）`);

  assistantMessage.rawText = result.reply || "护理记录流程没有返回回复。";
  renderAssistantMarkdown(assistantMessage.content, assistantMessage.rawText);
  renderCareActions(assistantMessage, result.status, result.conversation_id);
  if (result.status === "error" && !messageInput.value) {
    // The API returned a recoverable flow error; keep the user's text ready
    // so the same clarification can be retried after the provider recovers.
    messageInput.value = message;
  }
  const flowLabels = {
    collecting: "等待补充信息",
    awaiting_confirmation: "等待你确认保存",
    duplicate_warning: "发现可能重复的记录",
    completed: "护理记录已保存",
    cancelled: "护理记录已取消",
    answered: "查询完成",
    error: "解析服务暂不可用，记录未保存",
  };
  toolStatus.textContent = flowLabels[result.status] || "完成";

  if (["collecting", "awaiting_confirmation", "duplicate_warning"].includes(result.status)) {
    activeCareConversationId = result.conversation_id;
    try {
      sessionStorage.setItem(CARE_CONVERSATION_STORAGE_KEY, activeCareConversationId);
    } catch {
      // The current care flow can continue even if tab storage is unavailable.
    }
  } else if (result.status === "error" && previousConversationId) {
    // Keep the existing draft addressable so the user can retry a failed
    // clarification without starting a new conversation.
    activeCareConversationId = previousConversationId;
    try {
      sessionStorage.setItem(CARE_CONVERSATION_STORAGE_KEY, activeCareConversationId);
    } catch {
      // The current care flow can continue until the page is refreshed.
    }
  } else {
    activeCareConversationId = null;
    try {
      sessionStorage.removeItem(CARE_CONVERSATION_STORAGE_KEY);
    } catch {
      // No action is needed when tab storage is unavailable.
    }
  }
}

async function resolveCareAction(conversationId, label, previousStatus, assistantMessage, draft = {}) {
  const apiKey = apiKeyInput.value.trim();
  if (!apiKey || !conversationId) return;
  const action = label === "取消" ? "reject" : "approve";
  const options = {
    method: "POST",
    headers: { "X-API-Key": apiKey },
  };
  if (action === "approve") {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify({ confirmed: true });
  }

  for (const button of assistantMessage.actions.querySelectorAll("button")) {
    button.disabled = true;
  }
  try {
    const response = await fetch(
      `/api/v1/agent/actions/${encodeURIComponent(conversationId)}/${action}`,
      options,
    );
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(result.detail || `请求失败（HTTP ${response.status}）`);
    assistantMessage.rawText = result.reply || "操作已处理。";
    if (result.draft?.kind === SUMMARY_EMAIL_KIND) {
      assistantMessage.content.textContent = `${assistantMessage.rawText}\n${summaryEmailText(result.draft)}`;
    } else if (result.draft?.kind === CALENDAR_ACTION_KIND) {
      assistantMessage.content.textContent = `${assistantMessage.rawText}\n${calendarSummary(result.draft)}`;
    } else {
      renderAssistantMarkdown(assistantMessage.content, assistantMessage.rawText);
    }
    renderCareActions(assistantMessage, result.status, conversationId, result.draft);
    toolStatus.textContent = result.draft?.kind === SUMMARY_EMAIL_KIND
      ? result.reply
      : result.status === "completed"
      ? (result.draft?.kind === CALENDAR_ACTION_KIND ? "预约已创建" : "护理记录已保存")
      : result.status === "cancelled"
        ? "操作已取消"
        : result.status === "duplicate_warning"
          ? "发现可能重复的记录"
          : "等待你确认保存";
    recoveredCareApprovals.delete(conversationId);
    if (activeCareConversationId === conversationId &&
        !["awaiting_confirmation", "duplicate_warning"].includes(result.status)) {
      activeCareConversationId = null;
      try {
        sessionStorage.removeItem(CARE_CONVERSATION_STORAGE_KEY);
      } catch {
        // The completed action no longer needs a browser-side conversation pointer.
      }
    }
  } catch (error) {
    assistantMessage.wrapper.classList.add("error");
    assistantMessage.rawText = error.message || "审批操作失败。";
    renderAssistantMarkdown(assistantMessage.content, assistantMessage.rawText);
    renderCareActions(assistantMessage, previousStatus, conversationId, draft);
    toolStatus.textContent = "操作失败，可重试";
  }
}

function careApprovalSummary(draft) {
  const eventLabels = {
    feeding: "喂食", medication: "用药", symptom: "症状",
    weight: "体重", appointment: "预约", other: "其他",
  };
  const occurredAt = draft.occurred_at
    ? new Date(draft.occurred_at).toLocaleString()
    : "时间未填写";
  const quantity = draft.quantity ? `；数量：${draft.quantity}` : "";
  return `待确认的护理记录：宠物 ${draft.pet_name}；类型 ${eventLabels[draft.event_type] || draft.event_type}；时间 ${occurredAt}${quantity}；描述：${draft.description}`;
}

async function loadPendingAgentActions() {
  const apiKey = apiKeyInput.value.trim();
  if (!apiKey) return;
  try {
    const response = await fetch("/api/v1/agent/actions/pending", {
      headers: { "X-API-Key": apiKey },
    });
    if (!response.ok) return;
    const actions = await response.json();
    for (const action of actions) {
      if (!action || !action.conversation_id || recoveredCareApprovals.has(action.conversation_id)) continue;
      recoveredCareApprovals.add(action.conversation_id);
      if (activeCareConversationId === action.conversation_id) {
        activeCareConversationId = null;
        try {
          sessionStorage.removeItem(CARE_CONVERSATION_STORAGE_KEY);
        } catch {
          // The recovered approval card now owns the pending action.
        }
      }
      const draft = action.draft || {};
      const summary = draft.kind === SUMMARY_EMAIL_KIND ? summaryEmailText(draft)
        : draft.kind === CALENDAR_ACTION_KIND ? calendarSummary(draft) : careApprovalSummary(draft);
      const assistantMessage = addMessage("assistant", summary);
      if (draft.kind === CALENDAR_ACTION_KIND) assistantMessage.content.textContent = calendarSummary(draft);
      renderCareActions(assistantMessage, action.status, action.conversation_id, draft);
    }
  } catch {
    // Pending approvals can still be recovered by refreshing once the API is available.
  }
}

if (apiKeyInput.value.trim()) void loadPendingAgentActions();

const agentHistory = document.querySelector("#agent-history");
const agentHistoryList = document.querySelector("#agent-history-list");
const agentHistoryStatus = document.querySelector("#agent-history-status");
let historyRequest = 0;

let activeAgentTurn = null;
let agentSelectionVersion = 0;
const followUp = document.querySelector("#agent-follow-up");

function selectAgentTurn(id, question = "") {
  activeAgentTurn = id;
  agentSelectionVersion += 1;
  followUp.hidden = !id;
  document.querySelector("#agent-follow-up-label").textContent = id
    ? `续聊：${question.slice(0, 60)}`
    : "";
}

document.querySelector("#agent-new-chat").addEventListener("click", () => selectAgentTurn(null));
apiKeyInput.addEventListener("input", () => selectAgentTurn(null));

function renderHistoryEntry(entry) {
  const item = document.createElement("details");
  const heading = document.createElement("summary");
  const question = document.createElement("strong");
  question.textContent = entry.original_message;
  const timestamp = document.createElement("time");
  timestamp.dateTime = entry.updated_at;
  timestamp.textContent = new Date(entry.updated_at).toLocaleString();
  heading.append(question, timestamp);
  item.append(heading);

  const reply = document.createElement(entry.answer ? "div" : "p");
  reply.className = "agent-history-reply";
  const actionStatuses = {
    awaiting_confirmation: "待确认",
    duplicate_warning: "发现重复记录，等待决定",
    completed: "已确认并保存",
    cancelled: "已取消，未保存",
    collecting: "待补充信息",
  };
  if (entry.answer) {
    renderAssistantMarkdown(reply, entry.answer.reply);
  } else {
    const stage = entry.draft?.chat_cancelled ? "已停止生成" : actionStatuses[entry.status] || entry.status;
    reply.textContent = entry.draft?.description
      ? `${stage} · ${entry.draft.description}`
      : stage;
  }
  item.append(reply);
  if (entry.draft?.kind === "visit_plan") {
    reply.textContent = "就诊计划";
    item.addEventListener("toggle", () => {
      if (item.open && !item.dataset.planLoaded) {
        item.dataset.planLoaded = "true";
        renderVisitPlan(item, entry.conversation_id);
      }
    });
  }
  if (entry.draft?.kind === SUMMARY_EMAIL_KIND) {
    reply.textContent = `${entry.status === "cancelled" ? "已取消\n" : ""}${summaryEmailText(entry.draft)}`;
    reply.style.whiteSpace = "pre-wrap";
    appendEmailAttachment(item, entry.draft);
    if (entry.draft.delivery_status === "unknown") {
      const actions = document.createElement("div");
      appendEmailReconciliation({ actions, content: reply }, entry.draft, entry.conversation_id);
      item.append(actions);
    }
  }
  if (entry.draft?.kind === CALENDAR_ACTION_KIND) {
    reply.textContent = `${actionStatuses[entry.status] || entry.status}\n${calendarSummary(entry.draft)}`;
    appendCalendarLink(item, entry.draft);
  }

  if (entry.answer) {
    const sources = document.createElement("div");
    sources.className = "message-sources";
    renderMessageSources({ sources }, entry.answer.sources);
    appendToolArtifactDownloads(item, entry.answer.artifact_ids, apiKeyInput.value.trim());
    item.append(sources);
    const resume = document.createElement("button");
    resume.type = "button";
    resume.className = "header-action";
    resume.textContent = "继续追问";
    resume.addEventListener("click", () => {
      selectAgentTurn(entry.conversation_id, entry.original_message);
      agentHistory.close();
      requestAnimationFrame(() => messageInput.focus());
    });
    item.append(resume);
    const remember = document.createElement("button");
    remember.className = "header-action";
    remember.type = "button";
    remember.textContent = "提取或保存为记忆";
    remember.addEventListener("click", () => void saveHistoryMemory(entry));
    item.append(remember);

    for (const [name, result] of entry.answer.tool_results || []) {
      const tool = document.createElement("details");
      const label = document.createElement("summary");
      label.textContent = name;
      const output = document.createElement("pre");
      output.textContent = JSON.stringify(result, null, 2);
      tool.append(label, output);
      item.append(tool);
    }
  }
  return item;
}

function renderAgentHistory(entries) {
  const byId = new Map(entries.map((entry) => [entry.conversation_id, entry]));
  const threads = new Map();
  for (const entry of entries) {
    let rootId = entry.conversation_id;
    const visited = new Set([rootId]);
    while (byId.get(rootId)?.parent_turn_id && !visited.has(byId.get(rootId).parent_turn_id)) {
      rootId = byId.get(rootId).parent_turn_id;
      visited.add(rootId);
    }
    if (!threads.has(rootId)) threads.set(rootId, []);
    threads.get(rootId).push(entry);
  }

  return Array.from(threads.values(), (thread) => {
    if (thread.length === 1) return renderHistoryEntry(thread[0]);
    const group = document.createElement("details");
    const heading = document.createElement("summary");
    const turns = [...thread].reverse();
    heading.textContent = `${turns[0].original_message} · ${turns.length} 轮`;
    const contents = document.createElement("div");
    contents.className = "agent-history-thread";
    contents.append(...turns.map(renderHistoryEntry));
    group.append(heading, contents);
    return group;
  });
}

async function loadAgentHistory() {
  const request = ++historyRequest;
  const apiKey = apiKeyInput.value.trim();
  agentHistoryList.replaceChildren();
  agentHistoryStatus.textContent = apiKey ? "正在读取…" : "请输入家庭 API key。";
  if (!apiKey) return;
  try {
    const response = await fetch("/api/v1/agent/history", {
      headers: { "X-API-Key": apiKey },
      cache: "no-store",
    });
    if (!response.ok) throw new Error(`读取失败（HTTP ${response.status}）`);
    const entries = await response.json();
    if (request !== historyRequest) return;
    agentHistoryList.replaceChildren(...renderAgentHistory(entries));
    agentHistoryStatus.textContent = entries.length ? "" : "还没有会话记录。";
  } catch (error) {
    if (request === historyRequest) agentHistoryStatus.textContent = error.message;
  }
}

const agentHistoryToggle = document.querySelector("#agent-history-toggle");
agentHistoryToggle.addEventListener("click", () => {
  agentHistory.showModal();
  void loadAgentHistory();
});
agentHistory.addEventListener("close", () => {
  historyRequest++;
  agentHistoryToggle.focus();
});
document.querySelector("#agent-history-refresh").addEventListener("click", loadAgentHistory);
apiKeyInput.addEventListener("input", () => {
  historyRequest++;
  agentHistoryList.replaceChildren();
  agentHistoryStatus.textContent = "";
});
apiKeyInput.addEventListener("change", () => {
  if (agentHistory.open) void loadAgentHistory();
});

const historySearchForm = document.querySelector("#history-search-form");
historySearchForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const request = ++historyRequest;
  const key = apiKeyInput.value.trim();
  if (!key) return;
  const fields = new FormData(historySearchForm);
  const params = new URLSearchParams({ q: fields.get("q").trim() });
  for (const [field, time] of [["since", "00:00:00"], ["until", "23:59:59.999"]]) {
    if (fields.get(field)) params.set(field, new Date(`${fields.get(field)}T${time}`).toISOString());
  }
  agentHistoryStatus.textContent = "正在搜索…";
  try {
    const response = await fetch(`/api/v1/agent/history/search?${params}`, {
      headers: { "X-API-Key": key }, cache: "no-store",
    });
    if (!response.ok) throw new Error("无法搜索历史，请检查关键词和日期。");
    const rows = await response.json();
    if (request !== historyRequest || key !== apiKeyInput.value.trim()) return;
    agentHistoryList.replaceChildren(...rows.map(row => renderHistoryEntry({
      ...row, draft: {}, answer: { reply: row.reply, sources: [], artifact_ids: [] },
    })));
    agentHistoryStatus.textContent = rows.length ? "" : "没有找到匹配的会话。";
  } catch (error) {
    if (request === historyRequest) agentHistoryStatus.textContent = error.message;
  }
});

const memoryDialog = document.querySelector("#memory-dialog");
const memoryList = document.querySelector("#memory-list");
const memorySuggestions = document.querySelector("#memory-suggestions");
const memoryStatus = document.querySelector("#memory-status");
const memorySearchForm = document.querySelector("#memory-search-form");
const memoryEditForm = document.querySelector("#memory-edit-form");
const memorySettingsForm = document.querySelector("#memory-settings-form");
const memorySettingFields = ["recall_enabled", "suggestions_enabled"];
let editedMemory = null;
let memoryRequest = 0;

async function memoryFetch(path, key, options = {}) {
  const response = await fetch(`/api/v1/memories${path}`, {
    ...options,
    headers: { "X-API-Key": key, "Content-Type": "application/json" },
    cache: "no-store",
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(typeof error.detail === "string" ? error.detail : `记忆操作失败（HTTP ${response.status}）`);
  }
  return response.status === 204 ? null : response.json();
}

function renderMemorySuggestions(rows, key) {
  memorySuggestions.replaceChildren();
  for (const row of rows) {
    const item = document.createElement("article");
    const title = document.createElement("strong");
    title.textContent = "待确认的记忆";
    const content = document.createElement("p");
    content.textContent = row.evidence || row.content;
    item.append(title, content);
    for (const approve of [true, false]) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = approve ? "确认保存" : "忽略";
      button.addEventListener("click", async () => {
        if (key !== apiKeyInput.value.trim()) return;
        button.disabled = true;
        try {
          await memoryFetch(`/suggestions/${row.turn_id}`, key, {
            method: "POST", body: JSON.stringify({ approve }),
          });
          if (key === apiKeyInput.value.trim()) await loadMemories();
        } catch (error) {
          memoryStatus.textContent = error.message;
        } finally {
          button.disabled = false;
        }
      });
      item.append(button);
    }
    memorySuggestions.append(item);
  }
}

async function loadMemories() {
  const request = ++memoryRequest;
  const key = apiKeyInput.value.trim();
  memoryList.replaceChildren();
  memorySuggestions.replaceChildren();
  memoryStatus.textContent = key ? "正在读取…": "请输入家庭 API key。";
  if (!key) return;
  try {
    const params = new URLSearchParams({ q: memorySearchForm.elements.q.value.trim(), limit: "20" });
    const includeInactive = memorySearchForm.elements.include_inactive.checked;
    const [memoryRows, suggestions, settings] = await Promise.all([
      memoryFetch(includeInactive ? "/manage" : `?${params}`, key),
      memoryFetch("/suggestions", key),
      memoryFetch("/settings", key),
    ]);
    const query = params.get("q").toLocaleLowerCase();
    const rows = includeInactive && query
      ? memoryRows.filter(row => `${row.memory_key} ${row.content}`.toLocaleLowerCase().includes(query))
      : memoryRows;
    if (request !== memoryRequest || key !== apiKeyInput.value.trim()) return;
    for (const field of memorySettingFields) {
      memorySettingsForm.elements[field].checked = settings[field];
    }
    renderMemorySuggestions(suggestions, key);
    for (const row of rows) {
      const item = document.createElement("article");
      const heading = document.createElement("strong");
      heading.textContent = `${row.namespace} · ${row.memory_key}`;
      const content = document.createElement("p");
      content.textContent = row.content;
      const edit = document.createElement("button");
      edit.type = "button";
      edit.textContent = "编辑";
      edit.addEventListener("click", () => {
        editedMemory = row;
        memoryEditForm.elements.namespace.value = row.namespace;
        memoryEditForm.elements.key.value = row.memory_key;
        memoryEditForm.elements.content.value = row.content;
        memoryEditForm.elements.retention_days.value = "";
        memoryEditForm.elements.content.focus();
      });
      const remove = document.createElement("button");
      remove.type = "button";
      remove.textContent = "删除";
      remove.addEventListener("click", async () => {
        if (key !== apiKeyInput.value.trim() || !window.confirm("确认删除这条记忆？")) return;
        try {
          await memoryFetch(`/by-id/${row.id}?expected_version=${row.version}`, key, { method: "DELETE" });
          if (editedMemory?.id === row.id) {
            editedMemory = null;
            memoryEditForm.reset();
          }
          if (key === apiKeyInput.value.trim()) await loadMemories();
        } catch (error) {
          memoryStatus.textContent = error.message;
        }
      });
      const retention = document.createElement("small");
      const expiry = row.expires_at ? `到期：${new Date(row.expires_at).toLocaleDateString()}` : "长期保留";
      retention.textContent = `版本 ${row.version} · ${row.state === "inactive" ? "已失效 · " : ""}${expiry}`;
      const versions = document.createElement("button");
      versions.type = "button";
      versions.textContent = "历史版本";
      versions.disabled = row.version === 1;
      const prior = document.createElement("div");
      versions.addEventListener("click", async () => {
        try {
          const revisions = await memoryFetch(`/by-id/${row.id}/versions`, key);
          if (key !== apiKeyInput.value.trim()) return;
          prior.replaceChildren(...revisions.map(revision => {
            const line = document.createElement("p");
            line.textContent = `版本 ${revision.version}：${revision.content} `;
            const restore = document.createElement("button");
            restore.type = "button";
            restore.textContent = "恢复此版本";
            restore.addEventListener("click", async () => {
              if (key !== apiKeyInput.value.trim() || !window.confirm("确认恢复这条旧记忆？")) return;
              restore.disabled = true;
              try {
                await memoryFetch(`/by-id/${row.id}/restore`, key, {
                  method: "POST",
                  body: JSON.stringify({ revision: revision.version, expected_version: row.version }),
                });
                if (key === apiKeyInput.value.trim()) await loadMemories();
              } catch (error) {
                memoryStatus.textContent = error.message;
                restore.disabled = false;
              }
            });
            line.append(restore);
            return line;
          }));
        } catch (error) {
          memoryStatus.textContent = error.message;
        }
      });
      item.append(heading, content, retention, edit, versions, remove, prior);
      memoryList.append(item);
    }
    memoryStatus.textContent = rows.length ? "" : "没有找到有效记忆。";
  } catch (error) {
    if (request === memoryRequest) memoryStatus.textContent = error.message;
  }
}

document.querySelector("#memory-toggle").addEventListener("click", () => {
  memoryDialog.showModal();
  void loadMemories();
});
memorySearchForm.addEventListener("submit", event => {
  event.preventDefault();
  void loadMemories();
});
memorySettingsForm.addEventListener("submit", async event => {
  event.preventDefault();
  const key = apiKeyInput.value.trim();
  if (!key) return;
  const values = Object.fromEntries(memorySettingFields.map(field => [field, memorySettingsForm.elements[field].checked]));
  try {
    await memoryFetch("/settings", key, { method: "PUT", body: JSON.stringify(values) });
    if (key === apiKeyInput.value.trim()) {
      await loadMemories();
      memoryStatus.textContent = "记忆设置已保存。";
    }
  } catch (error) {
    if (key === apiKeyInput.value.trim()) memoryStatus.textContent = error.message;
  }
});
memoryEditForm.addEventListener("submit", async event => {
  event.preventDefault();
  const key = apiKeyInput.value.trim();
  if (!key) return;
  const values = Object.fromEntries(new FormData(memoryEditForm));
  const { retention_days, ...fields } = values;
  const same = editedMemory?.namespace === fields.namespace && editedMemory?.memory_key === fields.key;
  const source = same ? editedMemory : null;
  try {
    await memoryFetch("", key, {
      method: "POST",
      body: JSON.stringify({
        ...fields, tags: source?.tags || [],
        ...(source ? { expected_version: source.version, expected_id: source.id } : {}),
        ...(retention_days ? { retention_days: Number(retention_days) } : { expires_at: source?.expires_at && new Date(source.expires_at) > new Date() ? source.expires_at : null }),
      }),
    });
    if (key !== apiKeyInput.value.trim()) return;
    editedMemory = null;
    memoryEditForm.reset();
    await loadMemories();
  } catch (error) {
    memoryStatus.textContent = error.message;
  }
});
apiKeyInput.addEventListener("input", () => {
  memoryRequest++;
  editedMemory = null;
  memoryEditForm.reset();
  memoryList.replaceChildren();
  memorySuggestions.replaceChildren();
  if (memoryDialog.open) memoryDialog.close();
});

async function saveHistoryMemory(entry) {
  const key = apiKeyInput.value.trim();
  if (!key) return;
  try {
    const { candidate } = await memoryFetch("/candidate", key, {
      method: "POST", body: JSON.stringify({ message: entry.original_message }),
    });
    if (key !== apiKeyInput.value.trim()) return;
    if (!candidate) {
      if (!window.confirm("把这轮的原始发言保存为跨会话记忆？")) return;
      await memoryFetch(`/episodes/${entry.conversation_id}`, key, { method: "POST" });
      agentHistoryStatus.textContent = "已保存为情景记忆。";
      return;
    }
    agentHistory.close();
    editedMemory = null;
    memoryEditForm.reset();
    for (const field of ["namespace", "key", "content"]) {
      memoryEditForm.elements[field].value = candidate[field];
    }
    memoryDialog.showModal();
    void loadMemories();
  } catch (error) {
    agentHistoryStatus.textContent = error.message;
  }
}

async function openVisitSummaryFromChat(message, apiKey, assistantMessage) {
  const petInput = document.querySelector("#summary-pet");
  petInput.value = "";
  const end = new Date();
  const start = new Date(end);
  start.setDate(start.getDate() - 14);
  summaryStartInput.value = localDateTimeValue(start);
  summaryEndInput.value = localDateTimeValue(end);
  visitSummaryResult.replaceChildren();
  openVisitSummary();
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  visitSummaryFeedback.classList.remove("error");
  visitSummaryFeedback.textContent = `请选择宠物并核对日期范围（${zone}），生成摘要后可下载 PDF。`;
  assistantMessage.content.textContent = "已打开就诊摘要。选择宠物并核对范围后，可以导出 PDF。";
  try {
    const pets = await petApi();
    if (apiKey !== apiKeyInput.value.trim() || visitSummaryPanel.hidden || petInput.value) return;
    const mentioned = pets.filter((pet) => message.toLowerCase().includes(pet.name.toLowerCase()));
    if (mentioned.length === 1 || pets.length === 1) petInput.value = (mentioned[0] || pets[0]).name;
  } catch {
    // The editable pet field remains available when suggestions fail.
  }
  if (!visitSummaryPanel.hidden && apiKey === apiKeyInput.value.trim()) petInput.focus();
}

async function showVetClinicSearch(message, apiKey, assistantMessage, parentTurn, searchCategory) {
  assistantMessage.actions.dataset.persistent = "true";
  assistantMessage.content.textContent = "正在读取本轮会话的宠物和地区…";
  let selectionVersion = agentSelectionVersion;
  const response = await fetch("/api/v1/agent/vet-clinics/context", {
    method: "POST",
    headers: { "X-API-Key": apiKey, "Content-Type": "application/json" },
    body: JSON.stringify({ message, parent_turn_id: parentTurn }),
    signal: activeController.signal,
  });
  const context = await response.json();
  if (!response.ok) throw new Error(typeof context.detail === "string" ? context.detail : "无法读取地图查询上下文。");
  if (apiKeyInput.value.trim() !== apiKey || agentSelectionVersion !== selectionVersion) {
    assistantMessage.wrapper.remove();
    return;
  }
  const intent = resolveVetSearchContext(message, context);
  assistantMessage.content.textContent = intent.ambiguous
    ? "会话里提到了多只宠物，请选择这次要查哪一只，并核对查询地区。"
    : intent.region ? "已填入查询地区，请核对后查询。" : "请填写中国大陆的城市或区县。可以填写地标来查询附近地点。";
  const form = document.createElement("form");
  form.className = "calendar-appointment-form";
  function field(label, element) {
    const wrapper = document.createElement("label");
    wrapper.append(document.createTextNode(label), element);
    form.append(wrapper);
    return element;
  }
  const region = field("城市或区县", Object.assign(document.createElement("input"), {
    required: true, minLength: 2, maxLength: 60, placeholder: "例如：武汉市武昌区",
  }));
  region.value = intent.region;
  const category = field("查找类型", document.createElement("select"));
  category.add(new Option("宠物医院 / 诊所", "clinic"));
  category.add(new Option("宠物店", "pet_shop"));
  category.value = searchCategory;
  const pet = field("适合的宠物", document.createElement("select"));
  pet.add(new Option(intent.ambiguous ? "请选择宠物" : "不限", ""));
  pet.add(new Option("猫咪", "cat"));
  pet.add(new Option("狗狗", "dog"));
  for (const animal of context.pets) {
    const label = { cat: "猫", dog: "狗" }[animal.species];
    pet.add(new Option(label ? `${animal.name}（${label}）` : animal.name, `pet:${animal.id}`));
  }
  pet.value = intent.pet;
  pet.required = intent.ambiguous;
  const shopNeed = field("到店需求", document.createElement("select"));
  for (const [id, label] of [["", "不限"], ["food", "宠物食品"], ["supplies", "宠物用品"], ["grooming", "洗护美容"]]) {
    shopNeed.add(new Option(label, id));
  }
  shopNeed.value = intent.shopNeed;
  const updateShopNeed = () => {
    shopNeed.parentElement.hidden = category.value !== "pet_shop";
  };
  category.addEventListener("change", updateShopNeed);
  updateShopNeed();
  const landmark = field("地标（选填）", Object.assign(document.createElement("input"), {
    minLength: 2, maxLength: 100, placeholder: "例如：街道口地铁站",
  }));
  landmark.value = intent.landmark;
  const { weekdays, todayLabel } = intent;
  const day = field("营业日", document.createElement("select"));
  for (const [id, label] of [["any", "不限"], ["today", `今天（${todayLabel}）`], ["open_now", "现在营业"], ...weekdays, ["weekend", "周末任一天"]]) {
    day.add(new Option(label, id));
  }
  day.value = intent.day;
  const phone = field("只显示有联系电话的地点", Object.assign(document.createElement("input"), {
    type: "checkbox", checked: /有电话|有联系电话|带电话/.test(message),
  }));
  const search = document.createElement("button");
  search.className = "send-button";
  search.textContent = "查询高德地图";
  const result = document.createElement("div");
  result.className = "vet-search-results";
  result.setAttribute("aria-live", "polite");
  form.append(search, result);
  assistantMessage.actions.replaceChildren(form);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    search.disabled = true;
    result.textContent = "正在查询高德地图…";
    try {
      if (apiKeyInput.value.trim() !== apiKey) throw new Error("家庭已切换，请重新发起查询。");
      const petId = pet.value.startsWith("pet:") ? pet.value.slice(4) : null;
      const species = petId ? null : pet.value || null;
      const searchCategory = category.value;
      const response = await fetch("/api/v1/agent/vet-clinics/search", {
        method: "POST",
        headers: { "X-API-Key": apiKey, "Content-Type": "application/json" },
        body: JSON.stringify({
          region: region.value.trim(), landmark: landmark.value.trim() || null,
          day: day.value, require_phone: phone.checked, category: searchCategory,
          message, parent_turn_id: parentTurn, pet_id: petId, species,
          shop_need: searchCategory === "pet_shop" ? shopNeed.value || null : null,
        }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "请检查查询条件。");
      if (apiKeyInput.value.trim() !== apiKey) {
        result.replaceChildren();
        return;
      }
      parentTurn = data.conversation_id;
      if (agentSelectionVersion === selectionVersion) {
        selectAgentTurn(parentTurn, message);
        selectionVersion = agentSelectionVersion;
      }
      if (agentHistory.open) void loadAgentHistory();
      result.replaceChildren();
      const note = document.createElement("p");
      const checked = new Intl.DateTimeFormat("zh-CN", {
        timeZone: "Asia/Shanghai", month: "long", day: "numeric", year: "numeric", weekday: "short", hour: "2-digit", minute: "2-digit",
      }).format(new Date(data.checked_at));
      note.textContent = data.is_live === false
        ? `高德地图暂不可用。以下为 ${checked}（北京时间）的历史地点，出发前请核实地址和营业时间。`
        : `来源：高德地图 · ${checked}（北京时间）。出发前建议电话核实。`;
      result.append(note);
      if (!data.results.length) result.append(data.day === "open_now"
        ? "本次结果里没有能从地图时段确认现在营业的地点。可切换为「今天」查看待确认的地点。"
        : "未找到符合条件的地点。");
      for (const clinic of data.results) {
        const card = document.createElement("article");
        const name = document.createElement("strong");
        name.textContent = clinic.name;
        const details = document.createElement("p");
        details.textContent = [
          clinic.address || "地址待确认",
          clinic.phone ? `电话：${clinic.phone}` : "地图未提供电话",
          clinic.distance_m ? `距地标约 ${clinic.distance_m} 米` : "",
          data.species ? (clinic.service_evidence ? `地图资料提到：${clinic.service_evidence}`
            : `${data.species === "cat" ? "猫咪" : "狗狗"}${searchCategory === "clinic" ? "接诊情况" : "相关服务"}待确认`) : "",
          data.day === "open_now" ? "地图营业时段覆盖查询时刻" : "",
          ["today", "open_now"].includes(data.day)
            ? `今日营业时间：${clinic.today_hours || clinic.weekly_hours?.[data.today_weekday] || "待确认"}`
            : data.day !== "any" ? (
              clinic.requested_day_status === "yes" ? "地图显示所选星期营业"
                : clinic.requested_day_status === "no" ? "地图显示所选星期不营业"
                  : "所选星期营业时间待确认"
            ) : "",
        ].filter(Boolean).join("\n");
        const link = document.createElement("a");
        link.href = clinic.url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = "在高德地图中查看";
        const schedule = document.createElement("dl");
        schedule.className = "vet-weekly-hours";
        for (const [id, label] of weekdays) {
          const term = document.createElement("dt");
          const value = document.createElement("dd");
          term.textContent = id === data.today_weekday ? `${label}（今天）` : label;
          value.textContent = clinic.weekly_hours?.[id] || "待确认";
          schedule.append(term, value);
        }
        card.append(name, details, schedule);
        if (clinic.hours) {
          const rawHours = document.createElement("details");
          const title = document.createElement("summary");
          const raw = document.createElement("p");
          title.textContent = "查看高德原始营业时间";
          raw.textContent = clinic.hours;
          rawHours.append(title, raw);
          card.append(rawHours);
        }
        card.append(link);
        result.append(card);
      }
    } catch (error) {
      result.textContent = error.message || "暂时无法查询诊所。";
    } finally {
      search.disabled = false;
    }
  });
  (intent.ambiguous ? pet : intent.region ? search : region).focus();
}

async function openAgentWorkflow(workflow, message, apiKey, assistantMessage, parentTurn) {
  switch (workflow) {
    case "find_vet_clinic":
    case "find_pet_shop":
      await showVetClinicSearch(message, apiKey, assistantMessage, parentTurn,
        workflow === "find_pet_shop" ? "pet_shop" : "clinic");
      toolStatus.textContent = "请核对地图查询条件";
      break;
    case "send_summary_email":
      showSummaryEmailForm(assistantMessage);
      toolStatus.textContent = "邮件发送需要确认";
      break;
    case "visit_summary_pdf":
      await openVisitSummaryFromChat(message, apiKey, assistantMessage);
      toolStatus.textContent = "可在就诊摘要中导出 PDF";
      break;
    case "calendar_appointment":
      await showCalendarAppointmentForm(message, apiKey, assistantMessage);
      toolStatus.textContent = "请核对预约信息";
      break;
    case "start_care_record":
    case "continue_care_draft":
      await sendCareFlowMessage(message, apiKey, assistantMessage, {
        continueDraft: workflow === "continue_care_draft",
        draftOnly: true,
      });
      break;
    default:
      throw new Error("Agent 请求了未知操作。");
  }
}

async function resumeAgentHandoff(requestId, action, apiKey) {
  const response = await fetch(`/api/v1/agent/chat/${encodeURIComponent(requestId)}/handoff/resume`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-API-Key": apiKey,
    },
    body: JSON.stringify({ action }),
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    throw new Error(payload.detail || "无法恢复 Agent 工作流。");
  }
}

async function sendMessage(rawMessage) {
  const message = rawMessage.trim();
  const apiKey = apiKeyInput.value.trim();
  if (!message || !apiKey || activeController) return;

  messages.querySelectorAll(".message-actions:not([data-calendar]):not([data-persistent])").forEach((actions) => actions.replaceChildren());
  const parentTurn = activeAgentTurn;
  const selectionVersion = agentSelectionVersion;
  addMessage("user", message);
  const assistantMessage = addMessage("assistant");
  const explicitCareCommand = activeCareConversationId && isCareApprovalCommand(message);
  toolStatus.textContent = explicitCareCommand ? "正在处理护理记录…" : "Agent 正在判断下一步…";
  sendButton.disabled = true;
  stopButton.hidden = false;
  activeController = new AbortController();

  try {
    if (explicitCareCommand) {
      await sendCareFlowMessage(message, apiKey, assistantMessage);
      return;
    }

    const response = await fetch("/api/v1/agent/chat/stream", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-API-Key": apiKey,
      },
      body: JSON.stringify({
        message, parent_turn_id: parentTurn, ui_workflows: true,
        pending_care_draft: Boolean(activeCareConversationId),
        client_timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
      }),
      signal: activeController.signal,
    });

    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      throw new Error(payload.detail || `请求失败（HTTP ${response.status}）`);
    }
    if (!response.body) throw new Error("浏览器没有收到流式响应。");

    toolStatus.textContent = "正在查询并生成…";
    let completed = false;
    let lastEventId = 0;
    let workflow = null;
    let handoffRequestId = null;
    function handleFrame(frame) {
      const parsed = parseSseFrame(frame);
      if (!parsed) return;
      if (parsed.id !== null) {
        if (parsed.id <= lastEventId) return;
        lastEventId = parsed.id;
      }
      if (parsed.event === "token") {
        assistantMessage.rawText += parsed.data.text || "";
        renderAssistantMarkdown(assistantMessage.content, assistantMessage.rawText);
        assistantMessage.wrapper.scrollIntoView({ behavior: "smooth", block: "end" });
      } else if (parsed.event === "done") {
        completed = true;
        const selected = parsed.data.selected_tools || [];
        appendToolArtifactDownloads(assistantMessage.actions, parsed.data.artifact_ids, apiKey);
        const memoryLabels = {
          "response-language": "回复语言", "response-length": "回复详细程度",
          timezone: "时区", relevant_memory: "相关记忆",
        };
        const memorySources = parsed.data.memory_sources || [];
        if (memorySources.length) {
          const note = document.createElement("small");
          const labels = memorySources.map(({ kind, version }) =>
            `${memoryLabels[kind] || "相关记忆"}（版本 ${version}）`);
          note.textContent = `模型上下文参考了${labels.join("、")}`;
          assistantMessage.actions.append(note);
        }
        toolStatus.textContent = selected.length ? `已调用：${selected.join(" → ")}` : "完成";
      } else if (parsed.event === "tool") {
        toolStatus.textContent = `已调用 ${parsed.data.name}，正在判断下一步…`;
      } else if (parsed.event === "workflow") {
        workflow = parsed.data.workflow;
        handoffRequestId = parsed.data.request_id || null;
      } else if (parsed.event === "sources") {
        renderMessageSources(assistantMessage, parsed.data.sources);
      } else if (parsed.event === "error") {
        throw new Error(parsed.data.detail || "流式请求失败。");
      }
    }

    async function readEvents(body) {
      const reader = body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      try {
        while (true) {
          const { value, done } = await reader.read();
          buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
          const frames = buffer.split(/\r?\n\r?\n/);
          buffer = frames.pop() || "";
          for (const frame of frames) handleFrame(frame);
          if (done) break;
        }
        if (buffer.trim()) handleFrame(buffer);
      } finally {
        reader.releaseLock();
      }
    }
    const replayRunId = response.headers.get("X-Request-ID");
    const replayable = response.headers.has("X-PetCare-Replay") && replayRunId;
    try {
      await readEvents(response.body);
    } catch (error) {
      if (!replayable || !(error instanceof TypeError) || activeController.signal.aborted) throw error;
    }
    if (!completed && replayable && !activeController.signal.aborted) {
      for (let attempt = 0; attempt < 3 && !activeController.signal.aborted; attempt += 1) {
        const replay = await fetch(`/api/v1/agent/chat/stream/${encodeURIComponent(replayRunId)}`, {
          headers: { "X-API-Key": apiKey, "Last-Event-ID": String(lastEventId) },
          signal: activeController.signal,
        });
        if (replay.ok && replay.body) {
          await readEvents(replay.body);
          break;
        }
        if (replay.status !== 409 || !replay.headers.has("Retry-After")) break;
        await new Promise((resolve) => setTimeout(resolve, 1000));
      }
    }

    if (completed && workflow) {
      if (apiKeyInput.value.trim() === apiKey && agentSelectionVersion === selectionVersion) {
        await openAgentWorkflow(workflow, message, apiKey, assistantMessage, parentTurn);
        if (handoffRequestId) {
          try {
            await resumeAgentHandoff(handoffRequestId, "opened", apiKey);
          } catch (error) {
            console.warn("Workflow handoff resume failed", error);
          }
        }
      } else if (handoffRequestId) {
        try {
          await resumeAgentHandoff(handoffRequestId, "cancelled", apiKey);
        } catch (error) {
          console.warn("Workflow handoff cancellation failed", error);
        }
      }
      return;
    }
    if (!completed) {
      toolStatus.textContent = "连接结束";
    } else if (apiKeyInput.value.trim() === apiKey && agentSelectionVersion === selectionVersion) {
      if (!response.headers.has("X-PetCare-Transient")) {
        selectAgentTurn(response.headers.get("X-Request-ID"), message);
      }
    }
  } catch (error) {
    if (error.name === "AbortError") {
      assistantMessage.content.textContent = "已停止生成。";
      toolStatus.textContent = "已停止生成";
    } else {
      assistantMessage.wrapper.classList.add("error");
      assistantMessage.content.textContent = error.message || "请求失败，请检查服务是否启动。";
      // Keep the submitted text available after network/server errors so a
      // failed confirmation or clarification can be retried without retyping.
      if (!messageInput.value) messageInput.value = message;
      toolStatus.textContent = "请求失败，内容已保留，可重试";
    }
  } finally {
    activeController = null;
    sendButton.disabled = false;
    stopButton.hidden = true;
    messageInput.focus();
  }
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  const message = messageInput.value;
  messageInput.value = "";
  messageInput.style.height = "auto";
  void sendMessage(message);
});

messageInput.addEventListener("input", () => {
  messageInput.style.height = "auto";
  messageInput.style.height = `${Math.min(messageInput.scrollHeight, 150)}px`;
});

messageInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    form.requestSubmit();
  }
});

stopButton.addEventListener("click", () => activeController?.abort());

function formatReminderTime(value, timeZone = undefined) {
  return new Intl.DateTimeFormat("zh-CN", {
    dateStyle: "medium",
    timeStyle: "short",
    ...(timeZone ? { timeZone } : {}),
  }).format(new Date(value));
}

function isReminderDue(reminder) {
  const dueAt = Date.parse(reminder.due_at);
  return reminder.status === "scheduled" && Number.isFinite(dueAt) && dueAt <= Date.now();
}

function renderReminderHistory(reminder) {
  const panel = document.createElement("div");
  panel.className = "reminder-history-panel";
  const heading = document.createElement("strong");
  heading.textContent = "发送历史";
  panel.append(heading);
  const state = reminderHistoryCache.get(reminder.id);
  if (!state || state.loading) {
    const loading = document.createElement("p");
    loading.textContent = "正在加载发送记录…";
    panel.append(loading);
    return panel;
  }
  if (state.error) {
    const error = document.createElement("p");
    error.className = "reminder-history-error";
    error.textContent = state.error;
    panel.append(error);
    return panel;
  }
  if (!state.items.length) {
    const empty = document.createElement("p");
    empty.textContent = "还没有发送记录。";
    panel.append(empty);
    return panel;
  }
  const list = document.createElement("ul");
  list.className = "reminder-history-list";
  for (const entry of state.items) {
    const row = document.createElement("li");
    const result = document.createElement("strong");
    result.textContent = `${entry.outcome === "success" ? "成功" : "失败"} · ${entry.channel === "browser" ? "本地浏览器" : "后台推送"}`;
    const occurrence = document.createElement("span");
    occurrence.textContent = `提醒时间：${formatReminderTime(entry.occurrence_due_at, reminder.timezone)}`;
    const attempted = document.createElement("span");
    attempted.textContent = `尝试时间：${formatReminderTime(entry.attempted_at)}`;
    const attempt = document.createElement("span");
    attempt.textContent = entry.attempt > 0 ? `第 ${entry.attempt} 次后台推送尝试` : "本地浏览器通知";
    const detail = document.createElement("span");
    detail.textContent = entry.detail;
    row.append(result, occurrence, attempted, attempt, detail);
    list.append(row);
  }
  panel.append(list);
  return panel;
}

function renderReminders(reminders) {
  currentReminders = reminders;
  reminderList.replaceChildren();
  const cancelledCount = reminders.filter((reminder) => reminder.status === "cancelled").length;
  const completedCount = reminders.filter((reminder) => reminder.status === "completed").length;
  const scheduled = reminders.filter((reminder) => reminder.status === "scheduled");
  const dueCount = scheduled.filter(isReminderDue).length;
  reminderSummary.textContent = `有效 ${scheduled.length} 条 · 已到期 ${dueCount} 条 · 已完成 ${completedCount} 条 · 已取消 ${cancelledCount} 条`;
  const query = reminderSearchInput.value.trim().toLocaleLowerCase();
  const status = reminderStatusFilter.value;
  const visibleReminders = reminders.filter((reminder) => {
    if (reminder.status !== "scheduled") {
      return reminderShowCancelled.checked
        && (!query || `${reminder.pet_name} ${reminder.title}`.toLocaleLowerCase().includes(query));
    }
    if (status === "upcoming" && isReminderDue(reminder)) return false;
    if (status === "due" && !isReminderDue(reminder)) return false;
    return !query || `${reminder.pet_name} ${reminder.title}`.toLocaleLowerCase().includes(query);
  }).sort((first, second) => {
    const order = Date.parse(first.due_at) - Date.parse(second.due_at);
    return reminderSort.value === "desc" ? -order : order;
  });
  if (!visibleReminders.length) {
    const empty = document.createElement("p");
    empty.className = "reminder-empty";
    empty.textContent = query
      ? "没有符合关键词的提醒。"
      : status !== "all" ? "当前状态下没有提醒。"
        : reminderShowCancelled.checked ? "暂时没有提醒记录。" : "暂时没有待处理的提醒。";
    reminderList.append(empty);
    return;
  }

  for (const reminder of visibleReminders) {
    const card = document.createElement("article");
    card.className = "reminder-card";
    const details = document.createElement("div");
    details.className = "reminder-details";
    const title = document.createElement("strong");
    title.textContent = reminder.title;
    const meta = document.createElement("span");
    const recurrenceLabels = { daily: "每天", weekly: "每周" };
    const recurrenceLabel = recurrenceLabels[reminder.recurrence];
    const recurrenceText = recurrenceLabel
      ? ` · ${recurrenceLabel}（${reminder.timezone}）`
      : "";
    const lastDeliveredText = reminder.last_delivered_at
      ? ` · 上次提醒：${formatReminderTime(reminder.last_delivered_at, recurrenceLabel ? reminder.timezone : undefined)}`
      : "";
    meta.textContent = `${reminder.pet_name} · ${formatReminderTime(reminder.due_at, recurrenceLabel ? reminder.timezone : undefined)}${recurrenceText}${lastDeliveredText}`;
    details.append(title, meta);
    if (isReminderDue(reminder) && reminder.delivery_error) {
      const deliveryError = document.createElement("small");
      deliveryError.className = "reminder-delivery-error";
      deliveryError.textContent = `推送说明：${reminder.delivery_error}`;
      details.append(deliveryError);
    }

    const actions = document.createElement("div");
    actions.className = "reminder-actions";
    const state = document.createElement("span");
    const isDue = isReminderDue(reminder);
    const deliveryLabels = {
      sending: "发送中",
      delivered: "已提交推送",
      failed: `发送失败（尝试 ${reminder.delivery_attempts || 0} 次）`,
      pending: reminder.delivery_attempts > 0
        ? `等待自动重试（已尝试 ${reminder.delivery_attempts} 次）`
        : "等待推送",
    };
    const deliveryLabel = isDue ? deliveryLabels[reminder.delivery_status] : "";
    const ended = reminder.status !== "scheduled";
    state.className = `reminder-state ${ended ? "cancelled" : isDue ? "due" : "upcoming"}`;
    state.textContent = ended ? (reminder.status === "completed" ? "已完成" : "已取消")
      : deliveryLabel || (isDue ? "已到期" : "未到期");
    actions.append(state);
    if (reminder.status === "scheduled") {
      const complete = document.createElement("button");
      complete.type = "button";
      complete.className = "suggestion";
      complete.dataset.completeReminder = reminder.id;
      complete.textContent = recurrenceLabel ? "完成并停止循环" : "标记完成";
      actions.append(complete);
      if (isDue && ["pending", "failed"].includes(reminder.delivery_status)) {
        const snoozeHour = document.createElement("button");
        snoozeHour.type = "button";
        snoozeHour.className = "suggestion";
        snoozeHour.dataset.snoozeReminder = reminder.id;
        snoozeHour.dataset.snoozeMinutes = "60";
        snoozeHour.textContent = "延后1小时";
        actions.append(snoozeHour);
        const snoozeTomorrow = document.createElement("button");
        snoozeTomorrow.type = "button";
        snoozeTomorrow.className = "suggestion";
        snoozeTomorrow.dataset.snoozeReminder = reminder.id;
        snoozeTomorrow.dataset.snoozeDays = "1";
        snoozeTomorrow.textContent = "明天此时提醒";
        actions.append(snoozeTomorrow);
      }
      if (isDue && reminder.delivery_status === "failed") {
        const retry = document.createElement("button");
        retry.type = "button";
        retry.className = "suggestion";
        retry.dataset.retryReminder = reminder.id;
        retry.textContent = "立即重试推送";
        actions.append(retry);
      }
      if (["pending", "failed"].includes(reminder.delivery_status)) {
        const rename = document.createElement("button");
        rename.type = "button";
        rename.className = "suggestion";
        rename.dataset.renameReminder = reminder.id;
        rename.textContent = "修改标题";
        actions.append(rename);
        const reschedule = document.createElement("button");
        reschedule.type = "button";
        reschedule.className = "suggestion";
        reschedule.dataset.rescheduleReminder = reminder.id;
        reschedule.textContent = "修改时间";
        actions.append(reschedule);
      }
      const cancel = document.createElement("button");
      cancel.type = "button";
      cancel.className = "suggestion";
      cancel.dataset.cancelReminder = reminder.id;
      cancel.textContent = recurrenceLabel ? "取消循环" : "取消提醒";
      actions.append(cancel);
    }
    const historyButton = document.createElement("button");
    historyButton.type = "button";
    historyButton.className = "suggestion";
    historyButton.dataset.deliveryHistoryReminder = reminder.id;
    historyButton.textContent = expandedReminderHistory.has(reminder.id) ? "收起历史" : "发送历史";
    actions.append(historyButton);
    card.append(details, actions);
    if (expandedReminderHistory.has(reminder.id)) {
      card.append(renderReminderHistory(reminder));
    }
    reminderList.append(card);
  }
}

function escapeICalendarText(value) {
  return String(value).replace(/\\/g, "\\\\").replace(/\r?\n/g, "\\n").replace(/,/g, "\\,").replace(/;/g, "\\;");
}

function foldICalendarLine(line) {
  const chunks = [];
  let chunk = "";
  let bytes = 0;
  const encoder = new TextEncoder();
  for (const character of line) {
    const size = encoder.encode(character).length;
    if (bytes + size > 73 && chunk) {
      chunks.push(chunk);
      chunk = ` ${character}`;
      bytes = size + 1;
    } else {
      chunk += character;
      bytes += size;
    }
  }
  chunks.push(chunk);
  return chunks.join("\r\n");
}

function exportRemindersToCalendar() {
  const query = reminderSearchInput.value.trim().toLocaleLowerCase();
  const status = reminderStatusFilter.value;
  const reminders = currentReminders.filter((reminder) => {
    if (reminder.status !== "scheduled") return false;
    if (status === "upcoming" && isReminderDue(reminder)) return false;
    if (status === "due" && !isReminderDue(reminder)) return false;
    return !query || `${reminder.pet_name} ${reminder.title}`.toLocaleLowerCase().includes(query);
  }).sort((first, second) => {
    const order = Date.parse(first.due_at) - Date.parse(second.due_at);
    return reminderSort.value === "desc" ? -order : order;
  });
  if (!reminders.length) {
    reminderFeedback.textContent = "当前筛选中没有可导出的有效提醒。";
    return;
  }

  const toUtc = (value) => new Date(value).toISOString().replace(/[-:]/g, "").replace(/\.\d{3}/, "");
  const toLocalCalendarTime = (value, timeZone) => {
    const parts = Object.fromEntries(new Intl.DateTimeFormat("en-CA", {
      timeZone,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hourCycle: "h23",
    }).formatToParts(new Date(value)).map(({ type, value: partValue }) => [type, partValue]));
    return `${parts.year}${parts.month}${parts.day}T${parts.hour}${parts.minute}${parts.second}`;
  };
  const stamp = toUtc(new Date());
  const lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//PetCare Agent//Reminders//EN", "CALSCALE:GREGORIAN"];
  for (const reminder of reminders) {
    lines.push(
      "BEGIN:VEVENT",
      `UID:${reminder.id}@pet-care-agent`,
      `DTSTAMP:${stamp}`,
      reminder.recurrence === "none"
        ? `DTSTART:${toUtc(reminder.due_at)}`
        : `DTSTART;TZID=${reminder.timezone}:${toLocalCalendarTime(reminder.due_at, reminder.timezone)}`,
      `SUMMARY:${escapeICalendarText(reminder.title)}`,
      `DESCRIPTION:${escapeICalendarText(`宠物：${reminder.pet_name}`)}`,
    );
    if (reminder.recurrence === "daily") lines.push("RRULE:FREQ=DAILY");
    if (reminder.recurrence === "weekly") lines.push("RRULE:FREQ=WEEKLY");
    lines.push("END:VEVENT");
  }
  lines.push("END:VCALENDAR");
  const content = `${lines.map(foldICalendarLine).join("\r\n")}\r\n`;
  const blobUrl = URL.createObjectURL(new Blob([content], { type: "text/calendar;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = blobUrl;
  link.download = "宠物提醒.ics";
  link.click();
  URL.revokeObjectURL(blobUrl);
  reminderFeedback.textContent = `已导出 ${reminders.length} 条提醒。`;
}

function renderReminderEditor(card, reminder) {
  const form = document.createElement("form");
  form.className = "reminder-edit-form";
  form.dataset.reminderEditForm = reminder.id;
  const label = document.createElement("label");
  label.textContent = `修改${reminder.pet_name} · ${reminder.title}的提醒时间`;
  const input = document.createElement("input");
  input.type = "datetime-local";
  input.name = "due_at";
  input.required = true;
  input.value = localDateTimeValue(new Date(reminder.due_at));
  label.append(input);
  const actions = document.createElement("div");
  actions.className = "reminder-actions";
  const save = document.createElement("button");
  save.type = "submit";
  save.className = "send-button";
  save.textContent = "保存时间";
  const cancel = document.createElement("button");
  cancel.type = "button";
  cancel.className = "suggestion";
  cancel.dataset.cancelReminderEdit = reminder.id;
  cancel.textContent = "返回";
  actions.append(save, cancel);
  form.append(label, actions);
  card.replaceChildren(form);
}

function renderReminderTitleEditor(card, reminder) {
  const form = document.createElement("form");
  form.className = "reminder-edit-form";
  form.dataset.reminderTitleForm = reminder.id;
  const label = document.createElement("label");
  label.textContent = `修改${reminder.pet_name}的提醒内容`;
  const input = document.createElement("input");
  input.name = "title";
  input.type = "text";
  input.value = reminder.title;
  input.maxLength = 200;
  input.required = true;
  label.append(input);
  const actions = document.createElement("div");
  actions.className = "reminder-actions";
  const save = document.createElement("button");
  save.type = "submit";
  save.className = "send-button";
  save.textContent = "保存标题";
  const cancel = document.createElement("button");
  cancel.type = "button";
  cancel.className = "suggestion";
  cancel.dataset.cancelReminderEdit = reminder.id;
  cancel.textContent = "返回";
  actions.append(save, cancel);
  form.append(label, actions);
  card.replaceChildren(form);
  input.focus();
  input.select();
}

function updateNotificationToggle() {
  if (!("Notification" in window) || !("serviceWorker" in navigator)) {
    notificationToggle.hidden = true;
    notificationTest.hidden = true;
    return;
  }
  notificationToggle.hidden = false;
  notificationTest.hidden = false;
  notificationDisable.hidden = !serverPushReady;
  notificationToggle.disabled = serverPushReady;
  notificationToggle.textContent = serverPushReady
    ? "后台提醒已开启"
    : Notification.permission === "denied"
      ? "通知权限已关闭"
      : Notification.permission === "granted"
        ? "开启后台提醒"
        : "开启桌面通知";
}

function decodeVapidKey(value) {
  const padded = `${value}${"=".repeat((4 - value.length % 4) % 4)}`;
  const raw = atob(padded.replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(raw, (char) => char.charCodeAt(0));
}

async function initializePushSubscription() {
  if (!("serviceWorker" in navigator) || !("PushManager" in window)) return;
  try {
    const config = await reminderApi("/push-config");
    if (!config.enabled || !config.vapid_public_key) return;
    const registration = await navigator.serviceWorker.register("/app/sw.js", { scope: "/app/" });
    const subscription = await registration.pushManager.getSubscription();
    if (!subscription || Notification.permission !== "granted") return;
    await reminderApi("/push-subscriptions", {
      method: "POST",
      body: JSON.stringify(subscription.toJSON()),
    });
    serverPushReady = true;
    updateNotificationToggle();
  } catch {
    // Keep local notifications available when push setup is incomplete.
  }
}

async function enablePushNotifications() {
  if (!("Notification" in window) || !("serviceWorker" in navigator) || !("PushManager" in window)) {
    throw new Error("当前浏览器不支持后台推送通知。");
  }
  const permission = await Notification.requestPermission();
  if (permission !== "granted") {
    throw new Error(permission === "denied" ? "浏览器已禁止通知，请在网站设置中重新开启。" : "尚未授予通知权限。");
  }
  const config = await reminderApi("/push-config");
  if (!config.enabled || !config.vapid_public_key) return false;
  const registration = await navigator.serviceWorker.register("/app/sw.js", { scope: "/app/" });
  let subscription = await registration.pushManager.getSubscription();
  if (!subscription) {
    subscription = await registration.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: decodeVapidKey(config.vapid_public_key),
    });
  }
  await reminderApi("/push-subscriptions", {
    method: "POST",
    body: JSON.stringify(subscription.toJSON()),
  });
  serverPushReady = true;
  updateNotificationToggle();
  return true;
}

function notifyDueReminders(reminders) {
  const result = { sent: 0, failed: 0 };
  if (!("Notification" in window) || Notification.permission !== "granted") return result;
  for (const reminder of reminders) {
    if (!isReminderDue(reminder)) continue;
    const storageKey = reminder.recurrence === "none"
      ? `pet-care-agent.notified-reminder.v2.${reminder.id}`
      : `pet-care-agent.notified-reminder.v3.${reminder.id}.${Date.parse(reminder.due_at)}`;
    if (pendingReminderNotifications.has(reminder.id)) continue;
    let alreadyNotified = false;
    try {
      alreadyNotified = Boolean(localStorage.getItem(storageKey));
    } catch {
      // Continue without cross-refresh deduplication when storage is blocked.
    }
    if (alreadyNotified) {
      void reminderApi(`/${encodeURIComponent(reminder.id)}/ack`, { method: "POST" }).catch(() => {});
      continue;
    }
    try {
      const notification = new Notification(`${reminder.pet_name}：${reminder.title}`, {
        body: `提醒时间：${formatReminderTime(reminder.due_at, reminder.timezone)}`,
        tag: `${reminder.id}.${Date.parse(reminder.due_at)}`,
      });
      pendingReminderNotifications.add(reminder.id);
      notification.addEventListener("click", () => {
        window.focus();
        notification.close();
        openReminders();
      });
      notification.addEventListener("show", () => {
        pendingReminderNotifications.delete(reminder.id);
        try {
          localStorage.setItem(storageKey, "sent");
        } catch {
          // Notifications still work when persistent browser storage is unavailable.
        }
        result.sent += 1;
        void reminderApi(`/${encodeURIComponent(reminder.id)}/ack`, { method: "POST" }).catch(() => {});
        reminderFeedback.textContent = `已发送桌面提醒：${reminder.pet_name} · ${reminder.title}`;
        reminderFeedback.classList.remove("error");
      }, { once: true });
      notification.addEventListener("error", () => {
        pendingReminderNotifications.delete(reminder.id);
        result.failed += 1;
        reminderFeedback.textContent = "浏览器未能显示桌面通知。请检查此网站的通知权限和系统通知设置。";
        reminderFeedback.classList.add("error");
      }, { once: true });
      window.setTimeout(() => pendingReminderNotifications.delete(reminder.id), 120_000);
    } catch (error) {
      pendingReminderNotifications.delete(reminder.id);
      result.failed += 1;
      reminderFeedback.textContent = `桌面通知发送失败：${error.message || "浏览器拒绝了通知请求"}`;
      reminderFeedback.classList.add("error");
    }
  }
  return result;
}

async function reminderApi(path, options = {}) {
  const apiKey = apiKeyInput.value.trim();
  if (!apiKey) throw new Error("请先在下方输入 Household API key。");
  const response = await fetch(`/api/v1/reminders${path}`, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      "X-API-Key": apiKey,
      ...(options.headers || {}),
    },
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(result.detail || `请求失败（HTTP ${response.status}）`);
  return result;
}

function reminderListPath({ filterPet = true, includeCancelled = reminderShowCancelled.checked } = {}) {
  const params = new URLSearchParams({ include_cancelled: String(includeCancelled), limit: "100" });
  if (filterPet && reminderPetFilter.value) params.set("pet_name", reminderPetFilter.value);
  return `?${params}`;
}

async function refreshReminderPetFilter() {
  const selected = reminderPetFilter.value;
  try {
    const pets = await petApi();
    reminderPetFilter.replaceChildren(new Option("全部宠物", ""));
    for (const pet of pets) reminderPetFilter.append(new Option(pet.name, pet.name));
    if (pets.some((pet) => pet.name === selected)) reminderPetFilter.value = selected;
  } catch {
    // Reminder listing remains usable when pet suggestions cannot load.
  }
}

async function loadReminders() {
  reminderFeedback.classList.remove("error");
  reminderFeedback.textContent = "正在读取提醒…";
  try {
    const reminders = await reminderApi(reminderListPath());
    renderReminders(reminders);
    let notificationResult = { sent: 0, failed: 0 };
    if (!serverPushReady) {
      try {
        const notifications = reminderPetFilter.value
          ? await reminderApi(reminderListPath({ filterPet: false, includeCancelled: false }))
          : reminders;
        notificationResult = notifyDueReminders(notifications);
      } catch {
        // Keep the filtered list visible if the separate notification refresh fails.
      }
    }
    reminderFeedback.textContent = reminders.length ? "提醒已更新。" : "";
    if (notificationResult.failed) reminderFeedback.textContent = "桌面通知发送失败，请检查浏览器和系统通知设置。";
  } catch (error) {
    reminderFeedback.textContent = error.message || "暂时无法读取提醒。";
    reminderFeedback.classList.add("error");
  }
}

async function openReminders() {
  intro.hidden = true;
  messages.hidden = true;
  visitSummaryPanel.hidden = true;
  careEventsPanel.hidden = true;
  knowledgePanel.hidden = true;
  petsPanel.hidden = true;
  reminderPanel.hidden = false;
  remindersToggle.setAttribute("aria-expanded", "true");
  visitSummaryToggle.setAttribute("aria-expanded", "false");
  careEventsToggle.setAttribute("aria-expanded", "false");
  knowledgeToggle.setAttribute("aria-expanded", "false");
  petsToggle.setAttribute("aria-expanded", "false");
  void refreshRegisteredPetNames();
  await refreshReminderPetFilter();
  await loadReminders();
}

function closeReminders() {
  reminderPanel.hidden = true;
  messages.hidden = false;
  if (!messages.children.length) intro.hidden = false;
  remindersToggle.setAttribute("aria-expanded", "false");
}

function renderVisitSummary(summary, apiKey) {
  visitSummaryResult.replaceChildren();
  const typeLabels = {
    feeding: "喂食",
    medication: "用药",
    symptom: "症状",
    weight: "体重",
    appointment: "就诊",
    other: "其他",
  };
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  let pdfPromise;
  const getPdf = () => {
    if (!pdfPromise) pdfPromise = createVisitSummaryPdf(summary, typeLabels, zone).catch((error) => {
      pdfPromise = null;
      throw error;
    });
    return pdfPromise;
  };
  lastVisitSummary = { summary, apiKey, getPdf };
  const overview = document.createElement("div");
  overview.className = "visit-summary-overview";
  const total = document.createElement("strong");
  total.textContent = `${summary.pet_name} · 共 ${summary.total_events} 条记录`;
  const counts = document.createElement("span");
  counts.textContent = Object.entries(summary.counts_by_type)
    .map(([type, count]) => `${typeLabels[type] || type} ${count}`)
    .join(" · ") || "此时间范围没有记录";
  overview.append(total, counts);
  const facts = document.createElement("span");
  const feeding = Object.entries(summary.feeding_quantity_totals || {})
    .map(([unit, value]) => `${value} ${unit}`)
    .join("、");
  const weight = summary.weight_summary;
  facts.textContent = [
    feeding ? `明确记录的喂食量：${feeding}` : "",
    weight ? `体重：${weight.first_kg} kg → ${weight.last_kg} kg（变化 ${weight.change_kg} kg）` : "",
  ].filter(Boolean).join(" · ");
  if (facts.textContent && summary.truncated) facts.textContent = "仅基于所列记录 · " + facts.textContent;
  if (facts.textContent) overview.append(facts);
  visitSummaryResult.append(overview);

  const summaryActions = document.createElement("div");
  summaryActions.className = "visit-summary-actions";
  const copyButton = document.createElement("button");
  copyButton.type = "button";
  copyButton.className = "suggestion visit-summary-copy";
  copyButton.textContent = "复制摘要";
  copyButton.addEventListener("click", async () => {
    const formatTime = (value) => new Intl.DateTimeFormat("zh-CN", {
      dateStyle: "medium",
      timeStyle: "short",
    }).format(new Date(value));
    const lines = [
      `${summary.pet_name} 就诊记录摘要`,
      `时间范围：${formatTime(summary.start)} 至 ${formatTime(summary.end)}`,
      `记录总数：${summary.total_events}`,
      `分类统计：${counts.textContent}`,
      "护理记录：",
      ...summary.events.map((event) => {
        const when = formatTime(event.occurred_at);
        const typeName = typeLabels[event.event_type] || event.event_type;
        const quantityText = event.quantity ? `；数量：${event.quantity}` : "";
        return `- ${when}｜${typeName}：${event.description}${quantityText}`;
      }),
    ];
    if (summary.truncated) lines.push("注：记录超过 500 条，以上时间线仅列出前 500 条；分类统计包含全部记录。");
    try {
      await navigator.clipboard.writeText(lines.join("\n"));
      visitSummaryFeedback.classList.remove("error");
      visitSummaryFeedback.textContent = "摘要已复制，可以粘贴分享。";
    } catch {
      visitSummaryFeedback.textContent = "复制失败，请检查浏览器剪贴板权限。";
      visitSummaryFeedback.classList.add("error");
    }
  });
  const exportButton = document.createElement("button");
  exportButton.type = "button";
  exportButton.className = "suggestion visit-summary-export";
  exportButton.textContent = "导出 CSV";
  exportButton.addEventListener("click", () => exportVisitSummaryCsv(summary));
  const pdfButton = document.createElement("button");
  pdfButton.type = "button";
  pdfButton.className = "suggestion visit-summary-export";
  pdfButton.textContent = "下载 PDF";
  pdfButton.addEventListener("click", async () => {
    pdfButton.disabled = true;
    visitSummaryFeedback.classList.remove("error");
    visitSummaryFeedback.textContent = "正在生成 PDF…";
    try {
      const pdf = await getPdf();
      const url = URL.createObjectURL(pdf);
      const link = document.createElement("a");
      link.href = url;
      const petName = summary.pet_name.replace(/[^\p{L}\p{N}_ -]/gu, "_").trim() || "pet";
      link.download = `${petName}-就诊摘要.pdf`;
      document.body.append(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 30_000);
      visitSummaryFeedback.textContent = "PDF 已生成。";
    } catch (error) {
      visitSummaryFeedback.textContent = error.message || "无法生成 PDF。";
      visitSummaryFeedback.classList.add("error");
    } finally {
      pdfButton.disabled = false;
    }
  });
  const emailButton = document.createElement("button");
  emailButton.type = "button";
  emailButton.className = "suggestion";
  emailButton.textContent = "发给兽医";
  emailButton.addEventListener("click", () => {
    closeVisitSummary();
    showSummaryEmailForm(addMessage("assistant"));
  });
  summaryActions.append(pdfButton, emailButton, copyButton, exportButton);
  visitSummaryResult.append(summaryActions);

  if (summary.truncated) {
    const warning = document.createElement("p");
    warning.className = "visit-summary-truncated";
    warning.textContent = "记录超过 500 条，以下仅展示按时间排列的前 500 条；分类统计包含全部记录。";
    visitSummaryResult.append(warning);
  }
  if (!summary.events.length) {
    const empty = document.createElement("p");
    empty.className = "reminder-empty";
    empty.textContent = "该时间范围内没有已保存的护理记录。";
    visitSummaryResult.append(empty);
    return;
  }

  const visibleTypes = [...new Set(summary.events.map((event) => event.event_type))];
  const filterRow = document.createElement("div");
  filterRow.className = "visit-summary-filter";
  const filterLabel = document.createElement("label");
  filterLabel.textContent = "筛选记录";
  filterLabel.htmlFor = "visit-summary-event-filter";
  const filter = document.createElement("select");
  filter.id = "visit-summary-event-filter";
  const allOption = document.createElement("option");
  allOption.value = "all";
  allOption.textContent = `全部类型（${summary.events.length}）`;
  filter.append(allOption);
  for (const eventType of visibleTypes) {
    const option = document.createElement("option");
    option.value = eventType;
    option.textContent = `${typeLabels[eventType] || eventType}（${summary.events.filter((event) => event.event_type === eventType).length}）`;
    filter.append(option);
  }
  filterRow.append(filterLabel, filter);

  const list = document.createElement("div");
  list.className = "visit-summary-events";
  const renderEvents = () => {
    list.replaceChildren();
    const selectedEvents = filter.value === "all"
      ? summary.events
      : summary.events.filter((event) => event.event_type === filter.value);
    for (const event of selectedEvents) {
      const card = document.createElement("article");
      card.className = "visit-summary-event";
      const heading = document.createElement("div");
      heading.className = "visit-summary-event-heading";
      const type = document.createElement("strong");
      type.textContent = typeLabels[event.event_type] || event.event_type;
      const time = document.createElement("time");
      const occurredAt = new Date(event.occurred_at);
      time.dateTime = event.occurred_at;
      time.textContent = Number.isNaN(occurredAt.getTime())
        ? event.occurred_at
        : new Intl.DateTimeFormat("zh-CN", { dateStyle: "medium", timeStyle: "short" }).format(occurredAt);
      heading.append(type, time);
      const description = document.createElement("p");
      description.textContent = event.description;
      card.append(heading, description);
      if (event.quantity) {
        const quantity = document.createElement("span");
        quantity.className = "visit-summary-quantity";
        quantity.textContent = `数量：${event.quantity}`;
        card.append(quantity);
      }
      list.append(card);
    }
  };
  filter.addEventListener("change", renderEvents);
  visitSummaryResult.append(filterRow, list);
  renderEvents();
}

function exportVisitSummaryCsv(summary) {
  const escapeCell = (value) => {
    const text = String(value ?? "");
    const safeText = /^[\t\r ]*[=+\-@]/.test(text) ? `'${text}` : text;
    return `"${safeText.replace(/"/g, '""')}"`;
  };
  const formatTime = (value) => {
    const date = new Date(value);
    return Number.isNaN(date.getTime())
      ? value
      : new Intl.DateTimeFormat("zh-CN", { dateStyle: "medium", timeStyle: "short" }).format(date);
  };
  const typeLabels = {
    feeding: "喂食",
    medication: "用药",
    symptom: "症状",
    weight: "体重",
    appointment: "就诊",
    other: "其他",
  };
  const rows = [["宠物", "时间", "类型", "记录内容", "数量"]];
  for (const event of summary.events) {
    rows.push([
      summary.pet_name,
      formatTime(event.occurred_at),
      typeLabels[event.event_type] || event.event_type,
      event.description,
      event.quantity || "",
    ]);
  }
  if (summary.truncated) {
    rows.push(["备注", "", "", "记录超过 500 条；文件仅包含时间线返回的前 500 条。", ""]);
  }
  const csv = `\uFEFF${rows.map((row) => row.map(escapeCell).join(",")).join("\r\n")}`;
  const blobUrl = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
  const link = document.createElement("a");
  const safePetName = summary.pet_name.replace(/[\\/:*?"<>|\u0000-\u001f]/g, "_").trim() || "pet";
  link.href = blobUrl;
  link.download = `${safePetName}-就诊摘要.csv`;
  document.body.append(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(blobUrl), 1000);
}

function renderCareEvents(events) {
  currentCareEvents = events;
  careEventsList.replaceChildren();
  if (!events.length) {
    const empty = document.createElement("p");
    empty.className = "reminder-empty";
    empty.textContent = "没有符合条件的护理记录。";
    careEventsList.append(empty);
    return;
  }
  const labels = {
    feeding: "喂食",
    medication: "用药",
    symptom: "症状",
    weight: "体重",
    appointment: "预约",
    other: "其他",
  };
  const formatTime = (value) => new Intl.DateTimeFormat("zh-CN", {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(value));
  const formatDay = (value) => new Intl.DateTimeFormat("zh-CN", {
    dateStyle: "full",
  }).format(new Date(value));
  let currentDayKey = null;
  let currentDayEvents = null;
  for (const event of events) {
    const occurredAt = new Date(event.occurred_at);
    const dayKey = `${occurredAt.getFullYear()}-${occurredAt.getMonth()}-${occurredAt.getDate()}`;
    if (dayKey !== currentDayKey) {
      currentDayKey = dayKey;
      const dayGroup = document.createElement("section");
      dayGroup.className = "care-events-day-group";
      const dayHeading = document.createElement("h3");
      dayHeading.className = "care-events-day-heading";
      dayHeading.textContent = formatDay(event.occurred_at);
      currentDayEvents = document.createElement("div");
      currentDayEvents.className = "care-events-day-items";
      dayGroup.append(dayHeading, currentDayEvents);
      careEventsList.append(dayGroup);
    }
    const card = document.createElement("article");
    card.className = "visit-summary-event";
    const heading = document.createElement("div");
    heading.className = "visit-summary-event-heading";
    const title = document.createElement("strong");
    title.textContent = `${event.pet_name} · ${labels[event.event_type] || event.event_type}`;
    const time = document.createElement("time");
    time.dateTime = event.occurred_at;
    time.textContent = formatTime(event.occurred_at);
    heading.append(title, time);
    const description = document.createElement("p");
    description.textContent = event.description;
    card.append(heading, description);
    if (event.quantity) {
      const quantity = document.createElement("span");
      quantity.className = "visit-summary-quantity";
      quantity.textContent = `数量：${event.quantity}`;
      card.append(quantity);
    }
    const actions = document.createElement("div");
    actions.className = "visit-summary-actions";
    const edit = document.createElement("button");
    edit.type = "button";
    edit.className = "suggestion";
    edit.dataset.editCareEvent = event.id;
    edit.textContent = "修改记录";
    actions.append(edit);
    card.append(actions);
    currentDayEvents.append(card);
  }
}

function renderCareEventEditor(card, event) {
  const form = document.createElement("form");
  form.className = "care-event-edit-form";
  form.dataset.careEventEditForm = event.id;

  const petLabel = document.createElement("label");
  petLabel.textContent = "所属宠物";
  const pet = document.createElement("select");
  pet.name = "pet_name";
  pet.required = true;
  for (const option of careEventEntryPet.options) {
    if (option.value) pet.append(new Option(option.textContent, option.value));
  }
  if (![...pet.options].some((option) => option.value === event.pet_name)) {
    pet.append(new Option(event.pet_name, event.pet_name));
  }
  pet.value = event.pet_name;
  petLabel.append(pet);

  const typeLabel = document.createElement("label");
  typeLabel.textContent = "记录类型";
  const type = document.createElement("select");
  type.name = "event_type";
  type.required = true;
  const labels = { feeding: "喂食", medication: "用药", symptom: "症状", weight: "体重", appointment: "预约", other: "其他" };
  for (const [value, labelText] of Object.entries(labels)) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = labelText;
    type.append(option);
  }
  type.value = event.event_type;
  typeLabel.append(type);

  const timeLabel = document.createElement("label");
  timeLabel.textContent = "发生时间";
  const time = document.createElement("input");
  time.type = "datetime-local";
  time.name = "occurred_at";
  time.required = true;
  time.value = localDateTimeValue(new Date(event.occurred_at));
  timeLabel.append(time);

  const descriptionLabel = document.createElement("label");
  descriptionLabel.textContent = "记录内容";
  const description = document.createElement("textarea");
  description.name = "description";
  description.maxLength = 2000;
  description.required = true;
  description.value = event.description;
  descriptionLabel.append(description);

  const quantityLabel = document.createElement("label");
  quantityLabel.textContent = "数量（可选）";
  const quantity = document.createElement("input");
  quantity.name = "quantity";
  quantity.maxLength = 200;
  quantity.value = event.quantity || "";
  quantityLabel.append(quantity);

  const actions = document.createElement("div");
  actions.className = "visit-summary-actions";
  const save = document.createElement("button");
  save.type = "submit";
  save.className = "send-button";
  save.textContent = "保存修改";
  const cancel = document.createElement("button");
  cancel.type = "button";
  cancel.className = "suggestion";
  cancel.dataset.cancelCareEventEdit = event.id;
  cancel.textContent = "返回";
  actions.append(save, cancel);
  form.append(petLabel, typeLabel, timeLabel, descriptionLabel, quantityLabel, actions);
  card.replaceChildren(form);
}

function careEventFilters() {
  return {
    petName: careEventsPet.value,
    eventType: careEventsType.value,
    query: careEventsQuery.value.trim(),
    sort: careEventsSort.value,
    start: careEventsStart.value,
    end: careEventsEnd.value,
  };
}

function careEventParams({ limit, offset, filters = careEventFilters() }) {
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset), sort: filters.sort });
  if (filters.petName) params.set("pet_name", filters.petName);
  if (filters.eventType) params.set("event_type", filters.eventType);
  if (filters.query) params.set("q", filters.query);
  if (filters.start) params.set("occurred_after", new Date(filters.start).toISOString());
  if (filters.end) params.set("occurred_before", new Date(filters.end).toISOString());
  return params;
}

async function loadCareEvents({ reset = true } = {}) {
  careEventsFeedback.classList.remove("error");
  careEventsFeedback.textContent = "正在读取护理记录…";
  careEventsSubmit.disabled = true;
  careEventsPrevious.disabled = true;
  careEventsNext.disabled = true;
  try {
    const apiKey = apiKeyInput.value.trim();
    if (!apiKey) throw new Error("请先在下方输入 Household API key。");
    if (reset) careEventsOffset = 0;
    const params = careEventParams({
      limit: CARE_EVENTS_PAGE_SIZE + 1,
      offset: careEventsOffset,
    });
    const response = await fetch(`/api/v1/care-events?${params}`, {
      headers: { "X-API-Key": apiKey },
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(result.detail || `请求失败（HTTP ${response.status}）`);
    careEventsHasMore = result.length > CARE_EVENTS_PAGE_SIZE;
    renderCareEvents(result.slice(0, CARE_EVENTS_PAGE_SIZE));
    const page = Math.floor(careEventsOffset / CARE_EVENTS_PAGE_SIZE) + 1;
    careEventsPage.textContent = `第 ${page} 页`;
    careEventsPrevious.disabled = careEventsOffset === 0;
    careEventsNext.disabled = !careEventsHasMore;
    careEventsFeedback.textContent = result.length
      ? `本页显示 ${Math.min(result.length, CARE_EVENTS_PAGE_SIZE)} 条记录。`
      : "";
  } catch (error) {
    careEventsList.replaceChildren();
    careEventsFeedback.textContent = error.message || "暂时无法读取护理记录。";
    careEventsFeedback.classList.add("error");
  } finally {
    careEventsSubmit.disabled = false;
  }
}

async function exportCareEvents() {
  careEventsFeedback.classList.remove("error");
  careEventsFeedback.textContent = "正在导出筛选结果…";
  careEventsExport.disabled = true;
  try {
    const apiKey = apiKeyInput.value.trim();
    if (!apiKey) throw new Error("请先在下方输入 Household API key。");
    const filters = careEventFilters();
    const events = [];
    let offset = 0;
    let truncated = false;
    while (events.length < CARE_EVENTS_EXPORT_LIMIT) {
      const limit = Math.min(100, CARE_EVENTS_EXPORT_LIMIT - events.length);
      const params = careEventParams({ limit, offset, filters });
      const response = await fetch(`/api/v1/care-events?${params}`, {
        headers: { "X-API-Key": apiKey },
      });
      const result = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(result.detail || `请求失败（HTTP ${response.status}）`);
      if (!Array.isArray(result)) throw new Error("护理记录接口返回了无法识别的数据。");
      events.push(...result);
      offset += result.length;
      if (result.length < limit) break;
    }
    if (events.length === CARE_EVENTS_EXPORT_LIMIT) {
      const params = careEventParams({ limit: 1, offset, filters });
      const response = await fetch(`/api/v1/care-events?${params}`, {
        headers: { "X-API-Key": apiKey },
      });
      const result = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(result.detail || `请求失败（HTTP ${response.status}）`);
      if (!Array.isArray(result)) throw new Error("护理记录接口返回了无法识别的数据。");
      truncated = result.length > 0;
    }
    if (!events.length) {
      careEventsFeedback.textContent = "当前筛选条件下没有可导出的记录。";
      return;
    }
    const labels = {
      feeding: "喂食",
      medication: "用药",
      symptom: "症状",
      weight: "体重",
      appointment: "预约",
      other: "其他",
    };
    const escapeCell = (value) => {
      const text = String(value ?? "");
      const safeText = /^[\t\r ]*[=+\-@]/.test(text) ? `'${text}` : text;
      return `"${safeText.replace(/"/g, '""')}"`;
    };
    const rows = [["宠物", "发生时间", "类型", "记录内容", "数量或备注"]];
    for (const item of events) {
      const occurredAt = new Intl.DateTimeFormat("zh-CN", {
        dateStyle: "medium",
        timeStyle: "short",
      }).format(new Date(item.occurred_at));
      rows.push([
        item.pet_name,
        occurredAt,
        labels[item.event_type] || item.event_type,
        item.description,
        item.quantity || "",
      ]);
    }
    if (truncated) rows.push(["备注", "", "", `结果超过 ${CARE_EVENTS_EXPORT_LIMIT} 条；文件包含前 ${CARE_EVENTS_EXPORT_LIMIT} 条。`, ""]);
    const csv = `\uFEFF${rows.map((row) => row.map(escapeCell).join(",")).join("\r\n")}`;
    const blobUrl = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
    const link = document.createElement("a");
    link.href = blobUrl;
    link.download = "护理记录-筛选结果.csv";
    document.body.append(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(blobUrl), 1000);
    careEventsFeedback.textContent = truncated
      ? `已导出 ${CARE_EVENTS_EXPORT_LIMIT} 条记录；匹配结果超过导出上限。`
      : `已导出 ${events.length} 条记录。`;
  } catch (error) {
    careEventsFeedback.textContent = error.message || "导出护理记录失败。";
    careEventsFeedback.classList.add("error");
  } finally {
    careEventsExport.disabled = false;
  }
}

careEventsExport.addEventListener("click", () => void exportCareEvents());
document.querySelectorAll("[data-care-events-range]").forEach((button) => {
  button.addEventListener("click", () => {
    const range = button.dataset.careEventsRange;
    if (range === "all") {
      careEventsStart.value = "";
      careEventsEnd.value = "";
    } else {
      const end = new Date();
      const start = new Date(end);
      start.setDate(start.getDate() - Number(range));
      careEventsStart.value = localDateTimeValue(start);
      careEventsEnd.value = localDateTimeValue(end);
    }
    void loadCareEvents();
  });
});

async function openCareEvents() {
  intro.hidden = true;
  messages.hidden = true;
  reminderPanel.hidden = true;
  visitSummaryPanel.hidden = true;
  knowledgePanel.hidden = true;
  petsPanel.hidden = true;
  careEventsPanel.hidden = false;
  remindersToggle.setAttribute("aria-expanded", "false");
  visitSummaryToggle.setAttribute("aria-expanded", "false");
  careEventsToggle.setAttribute("aria-expanded", "true");
  knowledgeToggle.setAttribute("aria-expanded", "false");
  petsToggle.setAttribute("aria-expanded", "false");
  if (apiKeyInput.value.trim()) {
    try {
      const pets = await petApi();
      const selected = careEventsPet.value;
      const selectedEntryPet = careEventEntryPet.value;
      careEventsPet.replaceChildren(new Option("全部宠物", ""));
      careEventEntryPet.replaceChildren(new Option("选择已登记宠物", ""));
      for (const pet of pets) {
        careEventsPet.append(new Option(pet.name, pet.name));
        careEventEntryPet.append(new Option(pet.name, pet.name));
      }
      if (pets.some((pet) => pet.name === selected)) careEventsPet.value = selected;
      if (pets.some((pet) => pet.name === selectedEntryPet)) careEventEntryPet.value = selectedEntryPet;
    } catch {
      // The history query can still be used with the type and date filters.
    }
  }
  await loadCareEvents();
}

function closeCareEvents() {
  careEventsPanel.hidden = true;
  messages.hidden = false;
  if (!messages.children.length) intro.hidden = false;
  careEventsToggle.setAttribute("aria-expanded", "false");
}

careEventsToggle.addEventListener("click", () => {
  if (careEventsPanel.hidden) void openCareEvents();
  else closeCareEvents();
});
document.querySelector("#care-events-close").addEventListener("click", closeCareEvents);
document.querySelector("[data-open-care-events]").addEventListener("click", () => void openCareEvents());
careEventsForm.addEventListener("submit", (event) => {
  event.preventDefault();
  if (careEventsStart.value && careEventsEnd.value && careEventsStart.value > careEventsEnd.value) {
    careEventsFeedback.textContent = "开始时间不能晚于结束时间。";
    careEventsFeedback.classList.add("error");
    return;
  }
  void loadCareEvents();
});
careEventsPrevious.addEventListener("click", () => {
  careEventsOffset = Math.max(0, careEventsOffset - CARE_EVENTS_PAGE_SIZE);
  void loadCareEvents({ reset: false });
});
careEventsNext.addEventListener("click", () => {
  if (!careEventsHasMore) return;
  careEventsOffset += CARE_EVENTS_PAGE_SIZE;
  void loadCareEvents({ reset: false });
});
careEventsList.addEventListener("click", (event) => {
  const editButton = event.target.closest("[data-edit-care-event]");
  if (editButton) {
    const record = currentCareEvents.find((item) => item.id === editButton.dataset.editCareEvent);
    const card = editButton.closest(".visit-summary-event");
    if (record && card) renderCareEventEditor(card, record);
    return;
  }
  if (event.target.closest("[data-cancel-care-event-edit]")) {
    renderCareEvents(currentCareEvents);
  }
});
careEventsList.addEventListener("submit", async (event) => {
  const editForm = event.target.closest("[data-care-event-edit-form]");
  if (!editForm) return;
  event.preventDefault();
  careEventsFeedback.classList.remove("error");
  const saveButton = editForm.querySelector('button[type="submit"]');
  const occurredAt = new Date(editForm.elements.occurred_at.value);
  if (Number.isNaN(occurredAt.getTime())) {
    careEventsFeedback.textContent = "请选择有效的记录时间。";
    careEventsFeedback.classList.add("error");
    return;
  }
  saveButton.disabled = true;
  careEventsFeedback.textContent = "正在更新护理记录…";
  try {
    const apiKey = apiKeyInput.value.trim();
    if (!apiKey) throw new Error("请先在下方输入 Household API key。");
    const response = await fetch(`/api/v1/care-events/${encodeURIComponent(editForm.dataset.careEventEditForm)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json", "X-API-Key": apiKey },
      body: JSON.stringify({
        pet_name: editForm.elements.pet_name.value,
        event_type: editForm.elements.event_type.value,
        occurred_at: occurredAt.toISOString(),
        description: editForm.elements.description.value.trim(),
        quantity: editForm.elements.quantity.value.trim() || null,
      }),
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(result.detail || `请求失败（HTTP ${response.status}）`);
    careEventsFeedback.textContent = "护理记录已更新。";
    await loadCareEvents({ reset: false });
  } catch (error) {
    saveButton.disabled = false;
    careEventsFeedback.textContent = error.message || "更新护理记录失败。";
    careEventsFeedback.classList.add("error");
  }
});
careEventEntryForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  careEventEntryFeedback.classList.remove("error");
  careEventEntryFeedback.textContent = "正在保存记录…";
  careEventEntrySubmit.disabled = true;
  try {
    const apiKey = apiKeyInput.value.trim();
    if (!apiKey) throw new Error("请先在下方输入 Household API key。");
    const payload = {
      pet_name: careEventEntryPet.value,
      event_type: careEventEntryType.value,
      occurred_at: new Date(careEventEntryTime.value).toISOString(),
      description: careEventEntryDescription.value.trim(),
      quantity: careEventEntryQuantity.value.trim() || null,
    };
    const signature = JSON.stringify(payload);
    if (careEventSubmission.signature !== signature) {
      careEventSubmission = { signature, key: crypto.randomUUID() };
    }
    const response = await fetch("/api/v1/care-events", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-API-Key": apiKey,
        "Idempotency-Key": careEventSubmission.key,
      },
      body: signature,
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(result.detail || `请求失败（HTTP ${response.status}）`);
    careEventSubmission = { signature: null, key: null };
    careEventEntryDescription.value = "";
    careEventEntryQuantity.value = "";
    careEventEntryTime.value = localDateTimeValue(new Date());
    careEventsPet.value = result.pet_name;
    careEventsType.value = result.event_type;
    careEventsStart.value = "";
    careEventsEnd.value = "";
    await loadCareEvents();
    if (careEventsFeedback.classList.contains("error")) {
      careEventsFeedback.classList.remove("error");
      careEventsFeedback.textContent = "护理记录已保存；列表刷新失败，请点击“筛选记录”重试。";
    }
    careEventEntryFeedback.textContent = "护理记录已保存。";
  } catch (error) {
    careEventEntryFeedback.textContent = error.message || "保存护理记录失败。";
    careEventEntryFeedback.classList.add("error");
  } finally {
    careEventEntrySubmit.disabled = false;
  }
});

function openVisitSummary() {
  intro.hidden = true;
  messages.hidden = true;
  reminderPanel.hidden = true;
  careEventsPanel.hidden = true;
  knowledgePanel.hidden = true;
  petsPanel.hidden = true;
  visitSummaryPanel.hidden = false;
  remindersToggle.setAttribute("aria-expanded", "false");
  visitSummaryToggle.setAttribute("aria-expanded", "true");
  careEventsToggle.setAttribute("aria-expanded", "false");
  knowledgeToggle.setAttribute("aria-expanded", "false");
  petsToggle.setAttribute("aria-expanded", "false");
  void refreshRegisteredPetNames();
}

function closeVisitSummary() {
  visitSummaryPanel.hidden = true;
  messages.hidden = false;
  if (!messages.children.length) intro.hidden = false;
  visitSummaryToggle.setAttribute("aria-expanded", "false");
}

visitSummaryToggle.addEventListener("click", () => {
  if (visitSummaryPanel.hidden) openVisitSummary();
  else closeVisitSummary();
});
document.querySelector("#visit-summary-close").addEventListener("click", closeVisitSummary);
document.querySelector("[data-open-visit-summary]").addEventListener("click", openVisitSummary);

function openKnowledge() {
  intro.hidden = true;
  messages.hidden = true;
  reminderPanel.hidden = true;
  careEventsPanel.hidden = true;
  visitSummaryPanel.hidden = true;
  petsPanel.hidden = true;
  knowledgePanel.hidden = false;
  remindersToggle.setAttribute("aria-expanded", "false");
  visitSummaryToggle.setAttribute("aria-expanded", "false");
  careEventsToggle.setAttribute("aria-expanded", "false");
  knowledgeToggle.setAttribute("aria-expanded", "true");
  petsToggle.setAttribute("aria-expanded", "false");
  void loadKnowledgeDocuments();
}

function closeKnowledge() {
  knowledgePanel.hidden = true;
  messages.hidden = false;
  if (!messages.children.length) intro.hidden = false;
  knowledgeToggle.setAttribute("aria-expanded", "false");
}

function openPets() {
  intro.hidden = true;
  messages.hidden = true;
  reminderPanel.hidden = true;
  careEventsPanel.hidden = true;
  visitSummaryPanel.hidden = true;
  knowledgePanel.hidden = true;
  petsPanel.hidden = false;
  remindersToggle.setAttribute("aria-expanded", "false");
  visitSummaryToggle.setAttribute("aria-expanded", "false");
  careEventsToggle.setAttribute("aria-expanded", "false");
  knowledgeToggle.setAttribute("aria-expanded", "false");
  petsToggle.setAttribute("aria-expanded", "true");
  void loadPets();
}

function closePets() {
  petsPanel.hidden = true;
  messages.hidden = false;
  if (!messages.children.length) intro.hidden = false;
  petsToggle.setAttribute("aria-expanded", "false");
}

async function petApi(options = {}, path = "") {
  const requestOptions = { ...options };
  const apiKey = apiKeyInput.value.trim();
  if (!apiKey) throw new Error("请先在下方输入 Household API key。");
  const response = await fetch(`/api/v1/pets${path}`, {
    ...requestOptions,
    headers: {
      "Content-Type": "application/json",
      "X-API-Key": apiKey,
      ...(options.headers || {}),
    },
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(result.detail || `请求失败（HTTP ${response.status}）`);
  return result;
}

function renderRegisteredPetNames(pets) {
  const datalist = document.querySelector("#registered-pet-names");
  datalist.replaceChildren();
  for (const pet of pets) {
    if (!pet || typeof pet.name !== "string" || !pet.name.trim()) continue;
    const option = document.createElement("option");
    option.value = pet.name;
    datalist.append(option);
  }
}

async function refreshRegisteredPetNames() {
  if (!apiKeyInput.value.trim()) return;
  try {
    renderRegisteredPetNames(await petApi());
  } catch {
    // Suggestions are optional; keep the existing free-text forms usable.
  }
}

function renderPets(pets) {
  currentPets = pets;
  petsList.replaceChildren();
  if (!pets.length) {
    const empty = document.createElement("p");
    empty.className = "reminder-empty";
    empty.textContent = "还没有宠物档案。登记后，Agent 可以按宠物种类查找护理资料。";
    petsList.append(empty);
    return;
  }
  const speciesLabels = { cat: "猫", dog: "狗", rabbit: "兔子", bird: "鸟", other: "其他" };
  for (const pet of pets) {
    const card = document.createElement("article");
    card.className = "reminder-card";
    const details = document.createElement("div");
    details.className = "reminder-details";
    const name = document.createElement("strong");
    name.textContent = pet.name;
    const metadata = document.createElement("span");
    metadata.textContent = speciesLabels[pet.species] || pet.species || "种类未填写";
    details.append(name, metadata);
    const actions = document.createElement("div");
    actions.className = "reminder-actions";
    const edit = document.createElement("button");
    edit.type = "button";
    edit.className = "suggestion";
    edit.dataset.editPet = pet.id;
    edit.textContent = "修改种类";
    actions.append(edit);
    card.append(details, actions);
    petsList.append(card);
  }
}

function renderPetSpeciesEditor(card, pet) {
  const form = document.createElement("form");
  form.className = "pet-edit-form";
  form.dataset.petEditForm = pet.id;
  const label = document.createElement("label");
  label.textContent = `修改 ${pet.name} 的种类`;
  const select = document.createElement("select");
  select.name = "species";
  select.required = true;
  const placeholder = document.createElement("option");
  placeholder.value = "";
  placeholder.textContent = "请选择种类";
  placeholder.disabled = true;
  select.append(placeholder);
  const speciesLabels = { cat: "猫", dog: "狗", rabbit: "兔子", bird: "鸟", other: "其他" };
  for (const [value, text] of Object.entries(speciesLabels)) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = text;
    select.append(option);
  }
  if (pet.species && !speciesLabels[pet.species]) {
    const option = document.createElement("option");
    option.value = pet.species;
    option.textContent = pet.species;
    select.append(option);
  }
  select.value = pet.species || "";
  label.append(select);
  const actions = document.createElement("div");
  actions.className = "reminder-actions";
  const save = document.createElement("button");
  save.type = "submit";
  save.className = "send-button";
  save.textContent = "保存";
  const cancel = document.createElement("button");
  cancel.type = "button";
  cancel.className = "suggestion";
  cancel.dataset.cancelPetEdit = pet.id;
  cancel.textContent = "取消";
  actions.append(save, cancel);
  form.append(label, actions);
  card.replaceChildren(form);
}

async function loadPets() {
  petsFeedback.classList.remove("error");
  try {
    const pets = await petApi();
    renderPets(pets);
    renderRegisteredPetNames(pets);
  } catch (error) {
    petsList.replaceChildren();
    petsFeedback.textContent = error.message || "暂时无法读取宠物档案。";
    petsFeedback.classList.add("error");
  }
}

petsList.addEventListener("click", (event) => {
  const editButton = event.target.closest("[data-edit-pet]");
  if (editButton) {
    const pet = currentPets.find((item) => item.id === editButton.dataset.editPet);
    const card = editButton.closest(".reminder-card");
    if (pet && card) renderPetSpeciesEditor(card, pet);
    return;
  }
  const cancelButton = event.target.closest("[data-cancel-pet-edit]");
  if (cancelButton) renderPets(currentPets);
});

petsList.addEventListener("submit", async (event) => {
  const form = event.target.closest("[data-pet-edit-form]");
  if (!form) return;
  event.preventDefault();
  const petId = form.dataset.petEditForm;
  const saveButton = form.querySelector('button[type="submit"]');
  saveButton.disabled = true;
  petsFeedback.classList.remove("error");
  petsFeedback.textContent = "正在更新宠物档案…";
  try {
    const select = form.querySelector('select[name="species"]');
    await petApi(
      { method: "PATCH", body: JSON.stringify({ species: select.value }) },
      `/${encodeURIComponent(petId)}/species`,
    );
    const pets = await petApi();
    renderPets(pets);
    renderRegisteredPetNames(pets);
    const updatedPet = pets.find((pet) => pet.id === petId);
    petsFeedback.textContent = updatedPet ? `已更新${updatedPet.name}的档案。` : "宠物档案已更新。";
  } catch (error) {
    petsFeedback.textContent = error.message || "更新宠物档案失败。";
    petsFeedback.classList.add("error");
    saveButton.disabled = false;
  }
});

petsToggle.addEventListener("click", () => {
  if (petsPanel.hidden) openPets();
  else closePets();
});
document.querySelector("#pets-close").addEventListener("click", closePets);
document.querySelector("[data-open-pets]").addEventListener("click", openPets);

petsForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  petsFeedback.classList.remove("error");
  petsFeedback.textContent = "正在登记宠物…";
  petSubmit.disabled = true;
  try {
    const pet = await petApi({
      method: "POST",
      body: JSON.stringify({
        name: document.querySelector("#pet-name").value.trim(),
        species: document.querySelector("#pet-species").value,
      }),
    });
    petsForm.reset();
    petsFeedback.textContent = `已登记${pet.name}（${pet.species}）。`;
    try {
      const pets = await petApi();
      renderPets(pets);
      renderRegisteredPetNames(pets);
    } catch {
      petsFeedback.textContent += " 档案已保存，但列表暂时未能刷新。";
    }
  } catch (error) {
    petsFeedback.textContent = error.message || "登记宠物失败。";
    petsFeedback.classList.add("error");
  } finally {
    petSubmit.disabled = false;
  }
});

knowledgeToggle.addEventListener("click", () => {
  if (knowledgePanel.hidden) openKnowledge();
  else closeKnowledge();
});
document.querySelector("#knowledge-close").addEventListener("click", closeKnowledge);
document.querySelector("[data-open-knowledge]").addEventListener("click", openKnowledge);

knowledgeFileInput.addEventListener("change", async () => {
  const file = knowledgeFileInput.files?.[0];
  if (!file) return;
  knowledgeFeedback.classList.remove("error");
  try {
    if (!/\.(md|txt)$/i.test(file.name)) {
      throw new Error("请选择 Markdown（.md）或纯文本（.txt）文件。");
    }
    if (file.size > 400_000) {
      throw new Error("文件不能超过 400 KB；资料正文最多 100,000 个字符。");
    }
    const content = await file.text();
    if (content.length > 100_000) {
      throw new Error("文件正文超过 100,000 个字符，请缩短后再导入。");
    }
    const filename = file.name.replace(/\.(md|txt)$/i, "");
    document.querySelector("#knowledge-content").value = content;
    const titleInput = document.querySelector("#knowledge-title-input");
    if (!titleInput.value.trim()) titleInput.value = filename.slice(0, 300);
    const sourceIdInput = document.querySelector("#knowledge-source-id");
    if (!sourceIdInput.value.trim()) {
      const slug = filename
        .normalize("NFKD")
        .replace(/[\u0300-\u036f]/g, "")
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, "-")
        .replace(/^-|-$/g, "")
        .slice(0, 200);
      sourceIdInput.value = slug || `uploaded-${Date.now()}`;
    }
    knowledgeFeedback.textContent = `已读取 ${file.name}，请补充主题后保存。`;
  } catch (error) {
    knowledgeFeedback.textContent = error.message || "无法读取这个文件。";
    knowledgeFeedback.classList.add("error");
  }
});

async function knowledgeApi(path = "", options = {}) {
  const apiKey = apiKeyInput.value.trim();
  if (!apiKey) throw new Error("请先在下方输入 Household API key。");
  const response = await fetch(`/api/v1/knowledge/documents${path}`, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      "X-API-Key": apiKey,
      ...(options.headers || {}),
    },
  });
  if (response.status === 204) return null;
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(result.detail || `请求失败（HTTP ${response.status}）`);
  return result;
}

function renderKnowledgeDocuments(documents) {
  knowledgeList.replaceChildren();
  if (!documents.length) {
    const empty = document.createElement("p");
    empty.className = "reminder-empty";
    empty.textContent = "资料库还是空的。导入资料后，聊天 Agent 就能按来源检索。";
    knowledgeList.append(empty);
    return;
  }
  for (const knowledgeDocument of documents) {
    const card = document.createElement("article");
    card.className = "reminder-card";
    const details = document.createElement("div");
    details.className = "reminder-details";
    const title = document.createElement("strong");
    title.textContent = knowledgeDocument.title;
    const metadata = document.createElement("span");
    metadata.textContent = `${knowledgeDocument.source_id} · ${knowledgeDocument.topic}${knowledgeDocument.species ? ` · ${knowledgeDocument.species}` : ""} · ${knowledgeDocument.trust_level} · ${knowledgeDocument.chunk_count} 个片段`;
    details.append(title, metadata);
    const actions = document.createElement("div");
    actions.className = "reminder-actions";
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "suggestion";
    remove.dataset.deleteKnowledgeSource = knowledgeDocument.source_id;
    remove.textContent = "删除资料";
    actions.append(remove);
    card.append(details, actions);
    knowledgeList.append(card);
  }
}

async function loadKnowledgeDocuments() {
  knowledgeFeedback.classList.remove("error");
  try {
    const documents = await knowledgeApi();
    renderKnowledgeDocuments(documents);
  } catch (error) {
    knowledgeList.replaceChildren();
    knowledgeFeedback.textContent = error.message || "暂时无法读取资料库。";
    knowledgeFeedback.classList.add("error");
  }
}

knowledgeList.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-delete-knowledge-source]");
  if (!button) return;
  const sourceId = button.dataset.deleteKnowledgeSource;
  if (!window.confirm(`确定删除资料“${sourceId}”及其检索片段吗？`)) return;
  button.disabled = true;
  knowledgeFeedback.classList.remove("error");
  try {
    await knowledgeApi(`/${encodeURIComponent(sourceId)}`, { method: "DELETE" });
    await loadKnowledgeDocuments();
    knowledgeFeedback.textContent = `已删除资料“${sourceId}”。`;
  } catch (error) {
    button.disabled = false;
    knowledgeFeedback.textContent = error.message || "删除资料失败。";
    knowledgeFeedback.classList.add("error");
  }
});

knowledgeForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  knowledgeFeedback.classList.remove("error");
  knowledgeFeedback.textContent = "正在保存资料…";
  knowledgeSubmit.disabled = true;
  try {
    const apiKey = apiKeyInput.value.trim();
    if (!apiKey) throw new Error("请先在下方输入 Household API key。");
    const payload = {
      source_id: document.querySelector("#knowledge-source-id").value.trim(),
      title: document.querySelector("#knowledge-title-input").value.trim(),
      source_type: "owner_document",
      topic: document.querySelector("#knowledge-topic").value.trim(),
      trust_level: "owner_document",
      species: document.querySelector("#knowledge-species").value.trim() || null,
      source_url: document.querySelector("#knowledge-source-url").value.trim() || null,
      content: document.querySelector("#knowledge-content").value.trim(),
    };
    const response = await fetch("/api/v1/knowledge/documents", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-API-Key": apiKey,
      },
      body: JSON.stringify(payload),
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(result.detail || `请求失败（HTTP ${response.status}）`);
    knowledgeFeedback.textContent = `已导入“${result.title}”，切分为 ${result.chunk_count} 个检索片段。可返回聊天并询问相关护理问题。`;
    document.querySelector("#knowledge-content").value = "";
    try {
      renderKnowledgeDocuments(await knowledgeApi());
    } catch {
      knowledgeFeedback.textContent += " 资料已保存，但列表暂时未能刷新。";
    }
  } catch (error) {
    knowledgeFeedback.textContent = error.message || "资料导入失败。";
    knowledgeFeedback.classList.add("error");
  } finally {
    knowledgeSubmit.disabled = false;
  }
});

visitSummaryForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  visitSummaryFeedback.classList.remove("error");
  visitSummaryFeedback.textContent = "正在整理记录…";
  lastVisitSummary = null;
  visitSummaryResult.replaceChildren();
  visitSummarySubmit.disabled = true;
  try {
    const apiKey = apiKeyInput.value.trim();
    if (!apiKey) throw new Error("请先在下方输入 Household API key。");
    const params = new URLSearchParams({
      pet_name: document.querySelector("#summary-pet").value.trim(),
      start: new Date(summaryStartInput.value).toISOString(),
      end: new Date(summaryEndInput.value).toISOString(),
    });
    const response = await fetch(`/api/v1/care-events/visit-summary?${params}`, {
      headers: { "X-API-Key": apiKey },
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(result.detail || `请求失败（HTTP ${response.status}）`);
    if (apiKey !== apiKeyInput.value.trim()) return;
    renderVisitSummary(result, apiKey);
    visitSummaryFeedback.textContent = "摘要只包含已保存的护理记录。";
  } catch (error) {
    visitSummaryFeedback.textContent = error.message || "暂时无法生成摘要。";
    visitSummaryFeedback.classList.add("error");
  } finally {
    visitSummarySubmit.disabled = false;
  }
});

remindersToggle.addEventListener("click", () => {
  if (reminderPanel.hidden) openReminders();
  else closeReminders();
});
document.querySelector("#reminders-close").addEventListener("click", closeReminders);
document.querySelector("[data-open-reminders]").addEventListener("click", openReminders);
reminderPetFilter.addEventListener("change", () => void loadReminders());
reminderSearchInput.addEventListener("input", () => renderReminders(currentReminders));
reminderShowCancelled.addEventListener("change", () => void loadReminders());
reminderStatusFilter.addEventListener("change", () => renderReminders(currentReminders));
reminderSort.addEventListener("change", () => renderReminders(currentReminders));
reminderExport.addEventListener("click", exportRemindersToCalendar);

notificationToggle.addEventListener("click", async () => {
  if (!("Notification" in window)) {
    reminderFeedback.textContent = "当前浏览器不支持桌面通知。";
    return;
  }
  try {
    const pushEnabled = await enablePushNotifications();
    updateNotificationToggle();
    if (Notification.permission === "granted") {
      reminderFeedback.textContent = pushEnabled
        ? "后台提醒已开启；即使关闭聊天页面，到期时也会尝试发送系统通知。"
        : "服务器尚未配置 Web Push。已开启页面内通知；到期时请保持此页面打开。";
      const reminders = await reminderApi(reminderListPath({ filterPet: false, includeCancelled: false }));
      if (!serverPushReady) notifyDueReminders(reminders);
    }
  } catch (error) {
    reminderFeedback.textContent = error.message || "无法开启桌面通知。";
    reminderFeedback.classList.add("error");
  }
});

notificationTest.addEventListener("click", async () => {
  if (!("Notification" in window)) {
    reminderFeedback.textContent = "当前浏览器不支持桌面通知。";
    reminderFeedback.classList.add("error");
    return;
  }
  try {
    const permission = Notification.permission === "default"
      ? await Notification.requestPermission()
      : Notification.permission;
    if (permission !== "granted") {
      throw new Error("通知权限未开启。请允许此网站发送通知后再试。");
    }
    const registration = await navigator.serviceWorker?.ready;
    const options = {
      body: "这是一条测试通知。宠物提醒到期时会通过当前通知设置提醒你。",
      tag: `pet-care-agent-test-${Date.now()}`,
      data: { url: "/app/" },
    };
    if (serverPushReady) {
      const result = await reminderApi("/push-subscriptions/test", { method: "POST" });
      reminderFeedback.classList.remove("error");
      reminderFeedback.textContent = `服务器已向推送服务发送测试通知。${result.message || "请检查系统通知是否弹出。"}`;
    } else if (registration?.showNotification) {
      await registration.showNotification("PetCare Agent 通知测试", options);
      reminderFeedback.classList.remove("error");
      reminderFeedback.textContent = "本地测试通知已弹出；尚未开启服务器 Web Push，后台推送链路尚未测试。";
    } else {
      new Notification("PetCare Agent 通知测试", options);
      reminderFeedback.classList.remove("error");
      reminderFeedback.textContent = "本地测试通知已发送；尚未开启服务器 Web Push，后台推送链路尚未测试。";
    }
  } catch (error) {
    reminderFeedback.textContent = error.message || "发送测试通知失败。请检查浏览器通知权限。";
    reminderFeedback.classList.add("error");
  }
});

notificationDisable.addEventListener("click", async () => {
  try {
    const registration = await navigator.serviceWorker.register("/app/sw.js", { scope: "/app/" });
    const subscription = await registration.pushManager.getSubscription();
    if (!subscription) {
      notificationDisable.hidden = true;
      serverPushReady = false;
      updateNotificationToggle();
      reminderFeedback.textContent = "此浏览器没有有效的后台提醒订阅。";
      return;
    }
    await reminderApi("/push-subscriptions", {
      method: "DELETE",
      body: JSON.stringify({ endpoint: subscription.endpoint }),
    });
    await subscription.unsubscribe();
    serverPushReady = false;
    updateNotificationToggle();
    reminderFeedback.classList.remove("error");
    reminderFeedback.textContent = "已停用此浏览器的后台提醒；家庭内其他设备不受影响。";
  } catch (error) {
    reminderFeedback.textContent = error.message || "停用后台提醒失败。";
    reminderFeedback.classList.add("error");
  }
});

updateNotificationToggle();
void initializePushSubscription();
async function checkDueReminders() {
  if (serverPushReady || !("Notification" in window) || Notification.permission !== "granted") return;
  try {
    const reminders = await reminderApi(reminderListPath({ filterPet: false, includeCancelled: false }));
    notifyDueReminders(reminders);
    if (!reminderPanel.hidden) {
      const visibleReminders = reminderPetFilter.value || reminderShowCancelled.checked
        ? await reminderApi(reminderListPath())
        : reminders;
      renderReminders(visibleReminders);
    }
  } catch {
    // Background checks are best-effort; the reminder panel reports fetch errors.
  }
}
window.setInterval(checkDueReminders, 60_000);
void checkDueReminders();
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") void checkDueReminders();
});

navigator.serviceWorker?.addEventListener("message", (event) => {
  if (event.data?.type === "open-reminders") openReminders();
});

reminderForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  reminderFeedback.classList.remove("error");
  const localDueAt = new Date(reminderDueInput.value);
  if (Number.isNaN(localDueAt.getTime())) {
    reminderFeedback.textContent = "请选择有效的提醒时间。";
    reminderFeedback.classList.add("error");
    return;
  }
  const submitButton = reminderForm.querySelector("button[type='submit']");
  submitButton.disabled = true;
  try {
    const reminder = await reminderApi("", {
      method: "POST",
      body: JSON.stringify({
        pet_name: document.querySelector("#reminder-pet").value.trim(),
        title: document.querySelector("#reminder-title-input").value.trim(),
        due_at: localDueAt.toISOString(),
        recurrence: document.querySelector("#reminder-recurrence").value,
        timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC",
      }),
    });
    reminderForm.reset();
    reminderFeedback.textContent = `已为${reminder.pet_name}创建提醒。`;
    try {
      renderReminders(await reminderApi(reminderListPath()));
    } catch {
      reminderFeedback.textContent += " 列表暂时未能刷新，请稍后重新打开提醒。";
    }
  } catch (error) {
    reminderFeedback.textContent = error.message || "创建提醒失败。";
    reminderFeedback.classList.add("error");
  } finally {
    submitButton.disabled = false;
  }
});

reminderList.addEventListener("click", async (event) => {
  const historyButton = event.target.closest("[data-delivery-history-reminder]");
  if (historyButton) {
    const reminderId = historyButton.dataset.deliveryHistoryReminder;
    if (expandedReminderHistory.has(reminderId)) {
      expandedReminderHistory.delete(reminderId);
      reminderHistoryCache.delete(reminderId);
      renderReminders(currentReminders);
      return;
    }
    expandedReminderHistory.add(reminderId);
    if (!reminderHistoryCache.has(reminderId)) {
      reminderHistoryCache.set(reminderId, { loading: true, items: [] });
      renderReminders(currentReminders);
      try {
        const items = await reminderApi(`/${encodeURIComponent(reminderId)}/history?limit=20`);
        reminderHistoryCache.set(reminderId, { loading: false, items });
      } catch (error) {
        reminderHistoryCache.set(reminderId, { loading: false, items: [], error: error.message || "无法加载发送记录。" });
      }
    }
    renderReminders(currentReminders);
    return;
  }
  const retryButton = event.target.closest("[data-retry-reminder]");
  if (retryButton) {
    retryButton.disabled = true;
    reminderFeedback.classList.remove("error");
    try {
      await reminderApi(`/${encodeURIComponent(retryButton.dataset.retryReminder)}/retry`, {
        method: "POST",
      });
      reminderFeedback.textContent = "已加入推送重试队列，后台会尽快再次发送。";
      try {
        renderReminders(await reminderApi(reminderListPath()));
      } catch {
        reminderFeedback.textContent += " 列表暂时未能刷新，请稍后重新打开提醒。";
      }
    } catch (error) {
      retryButton.disabled = false;
      reminderFeedback.textContent = error.message || "无法重试此提醒。";
      reminderFeedback.classList.add("error");
    }
    return;
  }
  const snoozeButton = event.target.closest("[data-snooze-reminder]");
  if (snoozeButton) {
    snoozeButton.disabled = true;
    reminderFeedback.classList.remove("error");
    const dueAt = new Date();
    if (snoozeButton.dataset.snoozeMinutes) {
      dueAt.setMinutes(dueAt.getMinutes() + Number(snoozeButton.dataset.snoozeMinutes));
    } else {
      dueAt.setDate(dueAt.getDate() + Number(snoozeButton.dataset.snoozeDays || 1));
    }
    try {
      await reminderApi(`/${encodeURIComponent(snoozeButton.dataset.snoozeReminder)}`, {
        method: "PATCH",
        body: JSON.stringify({ due_at: dueAt.toISOString() }),
      });
      reminderFeedback.textContent = snoozeButton.dataset.snoozeMinutes
        ? "提醒已延后1小时。"
        : "提醒已延到明天此时。";
      try {
        renderReminders(await reminderApi(reminderListPath()));
      } catch {
        reminderFeedback.textContent += " 列表暂时未能刷新，请稍后重新打开提醒。";
      }
    } catch (error) {
      snoozeButton.disabled = false;
      reminderFeedback.textContent = error.message || "无法延期此提醒。";
      reminderFeedback.classList.add("error");
    }
    return;
  }
  const completeButton = event.target.closest("[data-complete-reminder]");
  if (completeButton) {
    completeButton.disabled = true;
    reminderFeedback.classList.remove("error");
    const completingReminder = currentReminders.find(
      (item) => item.id === completeButton.dataset.completeReminder,
    );
    try {
      await reminderApi(`/${encodeURIComponent(completeButton.dataset.completeReminder)}/complete`, {
        method: "POST",
      });
      reminderFeedback.textContent = ["daily", "weekly"].includes(completingReminder?.recurrence)
        ? "循环提醒已完成，后续提醒已停止。"
        : "提醒已标记为完成。";
      try {
        renderReminders(await reminderApi(reminderListPath()));
      } catch {
        reminderFeedback.textContent += " 列表暂时未能刷新，请稍后重新打开提醒。";
      }
    } catch (error) {
      completeButton.disabled = false;
      reminderFeedback.textContent = error.message || "无法完成此提醒。";
      reminderFeedback.classList.add("error");
    }
    return;
  }
  const renameButton = event.target.closest("[data-rename-reminder]");
  if (renameButton) {
    const reminder = currentReminders.find((item) => item.id === renameButton.dataset.renameReminder);
    const card = renameButton.closest(".reminder-card");
    if (reminder && card) renderReminderTitleEditor(card, reminder);
    return;
  }
  const rescheduleButton = event.target.closest("[data-reschedule-reminder]");
  if (rescheduleButton) {
    const reminder = currentReminders.find((item) => item.id === rescheduleButton.dataset.rescheduleReminder);
    const card = rescheduleButton.closest(".reminder-card");
    if (reminder && card) renderReminderEditor(card, reminder);
    return;
  }
  if (event.target.closest("[data-cancel-reminder-edit]")) {
    renderReminders(currentReminders);
    return;
  }
  const button = event.target.closest("[data-cancel-reminder]");
  if (!button) return;
  button.disabled = true;
  reminderFeedback.classList.remove("error");
  const cancellingReminder = currentReminders.find(
    (item) => item.id === button.dataset.cancelReminder,
  );
  try {
    await reminderApi(`/${encodeURIComponent(button.dataset.cancelReminder)}/cancel`, {
      method: "POST",
    });
    reminderFeedback.textContent = ["daily", "weekly"].includes(cancellingReminder?.recurrence)
      ? "循环提醒已取消，后续提醒已停止。"
      : "提醒已取消。";
    try {
      renderReminders(await reminderApi(reminderListPath()));
    } catch {
      reminderFeedback.textContent += " 列表暂时未能刷新，请稍后重新打开提醒。";
    }
  } catch (error) {
    button.disabled = false;
    reminderFeedback.textContent = error.message || "取消提醒失败。";
    reminderFeedback.classList.add("error");
  }
});

reminderList.addEventListener("submit", async (event) => {
  const titleForm = event.target.closest("[data-reminder-title-form]");
  if (titleForm) {
    event.preventDefault();
    const reminderId = titleForm.dataset.reminderTitleForm;
    const title = titleForm.querySelector('input[name="title"]').value.trim();
    const saveButton = titleForm.querySelector('button[type="submit"]');
    if (!title) {
      reminderFeedback.textContent = "提醒内容不能为空。";
      reminderFeedback.classList.add("error");
      return;
    }
    saveButton.disabled = true;
    reminderFeedback.classList.remove("error");
    reminderFeedback.textContent = "正在更新提醒内容…";
    try {
      await reminderApi(`/${encodeURIComponent(reminderId)}/title`, {
        method: "PATCH",
        body: JSON.stringify({ title }),
      });
      reminderFeedback.textContent = "提醒内容已更新。";
      try {
        renderReminders(await reminderApi(reminderListPath()));
      } catch {
        reminderFeedback.textContent += " 列表暂时未能刷新，请稍后重新打开提醒。";
      }
    } catch (error) {
      saveButton.disabled = false;
      reminderFeedback.textContent = error.message || "更新提醒内容失败。";
      reminderFeedback.classList.add("error");
    }
    return;
  }
  const form = event.target.closest("[data-reminder-edit-form]");
  if (!form) return;
  event.preventDefault();
  const reminderId = form.dataset.reminderEditForm;
  const input = form.querySelector('input[name="due_at"]');
  const dueAt = new Date(input.value);
  if (Number.isNaN(dueAt.getTime()) || dueAt <= new Date()) {
    reminderFeedback.textContent = "请选择一个未来的提醒时间。";
    reminderFeedback.classList.add("error");
    return;
  }
  const saveButton = form.querySelector('button[type="submit"]');
  saveButton.disabled = true;
  reminderFeedback.classList.remove("error");
  reminderFeedback.textContent = "正在更新提醒时间…";
  try {
    await reminderApi(`/${encodeURIComponent(reminderId)}`, {
      method: "PATCH",
      body: JSON.stringify({
        due_at: dueAt.toISOString(),
        timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC",
      }),
    });
    reminderFeedback.textContent = "提醒时间已更新。";
    try {
      renderReminders(await reminderApi(reminderListPath()));
    } catch {
      reminderFeedback.textContent += " 列表暂时未能刷新，请稍后重新打开提醒。";
    }
  } catch (error) {
    saveButton.disabled = false;
    reminderFeedback.textContent = error.message || "更新提醒时间失败。";
    reminderFeedback.classList.add("error");
  }
});

document.querySelectorAll(
  ".suggestion:not([data-open-reminders]):not([data-open-knowledge]):not([data-open-visit-summary]):not([data-open-pets]):not([data-open-care-events])",
).forEach((button) => {
  button.addEventListener("click", () => {
    messageInput.value = button.dataset.prompt || "";
    messageInput.focus();
  });
});
