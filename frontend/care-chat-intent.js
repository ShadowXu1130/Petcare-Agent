function isCareApprovalCommand(message) {
  return /^(?:确认保存|取消|不保存|仍然保存|还是保存|继续保存|确认仍然保存|confirm save|cancel|save anyway|save duplicate)$/i.test(message.trim());
}
