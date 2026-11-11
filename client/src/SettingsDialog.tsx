import type { SettingsPage } from "./Sidebar";
import { Icon } from "./ui";
import {
	Dialog,
	DialogContent,
	DialogDescription,
	DialogTitle,
} from "./components/ui/dialog";
import { Input } from "./components/ui/input";
import { Separator } from "./components/ui/separator";

export default function SettingsDialog({ page, connected, onClose }: { page: SettingsPage; connected: boolean; onClose: () => void }) {
	const titles = { rename: "怎么称呼我", persona: "人设", connectors: "连接器", settings: "设置" };
	return <Dialog open onOpenChange={open => { if (!open) onClose(); }}>
		<DialogContent aria-describedby={undefined} className="gap-0 p-6">
			<div className="flex items-center justify-between pb-5">
				<DialogTitle>{titles[page]}</DialogTitle>
				<DialogDescription className="sr-only">{titles[page]}</DialogDescription>
			</div>
			{page === "rename" && <>
				<label className="mb-2 block text-xs text-dim" htmlFor="bot-name">名字</label>
				<Input id="bot-name" value="Lavender" readOnly className="h-9 bg-white/[0.04] text-sm" />
				<p className="mt-3 text-xs text-dim">改名功能暂未开放。</p>
			</>}
			{page === "persona" && <div className="pb-4 text-dim">
				<p className="mb-2 text-sm text-ink">还没有可编辑的人设</p>
				<span className="text-xs">人设设置开放后，可以在这里调整。</span>
			</div>}
			{page === "connectors" && <div className="flex flex-col items-start gap-3 pb-4">
				<Icon name="plug" size={24} className="text-dim" />
				<p className="text-sm text-ink">暂时没有可连接的服务</p>
				<span className="text-xs leading-relaxed text-dim">账号连接功能尚未开放。需要账号的任务，可以稍后回到 Inbox 继续。</span>
			</div>}
			{page === "settings" && <div className="pb-2">
				<div className="flex items-center justify-between py-3 text-sm"><span className="text-dim">外观</span><strong className="font-normal text-ink">暗色</strong></div>
				<Separator className="bg-white/[0.06]" />
				<div className="flex items-center justify-between py-3 text-sm"><span className="text-dim">服务连接</span><strong className="font-normal text-ink">{connected ? "已连接" : "正在重连"}</strong></div>
				<Separator className="bg-white/[0.06]" />
				<div className="flex items-center justify-between py-3 text-sm"><span className="text-dim">应用</span><strong className="font-normal text-ink">Lavender</strong></div>
			</div>}
		</DialogContent>
	</Dialog>;
}
