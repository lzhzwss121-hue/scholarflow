export function formatFullTextSource(source: string): string {
  switch (source) {
    case "arxiv_pdf": return "arXiv PDF";
    case "openalex_open_access_pdf": return "OpenAlex 开放全文";
    case "open_access_pdf": return "开放获取 PDF";
    case "pdf.full_text": return "PDF 全文";
    case "metadata.abstract": return "论文摘要";
    case "metadata.title": return "论文标题";
    case "user.supplemental_text":
    case "user_provided": return "用户补充文本，未通过 PDF 验证";
    case "user_uploaded_pdf": return "用户上传 PDF";
    default: return source || "未记录来源";
  }
}
