"""탑저널 후속제언 지도 — 상위 저널의 최근 논문을 모두 모아 연구 설계와 저자의 후속연구 제언을 뽑고,
그 제언에 응답하는 논문(하위 저널 투고용) 아이디어를 정리한다. 추출 지시문: skills/frontier/extract.md
  python scripts/frontier.py collect --project SLUG [--source S1,S2 --from 2025-12-01 [--to 2026-12-12]]
        # 저널별 논문 전부 + 초록 보충(Semantic Scholar·Crossref). 인자 없이 다시 돌리면 지난 설정으로 새 논문만 더한다
  python scripts/frontier.py cut   --project SLUG [--all]   # 추출할 논문의 발췌 exc/{id}.txt + 원문_받을_목록.csv
  python scripts/frontier.py merge --project SLUG           # out/{id}.json → 분석 노트(인용 대조) + 논문별_정리.csv + 집계
저장: projects/SLUG/frontier/
"""
import argparse, collections, contextlib, csv, datetime, html, io, json, pathlib, re, sys, urllib.parse, urllib.request
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import db
import fetch_s2
from db import connect, log_hits, now, project_dir
from fetch_openalex import get, upsert_works
from fulltext import library_link

SHOW = ["한 줄 요약", "연구질문", "이론 기반", "표본·맥락", "측정 또는 자료", "분석 기법", "주요 결과", "이론적 기여", "한계"]
H = lambda pat: re.compile(r"^\s*(\d+(\.\d+)*\.?\s*)?(" + pat + r")\b", re.I | re.M)  # noqa: E731  절 제목 줄
REF = H(r"references|bibliography")
METH = H(r"methods?|methodology|data and methods?|research (design|method)|empirical (setting|strategy)|data|sample|research context")
DISC = H(r"(general )?discussion|conclusions?|implications|limitations")
KEY = re.compile(r"future (research|studies|work)|limitation|avenue|further research|scholars (could|might|should)|research agenda", re.I)
lab = lambda s: re.sub(r"\s*\(.*?\)", "", s or "")  # noqa: E731  집계용: 괄호 설명을 떼어 같은 이름으로 센다
CAP = 22000  # 발췌 뒷부분 글자 수 상한. 넘으면 한계·후속연구 문단이 있는 쪽만


def fdir(slug, sub=""):
    d = project_dir(slug) / "frontier" / sub
    d.mkdir(parents=True, exist_ok=True)
    return d


def abbr(venue):
    """Journal of Business Venturing → JBV. 한 단어(국문 학회지 등)는 그대로."""
    w = [x for x in re.split(r"[\s&:,\-]+", venue or "") if x and x.lower() not in {"of", "and", "the", "for", "in", "on"}]
    return "".join(x[0].upper() for x in w) if len(w) > 1 else (venue or "")


# ── 수집 ─────────────────────────────────────────────
def s2_abstract(doi):
    try:
        return (fetch_s2.get(f"/graph/v1/paper/DOI:{doi}", fields="abstract") or {}).get("abstract")
    except Exception:  # 한 편 실패는 건너뛴다
        return None


def crossref_abstract(doi):
    req = urllib.request.Request("https://api.crossref.org/works/" + urllib.parse.quote(doi), headers={"User-Agent": "paper-agent/0.1"})
    try:
        with urllib.request.urlopen(req, timeout=30) as f:
            a = json.load(f)["message"].get("abstract")
    except Exception:
        return None
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", a))).strip() if a else None


