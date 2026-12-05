import type { Approval } from "./api";
import { Printed } from "@/components/printed";
import { approvalPreview } from "./workspaceModel";

/**
 * Read-only preview of an approval, shared across chat, thread, and side panel.
 */
export function ApprovalBody({ approval, omitDiff = false }: { approval: Approval; omitDiff?: boolean }) {
	const effectiveApproval = omitDiff && "diff" in approval.arguments
		? { ...approval, arguments: Object.fromEntries(Object.entries(approval.arguments).filter(([key]) => key !== "diff")) }
		: approval;
	const preview = approvalPreview(effectiveApproval);
	return (
		<div className="flex flex-col gap-1.5 text-sm">
			{preview.outbound ? (
				<>
					<div className="flex flex-col gap-0.5">
						<span className="text-xs text-muted-foreground">收件人</span>
						<span className="break-words text-sm text-foreground">
							{preview.recipient || "此操作未提供收件人"}
						</span>
					</div>
					{preview.subject && <p className="text-sm font-medium text-foreground">{preview.subject}</p>}
					<Printed
						text={preview.draft || preview.description || "此操作未提供草稿预览。"}
						copyable={false}
					/>
				</>
			) : approval.tool_name === "automation_launch" ? (
				<>
					<span className="text-xs text-muted-foreground">自动化触发的新档案袋</span>
					<p className="whitespace-pre-wrap break-words text-sm leading-relaxed text-muted-foreground">
						{String(approval.arguments.user_setting ?? "")}
						<br />
						本次自动化任务：{String(approval.arguments.goal ?? "")}
					</p>
				</>
			) : (
				<>
					<span className="text-xs text-muted-foreground">
						{approval.tool_name === "workspace_delivery" ? "落盘提议" : approval.tool_name}
					</span>
					<p className="max-h-60 overflow-y-auto whitespace-pre-wrap break-words text-sm leading-relaxed text-foreground">
						{preview.description || "请确认是否允许这项操作。"}
					</p>
				</>
			)}
		</div>
	);
}
