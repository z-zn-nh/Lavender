import { useId, useState } from "react";
import { Field, FieldContent, FieldDescription, FieldError, FieldLabel } from "@/components/ui/field";
import { Switch } from "@/components/ui/switch";

// A thread-scoped UI preference only. Core and approval handlers never read it.
export function ThreadApprovalPlaceholder({ threadId }: { threadId: string }) {
  const id = useId();
  const storageKey = `lavender.thread.approval-placeholder.${threadId}`;
  const [checked, setChecked] = useState(() => {
    try {
      return window.localStorage.getItem(storageKey) === "true";
    } catch {
      return false;
    }
  });
  const [saveFailed, setSaveFailed] = useState(false);

  function save(next: boolean) {
    try {
      if (next) window.localStorage.setItem(storageKey, "true");
      else window.localStorage.removeItem(storageKey);
      setChecked(next);
      setSaveFailed(false);
    } catch {
      setSaveFailed(true);
    }
  }

  return <Field orientation="horizontal">
    <FieldContent>
      <FieldLabel htmlFor={id}>免审批（占位）</FieldLabel>
      <FieldDescription id={`${id}-description`}>仅保存本机偏好，待用户决定。开启也不会改变任何审批要求。</FieldDescription>
      {saveFailed && <FieldError>无法保存本机偏好，请重试。</FieldError>}
    </FieldContent>
    <Switch id={id} type="button" aria-describedby={`${id}-description`} checked={checked} onCheckedChange={save} />
  </Field>;
}
