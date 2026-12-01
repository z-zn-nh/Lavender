import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const read = rel => readFileSync(new URL(rel, import.meta.url), "utf8");
const dialog = read("../src/WorkersDialog.tsx");
const sidebar = read("../src/Sidebar.tsx");
const app = read("../src/App.tsx");
const api = read("../src/api.ts");
const model = read("../src/threadContextModel.ts");

test("Worker panel presents the Core active_count and honest empty, loading and stale-cache states", () => {
  assert.match(dialog, /projectWorkerPanel\(\{ workers, active_count: activeCount \}\)/);
  assert.match(dialog, /\{count\} 活跃/);
  assert.match(dialog, /暂无后台 Worker/);
  assert.match(dialog, /Skeleton role="status" aria-label="正在加载后台 Worker"/);
  assert.match(dialog, /rows\.length > 0 && <ScrollArea>/);
  assert.match(dialog, /当前展示上次缓存的数据/);
  assert.match(model, /activeCount: typeof count === "number"[^\n]+count : null/);
  assert.doesNotMatch(dialog, /workers\.length\s*\)/, "active_count must not be inferred from visible rows");
});

test("Worker retry, pause and resume use existing endpoints, busy lock and stable error fallback", () => {
  assert.match(dialog, /inFlight\.current\) return/);
  assert.match(dialog, /if \(action === "retry"\) await onRetry\(\)/);
  assert.match(dialog, /await onResumeWorker\(id\)/);
  assert.match(dialog, /await onPauseWorker\(id\)/);
  assert.match(dialog, /setError\(action === "retry"[\s\S]*?暂停失败，请重试。/);
  assert.match(dialog, /const pending = busy !== null \|\| retrying/);
  assert.match(dialog, /aria-busy=\{rowBusy\}/);
  assert.match(dialog, /disabled=\{pending\}/);
	assert.doesNotMatch(dialog, /disabled=\{pending \|\| Boolean\(loadError\)\}/);
  assert.match(dialog, /finally \{[\s\S]*?setBusy\(null\)[\s\S]*?setRetrying\(false\)/);
  assert.match(api, /export function getWorkers\(\): Promise<WorkersResponse>/);
  assert.match(api, /export function pauseWorker\(workerId: string\): Promise<WorkerStatusView>/);
  assert.match(api, /export function resumeWorker\(workerId: string\): Promise<WorkerStatusView>/);
});

test("Sidebar Worker badge opens the same read/pause/resume dialog without exposing custom controls", () => {
  assert.match(sidebar, /<Button[\s\S]*?aria-label=\{workersError \? `后台 · \$\{workersCount\}，同步失败` : `后台 · \$\{workersCount\}`\}[\s\S]*?onOpenWorkers\?\.\(\)[\s\S]*?<Badge[^>]*>后台 · \{workersCount\}<\/Badge>[\s\S]*?<\/Button>/);
  assert.match(app, /<WorkersDialog open=\{workersOpen\}/);
  assert.match(app, /workers=\{data\.workers\} activeCount=\{data\.activeWorkerCount\}/);
  assert.match(app, /onPauseWorker=\{data\.pauseWorker\} onResumeWorker=\{data\.resumeWorker\}/);
  assert.doesNotMatch(dialog, /dangerouslySetInnerHTML|<svg|style=\{/);
});
