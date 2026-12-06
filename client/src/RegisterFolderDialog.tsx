import { useEffect, useId, useRef, useState } from "react";
import type { FormEvent } from "react";
import type { FolderView } from "./api";
import { errorText } from "./workspaceModel";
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
import { Field, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";

export function RegisterFolderDialog({
	open,
	onOpenChange,
	onRegisterFolder,
	onRegistered,
}: {
	open: boolean;
	onOpenChange: (open: boolean) => void;
	onRegisterFolder?: (rootPath: string) => Promise<FolderView>;
	onRegistered: (folder: FolderView) => void;
}) {
	const inputId = useId();
	const [rootPathDraft, setRootPathDraft] = useState("");
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const prevOpenRef = useRef(false);

	useEffect(() => {
		const wasOpen = prevOpenRef.current;
		prevOpenRef.current = open;
		if (open && !wasOpen) {
			setError(null);
		}
	}, [open]);

	function handleOpenChange(next: boolean) {
		if (next) setError(null);
		onOpenChange(next);
	}

	async function handleSubmit(event: FormEvent) {
		event.preventDefault();
		if (busy || !onRegisterFolder) return;
		const trimmed = rootPathDraft.trim();
		if (!trimmed) {
			setError("请输入本地目录路径。");
			return;
		}
		setBusy(true);
		setError(null);
		try {
			const folder = await onRegisterFolder(trimmed);
			onRegistered(folder);
			setRootPathDraft("");
			onOpenChange(false);
		} catch (exc) {
			setError(errorText(exc));
		} finally {
			setBusy(false);
		}
	}

	return (
		<Dialog open={open} onOpenChange={handleOpenChange}>
			<DialogContent className="sm:max-w-md">
				<DialogHeader>
					<DialogTitle>登记文件夹</DialogTitle>
					<DialogDescription>
						输入本地目录或 Git 仓库绝对路径，登记后可在该目录下创建并管理线程。
					</DialogDescription>
				</DialogHeader>
				<form onSubmit={(event) => void handleSubmit(event)} className="flex flex-col gap-3">
					<Field>
						<FieldLabel htmlFor={inputId} className="sr-only">
							文件夹路径
						</FieldLabel>
						<Input
							id={inputId}
							type="text"
							value={rootPathDraft}
							onChange={(event) => setRootPathDraft(event.currentTarget.value)}
							placeholder="例如 D:\Lavender 或 /Users/name/project"
							aria-label="文件夹路径"
						/>
					</Field>
					{error && (
						<Alert variant="destructive">
							<AlertDescription>{error}</AlertDescription>
						</Alert>
					)}
					<DialogFooter>
						<Button type="button" variant="ghost" onClick={() => onOpenChange(false)}>
							取消
						</Button>
						<Button type="submit" disabled={busy}>
							{busy ? "登记中…" : "登记"}
						</Button>
					</DialogFooter>
				</form>
			</DialogContent>
		</Dialog>
	);
}
