(() => {
  "use strict";

  const near = { lat: 17.385, lng: 78.4867 };
  const state = {
    actors: null,
    order: null,
    rider: null,
    busy: false,
    stream: null,
    toastTimer: null,
    events: 0,
  };
  const byId = (id) => document.getElementById(id);
  const sleep = (ms) => new Promise((resolve) => window.setTimeout(resolve, ms));

  function toast(message, isError = false) {
    const element = byId("toast");
    element.textContent = message;
    element.classList.toggle("error", isError);
    element.classList.add("show");
    window.clearTimeout(state.toastTimer);
    state.toastTimer = window.setTimeout(() => element.classList.remove("show"), 3600);
  }

  function errorMessage(error) {
    const detail = error && error.payload && error.payload.detail;
    return (detail && detail.message) || (error && error.message) || "The request could not be completed.";
  }

  async function api(path, options = {}) {
    const headers = new Headers(options.headers || {});
    if (options.token) headers.set("Authorization", `Bearer ${options.token}`);
    if (options.body !== undefined) headers.set("Content-Type", "application/json");
    let response;
    try {
      response = await fetch(path, {
        method: options.method || "GET",
        headers,
        body: options.body === undefined ? undefined : JSON.stringify(options.body),
        cache: "no-store",
      });
    } catch (error) {
      throw new Error(`API connection failed: ${error.message}`);
    }
    const text = await response.text();
    let payload = null;
    if (text) {
      try { payload = JSON.parse(text); } catch { payload = { message: text }; }
    }
    if (!response.ok) {
      const error = new Error(`Request failed (${response.status})`);
      error.payload = payload;
      throw error;
    }
    return payload;
  }

  function addEvent(message, success = false) {
    const list = byId("eventList");
    const empty = list.querySelector(".empty-event");
    if (empty) empty.remove();
    const item = document.createElement("li");
    if (success) item.classList.add("event-success");
    const time = document.createElement("time");
    time.textContent = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    const text = document.createElement("span");
    text.textContent = message;
    item.append(time, text);
    list.prepend(item);
    state.events += 1;
    while (list.children.length > 24) list.lastElementChild.remove();
  }

  function setBusy(busy) {
    state.busy = busy;
    byId("runDemo").disabled = busy;
    byId("runDemoText").textContent = busy ? "Demo in progress…" : "Run live demo";
    if (busy) byId("journeyFootnote").textContent = "Following the live order and rider events.";
  }

  function resetJourney() {
    if (state.stream) state.stream.abort();
    state.actors = null;
    state.order = null;
    state.rider = null;
    state.events = 0;
    byId("eventList").innerHTML = '<li class="empty-event">Waiting for the first event…</li>';
    document.querySelectorAll(".journey-step").forEach((step) => {
      step.classList.remove("complete", "current");
      step.querySelector("time").textContent = "—";
    });
    byId("orderStatus").textContent = "WAITING";
    byId("orderStatus").className = "order-status status-muted";
    byId("orderReference").textContent = "No order selected";
    byId("metricOrder").textContent = "—";
    byId("metricOrderCaption").textContent = "Run the demo to create an order";
    byId("metricRiders").textContent = "0";
    byId("metricRiderCaption").textContent = "No demo actors yet";
    byId("metricEta").textContent = "—";
    byId("metricEtaUnit").textContent = "";
    byId("metricEtaCaption").textContent = "Updates from the tracking stream";
    byId("heroOrderStatus").textContent = "Ready to start";
    byId("heroEta").textContent = "—";
    byId("heroEtaUnit").textContent = "Waiting for rider";
    byId("mapEta").textContent = "—";
    byId("riderName").textContent = "Awaiting rider";
    byId("riderMeta").textContent = "Rider location will appear after assignment";
    byId("riderPin").style.left = "73%";
    byId("riderPin").style.top = "64%";
    byId("mapEmpty").classList.remove("hidden");
    byId("supportAnswer").innerHTML = '<span class="answer-mark">✳</span><span>Run the demo, then ask a question about the live order.</span>';
    byId("pingRider")?.setAttribute("disabled", "disabled");
  }

  function completeStep(name) {
    const keys = ["placed", "paid", "accepted", "ready", "assigned", "picked", "delivered"];
    const index = keys.indexOf(name);
    if (index < 0) return;
    document.querySelectorAll(".journey-step").forEach((step, stepIndex) => {
      step.classList.toggle("complete", stepIndex <= index);
      step.classList.toggle("current", stepIndex === index);
      if (stepIndex === index && step.querySelector("time").textContent === "—") {
        step.querySelector("time").textContent = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
      }
    });
  }

  function setStatus(status) {
    const badge = byId("orderStatus");
    badge.textContent = status.replaceAll("_", " ");
    byId("heroOrderStatus").textContent = status.replaceAll("_", " ");
    badge.className = `order-status ${status === "DELIVERED" ? "status-done" : "status-live"}`;
    byId("metricOrderCaption").textContent = `Current state · ${status.toLowerCase().replaceAll("_", " ")}`;
    const stepForStatus = {
      PLACED: "placed",
      ACCEPTED: "accepted",
      READY: "ready",
      PICKED_UP: "picked",
      DELIVERED: "delivered",
    }[status];
    if (stepForStatus) completeStep(stepForStatus);
  }

  function updateRiderPosition(lat, lng) {
    const lngSpan = 0.0045;
    const latSpan = 0.0045;
    const x = Math.max(22, Math.min(81, 22 + ((lng - near.lng) / lngSpan) * 55));
    const y = Math.max(25, Math.min(77, 30 + ((lat - near.lat) / latSpan) * 43));
    byId("riderPin").style.left = `${x}%`;
    byId("riderPin").style.top = `${y}%`;
  }

  function applyTracking(data) {
    if (data.status) {
      if (!state.order || state.order.lastStatus !== data.status) {
        addEvent(`Tracking stream: order is ${data.status.toLowerCase().replaceAll("_", " ")}.`);
        if (state.order) state.order.lastStatus = data.status;
      }
      setStatus(data.status);
    }
    if (data.rider) {
      byId("mapEmpty").classList.add("hidden");
      updateRiderPosition(data.rider.lat, data.rider.lng);
      byId("riderName").textContent = "Tomato demo rider";
      byId("riderMeta").textContent = data.rider.online ? "Online · location just updated" : "Location may be stale";
    }
    if (data.eta_minutes !== null && data.eta_minutes !== undefined) {
      byId("metricEta").textContent = String(data.eta_minutes);
      byId("metricEtaUnit").textContent = " min";
      byId("metricEtaCaption").textContent = "Estimated from rider location";
      byId("mapEta").textContent = `${data.eta_minutes} min`;
      byId("heroEta").textContent = String(data.eta_minutes);
      byId("heroEtaUnit").textContent = data.eta_minutes === 1 ? "minute" : "minutes";
    }
  }

  async function startTracking(orderId, token) {
    const controller = new AbortController();
    state.stream = controller;
    const response = await fetch(`/api/orders/${encodeURIComponent(orderId)}/track`, {
      headers: { Authorization: `Bearer ${token}`, Accept: "text/event-stream" },
      cache: "no-store",
      signal: controller.signal,
    });
    if (!response.ok || !response.body) throw new Error(`Tracking stream failed (${response.status})`);
    addEvent("Authenticated order tracking stream connected.", true);
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    try {
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const frames = buffer.split(/\r?\n\r?\n/);
        buffer = frames.pop() || "";
        for (const frame of frames) {
          const line = frame.split(/\r?\n/).find((entry) => entry.startsWith("data:"));
          if (!line) continue;
          try { applyTracking(JSON.parse(line.slice(5).trim())); } catch { addEvent("Received an unreadable tracking update."); }
        }
      }
    } catch (error) {
      if (error.name !== "AbortError") throw error;
    } finally {
      reader.releaseLock();
    }
  }

  async function changeOrderStatus(orderId, token, status) {
    return api(`/api/orders/${encodeURIComponent(orderId)}/status`, {
      method: "POST",
      token,
      body: { status },
    });
  }

  async function waitForOffer(actors, orderId) {
    const deadline = Date.now() + 30000;
    while (Date.now() < deadline) {
      const checks = await Promise.all(actors.riders.map(async (rider) => {
        const result = await api(`/api/riders/${encodeURIComponent(rider.id)}/offers`, { token: rider.token });
        return { rider, offers: result.offers || [] };
      }));
      for (const check of checks) {
        const offer = check.offers.find((item) => item.order_id === orderId);
        if (offer) {
          try {
            const accepted = await api(
              `/api/riders/${encodeURIComponent(check.rider.id)}/offers/${encodeURIComponent(offer.offer_id)}/accept`,
              { method: "POST", token: check.rider.token },
            );
            return { rider: check.rider, order: accepted.order };
          } catch (error) {
            const detail = error.payload && error.payload.detail;
            if (!detail || !["order_already_assigned", "offer_expired", "rider_unavailable"].includes(detail.code)) throw error;
          }
        }
      }
      await sleep(900);
    }
    throw new Error("No rider offer arrived within 30 seconds. Check that the API and dispatch worker are running.");
  }

  async function sendLocation(rider, lat, lng) {
    return api(`/api/riders/${encodeURIComponent(rider.id)}/location`, {
      method: "POST",
      token: rider.token,
      body: { lat, lng },
    });
  }

  async function runDemo() {
    if (state.busy) return;
    resetJourney();
    setBusy(true);
    try {
      addEvent("Creating temporary customer, restaurant, and rider actors.");
      const actors = await api("/api/eval/actors", {
        method: "POST",
        body: { riders: 3, restaurants: 1, customers: 1, near, rider_capacity: 2 },
      });
      state.actors = actors;
      byId("metricRiders").textContent = String(actors.riders.length);
      byId("metricRiderCaption").textContent = "Eval actors · online and ready";
      addEvent("Three rider actors are online near the restaurant.", true);

      const customer = actors.customers[0];
      const restaurant = actors.restaurants[0];
      const idempotencyKey = window.crypto && window.crypto.randomUUID
        ? window.crypto.randomUUID()
        : `demo-${Date.now()}-${Math.random().toString(16).slice(2)}`;
      const order = await api("/api/orders", {
        method: "POST",
        token: customer.token,
        headers: { "Idempotency-Key": idempotencyKey },
        body: { restaurant_id: restaurant.id, total: 18.5 },
      });
      state.order = { id: order.id, lastStatus: null };
      byId("metricOrder").textContent = `#${order.id.slice(0, 8)}`;
      byId("orderReference").textContent = order.id;
      setStatus(order.status);
      completeStep("placed");
      addEvent(`Order ${order.id.slice(0, 8)} created with an idempotency key.`, true);
      startTracking(order.id, customer.token).catch((error) => {
        if (error.name !== "AbortError") addEvent(`Tracking stream: ${errorMessage(error)}`);
      });

      await api(`/api/eval/orders/${encodeURIComponent(order.id)}/pay`, {
        method: "POST",
        token: customer.token,
      });
      completeStep("paid");
      addEvent("Demo payment recorded by the server; no real charge was made.", true);
      await changeOrderStatus(order.id, restaurant.token, "ACCEPTED");
      setStatus("ACCEPTED");
      addEvent("Restaurant accepted the paid order.", true);
      await changeOrderStatus(order.id, restaurant.token, "READY");
      setStatus("READY");
      addEvent("Restaurant marked the order ready; dispatch was queued.", true);
      const assigned = await waitForOffer(actors, order.id);
      state.rider = assigned.rider;
      byId("mapEmpty").classList.add("hidden");
      byId("riderName").textContent = "Tomato demo rider";
      byId("riderMeta").textContent = "Offer accepted · capacity reserved";
      byId("riderAvatar").textContent = "R";
      byId("pingRider")?.removeAttribute("disabled");
      completeStep("assigned");
      setStatus("READY");
      addEvent("A single rider accepted the offer; competing offers were released.", true);

      await sendLocation(assigned.rider, near.lat + 0.0032, near.lng + 0.0035);
      await sleep(700);
      await changeOrderStatus(order.id, assigned.rider.token, "PICKED_UP");
      setStatus("PICKED_UP");
      addEvent("Rider picked up the order; live location is streaming.", true);
      const route = [
        [near.lat + 0.0025, near.lng + 0.0028],
        [near.lat + 0.0015, near.lng + 0.0018],
        [near.lat + 0.0006, near.lng + 0.0007],
      ];
      for (const [lat, lng] of route) {
        await sendLocation(assigned.rider, lat, lng);
        await sleep(700);
      }
      await changeOrderStatus(order.id, assigned.rider.token, "DELIVERED");
      setStatus("DELIVERED");
      completeStep("delivered");
      addEvent("Order delivered; rider capacity has been released.", true);
      byId("journeyFootnote").textContent = "Complete. Ask support about the delivered order below.";
      toast("Demo complete. The full order lifecycle was exercised.");
    } catch (error) {
      const message = errorMessage(error);
      addEvent(message);
      byId("journeyFootnote").textContent = message;
      toast(message, true);
    } finally {
      setBusy(false);
    }
  }

  async function checkHealth() {
    const status = byId("apiStatus");
    const dot = status.querySelector(".status-dot");
    const label = status.querySelector("span:last-child");
    try {
      const result = await api("/health");
      if (result.status !== "ok") throw new Error("Unexpected health response");
      dot.className = "status-dot";
      label.textContent = "API connected";
      byId("footerApi").textContent = "online";
      byId("footerApi").style.color = "#4e8a6d";
    } catch {
      dot.className = "status-dot offline";
      label.textContent = "API unavailable";
      byId("footerApi").textContent = "offline";
      byId("footerApi").style.color = "#c74030";
    }
  }

  async function askSupport(event) {
    event.preventDefault();
    const questionInput = byId("supportQuestion");
    const question = questionInput.value.trim();
    if (!question) return;
    if (!state.actors || !state.order) {
      toast("Run the demo first so support has an order to inspect.", true);
      return;
    }
    const output = byId("supportAnswer");
    output.textContent = "Checking order and rider records…";
    try {
      const answer = await api("/api/support/ask", {
        method: "POST",
        token: state.actors.customers[0].token,
        body: { question, order_id: state.order.id },
      });
      output.replaceChildren();
      const mark = document.createElement("span");
      mark.className = "answer-mark";
      mark.textContent = "✳";
      const text = document.createElement("span");
      text.textContent = answer.answer;
      output.append(mark, text);
      addEvent(`Grounded support answered: "${question}".`, true);
      questionInput.value = "";
    } catch (error) {
      output.textContent = errorMessage(error);
      addEvent(`Support request failed: ${errorMessage(error)}`);
    }
  }

  async function pingRider() {
    if (!state.rider) return;
    try {
      const ping = await sendLocation(state.rider, near.lat + 0.0004, near.lng + 0.0004);
      updateRiderPosition(ping.lat, ping.lng);
      byId("riderMeta").textContent = "Online · location just updated";
      addEvent("Rider sent a fresh authenticated location ping.", true);
    } catch (error) {
      toast(errorMessage(error), true);
    }
  }

  byId("runDemo").addEventListener("click", runDemo);
  byId("refreshHealth").addEventListener("click", checkHealth);
  byId("supportForm").addEventListener("submit", askSupport);
  byId("clearEvents").addEventListener("click", () => {
    byId("eventList").innerHTML = '<li class="empty-event">Waiting for the next event…</li>';
  });
  byId("pingRider")?.addEventListener("click", pingRider);
  checkHealth();
  window.setInterval(checkHealth, 30000);
})();
