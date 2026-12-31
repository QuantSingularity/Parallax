/** Transactions added to a sandbox link are listed and announced. */
process.env.ALLOW_PRIVATE_WEBHOOKS = "true";

import request from "supertest";
import { app } from "../../src/app";
import { pool, query } from "../../src/db";
import { redis, connectRedis } from "../../src/redis";
import { syncLinkedInstitutions } from "../../src/services/syncService";

const APP_ID = "00000000-0000-0000-0000-000000000001";
const AUTH = {
  "x-client-id": "sandbox_client_id",
  "x-client-secret": "sandbox_client_secret",
};

const add = (body: object) =>
  request(app).post("/v1/sandbox/transactions").set(AUTH).send(body);

const transfer = {
  institution_id: "chase",
  amount: 4000,
  merchant_name: "Coinbase",
};

async function reset() {
  await query("DELETE FROM sandbox_transactions");
  await query("DELETE FROM webhook_deliveries");
  await query("DELETE FROM institution_tokens WHERE app_id = $1", [APP_ID]);
}

beforeAll(async () => {
  await connectRedis();
  await reset();
});

afterAll(async () => {
  await reset();
  await query("UPDATE apps SET webhook_url = NULL WHERE id = $1", [APP_ID]);
  await pool.end();
  await redis.quit();
});

test("needs an active link and a sensible body", async () => {
  expect((await add(transfer)).status).toBe(404);
  expect((await add({ ...transfer, amount: 0 })).status).toBe(400);
  expect((await add({ ...transfer, merchant_name: " " })).status).toBe(400);
});

test("is listed, and announced by the next sync", async () => {
  await request(app)
    .post("/v1/link/create")
    .send({
      client_id: AUTH["x-client-id"],
      client_secret: AUTH["x-client-secret"],
      institution_id: "chase",
    })
    .expect(201);
  await query("UPDATE apps SET webhook_url = $1 WHERE id = $2", [
    "http://localhost:9/hook",
    APP_ID,
  ]);
  expect((await add(transfer)).status).toBe(409);

  await syncLinkedInstitutions();
  const added = await add(transfer);
  expect(added.status).toBe(201);
  const { id } = added.body.transaction;

  const listed = await request(app)
    .get("/v1/transactions?institution_id=chase&count=500")
    .set(AUTH)
    .expect(200);
  const ids = listed.body.transactions.map((t: { id: string }) => t.id);
  expect(ids).toContain(id);
  // A payment added by hand carries the moment it was added.
  const { datetime, date } = added.body.transaction;
  expect(datetime).toMatch(/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$/);
  expect(datetime.slice(0, 10)).toBe(date);

  await syncLinkedInstitutions();
  const [event] = await query<{ payload: { data: { transaction_ids: [] } } }>(
    "SELECT payload FROM webhook_deliveries WHERE event_type = 'transactions.new'",
  );
  expect(event.payload.data.transaction_ids).toEqual([id]);
});
