(([selector, action, label, cue, chatLabel, generic]) => {
  const candidates = Array.from(document.querySelectorAll(selector)).filter(el => {
    if (!el.getClientRects().length || el.matches(":disabled, [aria-disabled=true]")) return false;
    if (el.closest('[inert], [aria-hidden="true"], [aria-disabled="true"], [aria-readonly="true"]')) return false;
    const style = getComputedStyle(el);
    if (style.visibility !== "visible" || style.opacity === "0") return false;
    if (action === "click") return !label || el.textContent.trim() === label;
    if (el.readOnly || (!el.isContentEditable && !el.matches("textarea, input[type=text]"))) return false;
    const name = ["aria-label", "placeholder", "data-placeholder", "id"]
      .map(key => el.getAttribute(key) || "").join(" ");
    if (/search|terminal|monaco|搜索|查找|终端|代码编辑器/i.test(name + " " + el.className)) return false;
    if (chatLabel) return name.toLowerCase().includes(chatLabel.toLowerCase());
    return !generic || /chat|composer|prompt|ask (?:anything|agent|codex)|message|聊天|对话|消息|和 Codex 一起工作/i.test(name);
  });
  if (candidates.length !== 1) return false;
  const el = candidates[0];
  if (action === "click") {
    el.click();
    return true;
  }
  const text = () => el.isContentEditable ? el.textContent : el.value;
  if (action === "focus" && !text()) el.focus();
  return document.activeElement === el && text() === cue;
})
