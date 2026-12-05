(function () {
  try {
    var params = new URLSearchParams(window.location.search);
    var urlTheme = params.get("theme");
    var theme;
    if (urlTheme === "white" || urlTheme === "light") {
      theme = "light";
    } else if (urlTheme === "black" || urlTheme === "dark") {
      theme = "dark";
    } else {
      var stored = localStorage.getItem("lavender.theme");
      theme = stored === "light" || stored === "white" ? "light" : "dark";
    }
    var root = document.documentElement;
    root.dataset.theme = theme;
    root.classList.toggle("dark", theme === "dark");
    root.classList.toggle("light", theme === "light");
    var colorTheme = localStorage.getItem("lavender.colorTheme") || "default";
    root.dataset.colorTheme = colorTheme;
    var cachedBg = colorTheme !== "default" ? localStorage.getItem("lavender.colorThemeBg") : null;
    if (cachedBg) {
      root.style.setProperty("--background", cachedBg);
    }
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", cachedBg || (theme === "light" ? "#ffffff" : "#1b1e28"));
  } catch (_) {
    document.documentElement.dataset.theme = "dark";
    document.documentElement.classList.add("dark");
  }
})();
