import { useState } from "react";
import type { ReactNode } from "react";
import {
  Check,
  ChevronDown,
  ExternalLink,
  Lock,
  MessageSquareQuote,
  RefreshCw,
  ShieldAlert,
  X,
} from "lucide-react";
import type { Approval, ThreadApprovalView } from "./api";
import { ApprovalBody } from "./Attention";
import { parseDiff } from "./panel";
import type { DiffLine } from "./panel";
import { Avatar } from "./ui";
import { errorText } from "./workspaceModel";
import {
  formatApprovalReceiptSummary,
  mergeApprovalRecord,
} from "./v5WorkspaceModel";
import { Button } from "@/components/ui/button";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Card, CardAction, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";

export interface ThreadApprovalCardProps {
  approval: Approval | ThreadApprovalView;
  surface: "thread" | "chat";
  compact?: boolean;
  renderDiff?: (diff: DiffLine[]) => ReactNode;
  folderName?: string | null;
  threadGoal?: string | null;
  threadCancelled?: boolean;
  busy?: boolean;
  reconcileFailed?: boolean;
  receipt?: Approval | ThreadApprovalView | null;
  optimisticDecision?: string | null;
  onDecide: (
    approval: Approval,
    action: "approve" | "reject",
    surface: "thread" | "chat",
  ) => Promise<void>;
  onRefreshState?: (approval: Approval) => Promise<void> | void;
  onAskRouter?: (
    approval: Approval,
    context: { folderName?: string | null; threadGoal?: string | null },
  ) => void;
  onOpenThread?: (threadId: string) => void;
}

const TIER_LABELS: Record<string, string> = {
  spend: "花费预算",
  delete: "删除文件",
  send: "对外发送",
  outbound: "外部通信",
  write_outside_workspace: "工作区外写入",
  push: "推送代码",
  replace_running_binary: "替换运行程序",
};

