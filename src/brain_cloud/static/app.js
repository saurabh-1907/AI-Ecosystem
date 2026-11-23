// Progressive enhancement only: every page works without JavaScript.
(function () {
  document.addEventListener("click", function (e) {
    var copy = e.target.closest("[data-copy]");
    if (copy) {
      var src = document.getElementById(copy.getAttribute("data-copy"));
      if (src && navigator.clipboard) {
        navigator.clipboard.writeText(src.value || src.textContent.trim()).then(function () {
          var old = copy.textContent;
          copy.textContent = "Copied";
          setTimeout(function () { copy.textContent = old; }, 1500);
        });
      }
      e.preventDefault();
    }
    var toggle = e.target.closest("[data-toggle]");
    if (toggle) {
      var el = document.getElementById(toggle.getAttribute("data-toggle"));
      if (el) el.classList.toggle("open");
      e.preventDefault();
    }
  });
  document.addEventListener("submit", function (e) {
    var msg = e.target.getAttribute("data-confirm");
    if (msg && !window.confirm(msg)) e.preventDefault();
  });
  document.addEventListener("change", function (e) {
    if (e.target.matches("[data-autosubmit]")) e.target.form.submit();
  });
})();
