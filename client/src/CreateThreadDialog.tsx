import { useEffect, useId, useRef, useState } from "react";
import type { FormEvent } from "react";
import { ChevronDown } from "lucide-react";
import { getThreadDirectoryOptions, getThreadRuntimes } from "./api";
import type {
	FolderView,
	ThreadCreateRequest,
	ThreadDetail,
	ThreadDirectoryOptions,
	ThreadRole,
	ThreadRuntime,
} from "./api";
import { errorText } from "./workspaceModel";
import { threadRuntimeLabel, threadRuntimeOptionText, visibleThreadRuntimes } from "./threadRuntimeModel";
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
import { Field, FieldDescription, FieldGroup, FieldLabel } from "@/components/ui/field";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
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
	const directoryLabelId = useId();
	const goalId = useId();
	const [folderId, setFolderId] = useState("");
	const [goalDraft, setGoalDraft] = useState("");
	const [role, setRole] = useState<ThreadRole>("writer");
	const [adapter, setAdapter] = useState<ThreadAdapter>("pi_rpc");
	const [directoryMode, setDirectoryMode] = useState<NonNullable<ThreadCreateRequest["directory_mode"]>>("auto");
	const [directoryProbe, setDirectoryProbe] = useState<{ key: string; options?: ThreadDirectoryOptions } | null>(null);
	const [probeRetry, setProbeRetry] = useState(0);
	const [runtimes, setRuntimes] = useState<ThreadRuntime[] | null>(null);
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const prevOpenRef = useRef(false);

	useEffect(() => {
		const wasOpen = prevOpenRef.current;
		prevOpenRef.current = open;
		if (open && !wasOpen) {
			setError(null);
			setFolderId(initialFolderId || folders[0]?.id || "");
			setGoalDraft("");
			setRole("writer");
			setAdapter("pi_rpc");
			setDirectoryMode("auto");
			setDirectoryProbe(null);
		}
	}, [open, initialFolderId, folders]);

	useEffect(() => {
		if (!open || runtimes !== null) return;
		let cancelled = false;
		void getThreadRuntimes()
			.then(({ runtimes: rows }) => {
				if (!cancelled) setRuntimes(rows);
			})
			.catch((exc) => {
				if (!cancelled) setError(errorText(exc));
			});
		return () => {
			cancelled = true;
		};
	}, [open, runtimes]);

	const selectedFolder = folders.find((f) => f.id === folderId) ?? folders[0] ?? null;
	const visibleRuntimes = runtimes ? visibleThreadRuntimes(runtimes) : [];
	const selectedRuntime = visibleRuntimes.find((r) => r.adapter === adapter) ?? null;
	const targetFolderId = selectedFolder?.id ?? "";
	const probeKey = `${targetFolderId}:${adapter}:${probeRetry}`;
	const probe = directoryProbe?.key === probeKey ? directoryProbe : null;
	const directoryBlocked = directoryMode !== "auto" && (!probe?.options || Boolean(probe.options[`${directoryMode}_reason`]));

	useEffect(() => {
		if (!open || !targetFolderId || !selectedRuntime?.available) return;
		const controller = new AbortController();
		void getThreadDirectoryOptions(targetFolderId, adapter, controller.signal).then(
			options => { if (!controller.signal.aborted) setDirectoryProbe({ key: probeKey, options }); },
			() => { if (!controller.signal.aborted) setDirectoryProbe({ key: probeKey }); },
		);
		return () => controller.abort();
	}, [open, targetFolderId, adapter, selectedRuntime?.available, probeKey]);

	async function handleSubmit(event: FormEvent) {
		event.preventDefault();
		if (busy || !onCreateThread || directoryBlocked) return;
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
				directory_mode: directoryMode,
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
									<DropdownMenuRadioGroup value={selectedFolder?.id ?? ""} onValueChange={setFolderId}>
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
													: threadRuntimeLabel(adapter)}
										</span>
										<ChevronDown className="size-4 shrink-0 opacity-60" />
									</Button>
								</DropdownMenuTrigger>
								<DropdownMenuContent className="w-[var(--radix-dropdown-menu-trigger-width)]">
									<DropdownMenuRadioGroup
										value={adapter}
										onValueChange={(value) => {
											setAdapter(value as ThreadAdapter);
											setDirectoryMode("auto");
										}}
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

						<Field>
							<FieldLabel id={directoryLabelId}>目录模式</FieldLabel>
							<RadioGroup aria-labelledby={directoryLabelId} value={directoryMode} disabled={busy}
								onValueChange={value => {
									if (value === "auto" || value === "shared" || value === "worktree") setDirectoryMode(value);
								}}>
								<Field orientation="horizontal">
									<RadioGroupItem id={`${directoryLabelId}-auto`} value="auto" />
									<FieldLabel htmlFor={`${directoryLabelId}-auto`}>自动（保持原有规则）</FieldLabel>
								</Field>
								<Field orientation="horizontal">
									<RadioGroupItem id={`${directoryLabelId}-shared`} value="shared" disabled={!probe?.options || !!probe.options.shared_reason} />
									<FieldLabel htmlFor={`${directoryLabelId}-shared`}>使用登记目录</FieldLabel>
								</Field>
								<Field orientation="horizontal">
									<RadioGroupItem id={`${directoryLabelId}-worktree`} value="worktree" disabled={!probe?.options || !!probe.options.worktree_reason} />
									<FieldLabel htmlFor={`${directoryLabelId}-worktree`}>独立 worktree（Git）</FieldLabel>
								</Field>
							</RadioGroup>
							{targetFolderId && selectedRuntime?.available && !probe && <FieldDescription role="status">正在检查目录选项…</FieldDescription>}
							{probe && !probe.options && <Alert><AlertDescription>无法检查目录选项。</AlertDescription>
								<Button type="button" variant="outline" size="sm" onClick={() => setProbeRetry(n => n + 1)}>重试目录检查</Button>
							</Alert>}
							{probe?.options?.shared_reason && <FieldDescription>{probe.options.shared_reason}</FieldDescription>}
							{probe?.options?.worktree_reason && <FieldDescription>{probe.options.worktree_reason}</FieldDescription>}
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
							disabled={busy || directoryBlocked || !selectedRuntime?.available}
						>
							{busy ? "创建中…" : "新建线程"}
						</Button>
					</DialogFooter>
				</form>
			</DialogContent>
		</Dialog>
	);
}
