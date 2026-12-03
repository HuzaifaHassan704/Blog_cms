// Runs in <head> before the page is painted, so a saved choice never flashes the wrong theme.
(function () {
  try {
    var saved = localStorage.getItem("theme");
    if (saved === "dark" || saved === "light") document.documentElement.setAttribute("data-theme", saved);
  } catch (e) {}
})();
