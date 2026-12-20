(function () {
  const isLocal =
    window.location.protocol === "file:" ||
    ["localhost", "127.0.0.1", "::1"].includes(window.location.hostname);

  const PROD_API_URL = "https://nexa-erp-cloud-1.onrender.com";

  window.API = window.API || (isLocal ? "http://127.0.0.1:8000" : PROD_API_URL);
})();
