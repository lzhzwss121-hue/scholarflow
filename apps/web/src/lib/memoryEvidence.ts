import type { ApiResearchMemoryQueryResponse } from "@scholarflow/schemas";

/** A topic hit is not evidence that the requested facet has been answered. */
export function memoryEvidence(result: ApiResearchMemoryQueryResponse) {
  const coverage = result.query_coverage;
  const memoryCount = coverage?.memory_hit_count ?? result.hits.length;
  const chunkCount = coverage?.raw_chunk_count ?? result.source_chunks?.length;
  const blocked = result.reliability_status === "no_memory" || result.reliability_status === "no_reliable_hit";
  // Older artifacts did not distinguish answering the question from matching a topic.
  const missing = coverage?.missing_facets?.length || coverage?.missing_terms?.length || result.unanswered_parts?.length;
  const status = blocked ? "blocked" : coverage?.answer_status ?? (missing ? "partial" : "unknown");
  const label = {
    complete: "已覆盖",
    partial: "部分覆盖",
    blocked: "未获得可靠证据",
    unknown: "未记录回答覆盖状态",
  }[status];
  const memoryLabel = `记忆命中 ${memoryCount} 篇`;
  const chunkLabel = chunkCount === undefined ? "原文命中未记录" : `原文命中 ${chunkCount} 段`;
  return { status, label, memoryLabel, chunkLabel, summary: `${label} · ${memoryLabel} · ${chunkLabel}` };
}
