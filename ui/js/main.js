// Initialize App
window.addEventListener("DOMContentLoaded", async () => {
  goTo("inicio");
  await pollMetrics();
  setInterval(() => {
    if (!document.hidden) pollMetrics();
  }, 1600);
  loadScannerPresets();
  loadHardwareSpecs(); // also fills the disk health the alerts use
  pollGameBoosterStatus();
  setInterval(() => {
    if (!document.hidden) pollGameBoosterStatus();
  }, 3000);
  setInterval(() => {
    if (!document.hidden && isPageOpen("ao-vivo")) pollGamerTelemetry();
  }, 1600);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      pollMetrics();
      pollGameBoosterStatus();
    }
  });
  setTimeout(() => checkUpdates(true), 3500);
  // Count of pending program updates for the menu. Once per launch: it runs `winget upgrade`.
  setTimeout(async () => {
    try {
      const r = await fetch("/api/software-updater/scan");
      const d = await r.json();
      setUpdatesCount(d.total || 0);
    } catch (e) {}
  }, 8000);
});

window.addEventListener("resize", drawStrip);
