/**
 * Transactions added by hand to a sandbox link, so that an integration can be
 * tested with a payment of its choosing. They appear next to the generated ones.
 */
import { generateAccounts } from "../adapters/sandbox";
import { query, queryOne } from "../db";
import { HttpError } from "../errors";
import { InstitutionId, Transaction } from "../models/types";

const MAX_PER_APP = 500;

interface Row {
  id: string;
  account_id: string;
  institution_id: InstitutionId;
  amount: string;
  currency: string;
  merchant_name: string;
  date: string;
  datetime: string;
}

const COLUMNS = `id, account_id, institution_id, amount, currency, merchant_name,
  to_char(date, 'YYYY-MM-DD') AS date,
  to_char(created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')
    AS datetime`;

function toTransaction(row: Row): Transaction {
  const amount = Number(row.amount);
  return {
    id: row.id,
    accountId: row.account_id,
    institutionId: row.institution_id,
    amount,
    currency: row.currency,
    description: `${row.merchant_name} Transfer`,
    merchantName: row.merchant_name,
    category: ["Transfer", "Manual"],
    subcategory: "Manual",
    type: amount < 0 ? "credit" : "debit",
    status: "posted",
    date: row.date,
    datetime: row.datetime,
    authorizedDate: row.date,
    location: null,
    paymentChannel: "online",
  };
}

export async function injectedTransactions(
  appId: string,
  institutionId: InstitutionId,
): Promise<Transaction[]> {
  const rows = await query<Row>(
    `SELECT ${COLUMNS} FROM sandbox_transactions
     WHERE app_id = $1 AND institution_id = $2`,
    [appId, institutionId],
  );
  return rows.map(toTransaction);
}

export async function injectTransaction(
  appId: string,
  input: {
    institutionId: InstitutionId;
    amount: number;
    merchantName: string;
  },
): Promise<Transaction> {
  const link = await queryOne<{ awaiting_baseline: boolean }>(
    `SELECT a.webhook_url IS NOT NULL AND t.sync_balance_hash IS NULL
            AS awaiting_baseline
     FROM institution_tokens t JOIN apps a ON a.id = t.app_id
     WHERE t.app_id = $1 AND t.institution_id = $2 AND t.status = 'active'`,
    [appId, input.institutionId],
  );
  if (!link) {
    throw new HttpError(404, `No active link for ${input.institutionId}`);
  }
  // Anything present at the first sync counts as old and is never announced.
  if (link.awaiting_baseline) {
    throw new HttpError(
      409,
      "The first sync has not run yet. Try again shortly.",
    );
  }

  const [account] = generateAccounts(input.institutionId, appId);
  const row = await queryOne<Row>(
    `INSERT INTO sandbox_transactions
       (app_id, institution_id, account_id, amount, currency, merchant_name)
     SELECT $1::uuid, $2::text, $3::text, $4::numeric, $5::text, $6::text
     WHERE (SELECT COUNT(*) FROM sandbox_transactions WHERE app_id = $1) < $7
     RETURNING ${COLUMNS}`,
    [
      appId,
      input.institutionId,
      account.id,
      input.amount,
      account.currency,
      input.merchantName,
      MAX_PER_APP,
    ],
  );
  if (!row) {
    throw new HttpError(
      400,
      "This sandbox app has too many added transactions",
    );
  }
  // Due at once, so that the webhook does not wait for the next interval.
  await query(
    `UPDATE institution_tokens SET next_sync_at = NULL
     WHERE app_id = $1 AND institution_id = $2`,
    [appId, input.institutionId],
  );
  return toTransaction(row);
}
