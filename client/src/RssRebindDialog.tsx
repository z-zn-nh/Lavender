import { useId, useRef, useState } from "react";
import { setRssBinding } from "./api";
import type { RssBinding, TaskView } from "./api";
import { Alert, AlertDescription } from "./components/ui/alert";
import { Button } from "./components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger } from "./components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuRadioGroup, DropdownMenuRadioItem, DropdownMenuTrigger } from "./components/ui/dropdown-menu";
import { Field, FieldGroup, FieldLabel } from "./components/ui/field";
import { Input } from "./components/ui/input";
import { RadioGroup, RadioGroupItem } from "./components/ui/radio-group";

export function RssRebindDialog({ initialUrl, targets, onSaved }: {
  initialUrl: string;
  targets: ReadonlyMap<string, TaskView>;
  onSaved: (binding: RssBinding) => void;
}) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const [url, setUrl] = useState("");
  const [scope, setScope] = useState<"" | "feed" | "item">("");
  const [item, setItem] = useState("");
  const [taskId, setTaskId] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const pending = useRef(false);
  const target = targets.get(taskId);
  const ready = Boolean(url.trim() && scope && target && (scope !== "item" || item.trim()));

  function changeOpen(next: boolean) {
    if (pending.current) return;
    if (next) {
      setUrl(initialUrl);
      setScope("");
      setItem("");
      setTaskId("");
      setError("");
    }
    setOpen(next);
  }

  async function save() {
    if (pending.current || !ready || !scope || !target) return;
    pending.current = true;
    setBusy(true);
    setError("");
    try {
      const binding = await setRssBinding({ feed_url: url.trim(), scope, task_id: taskId,
        item_id: scope === "item" ? item.trim() : null });
      setOpen(false);
      onSaved(binding);
    } catch (error) {
      setError(error instanceof Error ? error.message : "无法保存 RSS 重绑，请重试。");
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  return <Dialog modal open={open} onOpenChange={changeOpen}>
    <DialogTrigger asChild><Button type="button" variant="link" size="sm" className="px-0">手动重绑到 RSS 资源</Button></DialogTrigger>
    <DialogContent showCloseButton={!busy} className="sm:max-w-md">
      <DialogHeader>
        <DialogTitle>确认 RSS 手动重绑</DialogTitle>
        <DialogDescription>旧绑定保持停用。保存新绑定不会开启定时监听，也不会补发历史。</DialogDescription>
      </DialogHeader>
      <FieldGroup>
        <Field>
          <FieldLabel htmlFor={`${id}-url`}>Feed URL</FieldLabel>
          <Input id={`${id}-url`} type="url" value={url} disabled={busy} onChange={event => setUrl(event.target.value)} />
        </Field>
        <Field>
          <FieldLabel id={`${id}-scope`}>匹配范围</FieldLabel>
          <RadioGroup aria-labelledby={`${id}-scope`} value={scope} disabled={busy}
            onValueChange={value => { if (value === "feed" || value === "item") setScope(value); }}>
            <Field orientation="horizontal"><RadioGroupItem id={`${id}-feed`} value="feed" /><FieldLabel htmlFor={`${id}-feed`}>整个 Feed</FieldLabel></Field>
            <Field orientation="horizontal"><RadioGroupItem id={`${id}-item`} value="item" /><FieldLabel htmlFor={`${id}-item`}>指定条目</FieldLabel></Field>
          </RadioGroup>
        </Field>
        {scope === "item" && <Field>
          <FieldLabel htmlFor={`${id}-item-id`}>上游 Item ID</FieldLabel>
          <Input id={`${id}-item-id`} value={item} disabled={busy} onChange={event => setItem(event.target.value)} />
        </Field>}
        <Field>
          <FieldLabel htmlFor={`${id}-target`}>目标卷宗</FieldLabel>
          <DropdownMenu>
            <DropdownMenuTrigger asChild><Button id={`${id}-target`} type="button" variant="outline" disabled={busy || targets.size === 0} className="w-full max-w-full justify-between font-normal">
              <span className="truncate">{target?.task.goal ?? (targets.size ? "选择有效目标卷宗" : "没有可用的目标卷宗")}</span>
            </Button></DropdownMenuTrigger>
            <DropdownMenuContent><DropdownMenuRadioGroup value={target ? taskId : ""} onValueChange={setTaskId}>
              {[...targets.values()].map(({ task }) => <DropdownMenuRadioItem key={task.id} value={task.id}>{task.goal}</DropdownMenuRadioItem>)}
            </DropdownMenuRadioGroup></DropdownMenuContent>
          </DropdownMenu>
        </Field>
        {error && <Alert variant="destructive"><AlertDescription>{error}</AlertDescription></Alert>}
      </FieldGroup>
      <DialogFooter>
        <Button type="button" variant="outline" disabled={busy} onClick={() => changeOpen(false)}>取消</Button>
        <Button type="button" disabled={busy || !ready} onClick={() => void save()}>{busy ? "保存中…" : "确认并保存重绑"}</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>;
}
