import { useEffect, useId, useState } from "react";
import { ApiError, getGitHubBindings, getGitHubSourceStatus, setGitHubBinding } from "./api";
import type { GitHubBinding, GitHubSourceStatus, TaskView } from "./api";
import { githubBindingRequest, githubStatusLabel } from "./githubConnectorModel";
import { Alert, AlertDescription } from "./components/ui/alert";
import { Badge } from "./components/ui/badge";
import { Button } from "./components/ui/button";
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "./components/ui/card";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "./components/ui/dropdown-menu";
import { Empty, EmptyDescription } from "./components/ui/empty";
import { Field, FieldDescription, FieldGroup, FieldLabel } from "./components/ui/field";
import { Input } from "./components/ui/input";
import { Item, ItemContent, ItemDescription, ItemGroup, ItemTitle } from "./components/ui/item";
import { Skeleton } from "./components/ui/skeleton";

type Snapshot = { status: GitHubSourceStatus; bindings: GitHubBinding[] };

export function GitHubConnector({ filter, targets }: {
  filter: "all" | "configured" | "unconfigured";
  targets: ReadonlyMap<string, TaskView>;
}) {
  const inputId = useId();
  const targetId = useId();
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [loadError, setLoadError] = useState(false);
  const [loading, setLoading] = useState(true);
  const [revision, setRevision] = useState(0);
  const [thread, setThread] = useState("");
  const [task, setTask] = useState("");
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState("");
  const [saved, setSaved] = useState(false);
  const target = targets.get(task);
  const payload = githubBindingRequest(thread, task, targets);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    void Promise.all([getGitHubSourceStatus(signal), getGitHubBindings(signal)])
      .then(([status, { bindings }]) => {
        if (signal.aborted) return;
        setSnapshot({ status, bindings });
      }).catch(() => {
        if (!signal.aborted) setLoadError(true);
      }).finally(() => {
        if (!signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [revision]);

  function refresh() {
    setLoading(true);
    setLoadError(false);
    setRevision(value => value + 1);
  }

  async function save() {
    if (!snapshot || !payload || saving || loading || loadError) return;
    setSaving(true);
    setSaved(false);
    setSaveError("");
    try {
      const binding = await setGitHubBinding(payload);
      setSnapshot(current => current && {
        ...current,
        bindings: [...current.bindings.filter(item => item.thread_id !== binding.thread_id), binding],
      });
      setSaved(true);
    } catch (error) {
      setSaveError(error instanceof ApiError && (error.status === 404 || error.status === 422)
        ? "通知 ID 或目标卷宗不可用，请检查后重试。" : "无法保存 GitHub 通知绑定，请重试。");
    } finally {
      setSaving(false);
    }
  }

  if (snapshot && !loadError && filter !== "all" && (filter === "configured") !== snapshot.status.enabled) return null;
  const blocked = loading || loadError || saving;
  return <Card size="sm" aria-label="GitHub 通知" aria-busy={loading || saving}>
    <CardHeader>
      <CardTitle>GitHub 通知</CardTitle>
      <CardDescription>只读采集通知，不会在 GitHub 上执行任何操作。令牌由 Core 环境配置。</CardDescription>
      {snapshot && !loadError && <FieldDescription>
        <Badge variant="secondary">{githubStatusLabel(snapshot.status)}</Badge>
      </FieldDescription>}
    </CardHeader>
    <CardContent>
      <FieldGroup>
        {loading && <FieldGroup role="status" aria-label="正在读取 GitHub 状态与绑定…">
          <Skeleton />
          <Skeleton />
        </FieldGroup>}
        {loadError && <Alert variant="destructive"><AlertDescription>无法读取 GitHub 状态或绑定。</AlertDescription></Alert>}
        {snapshot && !loadError && <>
          {snapshot.bindings.length === 0 && <Empty>
            <EmptyDescription>尚无 GitHub 通知绑定。</EmptyDescription>
          </Empty>}
          {snapshot.bindings.length > 0 && <ItemGroup aria-label="GitHub 通知绑定">
            {snapshot.bindings.map(binding => <Item variant="outline" size="sm" key={binding.thread_id}>
              <ItemContent>
                <ItemTitle>通知 ID：{binding.thread_id}</ItemTitle>
                <ItemDescription>{targets.get(binding.task_id)?.task.goal ?? "目标卷宗不可用"}</ItemDescription>
              </ItemContent>
            </Item>)}
          </ItemGroup>}
          <Field>
            <FieldLabel htmlFor={inputId}>GitHub 通知 ID</FieldLabel>
            <Input id={inputId} inputMode="numeric" value={thread} disabled={blocked}
              onChange={event => { setThread(event.target.value); setSaved(false); setSaveError(""); }} />
            <FieldDescription>填写通知的数字 ID（1–32 位），不是 Issue 或 PR 的编号。</FieldDescription>
          </Field>
          <Field>
            <FieldLabel htmlFor={targetId}>目标卷宗</FieldLabel>
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button id={targetId} type="button" variant="outline" disabled={blocked || targets.size === 0}>
                  {target?.task.goal ?? (targets.size ? "选择目标卷宗" : "没有可绑定的卷宗")}
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent>
                {[...targets.values()].map(item => <DropdownMenuItem key={item.task.id}
                  onSelect={() => { setTask(item.task.id); setSaved(false); setSaveError(""); }}>
                  {item.task.goal}
                </DropdownMenuItem>)}
              </DropdownMenuContent>
            </DropdownMenu>
          </Field>
        </>}
        {saveError && <Alert variant="destructive"><AlertDescription>{saveError}</AlertDescription></Alert>}
        {saved && <FieldDescription role="status">GitHub 通知绑定已保存。</FieldDescription>}
      </FieldGroup>
    </CardContent>
    <CardFooter>
      <Button type="button" variant="outline" disabled={loading || saving} onClick={refresh}>
        {loadError ? "重试" : "刷新 GitHub 状态"}
      </Button>
      {snapshot && !loadError && <Button type="button" disabled={blocked || !payload} onClick={() => void save()}>
        {saving ? "保存中…" : "保存 GitHub 绑定"}
      </Button>}
    </CardFooter>
  </Card>;
}
