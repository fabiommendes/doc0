/* doc0 theme. Vanilla JS, works from file://. Pages are readable without it.
 *
 * - theme toggle (light/dark, remembered in localStorage)
 * - navigation drawer on narrow screens
 * - sidebar filter over modules and their documented objects (doc0-index.js)
 * - "On this page" outline that tracks the section in view
 * - long values of autodata/attributes folded into <details>
 */
(function () {
  "use strict";

  var root = document.documentElement;
  var base = root.getAttribute("data-content_root") || "";

  /* ---------------------------------------------------------- theme */

  var STORAGE_KEY = "doc0-theme";

  function syncToggles() {
    var dark = root.getAttribute("data-theme") === "dark";
    var label = dark ? "Switch to light theme" : "Switch to dark theme";
    document.querySelectorAll(".theme-toggle").forEach(function (button) {
      button.setAttribute("aria-label", label);
      button.setAttribute("title", label);
    });
  }

  document.querySelectorAll(".theme-toggle").forEach(function (button) {
    button.addEventListener("click", function () {
      var next = root.getAttribute("data-theme") === "dark" ? "light" : "dark";
      root.setAttribute("data-theme", next);
      try { localStorage.setItem(STORAGE_KEY, next); } catch (e) { /* storage blocked */ }
      syncToggles();
    });
  });

  // Follow the system setting until the reader picks one.
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", function (event) {
    var stored = null;
    try { stored = localStorage.getItem(STORAGE_KEY); } catch (e) { /* ignore */ }
    if (stored !== "light" && stored !== "dark") {
      root.setAttribute("data-theme", event.matches ? "dark" : "light");
      syncToggles();
    }
  });
  syncToggles();

  /* ------------------------------------------------------ nav drawer */

  var navToggle = document.querySelector(".nav-toggle");
  var sidebar = document.getElementById("sidebar");

  function setNav(open) {
    document.body.classList.toggle("nav-open", open);
    if (navToggle) navToggle.setAttribute("aria-expanded", String(open));
    if (open && sidebar) {
      var first = sidebar.querySelector("input, a");
      if (first) first.focus();
    }
  }

  if (navToggle) {
    navToggle.addEventListener("click", function () {
      setNav(!document.body.classList.contains("nav-open"));
    });
  }
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && document.body.classList.contains("nav-open")) {
      setNav(false);
      if (navToggle) navToggle.focus();
    }
  });
  document.addEventListener("click", function (event) {
    if (!document.body.classList.contains("nav-open")) return;
    if (sidebar.contains(event.target) || navToggle.contains(event.target)) return;
    setNav(false);
  });

  // The current page's link stands for "you are here" to assistive tech too.
  document.querySelectorAll(".guides a.current").forEach(function (link) {
    link.setAttribute("aria-current", "page");
  });

  /* ---------------------------------------------------------- filter */

  var MAX_HITS = 8;
  var filter = document.getElementById("filter");
  var moduleList = document.querySelector(".modules");
  var fullText = document.querySelector(".filter-fulltext");
  var searchUrl = filter && filter.closest(".filter").getAttribute("data-search-url");

  function highlight(text, query) {
    var at = text.toLowerCase().indexOf(query);
    var frag = document.createDocumentFragment();
    if (at < 0) { frag.append(text); return frag; }
    var mark = document.createElement("mark");
    mark.textContent = text.slice(at, at + query.length);
    frag.append(text.slice(0, at), mark, text.slice(at + query.length));
    return frag;
  }

  function hitItem(uri, item, query) {
    var li = document.createElement("li");
    var a = document.createElement("a");
    a.href = base + uri + "#" + item[2];
    var code = document.createElement("code");
    code.append(highlight(item[0], query));
    var kind = document.createElement("span");
    kind.className = "hit-kind";
    kind.textContent = item[1];
    a.append(code, kind);
    li.append(a);
    return li;
  }

  function runFilter() {
    var index = window.DOC0_INDEX || {};
    var query = filter.value.trim().toLowerCase();
    var shown = 0;
    moduleList.querySelectorAll(":scope > li").forEach(function (item) {
      var name = item.getAttribute("data-module");
      var old = item.querySelector(".hits");
      if (old) old.remove();
      if (!query) { item.hidden = false; shown++; return; }

      var entry = index[name] || { uri: "", items: [] };
      var hits = entry.items.filter(function (value) {
        return value[0].toLowerCase().indexOf(query) >= 0;
      });
      var moduleHit = name.toLowerCase().indexOf(query) >= 0;
      item.hidden = !moduleHit && hits.length === 0;
      if (item.hidden) return;
      shown++;
      if (!hits.length) return;

      var list = document.createElement("ul");
      list.className = "hits";
      hits.slice(0, MAX_HITS).forEach(function (value) {
        list.append(hitItem(entry.uri, value, query));
      });
      if (hits.length > MAX_HITS) {
        var more = document.createElement("li");
        more.className = "filter-empty";
        more.textContent = "+" + (hits.length - MAX_HITS) + " more";
        list.append(more);
      }
      item.append(list);
    });

    document.querySelector(".modules-empty").hidden = shown > 0 || !query;
    if (fullText) {
      fullText.hidden = !query || !searchUrl;
      if (!fullText.hidden) {
        var link = fullText.querySelector("a");
        link.href = searchUrl + "?q=" + encodeURIComponent(filter.value.trim());
        link.textContent = "Search the full text for “" + filter.value.trim() + "”";
      }
    }
  }

  if (filter && moduleList) {
    filter.addEventListener("input", runFilter);
    filter.addEventListener("keydown", function (event) {
      if (event.key === "Escape") { filter.value = ""; runFilter(); }
      if (event.key === "Enter") {
        var first = moduleList.querySelector(
          ":scope > li:not([hidden]) .hits a, :scope > li:not([hidden]) > a"
        );
        if (first) first.click();
        else if (fullText && !fullText.hidden) fullText.querySelector("a").click();
      }
    });
    document.addEventListener("keydown", function (event) {
      var tag = (event.target.tagName || "").toLowerCase();
      if (event.key === "/" && tag !== "input" && tag !== "textarea") {
        event.preventDefault();
        if (window.matchMedia("(max-width: 759px)").matches) setNav(true);
        filter.focus();
      }
    });
  }

  /* --------------------------------------------------------- outline */

  var links = Array.prototype.slice.call(document.querySelectorAll(".outline a[href^='#']"));
  var targets = links.map(function (a) {
    // The page title links to "#": its target is the top of the page.
    return a.hash.length > 1
      ? document.getElementById(decodeURIComponent(a.hash.slice(1)))
      : document.querySelector(".doc h1");
  });
  var currentLink = null;
  var ticking = false;

  function updateOutline() {
    ticking = false;
    var line = 80;
    var index = 0;
    for (var i = 0; i < targets.length; i++) {
      if (targets[i] && targets[i].getBoundingClientRect().top <= line) index = i;
    }
    var atBottom = window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 2;
    if (atBottom) {
      // Pick the last target that is visible at all.
      for (var j = targets.length - 1; j >= 0; j--) {
        if (targets[j] && targets[j].getBoundingClientRect().top < window.innerHeight) { index = j; break; }
      }
    }
    var link = links[index];
    if (link === currentLink) return;
    if (currentLink) { currentLink.classList.remove("is-current"); currentLink.removeAttribute("aria-current"); }
    currentLink = link;
    if (!link) return;
    link.classList.add("is-current");
    link.setAttribute("aria-current", "location");

    var box = link.closest(".outline");
    var top = link.offsetTop - box.offsetTop;
    if (top < box.scrollTop + 40 || top > box.scrollTop + box.clientHeight - 40) {
      box.scrollTop = top - box.clientHeight / 3;
    }
  }

  if (links.length) {
    window.addEventListener("scroll", function () {
      if (!ticking) { ticking = true; requestAnimationFrame(updateOutline); }
    }, { passive: true });
    window.addEventListener("resize", updateOutline);
    updateOutline();
  }

  /* ------------------------------------------------------ long values */

  var LONG_VALUE = 60;

  // Sphinx writes the value of autodata/attributes as a span.property starting
  // with "=". Fold the long ones: a one-line preview and a <details>
  // with the whole value, which works with keyboard and touch (unlike title).
  document.querySelectorAll("dl.py.data > dt .property, dl.py.attribute > dt .property")
    .forEach(function (property) {
      var text = property.textContent.replace(/\s+/g, " ").trim();
      if (text.charAt(0) !== "=") return;
      var value = text.slice(1).trim();
      if (value.length <= LONG_VALUE) return;

      var details = document.createElement("details");
      details.className = "repr";
      var summary = document.createElement("summary");
      var short = document.createElement("span");
      short.className = "repr-short";
      short.textContent = value;
      var more = document.createElement("span");
      more.className = "repr-more";
      more.textContent = "full value";
      summary.append(short, more);
      var full = document.createElement("pre");
      full.textContent = property.textContent.replace(/^\s*=\s*/, "");
      details.append(summary, full);

      property.textContent = " = ";
      property.append(details);
    });
})();
