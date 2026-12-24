"""Separate reported paper settings from project-scoped execution evidence.

No code, URL, or protocol found in a card is executed. Access evidence is a
project record of a check, not an assertion that ScholarFlow ran a live probe.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from scholarflow_api.research_decisions import ExperimentAnchor

LABELS = {
    "code_or_api": ("API access", "Code access", "Access", "访问权限"),
    "model_version": ("Model version", "Model", "模型版本"),
    "sample_size": ("Sample size", "Samples", "样本量"),
    "seed": ("Seed", "Random seed", "随机种子"),
    "run_protocol": ("Protocol", "Run protocol", "Command", "运行协议"),
    "compute": ("Compute", "Device", "Hardware", "算力", "设备"),
    "resource_budget": ("Resource budget", "Budget", "Request budget", "资源预算", "费用上限"),
    "annotation": ("Annotation protocol", "Annotation", "标注协议"),
    "success_threshold": ("Success threshold", "Success criterion", "成功阈值"),
    "stopping_threshold": ("Stop threshold", "Stopping criterion", "Failure threshold", "停止阈值"),
}
REMEDIES = {
    "code_or_api": "选择代码或 API；记录实际核验结果及可追溯的版本、日期或记录号，API 还需指定服务商。不要填写密钥。",
    "model_version": "指定固定模型版本或修订号，例如 LLaVA-1.5。",
    "sample_size": "填写本次运行的正整数样本量。",
    "seed": "填写非负整数随机种子，0 有效。",
    "run_protocol": "给出可复查的运行命令或冻结协议，勿包含凭据。",
    "compute": "确认具体设备型号、内存或可用请求配额。",
    "resource_budget": "给出正数资源上限及单位，如 8 GPU-hours、1000 requests。",
    "annotation": "需要人工评测时写明标注协议、工作量和工时。",
    "success_threshold": "明确指标、方向和数值，如 accuracy >= 85%。",
    "stopping_threshold": "明确停止条件及数量或指标边界，如 stop after 8 GPU-hours。",
}


def _text(value: Any) -> str:
    return str(value).strip() if type(value) in (str, int, float) else ""


def paper_sections(card: dict[str, Any]) -> list[tuple[str, str]]:
    """Decode the stored PaperCardSection array before looking at line labels."""
    sections = card.get("sections") or card.get("sections_json") or []
    rows: list[tuple[str, str]] = []
    if isinstance(sections, str):
        try:
            sections = json.loads(sections)
        except ValueError:
            if not sections.lstrip().startswith(("[", "{")):
                rows.append(("sections_json:legacy", sections))
    if isinstance(sections, list):
        for index, section in enumerate(sections):
            if not isinstance(section, dict):
                continue
            kind = section.get("kind")
            if kind in ("inference", "proposal", "prior_work"):
                continue
            content = _text(section.get("content"))
            if content:
                rows.append((f"sections[{index}].{section.get('id') or 'content'}", content))
    minimal = _text(card.get("minimal_reproduction"))
    if minimal and not minimal.startswith("建议实验"):
        rows.append(("minimal_reproduction:legacy", minimal))
    return rows


def paper_setting(rows: list[tuple[str, str]], labels: tuple[str, ...] | list[str]) -> tuple[str, str]:
    names = {label.casefold() for label in labels}
    for legacy in (False, True):
        values: dict[str, str] = {}
        for source, content in rows:
            if source.endswith(":legacy") != legacy:
                continue
            for n, line in enumerate(content.splitlines(), start=1):
                line = re.sub(r"^[^：\n]+（正文）：", "", line.strip())
                parts = re.split("[:：]", line.lstrip("-* "), maxsplit=1)
                if len(parts) == 2 and parts[0].strip().casefold() in names:
                    values[parts[1].strip()] = f"{source}:{n}"
        if values:
            return " | ".join(values), ", ".join(values.values())
    return "", ""


_DENIED = re.compile(
    r"\b(?:no|not|never|denied|revoked|unavailable|unverified|inaccessible|failed|failure|expired|"
    r"insufficient|unauthori[sz]ed|forbidden|without|disabled|ungranted)\b|"
    r"\b(?:HTTP|error|status)\s*[:=]?\s*[345]\d\d\b|不可|无法|未开通|没有|无(?:访问|使用)?权|未授权|"
    r"未核验|未验证|未获|未通过|撤销|失败|拒绝|过期|不足|不具备", re.I,
)
_UNKNOWN = re.compile(
    r"\b(?:unknown|unspecified|unconfirmed|pending|placeholder|none|null|n/?a|tbd|todo|tbc|later|maybe|"
    r"unsure|unclear|missing|unlimited|unreported|undetermined|proposed|planned|xxx+)\b|"
    r"待定|待补|未知|暂无|未确认|不确定|未提供|未指定|占位|待核验|计划中|[?？]", re.I,
)
_NUMBER = r"(?:\d+(?:\.\d+)?)"
_UNIT = (r"(?:gpu[- ]?|cpu[- ]?)?(?:hours?|hrs?|h|minutes?|mins?|seconds?|s|小时|分钟|秒)|"
         r"requests?|calls?|tokens?|请求|次(?:请求)?|USD|CNY|RMB|美元|元|GB")
_BUDGET = re.compile(rf"({_NUMBER})\s*({_UNIT})", re.I)
_CAP = re.compile(rf"(?:(?:stop\s+)?after|limit|maximum|max|最多|上限|达到|耗尽|运行|累计)?\s*({_NUMBER})\s*"
                  rf"({_UNIT}|epochs?|steps?|seeds?|iterations?|failures?|轮|步|次失败)\s*(?:后?停止|上限)?", re.I)
_BOUND = re.compile(
    rf"(?P<direction>>=|<=|>|<|≥|≤|at least|at most|(?:above|below|exceeds?|reaches?)|"
    rf"(?:increase|decrease|improve)s? by|至少|至多|达到|不超过|低于|超过|高于|提升|下降)"
    rf"\s*(?P<number>[+-]?{_NUMBER})\s*(?P<unit>%|百分点|分|points?|dB|ms|s\b)?", re.I,
)


def _problem(value: str) -> str:
    if " | " in value or re.search(r"\b(?:conflict|contradictory)\b|冲突", value, re.I):
        return "conflict"
    if not value or _UNKNOWN.search(value) or re.fullmatch(r"[-./_…]+", value):
        return "unknown"
    if _DENIED.search(value):
        return "unavailable"
    return ""


def _positive(number: str) -> bool:
    return 0 < float(number) < float("inf")


def _specific(key: str, value: str, metrics: list[str] | None = None) -> tuple[bool, str]:
    if key == "sample_size":
        return bool(re.fullmatch(r"[1-9]\d*(?:\s+(?:[\w-]+ )?(?:samples?|examples?|images?)|\s*(?:个)?样本)?", value, re.I)), "samples"
    if key == "seed":
        return bool(re.fullmatch(r"\d+", value)), ""
    if key == "resource_budget":
        budget = _BUDGET.fullmatch(value)
        return bool(budget and _positive(budget[1])), budget[2] if budget else ""
    if key == "model_version":
        return bool(re.search(r"\d", value) and re.search(r"[a-z]", value, re.I)
                    and not re.search(r"latest|floating|最新版|https?://", value, re.I)), ""
    if key == "compute":
        quota = _BUDGET.fullmatch(value)
        if quota and re.fullmatch(r"requests?|calls?|tokens?|次请求|请求|GB", quota[2], re.I):
            return _positive(quota[1]), quota[2]
        return bool(re.search(r"\b(?:[ahvlt]\d{1,3}|RTX\s*\d+|MI\d+\w*|M\d+|Xeon\s+\w*\d+)\b|"
                              r"\b[1-9]\d*\s*(?:GB|GiB|cores?|核)\b", value, re.I)
                    and not re.search(r"\b0\s*(?:x|×|GB|GiB|cores?|核)", value, re.I)), ""
    if key == "run_protocol":
        return bool(not re.search(r"https?://", value) and re.search(
            r"^(?:python[0-9.]*|bash|sh|npm|torchrun|accelerate|make|uv|docker)\s+\S+|"
            r"\b[\w-]+\.(?:py|sh|yaml|json)\b|(?:protocol|协议|流程)\s*[\w-]*\d|"
            r"\b(?:run|evaluate)\b.+\b(?:frozen|fixed|seed|split)\b|(?:固定|冻结).+(?:评估|运行|推理)", value, re.I,
        )), ""
    if key == "annotation":
        return bool(re.search(r"[1-9]\d*\s*(?:hours?|hrs?|h\b|minutes?|小时|分钟)", value, re.I)
                    and re.search(r"label|annotat|raters?|score|标注|评分|评估", value, re.I)), ""
    if key == "stopping_threshold":
        cap = _CAP.fullmatch(value)
        if cap:
            return _positive(cap[1]), cap[2]
    bound = _BOUND.search(value)
    if not bound:
        return False, ""
    name = value[:bound.start()].strip()
    unit = bound["unit"] or ""
    if not name or not re.fullmatch(r"(?:over [\w.-]+|时?停止|[。.]?)", value[bound.end():].strip(), re.I):
        return False, unit
    if metrics and not any(
        re.fullmatch(rf"(?:(?:stop if|stop when)\s+)?{re.escape(metric)}(?:\s+(?:score|rate|decreases? by|increases? by))?", name, re.I)
        for metric in metrics
    ):
        return False, unit
    n = float(bound["number"])
    if unit == "%" and not 0 <= n <= 100:
        return False, unit
    if re.search(r"\b(?:accuracy|precision|recall|f1|auc)\b|准确率|召回率", name, re.I):
        return (unit == "%" or (not unit and 0 <= n <= 1)), unit
    return True, unit


def _access(inputs: dict[str, str]) -> tuple[str, str]:
    kind = inputs.get("access_type", "")
    status = inputs.get("access_status", "")
    evidence = inputs.get("access_evidence", "")
    provider = inputs.get("provider", "") if kind == "api" else ""
    value = " / ".join(filter(None, [kind, provider, status, evidence]))
    if status != "verified":
        return value, "unavailable" if status == "unavailable" else "unknown"
    if kind not in ("code", "api") or (kind == "api" and _problem(provider)):
        return value, "unknown"
    issue = _problem(evidence)
    if issue:
        return value, "conflict" if issue == "unavailable" else issue
    # "verified", a link, or a provider name are not evidence of a check.
    record = re.sub(r"https?://\S+", "", evidence, flags=re.I)
    if kind == "api":
        result = r"(?:api|probe|request|请求|接口).*(?:\bHTTP\s*2\d\d\b|passed|succeeded|核验通过|测试通过|请求成功)"
    else:
        if re.search(r"\b(?:api|HTTP)\b|请求|接口", record, re.I):
            return value, "invalid"
        result = r"(?:test|check|build|clone)\s+(?:passed|succeeded|ok)|核验通过|测试通过|编译通过"
    identifier = (r"(?:revision|commit|ticket|record|run|ref|工单号?|记录号?|版本|修订号?)\s*[:：#-]?\s*"
                  r"(?=[\w.-]*\d)[\w.-]{2,}|\b\d{4}-\d{2}-\d{2}\b")
    if not re.search(result, record, re.I) or not re.search(identifier, record, re.I):
        return value, "invalid"
    return value, "ready"


def _needs_annotation(rows: list[tuple[str, str]]) -> bool:
    for _, content in rows:
        for line in re.split(r"[.\n。;；]", content):
            if re.search(r"no (?:new )?(?:annotation|human)|existing labels|无需标注|不新增|已有标注", line, re.I):
                continue
            if re.search(r"human (?:annotation|evaluation|labeling)|annotation (?:required|protocol)|人工评测|人工标注", line, re.I):
                return True
    return False


def _detail(status: str, value: str, source: str, reason: str, remedy: str = "", *,
            subject: str = "paper", unit: str = "") -> dict[str, str]:
    return dict(status=status, value=value, unit=unit, source=source, subject=subject, reason=reason, remedy=remedy)


def project_compute(paper_id: str, conditions: dict[str, Any] | None) -> str:
    if not conditions or conditions.get("anchor_paper_id") != paper_id:
        return ""
    value = _text(conditions.get("compute"))
    return value if not _problem(value) and _specific("compute", value)[0] else ""


def execution_details(anchor: ExperimentAnchor | None, conditions: dict[str, Any] | None) -> dict[str, dict[str, str]]:
    details: dict[str, dict[str, str]] = {}
    for key in ("anchor", "dataset", "baseline", "metric"):
        if anchor is None:
            details[key] = _detail("blocked", "", "pdf.full_text", "缺少四个核心字段均通过 PDF 全文校验的锚点",
                                   "补充同一论文的 claim、dataset、baseline、metric 全文证据。")
        else:
            value = {"anchor": anchor.paper_title, "dataset": anchor.dataset,
                     "baseline": anchor.baseline, "metric": ", ".join(anchor.metrics)}[key]
            details[key] = _detail("ready", value, f"pdf.full_text:{anchor.paper_id}", "已通过全文锚点校验。")

    rows = paper_sections(anchor.card) if anchor else []
    mismatched = bool(conditions and anchor and conditions.get("anchor_paper_id") != anchor.paper_id)
    inputs = {k: _text(v) for k, v in (conditions or {}).items()} if anchor and not mismatched else {}
    for key, labels in LABELS.items():
        paper_value, paper_source = paper_setting(rows, labels)
        paper_status = _problem(paper_value) or "reported"
        paper_unit = ""
        if paper_status == "reported" and key != "code_or_api":
            valid, paper_unit = _specific(key, paper_value)
            if not valid:
                paper_status = "invalid"
        input_key = "annotation_protocol" if key == "annotation" else key
        value = inputs.get(input_key, "")
        source = f"execution_conditions.{input_key}"
        unit = ""
        if anchor is None:
            status = "unknown"
        elif key == "annotation" and not _needs_annotation(rows) and not value:
            status = "not_required"
        elif key == "code_or_api":
            value, status = _access(inputs)
            source = "execution_conditions.access_evidence"
        else:
            status = _problem(value)
            if not status:
                valid, unit = _specific(key, value, anchor.metrics)
                status = "ready" if valid else "invalid"
        reason = {
            "ready": "本项目已记录核验依据（未联网复核）。" if key == "code_or_api" else "本项目已明确该执行参数。",
            "not_required": "未发现本次实验需要新增人工标注的要求。",
            "unknown": "项目条件缺失、未知或仍是占位值。",
            "invalid": "项目记录缺少具体核验结果或记录标识。" if key == "code_or_api" else "项目值没有明确的可执行格式、数值或单位。",
            "unavailable": "项目记录明确不可用或已失效。",
            "conflict": "项目记录包含相互矛盾的结果。",
        }[status]
        remedy = "" if status in {"ready", "not_required"} else REMEDIES[key]
        if not anchor:
            reason, remedy = "尚无可信实验锚点。", "先补齐论文的四项全文证据。"
        elif mismatched and status != "not_required":
            reason, remedy = "项目条件不属于当前论文。", "为当前论文单独记录项目执行条件。"
        details[key] = {
            **_detail(status, value, source, reason, remedy, subject="project", unit=unit),
            "paper_value": paper_value, "paper_source": paper_source,
            "paper_status": paper_status, "paper_unit": paper_unit,
        }
    _check_limits(details)
    return details


def _check_limits(details: dict[str, dict[str, str]]) -> None:
    """Only compare like-for-like units; never assume a monetary conversion."""
    protocol = details["run_protocol"]
    for field, flag in (("seed", "seed"), ("sample_size", "sample[-_]size")):
        actual = details[field]
        if actual["status"] != "ready" or protocol["status"] != "ready":
            continue
        args = re.findall(rf"--{flag}(?:=|\s+)(\S+)", protocol["value"])
        if any(value != re.match(r"\d+", actual["value"])[0] for value in args):
            protocol.update(status="conflict", reason=f"命令参数与 {field} 不一致。",
                            remedy="请让运行命令和项目条件中的参数一致。")

    def cap(key: str) -> tuple[float, str]:
        row = details[key]
        match = _CAP.fullmatch(row["value"]) if row["status"] == "ready" else None
        if not match:
            return 0, ""
        unit = re.sub(r"[- ]", "", match[2].casefold())
        duration = re.fullmatch(r"(gpu|cpu)?(hours?|hrs?|h|小时|minutes?|mins?|分钟|seconds?|s|秒)", unit)
        if duration:
            factor = 1
            if duration[2].startswith(("h", "小时")):
                factor = 3600
            elif duration[2].startswith(("m", "分钟")):
                factor = 60
            return float(match[1]) * factor, (duration[1] or "") + "_seconds"
        if unit in ("request", "requests", "call", "calls", "次请求", "请求"):
            unit = "request"
        return float(match[1]), unit

    quota, quota_unit = cap("compute")
    budget, budget_unit = cap("resource_budget")
    stop, stop_unit = cap("stopping_threshold")
    if quota_unit and quota_unit == budget_unit and quota < budget:
        details["resource_budget"].update(
            status="conflict", reason="资源预算超过可用配额。", remedy="调低预算或提供足够的已确认配额。",
        )
    if stop_unit and stop_unit == budget_unit and stop > budget:
        details["stopping_threshold"].update(
            status="conflict", reason="停止阈值超出资源预算。", remedy="在资源用尽前设置明确的停止阈值。",
        )
    success, failure = details["success_threshold"], details["stopping_threshold"]
    if success["status"] != "ready" or failure["status"] != "ready":
        return
    a, b = _BOUND.search(success["value"]), _BOUND.search(failure["value"])

    def metric_name(row: dict[str, str], bound: re.Match) -> str:
        return re.sub(r"^stop (?:if|when)\s+", "", row["value"][:bound.start()].strip().casefold())

    if a and b and metric_name(success, a) == metric_name(failure, b):
        higher = r">|≥|above|at least|至少|超过|提升|高于|exceed|increase|improve|达到|reach"
        first, second = float(a["number"]), float(b["number"])
        up = bool(re.match(higher, a["direction"], re.I))
        same_direction = up == bool(re.match(higher, b["direction"], re.I))
        inclusive = {">=", "<=", "≥", "≤", "at least", "at most", "至少", "至多", "达到", "不超过"}
        shared_boundary = first == second and all(m["direction"].lower() in inclusive for m in (a, b))
        if same_direction or shared_boundary or a["unit"] != b["unit"] or (first < second if up else second < first):
            failure.update(status="conflict", reason="同一指标的停止与成功阈值重叠或单位不一致。",
                           remedy="为成功和失败设置相同单位、不重叠的边界。")


def summarize_checks(details: dict[str, dict[str, str]]) -> tuple[dict[str, str], list[str]]:
    """Retain legacy strings for consumers; absence of a passing state never counts as ready."""
    checks: dict[str, str] = {}
    assumptions: list[str] = []
    for key, item in details.items():
        status = item["status"]
        if status == "ready":
            checks[key] = f"ready: {item['value']}"
        elif status == "not_required":
            checks[key] = f"not_required: {item['reason']}"
        else:
            prefix = "blocked" if status == "blocked" else "unknown"
            checks[key] = f"{prefix}: {item['reason']} {item['remedy']}"
            assumptions.append(f"{key}: {item['reason']}")
    return checks, assumptions
