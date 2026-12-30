import { Router } from "express";
import { handle, HttpError } from "../errors";
import type { AuthedRequest } from "../middleware/auth";
import { injectTransaction } from "../services/sandboxService";
import { sandboxTransactionBody } from "../validation";

export const sandboxRouter = Router();

sandboxRouter.post(
  "/transactions",
  handle<AuthedRequest>(async (req, res) => {
    if (!req.sandbox) throw new HttpError(403, "Only sandbox apps can do this");
    const body = sandboxTransactionBody.parse(req.body);
    const transaction = await injectTransaction(req.app_id!, {
      institutionId: body.institution_id,
      amount: body.amount,
      merchantName: body.merchant_name,
    });
    res.status(201).json({ transaction });
  }),
);
