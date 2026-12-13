module.exports = () => {
  let node,
    x = 1780,
    y = 830;
  const paint = () => {
    if (!document.body) return requestAnimationFrame(paint);
    const dialog = document.querySelector("dialog[open]");
    if (!node || !node.isConnected) {
      node = document.createElement("div");
      node.id = "film-recording-cursor";
      node.setAttribute("aria-hidden", "true");
      node.style.cssText =
        "width:24px;height:30px;pointer-events:none;z-index:2147483647;filter:drop-shadow(0 1px 1px #0007)";
      node.innerHTML =
        '<svg width="24" height="30" viewBox="0 0 26 32"><path d="M2 1L2 25L8.6 18.7L13.4 30L18.4 27.7L13.4 16.8L23 16.8Z" fill="white" stroke="#1b1b20" stroke-width="1.8" stroke-linejoin="round"/></svg>';
    }
    const parent = dialog || document.body;
    if (node.parentNode !== parent) parent.append(node);
    const rect = dialog?.getBoundingClientRect(),
      px = dialog ? x - rect.left + dialog.scrollLeft : x,
      py = dialog ? y - rect.top + dialog.scrollTop : y;
    node.style.position = dialog ? "absolute" : "fixed";
    if (node.style.left !== px + "px") node.style.left = px + "px";
    if (node.style.top !== py + "px") node.style.top = py + "px";
    requestAnimationFrame(paint);
  };
  addEventListener(
    "mousemove",
    (e) => {
      x = e.clientX;
      y = e.clientY;
    },
    true,
  );
  requestAnimationFrame(paint);
};
