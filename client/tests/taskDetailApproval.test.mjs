import test from "node:test";
import assert from "node:assert/strict";
import { persistedApprovalDecision } from "../src/taskDetailModel.ts";

const approval = status => ({ status });

test("TaskDetail restores an approved or denied decision from persisted approval state", () => {
  assert.equal(persistedApprovalDecision(approval("approved"), undefined), "approved");
  assert.equal(persistedApprovalDecision(approval("denied"), null), "denied");
});

test("TaskDetail leaves pending approvals actionable but cancelled-task closures are not", () => {
  assert.equal(persistedApprovalDecision(approval("pending"), undefined), null);
  assert.equal(persistedApprovalDecision(approval("denied"), undefined), "denied");
});
