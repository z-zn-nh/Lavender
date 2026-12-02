import type { Approval } from "./api";
import { approvalPreview } from "./workspaceModel";

/**
 * The read-only preview of an approval, shared by the Inbox cards and the
 * document panel. Decisions are handled by each surface so the button copy can
 * differ, but the preview itself stays in one place (TASK-23 C / TASK-21b).
 */
export function ApprovalBody({ approval }: { approval: Approval }) {
	const preview = approvalPreview(approval);
	return <div className="text-sm">
		{preview.outbound ? <>
			<div className="mb-2 flex flex-col gap-0.5">
				<span className="text-xs text-muted-foreground">收件人</span>
				<strong className="break-words text-sm font-normal text-foreground">{preview.recipient || "此操作未提供收件人"}</strong>
			</div>
			{preview.subject && <p className="mb-1.5 text-sm font-semibold text-foreground">{preview.subject}</p>}
			<p className="max-h-60 overflow-y-auto whitespace-pre-wrap break-words rounded-md border border-border bg-muted px-3 py-2 text-xs leading-relaxed text-muted-foreground">{preview.draft || preview.description || "此操作未提供草稿预览。"}</p>
		</> : <>
			{approval.tool_name === "automation_launch" ? <>
				<span className="text-xs text-muted-foreground">自动化触发的新档案袋</span>
				<p className="mt-1 whitespace-pre-wrap break-words text-sm leading-relaxed text-muted-foreground">{String(approval.arguments.user_setting ?? "")}<br />本次自动化任务：{String(approval.arguments.goal ?? "")}</p>
			</> : <>
			<span className="text-xs text-muted-foreground">{approval.tool_name === "workspace_delivery" ? "落盘提议" : approval.tool_name}</span>
			<p className="mt-1 max-h-60 overflow-y-auto whitespace-pre-wrap break-words text-sm leading-relaxed text-muted-foreground">{preview.description || "请确认是否允许这项操作。"}</p>
			</>}
		</>}
	</div>;
}
