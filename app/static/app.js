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
  const statusLabels = {
    PLACED: "Order placed",
    ACCEPTED: "Restaurant accepted",
    READY: "Food is ready",
    PICKED_UP: "On the way",
    DELIVERED: "Delivered",
    CANCELLED: "Cancelled",
  };
  const statusLabel = (status) => statusLabels[status] || status;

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
    if (detail && detail.code === "not_found" && detail.message === "Endpoint is disabled") {
      return "The demo is turned off. Enable evaluator actors in the API settings and restart the API.";
    }
    return (detail && detail.message) || (error && error.message) || "The request could not be completed.";
  }

  function simpleSupportAnswer(result) {
    if (!result.order) return result.answer;
    const messages = {
      payment_pending: "Payment is still waiting to be confirmed.",
      awaiting_restaurant_acceptance: "The restaurant has not accepted the order yet.",
      restaurant_preparation: "The restaurant is preparing your food.",
      rider_assignment: "The food is ready, and we are looking for a rider.",
      rider_location_stale: "The rider's location has not updated recently.",
      in_transit: "Your rider picked up the food and is on the way.",
      no_detected_delay: "No delay is showing right now.",
    };
    const status = statusLabel(result.order.status).toLowerCase();
    const detail = messages[result.delay_reason];
    if (detail) return `Your order is ${status}. ${detail}`;
    return result.order.rider_id
      ? `Your order is ${status}. A rider has your delivery.`
      : `Your order is ${status}. A rider has not been assigned yet.`;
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
    byId("runDemoText").textContent = busy ? "Demo in progress…" : "Start the demo";
    if (busy) byId("journeyFootnote").textContent = "Starting your sample order…";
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
    byId("orderStatus").textContent = "Not started";
    byId("orderStatus").className = "order-status status-muted";
    byId("orderReference").textContent = "No order selected";
    byId("metricOrderCaption").textContent = "Press “Start the demo” to begin.";
    byId("metricRiders").textContent = "0";
    byId("metricRiderCaption").textContent = "Riders appear when the demo starts.";
    byId("metricEta").textContent = "—";
    byId("metricEtaUnit").textContent = "";
    byId("metricEtaCaption").textContent = "Waiting for a rider.";
    byId("mapEta").textContent = "—";
    byId("riderName").textContent = "Awaiting rider";
    byId("riderMeta").textContent = "We'll show the rider when one accepts the delivery.";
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
    badge.textContent = statusLabel(status);
    badge.className = `order-status ${status === "DELIVERED" ? "status-done" : "status-live"}`;
    byId("metricOrderCaption").textContent = `Your sample order: ${statusLabel(status).toLowerCase()}.`;
    if (status === "DELIVERED") {
      byId("metricEta").textContent = "Done";
      byId("metricEtaUnit").textContent = "";
      byId("metricEtaCaption").textContent = "Your order has arrived.";
      byId("mapEta").textContent = "Delivered";
    }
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
        addEvent(`Order update: ${statusLabel(data.status).toLowerCase()}.`);
        if (state.order) state.order.lastStatus = data.status;
      }
      setStatus(data.status);
    }
    if (data.rider) {
      byId("mapEmpty").classList.add("hidden");
      updateRiderPosition(data.rider.lat, data.rider.lng);
      byId("riderName").textContent = "Your rider";
      byId("riderMeta").textContent = data.rider.online ? "Online · location just updated" : "Location may be stale";
    }
    if (data.eta_minutes !== null && data.eta_minutes !== undefined) {
      byId("metricEta").textContent = String(data.eta_minutes);
      byId("metricEtaUnit").textContent = " min";
      byId("metricEtaCaption").textContent = "Estimated from the rider's location.";
      byId("mapEta").textContent = `${data.eta_minutes} min`;
    }
    if (data.status === "DELIVERED") {
      byId("metricEta").textContent = "Done";
      byId("metricEtaUnit").textContent = "";
      byId("metricEtaCaption").textContent = "Your order has arrived.";
      byId("mapEta").textContent = "Delivered";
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
    addEvent("Live order updates are connected.", true);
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
    throw new Error("No rider has accepted yet. If using Docker, check that the dispatch worker is running.");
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
      byId("journeyFootnote").textContent = "Creating a sample customer, restaurant, and riders…";
      const actors = await api("/api/eval/actors", {
        method: "POST",
        body: { riders: 3, restaurants: 1, customers: 1, near, rider_capacity: 2 },
      });
      state.actors = actors;
      byId("metricRiders").textContent = String(actors.riders.length);
      byId("metricRiderCaption").textContent = "Ready to accept a delivery.";
      addEvent(`Set up one sample customer, one restaurant, and ${actors.riders.length} riders.`, true);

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
      byId("orderReference").textContent = `Order #${order.id.slice(0, 8)}`;
      setStatus(order.status);
      completeStep("placed");
      addEvent("Your sample order was placed.", true);
      startTracking(order.id, customer.token).catch((error) => {
        if (error.name !== "AbortError") addEvent(`Live order updates could not start: ${errorMessage(error)}`);
      });

      await api(`/api/eval/orders/${encodeURIComponent(order.id)}/pay`, {
        method: "POST",
        token: customer.token,
      });
      completeStep("paid");
      byId("journeyFootnote").textContent = "Your pretend payment is confirmed. The restaurant is receiving the order…";
      addEvent("Test payment confirmed. No money was charged.", true);
      await changeOrderStatus(order.id, restaurant.token, "ACCEPTED");
      setStatus("ACCEPTED");
      addEvent("The restaurant accepted your order.", true);
      await changeOrderStatus(order.id, restaurant.token, "READY");
      setStatus("READY");
      byId("journeyFootnote").textContent = "The food is ready. Looking for a nearby rider…";
      addEvent("The food is ready. Looking for a rider.", true);
      const assigned = await waitForOffer(actors, order.id);
      state.rider = assigned.rider;
      byId("mapEmpty").classList.add("hidden");
      byId("riderName").textContent = "Your rider is ready";
      byId("riderMeta").textContent = "Accepted your delivery.";
      byId("pingRider")?.removeAttribute("disabled");
      completeStep("assigned");
      setStatus("READY");
      addEvent("A nearby rider accepted the delivery.", true);

      await sendLocation(assigned.rider, near.lat + 0.0032, near.lng + 0.0035);
      await sleep(700);
      await changeOrderStatus(order.id, assigned.rider.token, "PICKED_UP");
      setStatus("PICKED_UP");
      byId("journeyFootnote").textContent = "Your rider picked up the food and is on the way.";
      byId("riderMeta").textContent = "Picked up your order · location updates live.";
      addEvent("The rider picked up your order.", true);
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
      addEvent("Your order was delivered.", true);
      byId("journeyFootnote").textContent = "All done! You can ask a question about this order below.";
      byId("supportAnswer").textContent = "Your order is ready. Ask a question about it.";
      toast("Your sample delivery is complete.");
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
      toast("Start the demo first so support has an order to check.", true);
      return;
    }
    const output = byId("supportAnswer");
    output.textContent = "Checking your order…";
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
      text.textContent = simpleSupportAnswer(answer);
      output.append(mark, text);
      addEvent("Support checked your question against the order details.", true);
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
      addEvent("The rider sent a new location update.", true);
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
