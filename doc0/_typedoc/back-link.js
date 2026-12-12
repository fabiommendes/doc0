// The link back to the site, at the top of the TypeDoc sidebar.
//
// The same file is loaded by pages of any depth, and under a prefix only
// known here (Read the Docs). TypeDoc tells each page the path to the root of
// its output, api/ts/, in <html data-base>, so the site root is two levels
// above it. A page without a sidebar gets no link.
(function () {
  function addLink() {
    var menu = document.querySelector(".site-menu");
    var base = document.documentElement.dataset.base;
    if (!menu || base === undefined) return;
    var tsRoot = new URL(base, window.location.href);
    var back = document.createElement("div");
    back.className = "doc0-back";
    var link = document.createElement("a");
    link.href = new URL("../../index.html", tsRoot).href;
    link.textContent = "← Back to docs";
    back.appendChild(link);
    menu.prepend(back);
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", addLink);
  } else {
    addLink();
  }
})();
