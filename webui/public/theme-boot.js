/* Restauration du thème avant tout rendu React (anti-flash).
 *
 * Fichier EXTERNE obligatoire : la CSP de la webui est `script-src 'self'`
 * (pas de 'unsafe-inline') — un <script> en ligne serait refusé par le
 * navigateur et le thème retomberait sur le clair à chaque rechargement (F5).
 * Contrat testé par `tests/web/test_static.py::test_theme_boot_is_csp_compliant`.
 */
(function () {
  var stored = null;
  try {
    stored = localStorage.getItem("theme");
  } catch (e) {
    // Stockage indisponible (mode privé strict) : suivi système.
  }
  var dark =
    stored === "dark" ||
    (stored !== "light" && window.matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.classList.toggle("dark", dark);
})();