def collect(con, slug, sources, start, end):
    cfg_p = fdir(slug) / "config.json"
    cfg = json.loads(cfg_p.read_text()) if cfg_p.exists() else {}
    cfg = {"sources": sources or cfg.get("sources", []), "from": start or cfg.get("from")}
    if not (cfg["sources"] and cfg["from"]):
        sys.exit("처음에는 --source 와 --from 이 필요합니다 (저널 id 는 journals.py find 로 찾는다)")
    cfg_p.write_text(json.dumps(cfg, ensure_ascii=False, indent=1))
    end = end or datetime.date.today().isoformat()
    for s in cfg["sources"]:
        name = (get(f"/sources/{s}") or {}).get("display_name", s)
        got = {}
        for page in range(1, 41):
            res = (get("/works", filter=f"primary_location.source.id:{s},from_publication_date:{cfg['from']},"
                                        f"to_publication_date:{end},type:article",
                       sort="publication_date:desc", per_page=50, page=page) or {}).get("results", [])
            got.update(upsert_works(con, res))
            if len(res) < 50:
                break
        log_hits(con, got.values(), f"journal:{name}")
        if got:  # 새로 들어온 논문은 읽을 목록으로 (원문 자동 받기 대상)
            con.execute(f"UPDATE papers SET status='shortlist' WHERE status='candidate' AND id IN ({','.join('?' * len(got))})",
                        list(got.values()))
        con.commit()
        print(f"{name}: {len(got)}편 ({cfg['from']} ~ {end})", flush=True)
    rows = con.execute("SELECT id, doi FROM papers WHERE (abstract IS NULL OR length(abstract)<100) AND doi IS NOT NULL").fetchall()
    n = 0
    for r in rows:
        doi = db.norm_doi(r["doi"])
        a = s2_abstract(doi) or crossref_abstract(doi)
        if a and len(a) >= 100:
            con.execute("UPDATE papers SET abstract=? WHERE id=?", (a, r["id"]))
            n += 1
    con.commit()
    print(f"초록 보충 {n}/{len(rows)}편" + (" — 남은 논문은 제목만 있어 원문을 받아야 분석할 수 있다" if n < len(rows) else ""))


# ── 발췌 ─────────────────────────────────────────────
def excerpt(p, pages):
    """앞 2쪽 + 방법 첫 쪽 + 토의~참고문헌 직전. 쪽 표시 === p.N === 유지."""
    head = f"# #{p['id']} {p['title']}\n저널: {p['venue']} · {p['year']}\n초록: {p['abstract'] or '(없음)'}\n"
    if not pages:
        return head + "\n[원문 없음 — 초록만]\n"
    end = max([i for i, t in enumerate(pages) if REF.search(t)] or [len(pages)])  # 마지막 'References' 제목 쪽
    body = pages[:end + 1] if end > len(pages) * 0.4 else pages
    take = {0, 1}
    m = next((i for i, t in enumerate(body) if i > 1 and METH.search(t)), None)
    if m is not None:
        take.add(m)
    d = next((i for i, t in enumerate(body) if i > len(body) * 0.45 and DISC.search(t)), int(len(body) * 0.7))
    tail = list(range(d, len(body)))
    fmt = lambda ids: "".join(f"\n=== p.{i + 1} ===\n{body[i]}" for i in ids)  # noqa: E731
    rest = fmt(i for i in tail if i not in take)
    if len(rest) > CAP:
        keep = [i for i in tail if KEY.search(body[i])][:6] or tail[-4:]
        rest = fmt(i for i in dict.fromkeys(tail[:2] + keep) if i not in take)
    return head + f"\n[원문 {len(pages)}쪽 중 발췌]\n" + fmt(sorted(take)) + rest


def basis(out, pid):
    try:
        return json.loads((out / f"{pid}.json").read_text()).get("meta", {}).get("basis")
    except (OSError, ValueError):
        return None


