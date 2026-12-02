import { useEffect, useRef, useState } from "react";
import { PauseCircle, X } from "lucide-react";
import { postInboxAction } from "./api";
import type { LavenderEvent } from "./api";
import { dailyUsageWarning } from "./usageGuardModel";
import type { DailyUsageWarning, UsagePause } from "./usageGuardModel";
import { errorText } from "./workspaceModel";

const SHOWN_DAY = "lavender.usageGuard.shownDay";
const notice = "rounded-lg border border-border bg-popover p-3 text-xs text-foreground";

function PauseCard({ pause }: { pause: UsagePause }) {
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const submit = async (action: "usage_continue" | "usage_stop") => {
    setSubmitting(true);
    setError(null);
    try {
      await postInboxAction(pause.taskId, { action, episode: pause.episode });
      // The persisted decision event closes just this episode, including on reconnect.
    } catch (exc) {
      setError(errorText(exc));
      setSubmitting(false);
    }
  };
  return <article className={notice} aria-label="任务用量暂停">
    <h2 className="flex items-center gap-1.5 font-semibold text-destructive"><PauseCircle size={14} /> 任务用量暂停</h2>
    <p className="mt-1.5 break-all font-semibold">{pause.goal}</p>
    <ul className="mt-1 flex flex-col gap-0.5 text-muted-foreground">
      {pause.reasons.map(reason => <li key={reason}>{reason}</li>)}
    </ul>
    {error && <p className="mt-1 break-all text-destructive" role="alert">{error}</p>}
    <div className="mt-2 flex justify-end gap-2">
      <button type="button" className="rounded px-2.5 py-1 text-destructive hover:bg-secondary disabled:opacity-50"
        disabled={submitting} onClick={() => void submit("usage_stop")}>停止</button>
      <button type="button" className="rounded bg-secondary px-2.5 py-1 font-semibold hover:bg-accent disabled:opacity-50"
        disabled={submitting} onClick={() => void submit("usage_continue")}>继续</button>
    </div>
  </article>;
}

export default function UsageGuardNotices({ pauses, events }: { pauses: Map<string, UsagePause>; events: LavenderEvent[] }) {
  const [warning, setWarning] = useState<DailyUsageWarning | null>(null);
  const shownDay = useRef<string | null>(null);
  useEffect(() => {
    let persisted = null;
    try { persisted = localStorage.getItem(SHOWN_DAY); } catch { /* In-memory deduplication still works. */ }
    const today = dailyUsageWarning(events, new Date(), persisted ?? shownDay.current);
    if (!today) return;
    shownDay.current = today.day;
    try { localStorage.setItem(SHOWN_DAY, today.day); } catch { /* In-memory deduplication still works. */ }
    setWarning(today);
  }, [events]);

  if (!warning && !pauses.size) return null;
  return <aside aria-label="模型用量通知" className="pointer-events-none fixed bottom-20 right-3 z-[65] flex max-h-[45vh] w-[min(21rem,calc(100%-1.5rem))] flex-col gap-2 overflow-y-auto [&>article]:pointer-events-auto">
    {warning && <article className={`${notice} flex items-start gap-2`}>
      <div className="min-w-0 flex-1" role="status">
        <h2 className="font-semibold">今日全局用量提醒</h2>
        <p className="mt-1 text-muted-foreground">北京时间今日用量已达 {warning.tokens.toLocaleString("zh-CN")} Token，超过提醒线 {warning.limit.toLocaleString("zh-CN")}。模型请求不受影响。</p>
      </div>
      <button type="button" className="rounded p-1 text-muted-foreground hover:bg-secondary" aria-label="关闭今日用量提醒"
        title="关闭今日用量提醒" onClick={() => setWarning(null)}><X size={14} /></button>
    </article>}
    {[...pauses.values()].map(pause => <PauseCard key={pause.episode} pause={pause} />)}
  </aside>;
}
