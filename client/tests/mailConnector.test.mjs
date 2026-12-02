import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { API_BASE, authorizeMail, getMailSourceStatus, revokeMail } from "../src/api.ts";
import { mailConnectorState } from "../src/mailConnectorModel.ts";

const read = path => readFileSync(new URL(`../${path}`, import.meta.url), "utf8");
const source = (authorization, status = "disabled") => ({
  authorization, status, enabled: authorization === "authorized",
});

test("Gmail actions follow Core authorization states without rendering unknown values", () => {
  assert.equal(mailConnectorState(source("unconfigured")).canAuthorize, false);
  assert.equal(mailConnectorState(source("unauthorized")).canAuthorize, true);
  assert.equal(mailConnectorState(source("unconfigured")).canRevoke, true);
  const pending = mailConnectorState(source("authorizing"));
  assert.equal(pending.authorizing, true);
  assert.equal(pending.canAuthorize, false);
  assert.equal(pending.canRevoke, true);
  assert.equal(mailConnectorState(source("authorized", "baseline")).connected, true);
  assert.match(mailConnectorState(source("authorized", "backoff")).label, /等待重试/);
  assert.equal(mailConnectorState(source("reauthorization_required")).canAuthorize, true);
  assert.equal(mailConnectorState(source("offline-secret-canary")).label, "状态未知");
});

test("authorization, refresh and cancellation call only the local Core, with no credential payload", async t => {
  const url = "https://accounts.google.com/o/oauth2/v2/auth?state=offline";
  const responses = [source("unauthorized"), { authorization_url: url }, source("authorizing"),
    { revoked: true }, source("unauthorized"), { revoked: false }];
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json(responses.shift()));
  const signal = new AbortController().signal;
  assert.equal((await getMailSourceStatus(signal)).authorization, "unauthorized");
  assert.deepEqual(await authorizeMail(), { authorization_url: url });
  assert.equal((await getMailSourceStatus()).authorization, "authorizing");
  await revokeMail();
  assert.equal((await getMailSourceStatus()).authorization, "unauthorized");
  await assert.rejects(revokeMail, /not confirmed/);
  assert.equal(fetch.mock.calls[0].arguments[1].signal, signal);
  assert.deepEqual(fetch.mock.calls.map(({ arguments: [address, init] }) => {
    assert.equal(init.body, undefined);
    assert.equal(init.cache, "no-store");
    assert.ok(address.startsWith(`${API_BASE}/sources/mail/`));
    return [address.split("/").at(-1), init.method ?? "GET"];
  }), [["status", "GET"], ["authorize", "POST"], ["status", "GET"], ["revoke", "POST"],
    ["status", "GET"], ["revoke", "POST"]]);
});

test("connectors page uses library-only Gmail UI and the restricted desktop opener", () => {
  const card = read("src/MailConnector.tsx");
  const desktop = read("src-tauri/src/lib.rs");
  assert.match(read("src/PageView.tsx"), /else if \(isConnectors\)[\s\S]*?<MailConnector filter=/);
  assert.match(desktop, /fn validate_authorization_url[\s\S]*?url\.path\(\) != "\/o\/oauth2\/v2\/auth"/);
  assert.match(desktop, /fn open_gmail_authorization[\s\S]*?validate_authorization_url[\s\S]*?\.open_url\(/);
  assert.match(card, /next\.authorization === "authorizing".*setTimeout/);
  assert.match(card, /controller\.abort\(\); clearTimeout/);
  assert.match(card, /invoke\("open_gmail_authorization", \{ url: authorization_url \}\)/);
  assert.doesNotMatch(card, /<(?:div|span|input|button|a|svg)\b|\b(?:style|className)=|window\.open/);
});
