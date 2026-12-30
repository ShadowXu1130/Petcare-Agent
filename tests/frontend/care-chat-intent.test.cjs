const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { test } = require("node:test");
const vm = require("node:vm");

const context = vm.createContext({});
vm.runInContext(readFileSync("frontend/care-chat-intent.js", "utf8"), context);

test("only explicit approval controls bypass the agent", () => {
  for (const message of ["Mochi现在怎么样", "我现在在武汉市武昌区", "mo chi", "是", "yes", "帮Mochi记录喂了一包猫粮", "怎么取消"]) {
    assert.equal(context.isCareApprovalCommand(message), false, message);
  }
  for (const message of ["确认保存", "取消", "仍然保存", " save anyway "]) {
    assert.equal(context.isCareApprovalCommand(message), true, message);
  }
});
