const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { test } = require("node:test");
const vm = require("node:vm");

const context = vm.createContext({});
vm.runInContext(readFileSync("frontend/vet-search-intent.js", "utf8"), context);
const cases = [
  ["今天有没有还开门的宠物诊所，在武汉市武昌区", "武汉市武昌区", "", "open_now"],
  ["武昌区今天有哪些宠物店营业？", "武昌区", "", "today"],
  ["请帮我找武汉市洪山区龙湖天街附近周日营业的宠物店", "武汉市洪山区", "龙湖天街", "sunday"],
  ["帮我找附近周末营业的宠物医院", "", "", "weekend"],
  ["查420106的宠物诊所", "420106", "", "any"],
];
for (const [message, region, landmark, day] of cases) {
  test(message, () => {
    const actual = context.vetSearchIntent(message);
    assert.equal(actual.region, region);
    assert.equal(actual.landmark, landmark);
    assert.equal(actual.day, day);
  });
}
test("today label changes at midnight in Beijing time", () => {
  assert.equal(context.vetSearchIntent("今天", new Date("2026-12-15T15:59:00Z")).todayLabel, "周二");
  assert.equal(context.vetSearchIntent("今天", new Date("2026-12-15T16:00:00Z")).todayLabel, "周三");
});

const pets = [
  { id: "cat-id", name: "Mochi", species: "cat" },
  { id: "dog-id", name: "Milo", species: "dog" },
];
const turns = [
  { message: "我和Mochi现在在武汉市武昌区" },
  { message: "武汉市武昌区楚河汉街附近" },
];

test("a place search reuses the pet and most recent region in the same chat", () => {
  const result = context.resolveVetSearchContext("附近有没有开门的诊所？", { pets, turns });
  assert.equal(result.pet, "pet:cat-id");
  assert.equal(result.region, "武汉市武昌区");
  assert.equal(result.day, "open_now");
});

test("a changed district drops the old landmark and an explicit pet takes precedence", () => {
  const result = context.resolveVetSearchContext("找武汉市洪山区适合Milo的宠物店洗澡", {
    pets,
    turns: [{ message: "", map_query: { region: "武汉市武昌区", landmark: "楚河汉街", pet_id: "cat-id" } }],
  });
  assert.equal(result.pet, "pet:dog-id");
  assert.equal(result.region, "武汉市洪山区");
  assert.equal(result.landmark, "");
  assert.equal(result.shopNeed, "grooming");
});

test("a new chat has no inferred location or pet and multi-pet chats require a choice", () => {
  const result = context.resolveVetSearchContext("找附近的宠物店", { pets });
  assert.equal(result.pet, "");
  assert.equal(result.region, "");
  const ambiguous = context.resolveVetSearchContext("找附近的宠物店", {
    pets, turns: [{ message: "Mochi和Milo都要洗澡" }],
  });
  assert.equal(ambiguous.pet, "");
  assert.equal(ambiguous.ambiguous, true);
  assert.equal(context.resolveVetSearchContext("找附近卖猫粮的宠物店", { pets }).pet, "cat");
  assert.equal(context.resolveVetSearchContext("找 Milos 附近的宠物店", { pets }).pet, "");
});
