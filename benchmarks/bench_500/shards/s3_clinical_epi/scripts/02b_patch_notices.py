"""Second-pass notice patch for positives still missing notice_text."""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import shard_lib as sl  # noqa: E402
import html as _html


def strip_jats(text: str) -> str:
    if not text:
        return ""
    t = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text, flags=re.I | re.S)
    t = re.sub(r"</?(jats|italic|bold|sup|sub|xref)[^>]*>", " ", t, flags=re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    return re.sub(r"\s+", " ", _html.unescape(t)).strip()


SHARD_DIR = Path(__file__).resolve().parents[1]
NOTICES = SHARD_DIR / "shard_notices.json"


def fetch_pmc(client, pmcid):
    pid = pmcid.split("/")[-1]
    if not pid.upper().startswith("PMC"):
        pid = "PMC" + pid
    url = f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pid}/fullTextXML"
    for attempt in range(3):
        try:
            r = client.get(url, timeout=60.0)
            if r.status_code == 200 and len(r.content) >= 300:
                txt = strip_jats(r.content.decode("utf-8", "ignore"))
                if len(txt) >= 200:
                    return txt[:6000], f"europepmc_pmc_xml:{pid}"
        except Exception:
            time.sleep(2 * (attempt + 1))
    return "", None


def fetch_publisher(client, notice_doi):
    url = f"https://doi.org/{quote(notice_doi, safe='/')}"
    try:
        r = client.get(url, timeout=40.0)
        if r.status_code != 200:
            return "", None
        txt = strip_jats(r.content.decode("utf-8", "ignore"))
        for key in ("Retraction Note", "has been retracted", "This article has been", "Retraction:"):
            i = txt.find(key)
            if i >= 0:
                return txt[max(0, i - 100):i + 2500], f"publisher_html:{notice_doi}"
        return txt[:2500], f"publisher_html:{notice_doi}"
    except Exception:
        return "", None


def main() -> int:
    data = json.loads(NOTICES.read_text(encoding="utf-8"))
    missing = [n for n in data["notices"] if not n.get("has_notice_text")]
    print(f"Patching {len(missing)} notices without text...", flush=True)
    with sl.make_client(60.0) as client:
        for rec in missing:
            notice_doi = rec.get("notice_doi") or ""
            text, src = "", None
            # candidate PMC ids: any hit with pmcid != article pmcid, notice-doi hits first
            cands = []
            for h in rec.get("europepmc_hits") or []:
                if h.get("pmcid") and h["pmcid"] != rec.get("pmcid"):
                    cands.append(h["pmcid"])
            # refresh EPMC search by notice DOI (in case earlier search missed)
            if not cands:
                url = ("https://www.ebi.ac.uk/europepmc/webservices/rest/search?query="
                       + quote(f'DOI:"{notice_doi}"') + "&format=json&pageSize=5&resultType=core")
                d = sl.cached_get_json(client, url, SHARD_DIR / "http_cache", retries=1) or {}
                for h in ((d.get("resultList") or {}).get("result") or []):
                    if h.get("pmcid") and h["pmcid"] not in cands:
                        cands.append(h["pmcid"])
            for pmcid in cands[:2]:
                text, src = fetch_pmc(client, pmcid)
                if text:
                    break
            if not text:
                text, src = fetch_publisher(client, notice_doi)
            if text:
                rec["notice_text"] = text
                rec["notice_text_source"] = src
                rec["has_notice_text"] = True
            print(f"  {rec['doi']}: {'OK ' + str(src) if text else 'still missing'}", flush=True)
    data["with_notice_text"] = sum(1 for n in data["notices"] if n.get("has_notice_text"))
    data["with_pubpeer_url"] = sum(1 for n in data["notices"] if n.get("pubpeer_url"))
    data["with_europepmc_hit"] = sum(1 for n in data["notices"] if n.get("europepmc_hits"))
    NOTICES.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Patched: with_notice_text={data['with_notice_text']}/{data['positive_count']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
