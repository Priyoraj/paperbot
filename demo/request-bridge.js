// Demo only: scripts/build_demo.py adds this to PaperBot's request page. The request goes to
// the demo PaperBot on the page around this one, not to Gmail, Outlook or a mail app.
(function () {
  const framed = window.parent !== window;
  const send = document.querySelector(".send");
  const hint = send.nextElementSibling;
  if (!framed) {
    send.innerHTML = '<a href="./">Open the PaperBot demo</a>';
    hint.textContent = "This page is part of PaperBot's live demo and sends nothing on its own.";
    return;
  }
  const button = document.createElement("button");
  button.className = "primary";
  button.dataset.via = "demo";       // render() enables it once there is something to send
  button.textContent = "Send to the demo PaperBot";
  button.disabled = true;
  send.replaceChildren(button);
  hint.textContent = "In this demo the email goes to the demo PaperBot on this page, " +
                     "not to a real mailbox.";

  button.addEventListener("click", () => {
    const ready = items.filter(it => it.state !== "bad" && it.state !== "choose" && it.state !== "wait");
    if (!ready.length) return;
    window.parent.postMessage({ type: "paperbot-request", subject: CONFIG.subject, body: body() },
                              location.origin);
    saveHistory(ready.map(line1));
    $("status").textContent = "Sent. PaperBot answers it in part 2 of this page.";
  });

  window.addEventListener("message", (e) => {
    if (e.origin !== location.origin || e.source !== window.parent) return;
    if (e.data && e.data.type === "paperbot-fill") {
      $("input").value = e.data.text;
      $("check").click();
    }
  });

  // The page around this one sizes the frame to fit, so there is no second scroll bar.
  const tell = () => window.parent.postMessage(
    { type: "paperbot-height", height: document.documentElement.scrollHeight }, location.origin);
  new ResizeObserver(tell).observe(document.body);
  tell();
})();
