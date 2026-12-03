// Small progressive enhancements. The site works without JavaScript.
document.addEventListener("DOMContentLoaded", () => {
  // Show UTC times in the visitor's own time zone.
  document.querySelectorAll("time[data-local]").forEach((el) => {
    const d = new Date(el.getAttribute("datetime"));
    if (!isNaN(d)) {
      el.textContent = d.toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
    }
  });

  // The post form sends the browser's UTC offset so scheduled times are read in the author's time zone.
  document.querySelectorAll("input[name=tz_offset]").forEach((input) => {
    input.value = String(new Date().getTimezoneOffset());
  });
  document.querySelectorAll("input[data-utc]").forEach((input) => {
    const d = new Date(input.dataset.utc + "Z");
    if (!isNaN(d)) {
      input.value = new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
    }
  });

  // Ask before destructive actions.
  document.querySelectorAll("form[data-confirm]").forEach((form) => {
    form.addEventListener("submit", (event) => {
      if (!window.confirm(form.dataset.confirm)) event.preventDefault();
    });
  });

  // "Select all" checkbox for the comment queue.
  document.querySelectorAll("input[data-select-all]").forEach((box) => {
    box.addEventListener("change", () => {
      document.querySelectorAll("input[name=ids]").forEach((c) => (c.checked = box.checked));
    });
  });

  const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  // Page-leave animation for browsers without cross-page View Transitions (those animate on their own).
  if (!calm && !("onpageswap" in window)) {
    document.addEventListener("click", (event) => {
      const link = event.target.closest && event.target.closest("a[href]");
      if (!link || event.defaultPrevented || event.button !== 0) return;
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      if (link.target && link.target !== "_self") return;
      if (link.hasAttribute("download")) return;
      const url = new URL(link.href, location.href);
      if (url.origin !== location.origin) return;
      if (url.pathname === location.pathname && url.search === location.search) return; // #anchor / same page
      if (/\.(xml|csv|txt)$/.test(url.pathname) || /^\/(static|uploads)\//.test(url.pathname)) return;
      event.preventDefault();
      document.body.classList.add("page-leaving");
      setTimeout(() => { location.href = url.href; }, 220);
    });
    // Coming back with the Back button: undo the leaving state.
    window.addEventListener("pageshow", (event) => {
      if (event.persisted) document.body.classList.remove("page-leaving");
    });
  }

  // Night mode: remembers the choice, animates the switch with a circular reveal from the button.
  const toggle = document.getElementById("theme-toggle");
  if (toggle) {
    const root = document.documentElement;
    const systemDark = window.matchMedia("(prefers-color-scheme: dark)");
    const isDark = () =>
      root.dataset.theme ? root.dataset.theme === "dark" : systemDark.matches;
    const sync = () => {
      toggle.setAttribute("aria-label", isDark() ? "Switch to day mode" : "Switch to night mode");
      toggle.setAttribute("aria-pressed", String(isDark()));
    };
    const apply = (theme) => {
      root.dataset.theme = theme;
      try { localStorage.setItem("theme", theme); } catch (e) {}
      sync();
    };
    toggle.hidden = false;
    sync();
    toggle.addEventListener("click", () => {
      const next = isDark() ? "light" : "dark";
      if (calm) return apply(next);
      if (document.startViewTransition) {
        const r = toggle.getBoundingClientRect();
        const x = r.left + r.width / 2, y = r.top + r.height / 2;
        const radius = Math.hypot(Math.max(x, innerWidth - x), Math.max(y, innerHeight - y));
        root.classList.add("theme-switching");
        const transition = document.startViewTransition(() => apply(next));
        transition.finished.finally(() => root.classList.remove("theme-switching"));
        transition.ready.then(() =>
          root.animate(
            { clipPath: [`circle(0px at ${x}px ${y}px)`, `circle(${radius}px at ${x}px ${y}px)`] },
            { duration: 650, easing: "cubic-bezier(.4, 0, .2, 1)", pseudoElement: "::view-transition-new(root)" }
          )
        ).catch(() => {});
      } else {
        root.classList.add("theme-anim");
        apply(next);
        setTimeout(() => root.classList.remove("theme-anim"), 600);
      }
    });
    // Follow the system setting live, unless the visitor made their own choice.
    systemDark.addEventListener("change", () => {
      let saved = null;
      try { saved = localStorage.getItem("theme"); } catch (e) {}
      if (!saved) sync();
    });
  }

  // Dashboard numbers count up from zero.
  if (!calm) {
    document.querySelectorAll(".card .n").forEach((el) => {
      const target = parseInt(el.textContent, 10);
      if (isNaN(target) || target < 1) return;
      const start = performance.now();
      const duration = 700;
      const tick = (now) => {
        const t = Math.min((now - start) / duration, 1);
        el.textContent = String(Math.round(target * (1 - Math.pow(1 - t, 3))));
        if (t < 1) requestAnimationFrame(tick);
      };
      el.textContent = "0";
      requestAnimationFrame(tick);
    });
  }

  // Reading-progress bar on post pages.
  const article = document.querySelector("article.post");
  if (article && !calm) {
    const bar = document.createElement("div");
    bar.id = "read-progress";
    document.body.appendChild(bar);
    const update = () => {
      const rect = article.getBoundingClientRect();
      const total = rect.height - window.innerHeight * 0.6;
      const done = Math.min(Math.max(-rect.top / Math.max(total, 1), 0), 1);
      bar.style.width = done * 100 + "%";
    };
    window.addEventListener("scroll", update, { passive: true });
    update();
  }

  // Back-to-top button once the page is scrolled.
  if (document.body.scrollHeight > window.innerHeight * 2) {
    const top = document.createElement("button");
    top.id = "to-top";
    top.type = "button";
    top.setAttribute("aria-label", "Back to top");
    top.textContent = "\u2191";
    top.addEventListener("click", () => window.scrollTo({ top: 0, behavior: calm ? "auto" : "smooth" }));
    document.body.appendChild(top);
    window.addEventListener(
      "scroll",
      () => top.classList.toggle("show", window.scrollY > 500),
      { passive: true }
    );
  }
});