def cut(con, slug, everything=False):
    out, exc = fdir(slug, "out"), fdir(slug, "exc")
    papers = con.execute("SELECT p.id, p.title, p.venue, p.year, p.abstract, p.doi, p.url, p.oa_url, f.pages "
                         "FROM papers p LEFT JOIN fulltext f ON f.paper_id=p.id WHERE p.status!='rejected' ORDER BY p.id").fetchall()
    ft, ab, bare = [], [], []
    for p in papers:
        b = basis(out, p["id"])
        if not p["pages"] and len(p["abstract"] or "") < 100:
            bare.append(p["id"])  # 제목만: 원문이 들어오면 다음 실행에 포함
            continue
        if everything or b is None or (p["pages"] and b != "원문"):
            (exc / f"{p['id']}.txt").write_text(excerpt(p, json.loads(p["pages"]) if p["pages"] else None))
            (ft if p["pages"] else ab).append(p["id"])
    miss = fdir(slug) / "원문_받을_목록.csv"
    with miss.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["저널", "번호", "제목", "구분", "링크"])
        for p in sorted((p for p in papers if not p["pages"]), key=lambda p: (abbr(p["venue"]), p["id"])):
            w.writerow([abbr(p["venue"]), p["id"], p["title"], "무료 공개본(브라우저로 바로 받기)" if p["oa_url"] else "도서관 경유",
                        p["oa_url"] or library_link(p["doi"], p["url"])])
    print(f"추출할 논문 {len(ft) + len(ab)}편 (원문 {len(ft)} · 초록 {len(ab)}) → {exc}")
    print("원문:", ",".join(map(str, ft)) or "-")
    print("초록:", ",".join(map(str, ab)) or "-")
    if bare:
        print(f"제목만 있어 건너뜀 {len(bare)}편: {','.join(map(str, bare))}")
    print(f"원문 없는 논문 {sum(not p['pages'] for p in papers)}편 → {miss}")


# ── 합치기 ───────────────────────────────────────────
def merge(con, slug):
    d, out = fdir(slug), fdir(slug, "out")
    seen_p = d / "merged.json"
    seen = json.loads(seen_p.read_text()) if seen_p.exists() else {}  # {id: [파일 수정 시각, 넣은 시각]}
    data, bad, loaded = {}, [], 0
    for f in out.glob("*.json"):
        if not f.stem.isdigit():
            continue
        pid = int(f.stem)
        try:
            x = json.loads(f.read_text())
        except ValueError as e:
            bad.append(f"#{pid} JSON 오류 {e}")
            continue
        if not con.execute("SELECT 1 FROM papers WHERE id=?", (pid,)).fetchone():
            bad.append(f"#{pid} 프로젝트에 없는 논문")
            continue
        data[pid] = x
        mt, prev = f.stat().st_mtime, seen.get(f.stem)
        if prev and prev[0] == mt:
            continue
        if prev and con.execute("SELECT 1 FROM notes WHERE paper_id=? AND created_at>?", (pid, prev[1])).fetchone():
            bad.append(f"#{pid} 지난번 이후 화면·심층 분석에서 더한 노트가 있어 노트를 바꾸지 않음 (집계에는 반영)")
            continue
        con.execute("DELETE FROM notes WHERE paper_id=?", (pid,))  # 이 논문의 지난 추출 노트를 새 추출로 바꾼다
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            db.load(con, pid, f)
        bad += [f"#{pid} {ln}" for ln in buf.getvalue().splitlines() if ln.startswith("건너뜀")]
        seen[f.stem] = [mt, now()]
        loaded += 1
    seen_p.write_text(json.dumps(seen))

    papers = con.execute("SELECT id, title, venue, doi, authors FROM papers WHERE status!='rejected' ORDER BY venue, id").fetchall()
    rows = []
    for p in papers:
        x = data.get(p["id"], {})
        m = x.get("meta", {})
        for fu in m.get("future", []):
            fu["quote_ok"] = db.quote_on_page(con, p["id"], int(fu["page"]), fu["quote"]) if fu.get("quote") and fu.get("page") else None
        notes = collections.defaultdict(list)
        for n in x.get("notes", []):
            notes[n.get("section")].append(n.get("content", "") + (f' (p.{n["page"]} "{n["quote"]}")' if n.get("quote") and n.get("page") else ""))
        rows.append({**m, "id": p["id"], "title": p["title"], "journal": abbr(p["venue"]), "doi": p["doi"],
                     "authors": p["authors"], "notes": dict(notes)})
    (d / "combined.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1))

    table = d / "논문별_정리.csv"
    with table.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["저널", "번호", "제목", "저자", "DOI", "근거", "유형", "주제", "국가", *SHOW,
                    "후속제언(원문 인용·쪽)", "[평가] 방법론", "[해석] 비운 자리", "응답 논문 아이디어"])
        for r in rows:
            nt = lambda s: "\n".join(r["notes"].get(s, []))  # noqa: E731
            fut = "\n".join(f'[{x.get("kind")}] {x.get("ko")} — "{x.get("quote")}" (p.{x.get("page")})' for x in r.get("future", []))
            res = "\n\n".join(f'{x.get("idea")}\n빌릴 것: {x.get("borrow")} / 바꿀 것: {x.get("change")} / 자료: {x.get("data")}\n'
                              f'투고처: {x.get("target")} · 실현성 {x.get("feasibility")} / 위험: {x.get("risk")}' for x in r.get("response", []))
            w.writerow([r["journal"], r["id"], r["title"], r["authors"], r["doi"], r.get("basis", "제목만"), r.get("type"), r.get("theme"),
                        r.get("country"), *map(nt, SHOW), fut, nt("[평가] 방법론"), nt("[해석] 비운 자리"), res])

    lst = future_list(con, slug, rows)

    C = collections.Counter
    done = [r for r in rows if r.get("basis")]
    fut = [x for r in done for x in r.get("future", [])]
    res = [x for r in done for x in r.get("response", [])]
    print(f"노트를 새로 넣은 논문 {loaded}편 · 분석 {len(done)}/{len(rows)}편")
    print("저널×근거", sorted(C((r["journal"], r.get("basis", "제목만")) for r in rows).items()))
    print("유형", C(r.get("type") for r in done).most_common())
    print("주제", C(lab(r.get("theme")) for r in done).most_common())
    print("주제×저널", C((lab(r.get("theme")), r["journal"]) for r in done).most_common(40))
    print("국가", C(r.get("country") for r in done).most_common(15))
    print("방법", C(t for r in done for t in r.get("method_tags", [])).most_common(40))
    print("자료", C(t for r in done for t in r.get("data_tags", [])).most_common(30))
    print(f"후속제언 {len(fut)}개 (원문 {sum(r.get('basis') == '원문' for r in done)}편)", C(lab(x.get("kind")) for x in fut).most_common())
    print("응답 아이디어", len(res), "투고처", C(x.get("target") for x in res).most_common(), "실현성", C(x.get("feasibility") for x in res).most_common())
    badq = [f"#{r['id']} p.{x['page']}" for r in done for x in r.get("future", []) if x.get("quote_ok") is False]
    badq += [f"#{n['paper_id']} {n['section']} p.{n['page']}" for n in
             con.execute("SELECT paper_id, section, page FROM notes WHERE quote_ok=0 ORDER BY paper_id")]
    print("인용 대조 실패", len(badq), "; ".join(badq))
    for b in bad:
        print("확인:", b)
    print(f"저장: {d / 'combined.json'} · {table} · {' · '.join(map(str, lst))}")


