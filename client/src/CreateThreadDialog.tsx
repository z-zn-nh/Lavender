import { useEffect, useId, useState } from "react";
import type { FormEvent } from "react";
import { ChevronDown } from "lucide-react";
import { getThreadRuntimes } from "./api";
import type {
	FolderView,
	ThreadCreateRequest,
	ThreadDetail,
	ThreadRole,
	ThreadRuntime,
} from "./api";
import { errorText } from "./workspaceModel";
import { threadRuntimeOptionText, visibleThreadRuntimes } from "./threadRuntimeModel";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
	Dialog,
	DialogContent,
	DialogDescription,
	DialogFooter,
	DialogHeader,
	DialogTitle,
} from "@/components/ui/dialog";
import {
	DropdownMenu,
	DropdownMenuContent,
	DropdownMenuRadioGroup,
	DropdownMenuRadioItem,
	DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Field, FieldGroup, FieldLabel } from "@/components/ui/field";
import { Textarea } from "@/components/ui/textarea";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";

type ThreadAdapter = NonNullable<ThreadCreateRequest["adapter"]>;

export function CreateThreadDialog({
	open,
	initialFolderId,
	folders,
	onOpenChange,
	onCreateThread,
	onCreated,
}: {
	open: boolean;
	initialFolderId?: string;
	folders: FolderView[];
	onOpenChange: (open: boolean) => void;
	onCreateThread?: (payload: ThreadCreateRequest) => Promise<ThreadDetail>;
	onCreated: (detail: ThreadDetail) => void;
}) {
	const folderLabelId = useId();
	const runtimeLabelId = useId();
	const goalId = useId();
	const [folderId, setFolderId] = useState("");
	const [goalDraft, setGoalDraft] = useState("");
	const [role, setRole] = useState<ThreadRole>("writer");
	const [adapter, setAdapter] = useState<ThreadAdapter>("pi_rpc");
	const [runtimes, setRuntimes] = useState<ThreadRuntime[] | null>(null);
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState<string | null>(null);

	useEffect(() => {
		if (!open) return;
		setError(null);
		setFolderId(initialFolderId || folders[0]?.id || "");
		setGoalDraft("");
		setRole("writer");
		setAdapter("pi_rpc");
		if (runtimes === null) {
			void getThreadRuntimes()
				.then(({ runtimes: rows }) => setRuntimes(rows))
				.catch((exc) => setError(errorText(exc)));
		}
	}, [open, initialFolderId, folders, runtimes]);

	const selectedFolder = folders.find((f) => f.id === folderId) ?? folders[0] ?? null;
	const visibleRuntimes = runtimes ? visibleThreadRuntimes(runtimes) : [];
	const selectedRuntime = visibleRuntimes.find((r) => r.adapter === adapter) ?? null;

	async function handleSubmit(event: FormEvent) {
		event.preventDefault();
		if (busy || !onCreateThread) return;
		const targetFolderId = folderId || folders[0]?.id || "";
		const goal = goalDraft.trim();
		if (!targetFolderId) {
			setError("请先登记至少一个文件夹。");
			return;
		}
		if (!goal) {
			setError("请输入线程目标。");
			return;
		}
		const chosen = runtimes?.find((runtime) => runtime.adapter === adapter);
		if (!chosen?.available) {
			setError(chosen?.reason ?? "正在检查运行时可用性，请稍候。");
			return;
		}
		setBusy(true);
		setError(null);
		try {
			const detail = await onCreateThread({
				folder_id: targetFolderId,
				goal,
				adapter,
				role,
			});
			setGoalDraft("");
			onOpenChange(false);
			onCreated(detail);
		} catch (exc) {
			setError(errorText(exc));
		} finally {
			setBusy(false);
		}
	}

	return (
		<Dialog open={open} onOpenChange={onOpenChange}>
			<DialogContent className="max-w-md">
				<DialogHeader>
					<DialogTitle>新建线程</DialogTitle>
					<DialogDescription>
						在已登记文件夹下开启一个独立 Agent 线程（默认 Pi RPC）。
					</DialogDescription>
				</DialogHeader>
				<form onSubmit={(event) => void handleSubmit(event)} className="flex flex-col gap-3">
					<FieldGroup className="gap-3">
						<Field>
							<FieldLabel id={folderLabelId}>所属文件夹</FieldLabel>
							<DropdownMenu>
								<DropdownMenuTrigger asChild>
									<Button
										type="button"
										variant="outline"
										aria-labelledby={folderLabelId}
										disabled={folders.length === 0}
										className="w-full justify-between font-normal"
									>
										<span className="truncate">
											{selectedFolder?.root_path ?? "请先登记文件夹"}
										</span>
										<ChevronDown className="size-4 shrink-0 opacity-60" />
									</Button>
								</DropdownMenuTrigger>
								<DropdownMenuContent className="w-[var(--radix-dropdown-menu-trigger-width)]">
									<DropdownMenuRadioGroup value={folderId} onValueChange={setFolderId}>
										{folders.map((folder) => (
											<DropdownMenuRadioItem key={folder.id} value={folder.id}>
												<span className="truncate">{folder.root_path}</span>
											</DropdownMenuRadioItem>
										))}
									</DropdownMenuRadioGroup>
								</DropdownMenuContent>
							</DropdownMenu>
						</Field>

						<Field>
							<FieldLabel id={runtimeLabelId}>运行时</FieldLabel>
							<DropdownMenu>
								<DropdownMenuTrigger asChild>
									<Button
										type="button"
										variant="outline"
										aria-labelledby={runtimeLabelId}
										className="w-full justify-between font-normal"
									>
										<span className="truncate">
											{runtimes === null
												? "正在检查本地运行时…"
												: selectedRuntime
													? threadRuntimeOptionText(selectedRuntime)
													: adapter}
										</span>
										<ChevronDown className="size-4 shrink-0 opacity-60" />
									</Button>
								</DropdownMenuTrigger>
								<DropdownMenuContent className="w-[var(--radix-dropdown-menu-trigger-width)]">
									<DropdownMenuRadioGroup
										value={adapter}
										onValueChange={(value) => setAdapter(value as ThreadAdapter)}
									>
										{runtimes === null ? (
											<DropdownMenuRadioItem value="pi_rpc" disabled>
												正在检查本地运行时…
											</DropdownMenuRadioItem>
										) : (
											visibleRuntimes.map((runtime) => (
												<DropdownMenuRadioItem
													key={runtime.adapter}
													value={runtime.adapter}
													disabled={!runtime.available}
												>
													{threadRuntimeOptionText(runtime)}
												</DropdownMenuRadioItem>
											))
										)}
									</DropdownMenuRadioGroup>
								</DropdownMenuContent>
							</DropdownMenu>
						</Field>

						<Field>
							<FieldLabel htmlFor={goalId}>线程目标</FieldLabel>
							<Textarea
								id={goalId}
								rows={2}
								value={goalDraft}
								onChange={(event) => setGoalDraft(event.currentTarget.value)}
								placeholder="描述这条线程需要完成的目标…"
								className="resize-none"
							/>
						</Field>

						<Field>
							<FieldLabel>角色</FieldLabel>
							<ToggleGroup
								type="single"
								value={role}
								onValueChange={(value) => {
									if (value === "writer" || value === "reviewer") setRole(value);
								}}
								variant="outline"
								spacing={2}
								className="grid w-full grid-cols-2"
							>
								<ToggleGroupItem value="writer" className="w-full text-xs">
									写（writer）
								</ToggleGroupItem>
								<ToggleGroupItem value="reviewer" className="w-full text-xs">
									审（reviewer · 只读）
								</ToggleGroupItem>
							</ToggleGroup>
						</Field>
					</FieldGroup>

					{error && (
						<Alert variant="destructive">
							<AlertDescription>{error}</AlertDescription>
						</Alert>
					)}

					<DialogFooter>
						<Button type="button" variant="ghost" onClick={() => onOpenChange(false)}>
							取消
						</Button>
						<Button
							type="submit"
							disabled={busy || !runtimes?.some((runtime) => runtime.adapter === adapter && runtime.available)}
						>
							{busy ? "创建中…" : "新建线程"}
						</Button>
					</DialogFooter>
				</form>
			</DialogContent>
		</Dialog>
	);
}
