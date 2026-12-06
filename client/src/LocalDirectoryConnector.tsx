import { useEffect, useState } from "react";
import { getFolders, getLocalDirWatches, setLocalDirWatch } from "./api";
import type { EnvironmentDirectoryWatch, FolderView, LocalDirWatchView } from "./api";
import { availableDirectoryFolders } from "./localDirConnectorModel";
import { Alert, AlertDescription } from "./components/ui/alert";
import { Badge } from "./components/ui/badge";
import { Button } from "./components/ui/button";
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "./components/ui/card";
import { Empty, EmptyDescription } from "./components/ui/empty";
import { Field, FieldDescription, FieldGroup, FieldLabel } from "./components/ui/field";
import { Input } from "./components/ui/input";
import { Item, ItemActions, ItemContent, ItemDescription, ItemGroup, ItemTitle } from "./components/ui/item";
import { Skeleton } from "./components/ui/skeleton";
import { Switch } from "./components/ui/switch";

export function LocalDirectoryConnector({ filter }: { filter: "all" | "connected" | "disconnected" }) {
  const [folders, setFolders] = useState<FolderView[]>([]);
  const [watches, setWatches] = useState<LocalDirWatchView[]>([]);
  const [environment, setEnvironment] = useState<EnvironmentDirectoryWatch[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [alias, setAlias] = useState("");
  const [folderId, setFolderId] = useState("");
  const [error, setError] = useState("");
  const eligible = availableDirectoryFolders(folders, watches);

  async function refresh() {
    setLoading(true);
    setLoadError("");
    try {
      const [folderResult, watchResult] = await Promise.all([getFolders(), getLocalDirWatches()]);
      setFolders(folderResult.folders);
      setWatches(watchResult.watches);
      setEnvironment(watchResult.environment);
    } catch {
      setLoadError("无法读取本地目录监听状态。");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { void refresh(); }, []);

  async function save(watch: LocalDirWatchView, enabled: boolean) {
    if (busy) return;
    setBusy(watch.id);
    setError("");
    try {
      const updated = await setLocalDirWatch({ folder_id: watch.folder_id, alias: watch.alias,
        enabled, interval_seconds: watch.interval_seconds });
      setWatches(items => items.map(item => item.id === updated.id ? updated : item));
    } catch {
      setError("无法更新目录授权；状态可能已变化，请刷新后重试。");
    } finally {
      setBusy(null);
    }
  }

  async function add() {
    const chosen = eligible.find(item => item.id === folderId);
    const cleanAlias = alias.trim();
    if (busy || !chosen || !/^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/.test(cleanAlias)) return;
    setBusy("new");
    setError("");
    try {
      const watch = await setLocalDirWatch({ folder_id: chosen.id, alias: cleanAlias, enabled: true, interval_seconds: 30 });
      setWatches(items => [...items, watch].sort((a, b) => a.alias.localeCompare(b.alias)));
      setAlias("");
      setFolderId("");
    } catch {
      setError("无法授权该登记目录；请检查路径、安全策略和别名后重试。");
    } finally {
      setBusy(null);
    }
  }

  const active = watches.some(item => item.enabled) || environment.length > 0;
  if (!loading && !loadError && filter !== "all" && (filter === "connected") !== active) return null;
  const disabled = loading || busy !== null || Boolean(loadError);
  const canAdd = !disabled && Boolean(folderId) && /^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/.test(alias.trim());

  return <Card size="sm" aria-label="本地目录监听" aria-busy={loading || busy !== null}>
    <CardHeader>
      <CardTitle>本地目录</CardTitle>
      <CardDescription>只读扫描元数据，产生不可信来源事件；不会读取或上传文件内容。登记文件夹不会自动授权监听。</CardDescription>
    </CardHeader>
    <CardContent><FieldGroup>
      {loading && <FieldGroup role="status" aria-label="正在读取登记目录与监听状态…">
        <Skeleton />
        <Skeleton />
      </FieldGroup>}
      {loadError && <Alert variant="destructive"><AlertDescription>{loadError}</AlertDescription></Alert>}
      {environment.length > 0 && <ItemGroup aria-label="环境变量配置的只读监听">
        {environment.map(item => <Item key={item.alias} variant="outline" size="sm">
          <ItemContent><ItemTitle>{item.alias}</ItemTitle>
            <ItemDescription>环境变量配置 · 只读，需修改 Core 配置管理</ItemDescription></ItemContent>
          <ItemActions><Badge variant="secondary">已配置</Badge></ItemActions>
        </Item>)}
      </ItemGroup>}
      {watches.length > 0 && <ItemGroup aria-label="授权的本地目录">
        {watches.map(watch => <Item key={watch.id} variant="outline" size="sm">
          <ItemContent><ItemTitle>{watch.alias}</ItemTitle>
            <ItemDescription>已登记目录 · {watch.interval_seconds} 秒 · {watch.enabled ? "已启用" : "已暂停"}</ItemDescription></ItemContent>
          <ItemActions><Switch aria-label={`监听 ${watch.alias}`} checked={watch.enabled} disabled={disabled}
            onCheckedChange={checked => void save(watch, checked)} /></ItemActions>
        </Item>)}
      </ItemGroup>}
      {!loading && !loadError && watches.length === 0 && environment.length === 0 && <Empty>
        <EmptyDescription>尚无本地目录监听。先从文件夹中登记目录，再在此单独授权。</EmptyDescription>
      </Empty>}
      {!loadError && <>
        <Field><FieldLabel>登记目录</FieldLabel>
          {eligible.length === 0 ? <FieldDescription>没有未绑定的已登记目录。</FieldDescription>
            : <ItemGroup aria-label="可授权的已登记目录">
              {eligible.map(folder => <Item key={folder.id} variant="outline" size="sm">
                <ItemContent><ItemTitle>登记目录</ItemTitle>
                  <ItemDescription>{folder.root_path}</ItemDescription></ItemContent>
                <ItemActions><Button type="button" size="sm" variant={folderId === folder.id ? "default" : "outline"}
                  aria-pressed={folderId === folder.id} disabled={disabled} onClick={() => setFolderId(folder.id)}>
                  {folderId === folder.id ? "已选择" : "选择"}
                </Button></ItemActions>
              </Item>)}
            </ItemGroup>}
          <FieldDescription>路径仅从本地登记目录读取；监听请求只发送 folder ID。</FieldDescription>
        </Field>
        <Field><FieldLabel htmlFor="local-dir-alias">监听别名</FieldLabel>
          <Input id="local-dir-alias" value={alias} disabled={disabled} maxLength={64}
            onChange={event => setAlias(event.target.value)} placeholder="例如 notes" />
        </Field>
      </>}
      {error && <Alert variant="destructive"><AlertDescription>{error}</AlertDescription></Alert>}
    </FieldGroup></CardContent>
    <CardFooter>
      <Button type="button" variant="outline" disabled={loading || busy !== null} onClick={() => void refresh()}>
        {loadError ? "重试" : "刷新目录状态"}
      </Button>
      {!loadError && (
        <Button type="button" disabled={!canAdd} onClick={() => void add()}>
          {busy === "new" ? "授权中…" : "授权并开始监听"}
        </Button>
      )}
    </CardFooter>
  </Card>;
}
