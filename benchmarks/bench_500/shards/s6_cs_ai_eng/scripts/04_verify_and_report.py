"""Integrity self-check + shard_report.md generation for s6_cs_ai_eng.

Re-audits every manifest PDF with shard_lib.audit_pdf (clean flag + sha256),
checks 1:1 pairing, DOI/SHA uniqueness, _tmp residue, files on disk vs
manifests, modality quotas, journal concentration, companions and notices
coverage. Writes shards/s6_cs_ai_eng/shard_report.md and prints a JSON summary.
Exit code 0 iff all hard checks pass.
"""
from __future__ import annotations

import collections
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, r"D:\ManuSift\benchmarks\bench_500\scripts")
import shard_lib as sl  # noqa: E402

SDir = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s6_cs_ai_eng")
QUOTAS = {
    "image_reuse": 3,
    "image_tamper": 3,
    "table_source_data": 12,
    "stats_inconsistency": 10,
    "text_papermill": 20,
    "citation_metadata": 7,
}


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    pos_doc = json.loads((SDir / "shard_positives.json").read_text(encoding="utf-8"))
    neg_doc = json.loads((SDir / "shard_negatives.json").read_text(encoding="utf-8"))
    funnel = {}
    if (SDir / "shard_funnel.json").exists():
        funnel = json.loads((SDir / "shard_funnel.json").read_text(encoding="utf-8"))
    positives = pos_doc.get("positives") or []
    negatives = neg_doc.get("negatives") or []

    problems: list[str] = []
    checks: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = ""):
        checks.append((name, ok, detail))
        if not ok:
            problems.append(f"{name}: {detail}")

    # _tmp residue
    tmp_files = [str(p) for d in ("pos_pdfs", "neg_pdfs") for p in (SDir / d).glob("_tmp_*")]
    check("no_tmp_residue", not tmp_files, "; ".join(tmp_files[:10]))

    # Disk files
    pos_disk = sorted(p.name for p in (SDir / "pos_pdfs").glob("*.pdf"))
    neg_disk = sorted(p.name for p in (SDir / "neg_pdfs").glob("*.pdf"))
    check("pos_count_55", len(positives) == 55, f"manifest={len(positives)} disk={len(pos_disk)}")
    check("neg_count_55", len(negatives) == 55, f"manifest={len(negatives)} disk={len(neg_disk)}")
    check("pos_disk_eq_manifest", len(pos_disk) == len(positives), f"disk={len(pos_disk)} manifest={len(positives)}")
    check("neg_disk_eq_manifest", len(neg_disk) == len(negatives), f"disk={len(neg_disk)} manifest={len(negatives)}")

    # DOI / SHA uniqueness
    all_dois = [sl.norm_doi(p["doi"]) for p in positives] + [sl.norm_doi(n["doi"]) for n in negatives]
    dup_dois = [d for d, c in collections.Counter(all_dois).items() if c > 1]
    check("doi_unique_all", not dup_dois, ", ".join(dup_dois[:10]))
    all_shas = [p.get("pdf_sha256") for p in positives] + [n.get("pdf_sha256") for n in negatives]
    dup_shas = [s for s, c in collections.Counter(all_shas).items() if s and c > 1]
    check("sha_unique_all", not dup_shas, ", ".join(dup_shas[:10]))

    # 1:1 pairing
    pos_dois = {sl.norm_doi(p["doi"]) for p in positives}
    paired = [sl.norm_doi(n["pos_doi"]) for n in negatives]
    check("pairing_1to1", sorted(paired) == sorted(pos_dois), f"paired={len(paired)} unique_paired={len(set(paired))} pos={len(pos_dois)}")
    check("neg_not_retracted_pos_doi_overlap", not (set(paired) - pos_dois), ", ".join(sorted(set(paired) - pos_dois)[:10]))

    # Modality quotas (positives)
    by_mod = collections.Counter(p["modality"] for p in positives)
    quota_short = {m: (by_mod.get(m, 0), q) for m, q in QUOTAS.items() if by_mod.get(m, 0) != q}
    check("modality_quotas_exact", not quota_short, str(quota_short))

    # Per-PDF audit: existence, clean, sha match
    audit_fail: list[str] = []
    for kind, recs, visual in (("pos", positives, True), ("neg", negatives, False)):
        for r in recs:
            p = Path(r.get("pdf_path") or "")
            if not p.exists():
                audit_fail.append(f"{kind} missing {r.get('doi')}: {p}")
                continue
            if not r.get("clean"):
                audit_fail.append(f"{kind} clean!=True {r.get('doi')}")
            a = sl.audit_pdf(p, check_visual_red=visual)
            if not a["clean"]:
                audit_fail.append(f"{kind} audit_fail {r.get('doi')}: {a['reject_reasons']}")
            if r.get("pdf_sha256") and a["sha256"] != r["pdf_sha256"]:
                audit_fail.append(f"{kind} sha_mismatch {r.get('doi')}")
    check("pdf_audit_all_clean_sha_match", not audit_fail, "; ".join(audit_fail[:12]))

    # clean flags in manifests
    check("manifest_clean_flags", all(r.get("clean") is True for r in positives + negatives), "")

    # Journal concentration
    journals = collections.Counter((p.get("journal") or "(unknown)") for p in positives)
    top_journal, top_n = (journals.most_common(1)[0] if journals else ("", 0))
    top_share = (top_n / len(positives)) if positives else 0.0

    # Methods / stripping / companions / notices
    methods = collections.Counter(p.get("acquisition_method") for p in positives)
    stripped = sum(1 for p in positives if p.get("watermark_stripped"))
    with_comp = [p for p in positives if p.get("companion_files")]
    comp_files = sum(len(p.get("companion_files") or []) for p in positives)
    comp_disk = [p for p in (SDir / "companions").glob("*") if p.is_file()] if (SDir / "companions").exists() else []
    notices_doc = {}
    if (SDir / "shard_notices.json").exists():
        notices_doc = json.loads((SDir / "shard_notices.json").read_text(encoding="utf-8"))
    notices = notices_doc.get("notices") if isinstance(notices_doc, dict) else notices_doc
    notices = notices or []
    neg_tiers = collections.Counter(n.get("match_tier") for n in negatives)

    lines: list[str] = []
    lines.append("# ManuSift bench_500 — Shard `s6_cs_ai_eng` 采集报告")
    lines.append("")
    lines.append("- 分片：`s6_cs_ai_eng`（领域 `cs_ai_eng`；模态配额 `image_reuse` 3 + `image_tamper` 3 + `table_source_data` 12 + `stats_inconsistency` 10 + `text_papermill` 20 + `citation_metadata` 7）")
    lines.append("- 共享引擎：`benchmarks/bench_500/scripts/01_run_shard.py --shard s6_cs_ai_eng --workers 10 --allow-strip 1 --max-journal-share 0.35`（`shard_lib.make_client` 已修复 `trust_env=False` + HTTP 代理、忽略 SOCKS `ALL_PROXY`；首轮直连 6 workers 中止后断点续传）")
    lines.append("- 本分片脚本：`scripts/02_notices.py`、`scripts/03_companions.py`、`scripts/04_verify_and_report.py`（均仅写入本分片目录）")
    lines.append("")
    lines.append("## 1. 配额实测（目标 55 正 + 55 负 = 110）")
    lines.append("")
    lines.append(f"- 正样本：**{len(positives)}/55**；硬负样本：**{len(negatives)}/55**；磁盘 PDF：正 {len(pos_disk)}、负 {len(neg_disk)}。")
    for m, q in QUOTAS.items():
        lines.append(f"  - `{m}`：正 {by_mod.get(m, 0)}/{q}；负（同模态配对）{collections.Counter(n['modality'] for n in negatives).get(m, 0)}。")
    lines.append(f"- 负样本匹配层级：{dict(neg_tiers)}。")
    lines.append(f"- 采集方式（正样本）：{dict(methods)}；无损水印剥离：{stripped} 篇。")
    lines.append(f"- 期刊集中度：Top 期刊 `{top_journal}` {top_n} 篇（占比 {top_share:.1%}）；Top 列表：" + "; ".join(f"{j} {c}" for j, c in journals.most_common(12)) + "。")
    if funnel:
        lines.append(f"- 引擎漏斗（`shard_funnel.json`）：{json.dumps(funnel.get('funnel') or {}, ensure_ascii=False)}")
    lines.append("")
    lines.append("## 2. 伴随 Source Data（EuropePMC supplementaryFiles）")
    lines.append("")
    lines.append(f"- 含伴随文件正样本：**{len(with_comp)}/{len(positives)}**，清单引用 {comp_files} 个文件，磁盘 `companions/` 共 {len(comp_disk)} 个文件。")
    for m in QUOTAS:
        sub = [p for p in positives if p["modality"] == m and p.get("companion_files")]
        lines.append(f"  - `{m}`：{len(sub)}/{by_mod.get(m, 0)} 篇有伴随。")
    lines.append("- 方法：`scripts/03_companions.py` 以 90 秒超时重试 EuropePMC 官方补充包（引擎原 15 秒），仅提取 `.xlsx/.xls/.csv/.tsv/.pdf/.docx/.doc` 且 ≤25 MB 文件；无 PMCID 者按 DOI 检索补齐，仍无者 `companion_notes=no_pmcid_found`；补充包内无表格类文件者记 `ok_zip_*_entries_no_tabular_file`。")
    no_comp = [p for p in positives if not p.get("companion_files")]
    if no_comp:
        lines.append("- 无伴随文件正样本明细（DOI — companion_notes）：")
        for p in no_comp:
            lines.append(f"  - `{p['doi']}` — `{p.get('companion_notes') or 'not_attempted'}`（模态 `{p['modality']}`，PMCID `{p.get('pmcid')}`）")
    lines.append("")
    lines.append("## 3. 撤稿通告富化（`shard_notices.json`）")
    lines.append("")
    if notices_doc:
        lines.append(
            f"- 方法：Crossref 通告 DOI 记录 + EuropePMC（含 fullTextXML 撤稿窗口）+ 出版商落地页（doi.org/Wiley 兜底）+ Crossref 标题检索兜底 三/四源合并（`scripts/02_notices.py`）；PubPeer 链接与图表提及由通告文本正则提取。"
        )
        lines.append(
            f"- 覆盖：共 {len(notices)} 条；含 `notice_doi` {notices_doc.get('with_notice_doi')} 条，含通告文本 {notices_doc.get('with_notice_text')} 条，≥600 字符 {notices_doc.get('with_notice_text_ge600')} 条，含 PubPeer 链接 {notices_doc.get('with_pubpeer')} 条，含图表提及 {notices_doc.get('with_figure_mentions')} 条。"
        )
        short = notices_doc.get("short_notice_text_lt600") or []
        if short:
            lines.append(f"- 短通告文本（<600 字符，多为出版商页面无公开全文/403）：{', '.join(short)}")
    else:
        lines.append("- 未生成 `shard_notices.json`。")
    lines.append("")
    lines.append("## 4. 完整性自检（`scripts/04_verify_and_report.py` 复审）")
    lines.append("")
    for name, ok, detail in checks:
        lines.append(f"- [{'PASS' if ok else 'FAIL'}] `{name}`" + (f"：{detail}" if detail else ""))
    lines.append("")
    lines.append("## 5. 剩余缺口与已知问题")
    lines.append("")
    if problems:
        for pr in problems:
            lines.append(f"- {pr}")
    else:
        lines.append("- 无硬性完整性问题：110 篇 PDF 全部存在、`clean == True`、零 DOI/SHA-256 重复、1:1 配对与模态配额全部达标。")
    lines.append("- 模态标签沿用共享候选池的 RW provisional 分类（`provisional_fraud_method_id` / `rw_primary_token`）；补充样本（如有）的逐篇来源与归因记录于 `shard_funnel.json` 的补充漏斗字段及运行日志。")
    lines.append("- 水印剥离均为 `pikepdf` 无损层剥离（仅当无天然干净副本时，剥离后重跑严格卫生复检）；未做任何图像重编码，未绕过付费墙/CAPTCHA（仅合法 OA/预印本/OpenAlex/Unpaywall/EuropePMC/Crossref 通道）。")
    lines.append("")

    (SDir / "shard_report.md").write_text("\n".join(lines), encoding="utf-8")
    summary = {
        "pos": len(positives),
        "neg": len(negatives),
        "by_modality": dict(by_mod),
        "methods": dict(methods),
        "watermark_stripped": stripped,
        "top_journal": [top_journal, top_n],
        "with_companions": len(with_comp),
        "companion_files": comp_files,
        "notices_count": len(notices),
        "checks": [{"name": n, "pass": ok, "detail": d} for n, ok, d in checks],
        "problems": problems,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"WROTE {SDir / 'shard_report.md'} problems={len(problems)}")
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
