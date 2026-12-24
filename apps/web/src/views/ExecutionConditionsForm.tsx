import { useEffect, useState } from "react";
import type { ApiExecutionConditions } from "@scholarflow/schemas";
import { getExecutionConditions } from "../services/researchService";
import type { WorkflowActions } from "../types/workflow";

const fields = [
  ["access_evidence", "核验依据", "本地测试通过的记录号或 API 探测结果及工单号"],
  ["provider", "API 提供方", "使用 API 时填写"],
  ["model_version", "模型版本", "例如 LLaVA-1.5"],
  ["sample_size", "样本量", "正整数，例如 120"],
  ["seed", "随机种子", "非负整数，可为 0"],
  ["run_protocol", "运行协议", "例如 python evaluate.py --config run.yaml"],
  ["compute", "设备与算力", "例如 1x A100 40GB 或 1000 requests"],
  ["resource_budget", "资源预算", "例如 8 GPU-hours"],
  ["success_threshold", "成功阈值", "例如 accuracy >= 90%"],
  ["stopping_threshold", "停止阈值", "例如 stop after 8 GPU-hours"],
  ["annotation_protocol", "标注协议", "需要人工评测时填写方法、人数与工时"],
] as const;

const sensitive = /(?:api[_ -]?key|token|password|secret|authorization|credential|密钥|密码|令牌)(?:\s*[:=]|\s+\S)|\bbearer\s+|(?:sk-|gh[pousr]_|github_pat_|AKIA)[\w-]{8,}|https?:\/\/[^\s/]+@|-----BEGIN .*PRIVATE KEY|[a-z0-9_+/=-]{40,}/i;

export function ExecutionConditionsForm({ projectId, anchorId, title, disabled, onGenerate }: {
  projectId: string;
  anchorId: string;
  title: string;
  disabled: boolean;
  onGenerate: WorkflowActions["onCreateResearchDecision"];
}) {
  const [requested, setRequested] = useState(false);
  const [retry, setRetry] = useState(0);
  const [draft, setDraft] = useState<ApiExecutionConditions | null>(null);
  const [otherAnchor, setOtherAnchor] = useState(false);
  const [canClear, setCanClear] = useState(false);
  const [confirmClear, setConfirmClear] = useState(false);
  const [issue, setIssue] = useState("");
  const [notice, setNotice] = useState("");
  useEffect(() => {
    if (!requested) return;
    const controller = new AbortController();
    getExecutionConditions(projectId, { signal: controller.signal }).then(data => {
      if (controller.signal.aborted) return;
      const different = Boolean(data.anchor_paper_id && data.anchor_paper_id !== anchorId);
      setOtherAnchor(different);
      setDraft(data.anchor_paper_id === anchorId ? data : {});
      setCanClear(data.anchor_paper_id === anchorId);
    }).catch(() => {
      if (!controller.signal.aborted) setIssue("读取失败，尚未覆盖已保存的执行条件。请重试。");
    });
    return () => controller.abort();
  }, [projectId, anchorId, requested, retry]);

  function update(key: keyof ApiExecutionConditions, value: string) {
    setDraft(previous => ({ ...previous, [key]: value }));
    setConfirmClear(false);
    setNotice("尚未保存。生成计划只会沿用已保存的条件。");
    setIssue("");
  }

  async function submit(clear: boolean) {
    if (!draft || disabled) return;
    setIssue("");
    setNotice("");
    const conditions = clear ? {} : { ...draft, anchor_paper_id: anchorId };
    if (Object.values(conditions).some(value => sensitive.test(String(value)))) {
      setIssue("请移除密钥、令牌或密码，仅填写核验记录。");
      return;
    }
    if (!await onGenerate(conditions)) {
      setIssue("保存失败，请核对输入、锚点和网络连接后再试。");
      return;
    }
    setConfirmClear(false);
    setCanClear(!clear);
    setOtherAnchor(false);
    setDraft(conditions);
    setNotice(clear ? "已清空项目执行条件并重新评估。" : "已保存并重新评估，请查看下方各项检查结果。");
  }

  return (
    <details className="execution-editor" onToggle={event => { if (event.currentTarget.open) setRequested(true); }}>
      <summary>录入项目执行条件</summary>
      <p>绑定当前论文：{title}。只填写本项目已核对的信息。留空表示未知。不要填写密钥、令牌或密码。</p>
      {otherAnchor ? <p role="status">已有条件属于另一篇论文，不会套用。保存后将替换原条件。</p> : null}
      <form aria-label="项目执行条件" autoComplete="off" onSubmit={event => { event.preventDefault(); void submit(false); }}>
        {draft ? <>
          <fieldset disabled={disabled}>
            <label>访问方式
              <select value={draft.access_type ?? ""} onChange={event => update("access_type", event.target.value)}>
                <option value="">未指定</option>
                <option value="code">本地代码</option>
                <option value="api">API</option>
              </select>
            </label>
            <label>访问状态
              <select value={draft.access_status ?? ""} onChange={event => update("access_status", event.target.value)}>
                <option value="">未指定</option>
                <option value="unknown">尚未核验</option>
                <option value="unavailable">明确无权限</option>
                <option value="verified">已核验（需提供依据）</option>
              </select>
            </label>
            {fields.map(([key, label, hint]) => (
              <label key={key}>{label}
                <input type="text" placeholder={hint} value={draft[key] ?? ""}
                  maxLength={["access_evidence", "run_protocol", "annotation_protocol"].includes(key) ? 300 : 160}
                  onChange={event => update(key, event.target.value)} />
              </label>
            ))}
          </fieldset>
          <div className="execution-actions">
            <button type="submit" className="desk-primary" disabled={disabled}>保存并重新评估</button>
            {canClear && <button type="button" className="secondary-command" disabled={disabled} onClick={() => {
              if (confirmClear) void submit(true); else setConfirmClear(true);
            }}>{confirmClear ? "确认清空" : "清空已存条件"}</button>}
            {confirmClear && <button type="button" className="secondary-command" disabled={disabled} onClick={() => setConfirmClear(false)}>取消</button>}
          </div>
        </> : !issue ? <p>正在读取项目条件…</p> : (
          <button type="button" className="secondary-command" onClick={() => { setRetry(attempt => attempt + 1); setIssue(""); }}>重试</button>
        )}
        {issue ? <p role="alert">{issue}</p> : null}
        {notice ? <p role="status">{notice}</p> : null}
      </form>
    </details>
  );
}
