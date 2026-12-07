// Wake-on-LAN – Statusabfrage und Weck-Button. Kein Framework, keine Inline-Skripte (CSP).
(function () {
  "use strict";

  var POLL_MS = 5000;
  var WAKE_TIMEOUT_MS = 180000; // 3 Minuten
  var SENT_MESSAGE_MS = 3000;

  var body = document.body;
  var csrfMeta = document.querySelector('meta[name="csrf-token"]');
  var csrfToken = csrfMeta ? csrfMeta.getAttribute("content") : "";
  var statusBox = document.getElementById("status");
  var statusIcon = document.getElementById("status-icon");
  var statusText = document.getElementById("status-text");
  var button = document.getElementById("wake");
  var message = document.getElementById("message");

  var statusEnabled = body.getAttribute("data-status-enabled") === "true";
  var checked = false; // mindestens eine Statusantwort erhalten (oder fehlgeschlagen)
  var online = null; // true | false | null (unbekannt)
  var waking = false;
  var sending = false;
  var polling = false;
  var pollTimer = null;
  var wakeTimer = null;
  var messageTimer = null;

  function setText(el, text) {
    if (el.textContent !== text) el.textContent = text; // keine doppelten Ansagen für Screenreader
  }

  function setMessage(text, kind, durationMs) {
    clearTimeout(messageTimer);
    setText(message, text || "");
    message.setAttribute("data-kind", kind || "");
    if (durationMs) {
      messageTimer = setTimeout(function () {
        setText(message, "");
        message.setAttribute("data-kind", "");
      }, durationMs);
    }
  }

  function render() {
    var state;
    if (!statusEnabled) {
      statusBox.hidden = true;
      state = "idle";
    } else {
      statusBox.hidden = false;
      var icon;
      var text;
      if (waking) {
        icon = "🟡";
        text = "Startet …";
        state = "waking";
      } else if (online === true) {
        icon = "🟢";
        text = "Online";
        state = "online";
      } else if (online === false) {
        icon = "🔴";
        text = "Offline";
        state = "offline";
      } else {
        icon = "⚪";
        text = checked ? "Status unbekannt" : "Status wird geprüft …";
        state = "unknown";
      }
      setText(statusIcon, icon);
      setText(statusText, text);
    }
    body.setAttribute("data-state", state);
    button.disabled = sending || waking || (statusEnabled && online === true);
    button.setAttribute("aria-busy", sending || waking ? "true" : "false");
  }

  function toLogin() {
    window.location.href = "/login";
  }

  function stopWaking() {
    waking = false;
    clearTimeout(wakeTimer);
  }

  function startWaking() {
    stopWaking();
    waking = true;
    wakeTimer = setTimeout(function () {
      waking = false;
      setMessage("Keine Antwort nach 3 Minuten", "error");
      render();
    }, WAKE_TIMEOUT_MS);
  }

  function schedulePoll() {
    clearTimeout(pollTimer);
    if (statusEnabled) pollTimer = setTimeout(poll, POLL_MS);
  }

  function poll() {
    if (polling) return;
    polling = true;
    fetch("/api/status", {
      headers: { Accept: "application/json" },
      credentials: "same-origin",
      cache: "no-store"
    })
      .then(function (r) {
        if (r.status === 401) {
          toLogin();
          return null;
        }
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function (data) {
        if (!data) return;
        checked = true;
        statusEnabled = data.enabled === true;
        online = statusEnabled ? data.online === true : null;
        if (online === true && waking) {
          stopWaking();
          setMessage("Der PC ist online.", "ok", 5000);
        }
        render();
      })
      .catch(function () {
        checked = true;
        online = null;
        render();
      })
      .then(function () {
        polling = false;
        schedulePoll();
      });
  }

  function wake() {
    if (button.disabled) return;
    sending = true;
    setMessage("Sende Magic Packet …", "");
    render();
    fetch("/api/wake", {
      method: "POST",
      headers: { "X-CSRF-Token": csrfToken, Accept: "application/json" },
      credentials: "same-origin",
      cache: "no-store"
    })
      .then(function (r) {
        if (r.status === 401) {
          toLogin();
          return null;
        }
        return r
          .json()
          .catch(function () {
            return {};
          })
          .then(function (data) {
            return { status: r.status, data: data || {} };
          });
      })
      .then(function (res) {
        sending = false;
        if (!res) return;
        if (res.status === 200 && res.data.ok === true) {
          if (statusEnabled) {
            startWaking();
            setMessage("Magic Packet gesendet.", "ok");
          } else {
            setMessage("Magic Packet gesendet", "ok", SENT_MESSAGE_MS);
          }
        } else if (res.status === 403) {
          setMessage("Sitzung abgelaufen. Bitte die Seite neu laden.", "error");
        } else {
          setMessage(res.data.error || "Fehler beim Senden (HTTP " + res.status + ").", "error");
        }
        render();
      })
      .catch(function () {
        sending = false;
        setMessage("Keine Verbindung zum Server.", "error");
        render();
      });
  }

  button.addEventListener("click", wake);

  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible" && statusEnabled) poll();
  });
  window.addEventListener("pageshow", function (event) {
    if (event.persisted && statusEnabled) poll();
  });

  render();
  poll(); // sofort, danach alle 5 s
})();
