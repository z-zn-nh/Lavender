import { useEffect, useState } from "react";
import { invoke, isTauri } from "@tauri-apps/api/core";
import { authorizeMail, getMailSourceStatus, revokeMail } from "./api";
import type { MailSourceStatus } from "./api";
import { mailConnectorState } from "./mailConnectorModel";
import { Alert, AlertDescription } from "./components/ui/alert";
import { Badge } from "./components/ui/badge";
import { Button } from "./components/ui/button";
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "./components/ui/card";
import { FieldDescription, FieldGroup } from "./components/ui/field";
import { Skeleton } from "./components/ui/skeleton";

export function MailConnector({ filter }: { filter: "all" | "connected" | "disconnected" }) {
  const desktop = isTauri();
  const [status, setStatus] = useState<MailSourceStatus | null>(null);
  const [reading, setReading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const [revision, setRevision] = useState(0);
  const [pending, setPending] = useState<"authorize" | "revoke" | null>(null);
  const [actionError, setActionError] = useState("");
  const state = mailConnectorState(status);

  useEffect(() => {
    if (pending) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer: ReturnType<typeof setTimeout> | undefined;
    async function read() {
      try {
        const next = await getMailSourceStatus(signal);
        if (signal.aborted) return;
        setStatus(next);
        setLoadError(false);
        if (next.authorization === "authorizing") timer = setTimeout(() => void read(), 2000);
      } catch {
        if (!signal.aborted) setLoadError(true);
      } finally {
        if (!signal.aborted) setReading(false);
      }
    }
    void read();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [revision, pending]);

  useEffect(() => {
    if (pending) return;
    const onFocus = () => setRevision(value => value + 1);
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, [pending]);

  function refresh() {
    setReading(true);
    setActionError("");
    setRevision(value => value + 1);
  }

  async function authorize() {
    if (!desktop || pending || reading || loadError || !state.canAuthorize) return;
    setPending("authorize");
    setActionError("");
    try {
      const { authorization_url } = await authorizeMail();
      await invoke("open_gmail_authorization", { url: authorization_url });
    } catch {
      setActionError("无法启动 Gmail 授权。如果状态显示等待授权，可先取消再试。");
    } finally {
      setReading(true);
      setPending(null);
    }
  }

  async function revoke() {
    if (pending || reading || loadError || !state.canRevoke) return;
    setPending("revoke");
    setActionError("");
    try {
      await revokeMail();
    } catch {
      setActionError("Core 未确认取消或断开，请检查状态后重试。");
    } finally {
      setReading(true);
      setPending(null);
    }
  }

  if (status && !loadError && filter !== "all" && (filter === "connected") !== state.connected) return null;
  const blocked = reading || pending !== null;
  return <Card size="sm" aria-label="Gmail" aria-busy={blocked}>
    <CardHeader>
      <CardTitle>Gmail</CardTitle>
      <CardDescription>只读采集邮件通知，不发送邮件。</CardDescription>
    </CardHeader>
    <CardContent>
      <FieldGroup>
        {loadError ? <Alert variant="destructive"><AlertDescription>无法读取 Gmail 状态。</AlertDescription></Alert>
          : status ? <FieldDescription role="status"><Badge variant="secondary">{state.label}</Badge></FieldDescription>
            : <FieldGroup role="status" aria-label="读取 Gmail 状态…"><Skeleton /></FieldGroup>}
        {!loadError && state.authorizing && <FieldDescription>请在系统浏览器完成授权；也可以在此取消。</FieldDescription>}
        {!loadError && state.canAuthorize && !desktop && <FieldDescription>请在 Lavender 桌面应用中授权。</FieldDescription>}
        {actionError && <Alert variant="destructive"><AlertDescription>{actionError}</AlertDescription></Alert>}
      </FieldGroup>
    </CardContent>
    <CardFooter>
      <Button type="button" variant="outline" disabled={blocked} onClick={refresh}>
        {loadError ? "重试" : "刷新 Gmail 状态"}
      </Button>
      {!loadError && state.canAuthorize && desktop && <Button type="button" disabled={blocked} onClick={() => void authorize()}>
        {pending === "authorize" ? "正在打开…" : "连接 Gmail"}
      </Button>}
      {!loadError && state.canRevoke && <Button type="button" variant="outline" disabled={blocked} onClick={() => void revoke()}>
        {pending === "revoke" ? "处理中…" : state.authorizing ? "取消 Gmail 授权"
          : status?.authorization === "unconfigured" ? "清除本地凭据" : "断开 Gmail"}
      </Button>}
    </CardFooter>
  </Card>;
}
