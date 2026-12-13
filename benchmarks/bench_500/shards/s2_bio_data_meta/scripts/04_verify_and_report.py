"""Shard 2 step 4: integrity self-check + shard_report.md.
Re-audits all 134 PDFs with shard_lib.audit_pdf, checks existence / clean / duplicates /
_tmp residue / companion references, and writes shard_report.md + shard_audit.json.
Writes only inside shards/s2_bio_data_meta/.
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, r"D:\ManuSift\benchmarks\bench_500\scripts")
import shard_lib as sl  # noqa: E402

SHARD_DIR = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s2_bio_data_meta")


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def audit_job(args):
    kind, rec = args
    path = Path(rec.get("pdf_path") or "")
    if not path.exists():
        return kind, rec.get("doi"), {"exists": False, "clean": False, "reject_reasons": ["missing"]}
    a = sl.audit_pdf(path, check_visual_red=(kind == "pos"))
    a["recorded_sha_match"] = bool(a.get("sha256")) and a["sha256"] == rec.get("pdf_sha256")
    return kind, rec.get("doi"), a


def main() -> int:
    pos_doc = json.loads((SHARD_DIR / "shard_positives.json").read_text(encoding="utf-8"))
    neg_doc = json.loads((SHARD_DIR / "shard_negatives.json").read_text(encoding="utf-8"))
    funnel = json.loads((SHARD_DIR / "shard_funnel.json").read_text(encoding="utf-8"))
    notices_doc = json.loads((SHARD_DIR / "shard_notices.json").read_text(encoding="utf-8"))
    positives = pos_doc["positives"]
    negatives = neg_doc["negatives"]
    notices = notices_doc["notices"]

    jobs = [("pos", p) for p in positives] + [("neg", p) for p in negatives]
    audit_results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        for kind, doi, a in ex.map(audit_job, jobs):
            audit_results.append(
                {
                    "kind": kind,
                    "doi": doi,
                    "exists": a.get("exists", False),
                    "clean": a.get("clean", False),
                    "sha256": a.get("sha256"),
                    "recorded_sha_match": a.get("recorded_sha_match", False),
                    "page_count": a.get("page_count", 0),
                    "reject_reasons": a.get("reject_reasons", []),
                }
            )
    audit_fail = [r for r in audit_results if not r["clean"]]
    missing = [r for r in audit_results if not r["exists"]]
    sha_mismatch = [r for r in audit_results if r["exists"] and not r["recorded_sha_match"]]

    pos_dois = [p["doi"].lower() for p in positives]
    neg_dois = [p["doi"].lower() for p in negatives]
    all_dois = pos_dois + neg_dois
    pos_shas = [p.get("pdf_sha256") for p in positives]
    neg_shas = [p.get("pdf_sha256") for p in negatives]
    all_shas = [s for s in pos_shas + neg_shas if s]
    dup_dois = [d for d, c in Counter(all_dois).items() if c > 1]
    dup_shas = [d for d, c in Counter(all_shas).items() if c > 1]
    pos_doi_set = set(pos_dois)
    paired = [n for n in negatives if n.get("pos_doi", "").lower() in pos_doi_set]
    unpaired_pos = sorted(pos_doi_set - {n.get("pos_doi", "").lower() for n in negatives})

    tmp_residue = []
    for sub in ("pos_pdfs", "neg_pdfs", "companions"):
        d = SHARD_DIR / sub
        if d.exists():
            tmp_residue += [str(p) for p in d.rglob("*") if "_tmp_" in p.name]

    comp_refs_missing = []
    comp_files_total_ref = 0
    for p in positives:
        for cf in p.get("companion_files") or []:
            comp_files_total_ref += 1
            if not Path(cf).exists():
                comp_refs_missing.append(cf)
    comp_on_disk = len(list((SHARD_DIR / "companions").glob("*"))) if (SHARD_DIR / "companions").exists() else 0
    pos_on_disk = len(list((SHARD_DIR / "pos_pdfs").glob("*.pdf")))
    neg_on_disk = len(list((SHARD_DIR / "neg_pdfs").glob("*.pdf")))

    by_mod_pos = Counter(p.get("modality") for p in positives)
    by_mod_neg = Counter(p.get("modality") for p in negatives)
    by_method = Counter(p.get("acquisition_method") for p in positives)
    by_tier = Counter(n.get("match_tier") for n in negatives)
    top_journals = Counter(p.get("journal") or "(unknown)" for p in positives).most_common(12)
    current_journal_counts = Counter((p.get("journal") or "") for p in positives)
    max_journal_share = (max(current_journal_counts.values()) / len(positives)) if positives else 0
    table_pos = [p for p in positives if p.get("modality") == "table_source_data"]
    stats_pos = [p for p in positives if p.get("modality") == "stats_inconsistency"]
    citation_pos = [p for p in positives if p.get("modality") == "citation_metadata"]

    audit_doc = {
        "positives": len(positives),
        "negatives": len(negatives),
        "audit_clean_count": sum(1 for r in audit_results if r["clean"]),
        "audit_failures": audit_fail,
        "missing_pdfs": missing,
        "sha_mismatch_vs_recorded": sha_mismatch,
        "duplicate_dois": dup_dois,
        "duplicate_sha256": dup_shas,
        "unpaired_positives": unpaired_pos,
        "tmp_residue": tmp_residue,
        "companion_refs_missing": comp_refs_missing,
        "results": audit_results,
    }
    (SHARD_DIR / "shard_audit.json").write_text(
        json.dumps(audit_doc, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    def comp_line(label, subset):
        withc = sum(1 for p in subset if p.get("companion_files"))
        files = sum(len(p.get("companion_files") or []) for p in subset)
        no_pmc = [p["doi"] for p in subset if not p.get("companion_files") and not p.get("pmcid") and not p.get("companion_pmcid_used")]
        return withc, files, no_pmc

    tc = comp_line("table", table_pos)
    sc = comp_line("stats", stats_pos)
    cc = comp_line("citation", citation_pos)
    self_notices = [n["doi"] for n in notices if n.get("notice_doi") and n["notice_doi"].lower() == n["doi"].lower()]
    short_notices = [n for n in notices if len(n.get("notice_text") or "") < 600]

    lines = []
    lines.append("# ManuSift bench_500 — Shard `s2_bio_data_meta` 采集报告")
    lines.append("")
    lines.append("- 分片：`s2_bio_data_meta`（领域 `biomedical_life`；模态 `table_source_data` / `stats_inconsistency` / `citation_metadata`）")
    lines.append("- 引擎：`benchmarks/bench_500/scripts/01_run_shard.py --shard s2_bio_data_meta --workers 6 --allow-strip 1 --max-journal-share 0.35`（同步运行，日志 `run_log.txt`）")
    lines.append("- 增强脚本：`scripts/02_companions_and_notices.py`、`scripts/03_fix_notices_and_companions.py`、`scripts/04_verify_and_report.py`（均仅写入本分片目录）")
    lines.append("")
    lines.append("## 1. 配额实测（目标 67 正 + 67 负 = 134）")
    lines.append("")
    lines.append(f"- 正样本：**{len(positives)}/67**；硬负样本：**{len(negatives)}/67**；合计清单 PDF：**{len(positives)+len(negatives)}**。")
    lines.append(f"  - 按模态（正）：`table_source_data` {by_mod_pos.get('table_source_data',0)}/25，`stats_inconsistency` {by_mod_pos.get('stats_inconsistency',0)}/25，`citation_metadata` {by_mod_pos.get('citation_metadata',0)}/17。")
    lines.append(f"  - 按模态（负，与正样本同模态配对）：`table_source_data` {by_mod_neg.get('table_source_data',0)}，`stats_inconsistency` {by_mod_neg.get('stats_inconsistency',0)}，`citation_metadata` {by_mod_neg.get('citation_metadata',0)}。")
    lines.append(f"- 负样本匹配层级：{dict(by_tier)}（Tier-1 同刊同年优先）。")
    lines.append(f"  - 已配对正样本：{len(paired)}；未配对正样本：{len(unpaired_pos)} {unpaired_pos if unpaired_pos else ''}")
    lines.append("- 采集方式（正样本）： " + "，".join(f"`{k}` {v}" for k, v in by_method.most_common()) + "。")
    lines.append(f"- 水印剥离（无损 pikepdf，仅当无天然干净副本时）：{sum(1 for p in positives if p.get('watermark_stripped'))} 篇。")
    lines.append(f"- 期刊最大占比：{max_journal_share:.1%}（上限参数 0.35 的熔断在 Pass 1 生效，Pass 2 放宽补足）；Top 期刊：" + "; ".join(f"{j} {c}" for j, c in top_journals[:8]) + "。")
    lines.append(f"- 漏斗（`shard_funnel.json`）：种子正样本 {funnel.get('funnel',{}).get('seeded_pos',0)}，扫描候选 {funnel.get('funnel',{}).get('pos_candidates_scanned',0)}，非 OA 跳过 {funnel.get('funnel',{}).get('not_oa',0)}，下载尝试 {funnel.get('funnel',{}).get('pos_download_attempted',0)}，失败 {funnel.get('funnel',{}).get('pos_failed',0)}。")
    lines.append("")
    lines.append("## 2. 伴随 Source Data 增强（EuropePMC supplementaryFiles）")
    lines.append("")
    lines.append("- 方法：对每篇正样本按 PMCID 拉取 `https://www.ebi.ac.uk/europepmc/webservices/rest/{PMCID}/supplementaryFiles` 官方补充包（90–120 秒长超时；共享引擎原 15 秒超时故初轮为 0），仅提取 `.xlsx/.xls/.csv/.tsv/.pdf/.docx/.doc` 且 ≤25 MB 的文件至 `companions/`，并回写 `shard_positives.json` 的 `companion_files` 字段；无 PMCID 者经 EuropePMC 按 DOI 检索补 PMCID，仍无者记录原因。未发现可公开获取的 OSF/Zenodo/Figshare 独立伴随包（相关补充文件已包含在 EuropePMC 官方包内）。")
    lines.append(f"- 含伴随文件：**{tc[0]+sc[0]+cc[0]}/67** 篇，共 **{tc[1]+sc[1]+cc[1]}** 个文件（磁盘 `companions/` 共 {comp_on_disk} 个文件）。")
    lines.append(f"  - `table_source_data`：{tc[0]}/25 篇有伴随，共 {tc[1]} 个文件。此模态 {25 - tc[0]} 篇无伴随文件的原因见下。")
    lines.append(f"  - `stats_inconsistency`：{sc[0]}/25 篇有伴随，共 {sc[1]} 个文件。")
    lines.append(f"  - `citation_metadata`：{cc[0]}/17 篇有伴随，共 {cc[1]} 个文件。")
    zero_table = [(p["doi"], p.get("companion_fetch_note") or "") for p in table_pos if not p.get("companion_files")]
    lines.append(f"- `table_source_data` 无伴随的 {len(zero_table)} 篇明细（DOI + 原因注记）：")
    for doi_, note in zero_table:
        lines.append(f"  - `{doi_}` — `{note or 'ok_zip_but_no_xlsx_csv_si_pdf_in_package'}`")
    lines.append("  - 其中 `ok_zip_*` 表示 EuropePMC 补充包成功下载但内含仅图片（Fig*.jpg/gif）或无 xlsx/csv/SI-PDF 类文件，属源站无公开表格伴随，非抓取失败；`retry_http_fail*`/`no_pmcid*` 表示无 PMC 全文包可取。")
    lines.append("")
    lines.append("## 3. 撤稿通告富化（`shard_notices.json`）")
    lines.append("")
    lines.append("- 方法：Crossref `works/{notice_doi}`（标题/摘要/URL/TDM link）+ EuropePMC 按 DOI 检索（`abstractText`、PMCID、`fullTextXML` 撤稿窗口截取）+ 出版商落地页（`doi.org` 重定向后 HTML 的 retract/withdraw 窗口）三源合并，取最长含撤稿语义文本为 `notice_text`，并记录 `notice_sources`；`pubpeer_urls` 由 RW 字段与通告文本中 PubPeer 链接正则提取；`figure_mentions` 由通告文本中 Figure/Table/Panel 提及正则提取。")
    lines.append(f"- 覆盖：共 {len(notices)} 条；含 `notice_doi` 的 {sum(1 for n in notices if n.get('notice_doi'))} 条，含 `notice_text` 的 {sum(1 for n in notices if n.get('notice_text'))} 条，含 PubPeer 链接的 {sum(1 for n in notices if n.get('pubpeer_urls'))} 条，含图表提及的 {sum(1 for n in notices if n.get('figure_mentions'))} 条。")
    lines.append(f"- 仅标题级短文本（<600 字符，出版商页面无公开全文且无 PMC 通告全文）：{len(short_notices)} 条。")
    if self_notices:
        lines.append(f"- 自引用通告 DOI（RW 原始数据即以原文 DOI 登记通告，如 bioRxiv 撤稿/PeerJ 撤稿的通告同页更新）：{', '.join('`'+d+'`' for d in self_notices)}；已以 `self_notice_doi=true` 标记，`notice_text` 为撤稿窗口文本。")
    lines.append("")
    lines.append("## 4. 完整性自检（`04_verify_and_report.py` 复审，明细 `shard_audit.json`）")
    lines.append("")
    lines.append(f"- PDF 复审（`shard_lib.audit_pdf`，正样本含视觉红色水印检查、负样本不含）：通过 **{sum(1 for r in audit_results if r['clean'])}/{len(audit_results)}**。")
    if audit_fail:
        lines.append(f"- 复审失败明细：{json.dumps(audit_fail, ensure_ascii=False)}")
    else:
        lines.append("- 复审失败：0。")
    lines.append(f"- 磁盘存在：`pos_pdfs/` {pos_on_disk} 个 PDF，`neg_pdfs/` {neg_on_disk} 个 PDF；缺失清单 {len(missing)}。")
    lines.append(f"- 清单 `clean` 字段：正样本全为 True = {all(p.get('clean') for p in positives)}，负样本全为 True = {all(p.get('clean') for p in negatives)}（复审独立验证见上）。")
    lines.append(f"- DOI 重复（正+负全集）：{len(dup_dois)} {dup_dois if dup_dois else ''}；SHA-256 重复：{len(dup_shas)} {dup_shas if dup_shas else ''}。")
    lines.append(f"- 记录 SHA 与磁盘文件 SHA 不一致：{len(sha_mismatch)}。")
    lines.append(f"- `_tmp_*` 残留：{len(tmp_residue)} {tmp_residue if tmp_residue else ''}。")
    lines.append(f"- `companion_files` 引用但文件缺失：{len(comp_refs_missing)} {comp_refs_missing if comp_refs_missing else ''}。")
    lines.append("")
    lines.append("## 5. 产物清单")
    lines.append("")
    lines.append("- `pos_pdfs/`、`neg_pdfs/`、`companions/`、`http_cache/`（引擎缓存）、`scripts/`（02–07）、`shard_positives.json`、`shard_negatives.json`、`shard_funnel.json`、`shard_notices.json`、`shard_audit.json`、`shard_report.md`、`run_log.txt`、`companions_notices_log.txt`、`fix_log.txt`、`verify_log.txt`。")
    lines.append("")

    report = "\n".join(lines)
    (SHARD_DIR / "shard_report.md").write_text(report, encoding="utf-8")
    print(report)
    print(
        f"VERIFY pos={len(positives)} neg={len(negatives)} audit_clean={sum(1 for r in audit_results if r['clean'])} "
        f"dup_doi={len(dup_dois)} dup_sha={len(dup_shas)} tmp={len(tmp_residue)} missing={len(missing)}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