function formatDecisionTime(iso: string | null): string | null {
  if (!iso) return null;
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso;
  return parsed.toLocaleTimeString("zh-CN", {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

export default function ThreadApprovalCard({
  approval,
  surface,
  compact = false,
  renderDiff,
  folderName = null,
  threadGoal = null,
  threadCancelled = false,
  busy = false,
  reconcileFailed = false,
  receipt = null,
  optimisticDecision = null,
  onDecide,
  onRefreshState,
  onAskRouter,
  onOpenThread,
}: ThreadApprovalCardProps) {
  const [localError, setLocalError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);

  const mergedBase = mergeApprovalRecord(
    approval as Approval,
    receipt ?? approval,
  ) ?? (approval as Approval);

  const effective: Approval =
    (optimisticDecision === "approved" || optimisticDecision === "denied")
    && mergedBase.status === "pending"
      ? { ...mergedBase, status: optimisticDecision }
      : mergedBase;

  const isTerminal = effective.status === "approved" || effective.status === "denied";
  const sourceLabel =
    folderName && threadGoal
      ? `${folderName} · ${threadGoal}`
      : threadGoal ?? (effective.thread_id ? `线程 ${effective.thread_id.slice(0, 8)}` : "主聊天");
  const diff = parseDiff(String(effective.arguments?.diff ?? ""));

  async function handleAction(action: "approve" | "reject") {
    if (busy || reconcileFailed || threadCancelled || isTerminal) return;
    setLocalError(null);
    try {
      await onDecide(effective, action, surface);
    } catch (exc) {
      setLocalError(errorText(exc));
    }
  }

  async function handleRefreshState() {
    if (!onRefreshState || refreshing) return;
    setRefreshing(true);
    setLocalError(null);
    try {
      await onRefreshState(effective);
    } catch (exc) {
      setLocalError(errorText(exc));
    } finally {
      setRefreshing(false);
    }
  }

  if (compact) {
    const summary = isTerminal ? formatApprovalReceiptSummary(effective) : null;
    return <Card data-approval-id={effective.id} data-approval-surface="right-panel">
      <CardHeader>
        <CardTitle>{summary?.headline ?? (threadCancelled ? "线程审批已失效" : "需要你的确认")}</CardTitle>
        <CardDescription>{effective.tool_name}</CardDescription>
        {!isTerminal && effective.action_tiers.map(tier => <Badge key={tier} variant="outline">{TIER_LABELS[tier] ?? tier}</Badge>)}
        {effective.user_only && <Badge variant="secondary">仅限本人亲手确认</Badge>}
      </CardHeader>
      {summary ? <CardContent role="status">
        {summary.continuationText && <CardDescription>{summary.continuationText}</CardDescription>}
        {summary.isProxy && summary.proxyQuote && <Collapsible>
          <CollapsibleTrigger asChild><Button type="button" variant="outline">查看授权原话</Button></CollapsibleTrigger>
          <CollapsibleContent><CardDescription>{summary.proxyQuote}</CardDescription></CollapsibleContent>
        </Collapsible>}
      </CardContent> : <>
        <CardContent><ApprovalBody approval={effective} />{renderDiff?.(diff)}</CardContent>
        {!threadCancelled && <CardFooter>
          <Button type="button" size="sm" disabled={busy || reconcileFailed} onClick={() => void handleAction("approve")}>{busy ? "处理中…" : "批准"}</Button>
          <Button type="button" size="sm" variant="outline" disabled={busy || reconcileFailed} onClick={() => void handleAction("reject")}>拒绝</Button>
          {!effective.user_only && onAskRouter && <Button type="button" size="sm" variant="ghost" onClick={() => onAskRouter(effective, { folderName, threadGoal })}>问 R</Button>}
        </CardFooter>}
        {!threadCancelled && reconcileFailed && <Alert variant="destructive"><AlertDescription>
          状态同步失败，请刷新确认
          {onRefreshState && <Button type="button" variant="outline" disabled={refreshing} onClick={() => void handleRefreshState()}>刷新状态</Button>}
        </AlertDescription></Alert>}
        {localError && <Alert variant="destructive"><AlertDescription>{localError}</AlertDescription></Alert>}
      </>}
    </Card>;
  }

  if (isTerminal) {
    const summary = formatApprovalReceiptSummary(effective);
    const timeText = formatDecisionTime(summary.decidedAt);

    return (
      <Card
        data-approval-card="thread-receipt"
        data-approval-id={effective.id}
        data-approval-surface={surface}
        role="status"
        className="gap-2 py-2.5 text-xs"
      >
        <CardHeader className="px-3.5">
          <div className="flex min-w-0 flex-wrap items-center gap-1.5">
            <Badge variant={effective.status === "approved" ? "secondary" : "outline"}>
              {effective.status === "approved" ? (
                <Check className="size-3" strokeWidth={2} />
              ) : (
                <X className="size-3" strokeWidth={2} />
              )}
              <span>{summary.headline}</span>
            </Badge>
            {summary.continuationText && (
              <CardDescription className="text-[11px]">
                {summary.continuationText}
              </CardDescription>
            )}
            <Badge variant="outline" className="font-mono text-[10.5px]">
              {effective.tool_name}
            </Badge>
          </div>
          <CardAction className="flex items-center gap-2 text-[11px] text-muted-foreground">
            <span className="max-w-[180px] truncate">{sourceLabel}</span>
            {timeText && <span className="tabular-nums">{timeText}</span>}
            {surface === "chat" && effective.thread_id && onOpenThread && (
              <Button
                type="button"
                variant="link"
                size="xs"
                onClick={() => onOpenThread(effective.thread_id!)}
                className="h-auto p-0 text-[11px]"
              >
                查看线程
              </Button>
            )}
          </CardAction>
        </CardHeader>

        {summary.isProxy && summary.proxyQuote && (
          <CardContent className="px-3.5">
            <Collapsible>
              <CollapsibleTrigger asChild>
                <Button type="button" variant="secondary" size="xs" className="h-6 gap-1 px-2 text-[11px]">
                  <span>由 R 代批（点击查看授权原话）</span>
                  <ChevronDown className="size-3" strokeWidth={1.75} />
                </Button>
              </CollapsibleTrigger>
              <CollapsibleContent>
                <blockquote className="mt-1.5 whitespace-pre-wrap break-words rounded-lg border border-border bg-muted/40 px-2.5 py-1.5 text-[11.5px] leading-relaxed text-foreground">
                  “{summary.proxyQuote}”
                </blockquote>
              </CollapsibleContent>
            </Collapsible>
          </CardContent>
        )}
      </Card>
    );
  }

  return (
    <Card
      data-approval-card="thread-action"
      data-approval-id={effective.id}
      data-approval-surface={surface}
      className="gap-3 py-3"
    >
      <CardHeader className="px-4">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <Avatar state="waiting" size={20} className="shrink-0" />
          <CardTitle className="text-sm font-medium text-ink">
            {threadCancelled ? "线程审批已失效" : "需要你的确认"}
          </CardTitle>
          <Badge variant="secondary" className="max-w-[240px]">
            <span className="truncate">{sourceLabel}</span>
          </Badge>
          <Badge variant="outline" className="font-mono text-[11px]">
            {effective.tool_name}
          </Badge>
        </div>
        <CardAction className="flex flex-wrap items-center gap-1.5">
          {effective.action_tiers.map((tier) => (
            <Badge key={tier} variant="outline" className="text-[10.5px]">
              <ShieldAlert className="size-3" strokeWidth={1.75} />
              <span>{TIER_LABELS[tier] ?? tier}</span>
            </Badge>
          ))}
          {effective.user_only && (
            <Badge variant="secondary" className="text-[10.5px]">
              <Lock className="size-3" strokeWidth={1.75} />
              <span>仅限本人亲手确认</span>
            </Badge>
          )}
        </CardAction>
      </CardHeader>

      <CardContent className="px-4">
        <ApprovalBody approval={effective} />

        {diff.length > 0 && (
          <pre
            aria-label="改动"
            className="mt-2 max-h-[200px] overflow-auto rounded-md border border-border bg-[var(--surface-code)] py-1.5 font-mono text-[11px] leading-5"
          >
            {diff.map((line, index) => (
              <div key={index} className="whitespace-pre px-2 text-dim">
                {line.text || " "}
              </div>
            ))}
          </pre>
        )}
      </CardContent>

      {threadCancelled ? (
        <CardFooter className="px-4">
          <p role="status" className="text-xs text-muted-foreground">
            线程已取消 · 审批已失效
          </p>
        </CardFooter>
      ) : (
        <CardFooter className="flex-wrap gap-1.5 px-4">
          <Button
            type="button"
            size="sm"
            disabled={busy || reconcileFailed}
            onClick={() => void handleAction("approve")}
            className="h-7 gap-1 px-2.5 text-xs"
          >
            <Check className="size-3.5" strokeWidth={2} />
            <span>{busy ? "处理中…" : "批准"}</span>
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={busy || reconcileFailed}
            onClick={() => void handleAction("reject")}
            className="h-7 gap-1 px-2.5 text-xs"
          >
            <X className="size-3.5" strokeWidth={2} />
            <span>拒绝</span>
          </Button>
          {onAskRouter && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => onAskRouter(effective, { folderName, threadGoal })}
              className="h-7 gap-1 px-2.5 text-xs text-muted-foreground hover:text-foreground"
            >
              <MessageSquareQuote className="size-3.5" strokeWidth={1.75} />
              <span>问 R</span>
            </Button>
          )}
          {surface === "chat" && effective.thread_id && onOpenThread && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => onOpenThread(effective.thread_id!)}
              className="h-7 gap-1 px-2.5 text-xs text-muted-foreground hover:text-foreground"
            >
              <ExternalLink className="size-3.5" strokeWidth={1.75} />
              <span>打开线程</span>
            </Button>
          )}
        </CardFooter>
      )}

      {!threadCancelled && reconcileFailed && (
        <CardContent className="px-4">
          <Alert variant="destructive" className="flex items-center justify-between gap-2 px-2.5 py-1.5 text-xs">
            <AlertDescription className="col-start-1 text-xs">
              状态同步失败，请刷新确认
            </AlertDescription>
            {onRefreshState && (
              <Button
                type="button"
                variant="outline"
                size="xs"
                disabled={refreshing}
                onClick={() => void handleRefreshState()}
                className="shrink-0"
              >
                <RefreshCw className={`size-3 ${refreshing ? "animate-spin" : ""}`} strokeWidth={1.75} />
                <span>{refreshing ? "刷新中…" : "刷新状态"}</span>
              </Button>
            )}
          </Alert>
        </CardContent>
      )}

      {localError && (
        <CardContent className="px-4">
          <Alert variant="destructive" className="px-2.5 py-1.5 text-xs">
            <AlertDescription className="col-start-1 text-xs">
              {localError}
            </AlertDescription>
          </Alert>
        </CardContent>
      )}
    </Card>
  );
}
