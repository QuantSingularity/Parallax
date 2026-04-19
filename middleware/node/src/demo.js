"use strict";

/**
 * Vantage Node.js Demo Service
 * Three-line integration example.
 */

const express = require("express");
const { Vantage } = require("./index");

// ── Three lines of Vantage config ─────────────────────────────────────────────
const vantage = Vantage.fromEnv(); // reads VANTAGE_* env vars
const app = express();
vantage.instrument(app); // auto-instruments traces + metrics + logs
// ─────────────────────────────────────────────────────────────────────────────

app.use(express.json());

const logger = vantage.getLogger("demo");
const tracer = vantage.getTracer();

app.get("/", (req, res) => {
  res.json({ service: "vantage-node-demo", status: "ok" });
});

app.get("/orders/:orderId", (req, res) => {
  tracer.startActiveSpan("fetch-order", (span) => {
    span.setAttribute("order.id", req.params.orderId);

    setTimeout(() => {
      const amount = (Math.random() * 5000).toFixed(2);
      logger.info("Order fetched", { orderId: req.params.orderId, amount });
      vantage.trackBusinessEvent(
        "order_fetched",
        "success",
        parseFloat(amount),
        "order_amount",
      );
      span.end();
      res.json({ orderId: req.params.orderId, amount: parseFloat(amount) });
    }, Math.random() * 80);
  });
});

app.post("/payments", (req, res) => {
  const { amount = 100 } = req.body;
  const success = Math.random() > 0.05;

  setTimeout(() => {
    if (!success) {
      vantage.trackBusinessEvent("payment_processed", "failed", amount);
      logger.error("Payment failed", { amount });
      return res.status(500).json({ error: "Gateway error" });
    }
    vantage.trackBusinessEvent(
      "payment_processed",
      "success",
      amount,
      "payment_amount",
    );
    logger.info("Payment processed", { amount });
    res.json({ status: "success", amount });
  }, Math.random() * 150);
});

app.get("/error", (req, res) => {
  logger.error("Deliberate error triggered");
  res.status(500).json({ error: "Deliberate error for alert testing" });
});

const PORT = process.env.PORT || 3001;
app.listen(PORT, () => {
  logger.info(`Vantage Node demo running on :${PORT}`);
});

module.exports = app;
