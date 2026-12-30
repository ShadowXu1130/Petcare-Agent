function vetSearchIntent(message, now = new Date()) {
  const timeZone = "Asia/Shanghai";
  const todayLabel = new Intl.DateTimeFormat("zh-CN", { timeZone, weekday: "short" }).format(now);
  const weekdays = [
    ["monday", "周一"], ["tuesday", "周二"], ["wednesday", "周三"],
    ["thursday", "周四"], ["friday", "周五"], ["saturday", "周六"], ["sunday", "周日"],
  ];
  let region = "";
  let landmark = "";
  const clauses = message
    .replace(/(?:我现在|我目前|我们|我和[^，,。；;！？?\n]{1,20}?|宠物诊所|宠物医院|宠物店)\s*(?=在|位于)/g, "，")
    .split(/[，,。；;！？?\n]/);
  for (const clause of clauses) {
    const text = clause.trim().replace(/^(?:(?:请问|请|帮我|给我|想|找一下|查一下|查询|查找|找|查|看看|我住在|我在|位于|在|今天|今日|现在)\s*)+/, "");
    const match = text.match(/^(\d{6}(?!\d)|[\p{Script=Han}]{2,8}?市(?:[\p{Script=Han}]{1,8}?[区县])?|[\p{Script=Han}]{2,8}?[区县])/u);
    if (!match || /附近|周边|宠物|诊所|有没有|小区/.test(match[1])) continue;
    region = match[1];
    landmark = text.slice(match[0].length).match(/^\s*([\p{Script=Han}]{2,20}?)(?:附近|周边)/u)?.[1] || "";
    break;
  }
  const normalized = message.replace(/星期|礼拜/g, "周").replace(/周天/g, "周日");
  const mentioned = weekdays.filter(([, label]) => normalized.includes(label));
  let day = "any";
  if (/周末|周六.{0,4}周日/.test(normalized)) day = "weekend";
  else if (mentioned.length === 1) day = mentioned[0][0];
  else if (/还开门|还在营业|还营业|(?:有没有|有没|哪些|哪家|找).{0,6}(?:开门|在营业|营业中)|(?:现在|此刻).{0,15}(?:开门|营业)/.test(normalized) &&
      !/明天|后天|下周/.test(normalized)) day = "open_now";
  else if (/今天|今日/.test(normalized)) day = "today";
  return { region, landmark, day, weekdays, todayLabel };
}

function resolveVetSearchContext(message, { pets = [], turns = [] } = {}) {
  const intent = vetSearchIntent(message);
  const previousLocation = turns
    .map((turn) => turn.map_query || vetSearchIntent(turn.message))
    .find((location) => location.region);
  if (!intent.region && previousLocation) {
    intent.region = previousLocation.region;
    const landmark = message.match(/(?:^|[，,。])\s*(?:帮我找|找|在)?([\p{Script=Han}]{2,20}(?:地铁站|火车站|商场))\s*(?:附近|周边)/u)?.[1];
    intent.landmark = landmark || previousLocation.landmark || "";
  }

  let pet = "";
  let ambiguous = false;
  for (const turn of [{ message }, ...turns]) {
    if (turn.map_query) {
      const saved = pets.find(({ id }) => id === turn.map_query.pet_id);
      pet = saved ? `pet:${saved.id}` : turn.map_query.species || "";
      break;
    }
    const mentioned = pets.filter(({ name }) => {
      const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      const left = /^[a-z0-9]/i.test(name) ? "(?<![a-z0-9_])" : "";
      const right = /[a-z0-9]$/i.test(name) ? "(?![a-z0-9_])" : "";
      return Boolean(name) && new RegExp(left + escaped + right, "i").test(turn.message);
    });
    const cat = /猫|\bcats?\b/i.test(turn.message);
    const dog = /狗|犬|\bdogs?\b/i.test(turn.message);
    if (mentioned.length > 1 || (cat && dog)) {
      ambiguous = true;
      break;
    }
    if (mentioned.length === 1) {
      pet = `pet:${mentioned[0].id}`;
      break;
    }
    if (cat || dog) {
      pet = cat ? "cat" : "dog";
      break;
    }
  }
  const shopNeed = /猫粮|狗粮|犬粮|罐头|宠物食品/.test(message) ? "food"
    : /洗澡|洗护|美容/.test(message) ? "grooming"
    : /猫砂|用品|玩具/.test(message) ? "supplies" : "";
  return { ...intent, pet, ambiguous, shopNeed };
}