def future_list(con, slug, rows):
    """논문별 후속제언 목록: 저자 제언(원문 인용·쪽)과, 저자 제언을 못 뽑은 논문의 비운 자리(해석). 모아보기 탭 md + 고르기용 CSV"""
    src = {r["id"]: "있음" if r["ft"] else "무료 공개본" if r["oa_url"] else "도서관 경유" for r in
           con.execute("SELECT p.id, p.oa_url, f.paper_id AS ft FROM papers p LEFT JOIN fulltext f ON f.paper_id=p.id")}
    ok = {True: "✓", False: "⚠", None: ""}
    gap = lambda r: " ".join(r["notes"].get("[해석] 비운 자리", []))  # noqa: E731
    ideas = lambda r: [f'{x.get("idea")} ({x.get("target")} · 실현성 {x.get("feasibility")})' for x in r.get("response", [])]  # noqa: E731
    au = [r for r in rows if r.get("future")]
    ab = [r for r in rows if r.get("basis") and not r.get("future")]
    bare = [r for r in rows if not r.get("basis")]
    csv_p = fdir(slug) / "후속제언_목록.csv"
    with csv_p.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["구분", "저널", "번호", "제목", "저자", "주제", "연구 유형", "원문", "제언 유형", "내용", "원문 인용", "쪽", "인용 대조",
                    "응답 아이디어", "고름"])
        for r in au + ab:
            base, tail = [r["journal"], r["id"], r["title"], r["authors"], lab(r.get("theme")), r.get("type"), src.get(r["id"])], ["\n".join(ideas(r)), ""]
            for x in r.get("future", []):
                w.writerow(["저자 제언", *base, lab(x.get("kind")), x.get("ko"), x.get("quote"), x.get("page"), ok[x.get("quote_ok")], *tail])
            if not r.get("future"):
                w.writerow(["비운 자리(해석)", *base, "", gap(r), "", "", "", *tail])

    kinds = collections.Counter(lab(x.get("kind")) for r in au for x in r["future"])
    L = ["# 탑저널 후속제언 목록", "",
         f"갱신 {datetime.date.today()} · 저자 제언 {sum(kinds.values())}개(원문 {len(au)}편) · 비운 자리(해석) {len(ab)}편 · 제목만 {len(bare)}편", "",
         "- **저자 제언**: 원문의 한계·후속연구 절에 저자가 직접 쓴 제언이다. 인용은 원문 그대로이고, ✓는 그 쪽 원문과 대조해 맞은 것이다.",
         "- **비운 자리(해석)**: 저자 제언을 뽑지 못한 논문(대부분 초록만 있음)에서 응답 논문이 파고들 빈칸을 추정한 것이다. 원문을 확인하기 전까지는 가설이다.",
         f"- 표로 골라 보려면 `{csv_p.relative_to(project_dir(slug))}` 의 '고름' 칸에 표시한다.", "",
         "## 제언 유형별 개수", "", "| 유형 | 개수 |", "| --- | --- |", *[f"| {k} | {v} |" for k, v in kinds.most_common()], ""]

    def block(title, rs, body):
        L.extend([f"## {title} ({len(rs)}편)", ""])
        j = None
        for r in rs:
            if r["journal"] != j:
                j = r["journal"]
                L.extend([f"### {j}", ""])
            a = (r["authors"] or "").split(";")
            L.append(f'**#{r["id"]} {r["title"]}** — {a[0].strip()}{" 외" if len(a) > 1 else ""} · {lab(r.get("theme"))} · 원문 {src.get(r["id"])}')
            L.extend(body(r) + [f"- 응답: {i}" for i in ideas(r)] + [""])

    block("1. 저자 제언", au, lambda r: [f'- [{lab(x.get("kind"))}] {x.get("ko")} — "{x.get("quote")}" (p.{x.get("page")}) {ok[x.get("quote_ok")]}'
                                       for x in r["future"]])
    block("2. 비운 자리(해석)", ab, lambda r: [f"- 비운 자리: {gap(r)}"])
    if bare:
        L.extend([f"## 3. 제목만 있어 분석하지 못한 논문 ({len(bare)}편)", "", "원문을 받으면 다음 실행에 들어간다.", "",
                  ", ".join(f'#{r["id"]}' for r in bare), ""])
    md_p = project_dir(slug) / "gaps" / "frontier_future.md"
    md_p.parent.mkdir(exist_ok=True)
    md_p.write_text("\n".join(L))
    return csv_p, md_p


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["collect", "cut", "merge"])
    ap.add_argument("--project", required=True)
    ap.add_argument("--source", help="OpenAlex 저널 id, 쉼표로 (S66201313,S187626162)")
    ap.add_argument("--from", dest="start", help="게재일 시작 YYYY-MM-DD")
    ap.add_argument("--to", dest="end", help="게재일 끝 (기본 오늘)")
    ap.add_argument("--all", action="store_true", help="cut: 이미 추출한 논문도 다시")
    a = ap.parse_args()
    con = connect(a.project)
    if a.cmd == "collect":
        collect(con, a.project, [s.strip() for s in (a.source or "").split(",") if s.strip()], a.start, a.end)
    elif a.cmd == "cut":
        cut(con, a.project, a.all)
    else:
        merge(con, a.project)
