"""논문 프로젝트 페이지.  실행: streamlit run app.py"""
import base64, html, json, os, pathlib, re, shutil, subprocess, sys, time
import streamlit as st
import streamlit.components.v1 as components

ROOT = pathlib.Path(__file__).parent
sys.path.insert(0, str(ROOT / "scripts"))
import db  # noqa: E402
import diagram  # noqa: E402
import figures  # noqa: E402
import seeds as seedmod  # noqa: E402
import verify  # noqa: E402
import journals as jmod  # noqa: E402
from fulltext import library_link  # noqa: E402
import fetch_openalex  # noqa: E402

st.set_page_config(page_title="논문 에이전트", layout="wide", initial_sidebar_state="expanded")
st.markdown("<style>.block-container{padding-top:1.5rem;padding-bottom:2rem}</style>", unsafe_allow_html=True)
highlighter = components.declare_component("pdf_highlighter", path=str(ROOT / "components/pdf_highlighter"))

# 화면에 보이는 상태 이름 (DB 값 → 한국어)
STATUS_KO = {"candidate": "후보", "shortlist": "읽을 목록", "fulltext": "원문 있음", "analyzed": "분석됨", "rejected": "제외"}
KO_STATUS = {v: k for k, v in STATUS_KO.items()}


def run(*args):
    args = [str(ROOT / a) if a.startswith("scripts/") else a for a in args]
    with st.spinner(pathlib.Path(args[0]).stem):
        r = subprocess.run([sys.executable, *args], cwd=db.HOME, capture_output=True, text=True)
    out = (r.stdout + r.stderr)[-4000:] or "(출력 없음)"
    st.code(out)
    return out


# ── 심층 분석 (백그라운드 Claude Code) ─────────────────────
# 화면에서 /paper-agent:analyze 를 그대로 돌린다. 이 폴더의 플러그인을 직접 불러 쓰므로 설치하지 않아도 된다.
# 권한은 분석에 필요한 것만: 파일 읽기·쓰기와 pa·mkdir·ls·sqlite3 명령.
# pa 는 PATH 에 올려 `pa …` 로 부르게 한다. 전체 경로 규칙은 ${…} 변수·한글 경로에서 허용 매칭이 안 된다
ANALYZE_TOOLS = ["Read", "Write", "Edit", "Bash(pa *)", "Bash(mkdir *)", "Bash(ls *)", "Bash(sqlite3 *)"]


def job_files(slug):
    d = db.HOME / "projects" / slug / "export"
    return d / "analyze.pid", d / "analyze.ids", d / "analyze.log"


def job_minutes(slug):
    """지금 작업이 시작된 지 몇 분. 작업 파일(pid)을 쓴 시각 기준."""
    try:
        return int((time.time() - job_files(slug)[0].stat().st_mtime) // 60)
    except OSError:
        return 0


def analysis_running(slug):
    pidf = job_files(slug)[0]
    try:
        pid = int(pidf.read_text())
    except (OSError, ValueError):
        return False
    try:  # 이 서버가 띄운 작업이면, 끝났을 때 거둬 가야 좀비로 남아 '분석 중'에 멈추지 않는다
        if os.waitpid(pid, os.WNOHANG)[0] == pid:
            return False
    except ChildProcessError:  # 이 서버가 띄운 게 아니거나 이미 거둬 감
        pass
    try:
        os.kill(pid, 0)  # 살아 있는지
        return True
    except OSError:
        return False


JOB_LABEL = {"갭": "갭·가설 찾기", "설계": "연구 설계 추천"}


def start_analysis(slug, ids, cmd=None, quick=False):
    """백그라운드 분석. ids = 논문 심층 분석(quick=빠른 분석), cmd = '갭'·'설계' 같은 프로젝트 단위 작업."""
    pidf, idsf, logf = job_files(slug)
    prompt = (f"/paper-agent:analyze {cmd or ('빠르게 ' if quick else '') + ' '.join(map(str, ids))}\n\n"
              f"프로젝트는 {slug}. 화면에서 시작한 백그라운드 작업이라 사용자에게 묻지 말고 끝까지 진행한다.\n"
              "이 작업에서는 pa 가 PATH 에 있다. 모든 pa 명령은 전체 경로 대신 `pa 스크립트.py …` 로 실행하고, "
              "researcher 에이전트 프롬프트 첫 줄에도 이 문장을 그대로 넣는다.")
    with open(logf, "w") as log:
        proc = subprocess.Popen(["claude", "-p", prompt, "--plugin-dir", str(ROOT), "--model", "claude-opus-5-5",
                                 "--allowedTools", *ANALYZE_TOOLS], cwd=db.HOME, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                                env={**os.environ, "PAPER_AGENT_HOME": str(db.HOME),
                                     "PATH": f"{ROOT / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}"})
    pidf.write_text(str(proc.pid))
    idsf.write_text(cmd or " ".join(map(str, ids)))


def analysis_box(slug):
    """분석 시작 버튼과 진행 상황. 진행은 DB 의 상태(분석됨)로 센다."""
    pidf, idsf, logf = job_files(slug)
    if analysis_running(slug):
        job = idsf.read_text().strip()
        if job in JOB_LABEL:
            st.info(f"{JOB_LABEL[job]} 작성 중 · 시작 후 {job_minutes(slug)}분. 보통 10~30분 걸리고, 끝날 때 한꺼번에 나옵니다(모아보기 탭).")
            st.button("진행 새로고침", width="stretch")
            return
        ids = [int(x) for x in job.split()]
        done = con.execute(f"SELECT count(*) FROM papers WHERE status='analyzed' AND id IN ({','.join('?' * len(ids))})", ids).fetchone()[0]
        st.info(f"심층 분석 중 · {done}/{len(ids)}편 끝남 · 시작 후 {job_minutes(slug)}분. 5편씩 동시에, 한 편에 5~10분쯤. 창을 닫아도 계속됩니다.")
        st.button("진행 새로고침", width="stretch")
        return
    # 원문 있고 아직 분석 전인 논문. 핵심(★)·역할 지정 논문을 위로
    rows = con.execute("SELECT id, title, year, authors, favorite, key_role, anchor FROM papers WHERE status='fulltext' "
                       "ORDER BY anchor IS NULL, favorite DESC, key_role IS NULL, year DESC").fetchall()
    if rows:
        def lab(i):
            r = by[i]
            first = ((r["authors"] or "").split(";")[0].split() or [""])[-1]
            return (f"{'[기준] ' if r['anchor'] else '★ ' if r['favorite'] else ''}{r['key_role'] + ' · ' if r['key_role'] else ''}"
                    f"{first} {r['year'] or ''} — {(r['title'] or '')[:40]}")
        by = {r["id"]: r for r in rows}
        key = f"an_pick_{slug}"
        core = [r["id"] for r in rows if r["favorite"] or r["key_role"]]
        st.multiselect(f"분석할 논문 고르기 (원문 있음 {len(rows)}편)", list(by), format_func=lab, key=key,
                       placeholder="논문을 고르세요", help="한 편에 빠르게 5~8분·정밀하게 10분 안팎, 한 번에 5편씩 돌아갑니다")
        if core:
            st.button(f"핵심·역할 논문만 고르기 ({len(core)}편)", type="tertiary",
                      on_click=lambda: st.session_state.update({key: core}))
        picked = st.session_state.get(key) or []
        depth = st.radio("분석 깊이", ["빠르게", "정밀하게"], horizontal=True, key="an_depth",
                         help="빠르게: 핵심 12개 항목·논증 흐름·변수·가설, 한 편 5분 안팎. "
                              "정밀하게: 원문 전체·20개 항목·그림 확인·절 목차, 한 편 10분 안팎. 핵심 논문 몇 편만 정밀하게 권장")
        if st.button(f"고른 {len(picked)}편 심층 분석 시작", type="primary", width="stretch", disabled=not picked,
                     help="논문마다 분석 에이전트가 원문을 읽고 원문 인용과 쪽수로 정리합니다. 한 번에 5편씩"):
            start_analysis(slug, picked, quick=depth == "빠르게")
            st.session_state.pop(key, None)
            st.rerun()
        if st.button(f"원문 있는 {len(rows)}편 전부 분석", width="stretch",
                     help=f"오래 걸립니다(대략 {len(rows) * 8 // 5 // 60}시간 이상). 사용량도 그만큼 씁니다"):
            start_analysis(slug, list(by), quick=st.session_state.get("an_depth", "빠르게") == "빠르게")
            st.rerun()
    if logf.exists() and logf.stat().st_size:
        with st.expander("지난 분석 기록"):
            st.code(logf.read_text()[-3000:])


# ── 학회지 구독 (프로젝트와 별개) ───────────────────────────
def run_live(*args):
    """오래 걸리는 스크립트를 진행 막대와 함께 돌린다. 스크립트가 '[i/n]' 줄을 찍으면 그만큼 막대가 찬다."""
    args = [str(ROOT / a) if a.startswith("scripts/") else a for a in args]
    bar, log = st.progress(0.0, text="시작하는 중…"), []
    p = subprocess.Popen([sys.executable, "-u", *args], cwd=db.HOME, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True)
    for line in p.stdout:
        log.append(line)
        m = re.match(r"\[(\d+)/(\d+)\] (.*)", line)
        if m:
            i, n = int(m[1]), int(m[2])
            bar.progress(i / n, text=f"{i}/{n}편 확인 중 · {m[3][:40]}")
    p.wait()
    bar.empty()
    return "".join(log)[-4000:] or "(출력 없음)"


def check_all(key):
    """체크 칸 표 위의 '모두 체크 / 모두 해제'. (기본값, 표 key) 를 돌려준다.
    누르면 표 key 를 바꿔 새로 그리므로, 그 표의 체크 칸이 한꺼번에 바뀐다. 기본값 None = 원래 기본값."""
    s = st.session_state.setdefault(f"all_{key}", [None, 0])
    a, b, _ = st.columns([1, 1, 6], gap="small")
    if a.button("모두 체크", key=f"alla_{key}", type="tertiary"):
        s[:] = [True, s[1] + 1]
    if b.button("모두 해제", key=f"alln_{key}", type="tertiary"):
        s[:] = [False, s[1] + 1]
    return s[0], f"{key}_{s[1]}"


def journal_card(j):
    pr = j.get("profile")
    issn = j.get("issn")
    head = j["name"] + (f" · ISSN {issn}" if issn else "") + (f" · {j['publisher']}" if j.get("publisher") else "")
    with st.expander(head):
        if issn:
            st.markdown(f"[SSCI·SCIE 등재 확인 (Clarivate)](https://mjl.clarivate.com/search-results?issn={issn})")
        if not pr:
            st.caption("아직 분석 전입니다.")
        else:
            st.caption(f"최근 {pr['period']} 분석 · {pr['at'][:10]}")
            c1, c2 = st.columns(2)
            with c1:
                st.markdown("**연도별 게재 편수**  \n" + " · ".join(f"{y} {n}편" for y, n in pr["years"]))
                st.markdown("**주요 주제**  \n" + "  \n".join(f"{t} ({n})" for t, n in pr["topics"][:5]))
            with c2:
                st.markdown("**저자 국가**  \n" + " · ".join(f"{c} {n}" for c, n in pr["countries"][:6])
                            + (f"  \n한국 저자 논문 **{pr['korea']}편**" if "korea" in pr else ""))
                st.markdown("**최근 고인용**  \n" + "  \n".join(f"{y} · {t} ({c}회)" for y, t, c in pr["top"][:5]))
            for proj, f in (j.get("fit") or {}).items():
                st.markdown(f"**프로젝트 '{proj}' 와의 맞춤도** · {(f.get('at') or '')[:10]}")
                c1, c2 = st.columns(2)
                c1.dataframe([{"주제 키워드": k, "편수": n} for k, n in f["my_keywords"].items()], hide_index=True, width="stretch")
                c2.dataframe([{"핵심 논문을 인용한 최근 논문": k[:60], "편수": n} for k, n in f["cites_my_seeds"].items()],
                             hide_index=True, width="stretch")
        a, b, c = st.columns([1, 2, 1])
        if a.button("분석", key=f"jp{j['source']}", help="최근 3년 게재 경향"):
            run("scripts/journals.py", "profile", "--source", j["source"])
            st.rerun()
        fit_proj = b.selectbox("맞춤도 볼 프로젝트", ["—"] + projects, key=f"jf{j['source']}", label_visibility="collapsed")
        if fit_proj != "—" and b.button("이 프로젝트와 맞춤도 분석", key=f"jfb{j['source']}"):
            run("scripts/journals.py", "profile", "--source", j["source"], "--project", fit_proj)
            st.rerun()
        if c.button("구독 해제", key=f"jr{j['source']}"):
            run("scripts/journals.py", "remove", "--source", j["source"])
            st.rerun()


def journal_page():
    st.caption("구독한 학회지에 새로 실린 논문을 키워드로 거르지 않고 모두 받아, 학회지별로 무엇이 나왔는지 정리합니다. "
               "연구 프로젝트와는 별개이고, 원하면 고른 논문을 프로젝트로 보낼 수 있습니다.")
    jd = jmod.load()
    t_new, t_sum, t_list = st.tabs([f"새 논문 {len(jd['new'])}", "요약", f"구독 학회지 {len(jd['journals'])}"])
    with t_list:
        for j in jd["journals"]:
            journal_card(j)
        with st.expander("학회지 추가", expanded=not jd["journals"]):
            jq = st.text_input("학회지 이름 또는 ISSN", key="jq")
            if st.button("찾기", key="jfind") and jq.strip():
                try:
                    st.session_state["jcands"] = jmod.find(jq)
                except fetch_openalex.BudgetError as e:
                    st.error(str(e))
            jc = st.session_state.get("jcands", [])
            if jc:
                lab = {c["source"]: f"{c['name']} · ISSN {c['issn']} · {c['publisher'] or ''} · 논문 {c['works']} · h {c['h']}"
                       for c in jc}
                pick = st.radio("후보 (이름이 비슷한 다른 학회지가 섞일 수 있습니다)", list(lab), format_func=lab.get, key="jpick")
                if st.button("구독", key="jadd", type="primary"):
                    run("scripts/journals.py", "add", "--source", pick)
                    run("scripts/journals.py", "profile", "--source", pick)
                    st.session_state.pop("jcands", None)
                    st.rerun()
    with t_new:
        last = max((j.get("last_checked") or "" for j in jd["journals"]), default="")
        c1, c2 = st.columns([1, 3], vertical_alignment="center")
        if c1.button("새 논문 받기", type="primary", disabled=not jd["journals"],
                     help="지난 확인 이후 실린 논문을 모두 가져옵니다 (처음엔 최근 90일)"):
            run("scripts/journals.py", "update")
            st.rerun()
        c2.caption(f"마지막 확인 {last or '없음'} · 매주 자동으로 받으려면 Claude 에게 '학회지 구독 매주 받아서 요약해줘'라고 하세요")
        items = jmod.new_list()
        if not items:
            st.caption("확인하지 않은 새 논문이 없습니다.")
        groups = {}
        for r in items:
            groups.setdefault(r["journal"] or "기타", []).append(r)
        for jname, rows in groups.items():
            with st.expander(f"{jname} · {len(rows)}편", expanded=False):
                a, b, _ = st.columns([1, 1, 6], gap="small")
                for lab, val, col in (("모두 체크", True, a), ("모두 해제", False, b)):
                    col.button(lab, key=f"jall{val}{jname}", type="tertiary",
                               on_click=lambda rs=rows, v=val: st.session_state.update({f"js{r['id']}": v for r in rs}))
                for r in rows:
                    a, b = st.columns([1, 20])
                    a.checkbox("보내기", key=f"js{r['id']}", label_visibility="collapsed")
                    b.markdown(f"<div style='font-size:13px;line-height:1.45;margin-bottom:10px'><b>{html.escape(r['title'])}</b> · {r['date']}"
                               f"<br><span style='color:#5b6474'>{html.escape((r['abstract'] or '(초록 없음)')[:420])}</span></div>",
                               unsafe_allow_html=True)
        if items:
            st.divider()
            c1, c2, c3 = st.columns([2, 2, 1], vertical_alignment="bottom")
            target = c1.selectbox("체크한 논문을 보낼 프로젝트", projects or ["(프로젝트 없음)"], key="jsend_to")
            if c2.button("프로젝트 읽을 목록으로 보내기", disabled=not projects):
                ids = [r["id"] for r in items if st.session_state.get(f"js{r['id']}")]
                if ids:
                    run("scripts/journals.py", "send", "--project", target, "--ids", ",".join(map(str, ids)))
            if c3.button("모두 확인함", help="새 논문 목록을 비웁니다. 다음 받기부터 새로 쌓입니다"):
                run("scripts/journals.py", "seen")
                st.rerun()
    with t_sum:
        digests = sorted((jmod.jdir() / "feeds").glob("*.md"), reverse=True)
        if not digests:
            st.caption("아직 요약이 없습니다. Claude 에게 '학회지 새 논문 요약해줘'라고 하면 학회지별로 이번에 나온 주제·방법·눈에 띄는 논문을 정리해 여기에 올립니다.")
        else:
            pick = st.selectbox("요약", [d.stem for d in digests], key="jdig")
            st.markdown((jmod.jdir() / "feeds" / f"{pick}.md").read_text())


# ── 맨 위 메뉴 (사이드바 없음: 좁은 창에서도 본문을 가리지 않게) ─────────────
(db.HOME / "projects").mkdir(exist_ok=True)
def last_used(d):
    """프로젝트 폴더 바로 아래 파일(library.db, brief.md, 마지막으로 연 표시 .opened 등) 중 가장 최근 수정 시각."""
    return max((f.stat().st_mtime for f in d.iterdir() if f.is_file()), default=0)


# 최근에 작업하거나 연 프로젝트가 맨 위 → 앱을 열면 그것부터 선택된다
projects = [p.name for p in sorted((p for p in (db.HOME / "projects").iterdir() if (p / "brief.md").exists()),
                                   key=last_used, reverse=True)]
# 왼쪽 위: 무엇을 할지(메뉴) · 오른쪽 위: 어느 프로젝트인지
top_l, top_r = st.columns([3, 2], vertical_alignment="center")
mode = top_l.segmented_control("메뉴", ["논문 프로젝트", "학회지 구독"], default="논문 프로젝트",
                               key="mode", label_visibility="collapsed") or "논문 프로젝트"
if mode == "학회지 구독":
    journal_page()
    st.stop()

c1, c2 = top_r.columns([3, 2], vertical_alignment="center")
def first_tab(s):
    """작업 순서대로. 주제 키워드가 아직 없으면 연구 주제 설정부터 연다."""
    return "찾기" if any("(" not in k and ")" not in k for k in db.read_brief(s)["keywords"]) else "연구 주제 설정"


if "made" in st.session_state:  # 방금 만든 프로젝트를 바로 고른 상태로
    st.session_state["slug"] = st.session_state.pop("made")
    st.session_state["sec"] = "연구 주제 설정"  # 다음 할 일: 주제·키워드 채우기
slug = c1.selectbox("프로젝트", projects, key="slug", label_visibility="collapsed",
                    on_change=lambda: (st.session_state.update(sec=first_tab(st.session_state["slug"])),
                                       (db.HOME / "projects" / st.session_state["slug"] / ".opened").touch()),
                    placeholder="프로젝트를 만드세요") if projects else None
with c2.popover("새 프로젝트", width="stretch"):
    new = st.text_input("영문 약칭 (예: women-founders)").strip().lower().replace(" ", "-")
    if st.button("만들기"):
        d = db.HOME / "projects" / new
        if not re.fullmatch(r"[a-z0-9-]+", new):
            st.error("영문 소문자·숫자·하이픈(-)만 쓸 수 있습니다.")
        elif (d / "brief.md").exists():
            st.error(f"'{new}' 프로젝트가 이미 있습니다.")
        else:
            d.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / "templates/brief.md", d / "brief.md")
            shutil.copy(ROOT / "templates/decisions.md", d / "decisions.md")
            st.session_state["made"] = new
            st.rerun()
if not slug:
    st.info("오른쪽 위 '새 프로젝트'로 연구 프로젝트를 만드세요.")
    st.stop()

@st.cache_resource
def project_con(s):
    """프로젝트마다 연결 하나. 다시 그릴 때마다 새로 열면 닫히지 않은 연결이 쌓여 잠금을 쥔다."""
    return db.connect(s)


con = project_con(slug)
con.commit()  # 앞선 실행이 끝내지 못한 쓰기가 남아 있으면 마무리해 잠금을 푼다
P = ["--project", slug]
cnt = dict(con.execute("SELECT status, COUNT(*) FROM papers GROUP BY status").fetchall())
n_memo = con.execute("SELECT COUNT(*) FROM memos").fetchone()[0]
s1, s2 = st.columns([3, 2], vertical_alignment="center")
s2.markdown("<div style='text-align:right;font-size:.8rem;opacity:.6'>"
            + " · ".join([f"{STATUS_KO.get(k, k)} {v}" for k, v in cnt.items() if k != "candidate"]
                         + [f"후보 {cnt.get('candidate', 0)}", f"내 메모 {n_memo}"]) + "</div>", unsafe_allow_html=True)

first = first_tab(slug)
sec = s1.segmented_control("화면", ["연구 주제 설정", "찾기", "읽기", "모아보기"], default=first,
                           key="sec", label_visibility="collapsed") or first
anc = db.anchor_paper(con)
if anc:
    st.caption(f"**기준 논문** · {((anc['authors'] or '').split(';')[0].split() or [''])[-1]} {anc['year'] or ''} — "
               f"{anc['title']} · *{anc['venue'] or ''}*")

# ── 찾기 ─────────────────────────────────────────────────
VERIFY_ICON = {"human": "● 사람 확인", "text": "● 원문 확인", "db2": "◐ DB 2곳", "db1": "○ DB 1곳", "miss": "⚠ 원문에 없음"}


def screen_ui():
    """모은 논문 전체를 초록으로 훑고(관련도·이론·방법·맥락·역할 제안), 사람이 핵심 논문을 다시 고른다."""
    st.caption("① 연구 주제 키워드·핵심 논문과의 인용 연결·연도로 상위 논문을 추리고 ② Claude 가 초록을 40편씩 읽어 "
               "관련도(0~3)·이론·방법·맥락·역할을 제안합니다. 상태는 바꾸지 않습니다. ③ 아래 표에서 골라 핵심·읽을 목록·역할로 정하고, "
               "읽기 탭에서 고른 논문만 심층 분석합니다.")
    a, b = st.columns([1, 3], vertical_alignment="bottom")
    top = a.number_input("초록 분석할 편수", 50, 2000, 400, 50, help="1차 점수 상위부터. 이미 분석한 논문은 건너뜁니다")
    if b.button(f"초록 분석 (상위 {top}편)", type="primary",
                help="40편 묶음 하나에 1~3분, 3묶음씩 동시에. 400편이면 10분 안팎"):
        st.session_state["scr_log"] = run_live("scripts/screen.py", "run", *P, "--top", str(top))
        st.rerun()
    if "scr_log" in st.session_state:
        with st.expander("지난 실행 기록"):
            st.code(st.session_state["scr_log"])
    rows = [dict(r) for r in con.execute(
        "SELECT id, title, year, venue, abs_score, abs_role, abs_theory, abs_method, abs_context, abs_note, status, favorite, "
        "key_role FROM papers WHERE abs_at IS NOT NULL ORDER BY abs_score DESC, pre_score DESC")]
    if not rows:
        st.caption("아직 초록 분석 결과가 없습니다.")
        return
    cnt = {k: sum(r["abs_score"] == k for r in rows) for k in (3, 2, 1, 0)}
    st.markdown(f"**초록 분석 {len(rows)}편** · 관련도 3(핵심 후보) {cnt[3]} · 2(꼭 읽을 것) {cnt[2]} · 1(배경) {cnt[1]} · 0(무관) {cnt[0]}")
    c1, c2, c3 = st.columns([1, 2, 2])
    lo = c1.selectbox("관련도", [3, 2, 1, 0], index=1, format_func=lambda v: f"{v} 이상", key="scr_lo")
    roles = c2.multiselect("제안 역할", list(db.KEY_ROLES) + ["무관"], key="scr_roles", placeholder="전체")
    q = c3.text_input("검색", key="scr_q", placeholder="제목·이론·방법·맥락").lower()
    shown = [r for r in rows if r["abs_score"] >= lo and (not roles or r["abs_role"] in roles)
             and (not q or q in " ".join(str(r[k] or "") for k in ("title", "abs_theory", "abs_method", "abs_context")).lower())]
    on, ekey = check_all(f"scr_{slug}")
    for r in shown:
        r["선택"] = bool(on)
        r["지금"] = ("★ " if r["favorite"] else "") + STATUS_KO.get(r["status"], r["status"]) + (f" · {r['key_role']}" if r["key_role"] else "")
    ed = st.data_editor(shown, key=ekey, hide_index=True, width="stretch", height=520,
                        column_order=["선택", "abs_score", "abs_role", "title", "year", "abs_theory", "abs_method",
                                      "abs_context", "abs_note", "지금"],
                        disabled=["abs_score", "abs_role", "title", "year", "abs_theory", "abs_method", "abs_context", "abs_note", "지금"],
                        column_config={"선택": st.column_config.CheckboxColumn("선택", width="small"),
                                       "abs_score": st.column_config.NumberColumn("관련도", width="small"),
                                       "abs_role": st.column_config.TextColumn("제안 역할", width="small"),
                                       "title": st.column_config.TextColumn("제목", width="large"), "year": "연도",
                                       "abs_theory": "이론", "abs_method": "방법", "abs_context": "맥락",
                                       "abs_note": st.column_config.TextColumn("이유", width="large"), "지금": "지금 상태"})
    ids = [r["id"] for r in ed if r["선택"]]
    b1, b2, b3 = st.columns(3)
    if b1.button(f"체크한 {len(ids)}편 핵심 논문(★)으로", disabled=not ids, width="stretch",
                 help="핵심 논문은 '핵심 논문에서 찾기'의 인용 확장 기준이 됩니다"):
        con.executemany("UPDATE papers SET favorite=1 WHERE id=?", [(i,) for i in ids])
        con.commit()
        st.rerun()
    if b2.button(f"체크한 {len(ids)}편 읽을 목록에 넣기", disabled=not ids, width="stretch"):
        con.executemany("UPDATE papers SET status='shortlist' WHERE id=? AND status='candidate'", [(i,) for i in ids])
        con.commit()
        st.rerun()
    if b3.button(f"체크한 {len(ids)}편 제안 역할 적용", disabled=not ids, width="stretch",
                 help="이미 역할을 정한 논문과 '무관'으로 제안된 논문은 그대로 둡니다"):
        con.executemany("UPDATE papers SET key_role=abs_role WHERE id=? AND key_role IS NULL AND abs_role != '무관'",
                        [(i,) for i in ids])
        con.commit()
        st.rerun()


def seed_ui():
    st.caption("① 핵심 논문을 먼저 정하고 ② 그 논문들의 인용 관계를 따라 연관 논문으로 넓힙니다. "
               "관계마다 그 인용이 실제로 있는지 검증 단계를 붙이고, 원문을 본 사람이 최종 확인합니다.")
    # 역할을 정한 논문(기준·차별화 대상 등) → 초록 관련도 → 최신순. 핵심 논문이 많아도 기준 논문이 묻히지 않게
    seeds = con.execute("SELECT id, title, year, venue, authors, doi, review, key_role, abs_score, status, anchor FROM papers WHERE favorite=1 "
                        "ORDER BY anchor IS NULL, key_role IS NULL, COALESCE(abs_score, -1) DESC, year DESC").fetchall()
    st.markdown(f"**① 핵심 논문 {len(seeds)}편**")
    if seeds:
        on, ekey = check_all(f"seeds_{slug}")
        rows = [dict(r, 빼기=bool(on), 저자=(r["authors"] or "").split(";")[0], 검토=r["review"] or "미검토",
                     역할=("기준 · " if r["anchor"] else "") + (r["key_role"] or ""), 분석="분석됨" if r["status"] == "analyzed" else STATUS_KO.get(r["status"], r["status"]),
                     DOI=f"https://doi.org/{r['doi']}" if r["doi"] else None) for r in seeds]
        se = st.data_editor(rows, key=ekey, hide_index=True, width="stretch",
                            column_order=["빼기", "역할", "title", "year", "저자", "venue", "분석", "검토", "DOI"],
                            disabled=["역할", "title", "year", "저자", "venue", "분석", "검토", "DOI"],
                            column_config={"빼기": st.column_config.CheckboxColumn("빼기", width="small"),
                                           "title": st.column_config.TextColumn("제목", width="large"),
                                           "year": "연도", "venue": "저널",
                                           "DOI": st.column_config.LinkColumn("DOI", display_text="열기")})
        drop = [r["id"] for r in se if r["빼기"]]
        if drop and st.button(f"체크한 {len(drop)}편을 핵심 논문에서 빼기"):
            con.executemany("UPDATE papers SET favorite=0 WHERE id=?", [(i,) for i in drop])
            con.commit()
            st.rerun()
    with st.expander("핵심 논문 추가", expanded=not seeds):
        t_ai, t_known, t_find = st.tabs(["Claude 추천", "아는 논문 입력", "인용 통계로 찾기"])
        with t_ai:
            st.caption("연구 주제와 대화 내용을 Claude 가 읽고, 관찰을 이론으로 번역해 이론 원전·직접 선행연구·인접 분야 연구·"
                       "방법·측정 논문을 추천합니다. 추천마다 OpenAlex 에서 실제로 있는지 확인합니다. 분야 제한이 없습니다.")
            if st.button("연구 주제로 핵심 논문 추천받기", key="suggest", type="primary"):
                with st.spinner("Claude 가 추천하고 OpenAlex 에서 확인하는 중 (1~2분)"):
                    run("scripts/suggest.py", "ask", *P)
            sf = db.HOME / "projects" / slug / "suggest.json"
            sug = json.loads(sf.read_text()) if sf.exists() else []
            if not sug:
                st.caption("아직 추천이 없습니다. '연구 주제 설정'을 채운 뒤 위 버튼을 누르세요.")
            else:
                mark = {"확인됨": "● 확인됨", "확인 필요": "◐ 확인 필요", "못 찾음": "○ 못 찾음"}
                rows = []
                for i, r in enumerate(sug):
                    m = r.get("match") or {}
                    rows.append({"i": i, "핵심": False, "묶음": r["group"], "확인": mark[r["status"]],
                                 "추천": f"{r['first_author']} {r['year']} · {r['title']}",
                                 "찾은 기록": f"{m.get('year')} · {m.get('title')} · {m.get('venue') or ''}" if m else "",
                                 "이유": r["why"], "DOI": m.get("doi")})
                st.caption("● 확인됨 = 제목·연도(±1)·1저자가 일치 · ◐ 확인 필요 = 비슷한 기록은 있으나 판·연도·저자가 다름 · "
                           "○ 못 찾음 = OpenAlex 에 없음 (한국 논문은 DBpia 에서 확인)")
                on, ekey = check_all(f"sug_{slug}")
                for r in rows:
                    r["핵심"] = bool(on)
                se = st.data_editor(rows, key=ekey, hide_index=True, width="stretch",
                                    column_order=["핵심", "묶음", "확인", "추천", "찾은 기록", "이유", "DOI"],
                                    disabled=["묶음", "확인", "추천", "찾은 기록", "이유", "DOI"],
                                    column_config={"핵심": st.column_config.CheckboxColumn("핵심", width="small"),
                                                   "추천": st.column_config.TextColumn("추천", width="large"),
                                                   "찾은 기록": st.column_config.TextColumn("OpenAlex 기록", width="large"),
                                                   "이유": st.column_config.TextColumn("왜 필요한가", width="large"),
                                                   "DOI": st.column_config.LinkColumn("DOI", display_text="열기")})
                if st.button("체크한 논문을 핵심 논문으로 등록", key="sug_add"):
                    added, skipped = 0, 0
                    for r in se:
                        m = sug[r["i"]].get("match")
                        if r["핵심"] and m and seedmod.add(con, m["openalex"]):
                            added += 1
                        elif r["핵심"]:
                            skipped += 1
                    st.success(f"{added}편 등록" + (f" · 못 찾은 {skipped}편은 '아는 논문 입력'에 DOI 로 넣으세요" if skipped else ""))
                    st.rerun()
        with t_known:
            lines = st.text_area("제목 또는 DOI 를 한 줄에 하나씩", key="seed_lines", height=110)
            if st.button("찾기", key="seed_find") and lines.strip():
                with st.spinner("OpenAlex 에서 찾는 중"):
                    st.session_state["seed_cands"] = {ln.strip(): seedmod.find(ln) for ln in lines.splitlines() if ln.strip()}
            cands = st.session_state.get("seed_cands", {})
            if cands:
                st.caption("같은 제목이 단행본 재수록·학회 발표본으로 여러 개 나올 수 있습니다. 저자·연도·저널·DOI 를 보고 원 논문을 고르세요.")
            for i, (line, cs) in enumerate(cands.items()):
                lab = {c["openalex"]: f"{c['year']} · {c['title']} — {(c['authors'] or '').split(';')[0]} · {c['venue'] or '출처 없음'} · "
                                      f"{c['doi'] or 'DOI 없음'} (일치 {c['match']})" for c in cs}
                st.radio(line[:90], ["건너뛰기"] + list(lab), key=f"seedpick{i}", format_func=lambda k, lab=lab: lab.get(k, k),
                         index=1 if cs and cs[0]["match"] >= 0.9 and not (len(cs) > 1 and cs[1]["match"] >= 0.9) else 0)
            if cands and st.button("고른 논문을 핵심 논문으로 등록", type="primary"):
                n = 0
                for i in range(len(cands)):
                    w = st.session_state.get(f"seedpick{i}")
                    if w and w != "건너뛰기" and seedmod.add(con, w):
                        n += 1
                st.session_state.pop("seed_cands", None)
                st.success(f"{n}편 등록")
                st.rerun()

        with t_find:
            st.caption("연구 주제 설정의 키워드마다(그리고 첫 키워드와 다음 키워드의 교차로) 가볍게 검색한 뒤, "
                       "흐름마다 공통으로 인용되는 고전 3편과 리뷰 논문을 후보로 보여줍니다. 저자·연도·저널·DOI 를 확인하고 고르세요.")
            if st.button("키워드로 핵심 논문 후보 찾기", key="discover"):
                run("scripts/keypapers.py", "discover", *P)
            # 흐름(키워드·교차 검색)마다 고전 3편씩 — 논문이 많은 흐름이 작은 흐름을 묻지 않게
            kp = db.HOME / "projects" / slug / "keypapers.json"
            streams = json.loads(kp.read_text()).get("streams", {}) if kp.exists() else {}
            cands, seen_ids = [], set()
            for label, lst in streams.items():
                for pid_, n in [x for x in lst if x[0] not in seen_ids][:3]:
                    r = con.execute("SELECT id, title, year, venue, authors, doi, favorite FROM papers WHERE id=?", (pid_,)).fetchone()
                    if r and not r["favorite"]:
                        cands.append(dict(r, kind="고전", flow=label, local_cites=n))
                        seen_ids.add(pid_)
            if not streams:  # 예전 방식으로 계산된 프로젝트
                cands = [dict(r, flow="전체") for r in con.execute(
                    "SELECT id, '고전' AS kind, local_cites, title, year, venue, authors, doi FROM papers "
                    "WHERE favorite=0 AND local_cites IS NOT NULL ORDER BY local_cites DESC LIMIT 15")]
            cands += [dict(r, flow="리뷰") for r in con.execute(
                "SELECT id, '리뷰' AS kind, local_cites, title, year, venue, authors, doi FROM papers "
                "WHERE favorite=0 AND is_review=1 ORDER BY COALESCE(core_links,0) DESC, cited_by DESC LIMIT 8")]
            if not cands:
                st.caption("아직 후보가 없습니다. 위 버튼을 누르세요. (연구 주제 설정에 키워드가 있어야 합니다)")
            else:
                on, ekey = check_all(f"disc_{slug}")
                for r in cands:
                    r["핵심으로"] = bool(on)
                    r["1저자"] = (r["authors"] or "").split(";")[0]
                ce = st.data_editor(cands, key=ekey, hide_index=True, width="stretch",
                                    column_order=["핵심으로", "flow", "local_cites", "title", "year", "1저자", "venue", "doi"],
                                    disabled=["flow", "kind", "local_cites", "title", "year", "1저자", "venue", "doi"],
                                    column_config={"핵심으로": st.column_config.CheckboxColumn("핵심", width="small"),
                                                   "flow": st.column_config.TextColumn("흐름", help="이 고전을 공통으로 인용한 검색 흐름. 리뷰는 리뷰 논문"),
                                                   "local_cites": st.column_config.NumberColumn(
                                                       "후보 인용", help="그 흐름에서 모은 논문들 중 이 논문을 인용한 수"),
                                                   "title": st.column_config.TextColumn("제목", width="large"),
                                                   "year": "연도", "venue": "저널", "doi": "DOI"})
                if st.button("체크한 논문을 핵심 논문으로 등록", key="disc_add", type="primary"):
                    ids = [r["id"] for r in ce if r["핵심으로"]]
                    con.executemany("UPDATE papers SET favorite=1 WHERE id=?", [(i,) for i in ids])
                    con.commit()
                    st.rerun()

    st.markdown("**② 연관 논문**")
    if st.button("핵심 논문의 참고문헌·인용 논문 모으고 인용 검증", disabled=not seeds,
                 help="OpenAlex·Semantic Scholar 에서 참고문헌(선행)·인용한 논문(후속)·유사 논문을 모으고, 원문이 있으면 참고문헌과 대조합니다"):
        run("scripts/seeds.py", "expand", *P, "--top", "0")
    rows = seedmod.rank(con, 0)
    if not rows:
        st.caption("핵심 논문을 등록하고 위 버튼을 누르면 연관 논문이 여기에 나옵니다.")
        return
    c1, c2 = st.columns([1, 2])
    max_n = max(r["n_seeds"] for r in rows)
    min_n = c1.slider("이어진 핵심 논문 수 ≥", 1, max(2, max_n), min(2, max_n))
    rels = c2.multiselect("관계", ["선행", "후속", "유사"], default=["선행", "후속", "유사"],
                          help="선행: 핵심 논문이 인용한 논문 · 후속: 핵심 논문을 인용한 논문 · 유사: 데이터베이스가 추천한 비슷한 논문")
    shown = [r for r in rows if r["n_seeds"] >= min_n and any(x in r["rels"] for x in rels)]
    st.caption(f"{len(shown)}편 · 인용 검증: " + " · ".join(f"{v} = {db.VERIFY[k]}" for k, v in VERIFY_ICON.items()))
    on, ekey = check_all(f"rel_{slug}")
    for r in shown:
        r["읽기"] = bool(on)
        r["검증"] = VERIFY_ICON.get(r["verified"], "—")
        r["검토"] = r["review"] or "미검토"
        r["상태"] = STATUS_KO.get(r["status"], r["status"])
    ed = st.data_editor(shown, key=ekey, hide_index=True, width="stretch", height=480,
                        column_order=["읽기", "n_seeds", "rels", "검증", "title", "year", "venue", "검토", "상태"],
                        disabled=["n_seeds", "rels", "검증", "title", "year", "venue", "검토", "상태"],
                        column_config={"읽기": st.column_config.CheckboxColumn("읽기", width="small"),
                                       "n_seeds": st.column_config.NumberColumn("핵심", help="이어진 핵심 논문 수"),
                                       "rels": "관계", "title": st.column_config.TextColumn("제목", width="large"),
                                       "year": "연도", "venue": "저널"})
    ids = [r["id"] for r in ed if r["읽기"]]
    if st.button(f"체크한 {len(ids)}편을 읽을 목록에 넣기", key="rel_add", type="primary", disabled=not ids):
        con.executemany("UPDATE papers SET status='shortlist' WHERE id=? AND status='candidate'", [(i,) for i in ids])
        con.commit()
        st.success(f"{len(ids)}편을 읽을 목록에 넣었습니다. '키워드로 찾기' 탭의 '읽을 목록 원문 받기'로 원문을 받거나 읽기 탭에서 PDF 를 올리세요.")


if sec == "찾기":
    t_seed, t_scr, t_kw, t_all = st.tabs(["핵심 논문에서 찾기", "초록으로 핵심 추리기", "키워드로 넓게 찾기 (참고)", "전체 후보"])
    with t_seed:
        seed_ui()
    with t_scr:
        screen_ui()
    with t_kw:
        st.caption("핵심 논문이 아직 없을 때 쓰는 길입니다. 주제 키워드로 넓게 모은 뒤 리뷰·고전·최전선·직결로 추립니다.")
        b1, b3, b4 = st.columns(3)
        if b1.button("전 채널 검색", width="stretch", help="연구 주제 설정의 키워드로 OpenAlex·Semantic Scholar·DBpia 검색"):
            run("scripts/fetch_openalex.py", "search", *P)
            run("scripts/fetch_s2.py", "search", *P)
            if db.load_env().get("DBPIA_API_KEY"):
                run("scripts/fetch_dbpia.py", "search", *P)
            else:
                st.info("DBpia 키가 없어 국내 검색은 건너뛰었습니다.")
        if b3.button("읽을 목록 원문 받기", width="stretch", help="무료 공개 원문을 자동으로 받는다. 못 받은 것은 읽기 탭에서 PDF 를 올린다"):
            run("scripts/fulltext.py", "fetch", *P)
        with b4.popover("Google Scholar 결과 가져오기", width="stretch"):
            st.caption("Publish or Perish 에서 Google Scholar 검색 후 CSV 로 저장한 파일")
            up = st.file_uploader("CSV", type="csv", label_visibility="collapsed")
            if up and st.button("가져오기"):
                tmp = db.HOME / "projects" / slug / "export" / "_scholar.csv"
                tmp.write_bytes(up.getvalue())
                run("scripts/import_scholar_csv.py", *P, "--file", str(tmp))

        # ── 읽을 목록 제안 ──
        TIER_HELP = {"리뷰": "연구 지형을 한 번에 보는 리뷰 논문", "고전": "후보 논문들이 가장 많이 인용한, 이 분야가 기대는 논문",
                     "최전선": "최근 3년, 핵심 논문을 이어받아 빠르게 인용되는 논문", "직결": "내 주제를 직접 다룬 논문"}
        picks = [dict(r) for r in con.execute(
            "SELECT id, tier, title, year, venue, local_cites, reason, status, COALESCE(url, 'https://doi.org/'||doi) AS link "
            "FROM papers WHERE tier IS NOT NULL")]
        st.subheader("읽을 목록 제안")
        if not picks:
            st.caption("아직 제안이 없습니다. Claude 에게 연구 방향을 이야기하면 "
                       "리뷰·고전·최전선·직결 네 묶음으로 읽을 논문을 골라 여기에 올립니다.")
        else:
            order = {t: i for i, t in enumerate(db.TIERS)}
            picks.sort(key=lambda r: (order[r["tier"]], -(r["local_cites"] or 0)))
            st.caption(" · ".join(f"**{t}** {TIER_HELP[t]}" for t in db.TIERS))
            on, ekey = check_all(f"picks_{slug}")
            for r in picks:
                r["담기"] = r["status"] in ("candidate",) if on is None else on
                r["status"] = STATUS_KO.get(r["status"], r["status"])
            pe = st.data_editor(
                picks, key=ekey, hide_index=True, width="stretch",
                column_order=["담기", "tier", "title", "year", "reason", "local_cites", "status", "link"],
                disabled=["tier", "title", "year", "reason", "local_cites", "status", "link"],
                column_config={"담기": st.column_config.CheckboxColumn("읽기", width="small"),
                               "tier": st.column_config.TextColumn("묶음", width="small"),
                               "title": st.column_config.TextColumn("제목", width="large"), "year": "연도",
                               "reason": st.column_config.TextColumn("고른 이유", width="large"),
                               "local_cites": st.column_config.NumberColumn("후보 인용", help="이 프로젝트 후보 논문 중 이 논문을 인용한 수"),
                               "status": "상태", "link": st.column_config.LinkColumn("링크", display_text="열기")})
            ids = [r["id"] for r in pe if r["담기"]]
            if st.button(f"체크한 {len(ids)}편을 읽을 목록에 넣기", type="primary", disabled=not ids):
                con.executemany("UPDATE papers SET status='shortlist' WHERE id=? AND status='candidate'", [(i,) for i in ids])
                con.commit()
                st.success(f"{len(ids)}편을 읽을 목록에 넣었습니다. 위 ③ 버튼으로 원문을 받으세요.")

    with t_all:
        # ── 전체 후보 ──
        n_all = con.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
        with st.expander(f"전체 후보 {n_all}편 (참고용)", expanded=not picks):
            c1, c2, c3, c4 = st.columns([3, 2, 1, 1])
            q = c1.text_input("제목·초록 검색")
            sts = c2.multiselect("상태", list(KO_STATUS), default=["후보", "읽을 목록", "원문 있음", "분석됨"])
            y_min = c3.number_input("연도 ≥", 1900, 2100, 1900)
            only_fav = c4.checkbox("★만")
            sql = ("SELECT p.id, p.favorite, p.status, p.title, p.year, p.venue, p.local_cites, p.core_links, p.cited_by, p.index_tag,"
                   " p.pdf_path IS NOT NULL AS pdf, (SELECT group_concat(source) FROM sources s WHERE s.paper_id=p.id) AS ch,"
                   " COALESCE(p.url, 'https://doi.org/'||p.doi) AS link FROM papers p WHERE COALESCE(p.year, 9999) >= ?")
            args = [y_min]
            if sts:
                sql += f" AND p.status IN ({','.join('?' * len(sts))})"
                args += [KO_STATUS[x] for x in sts]
            if q:
                sql += " AND (p.title LIKE ? OR p.abstract LIKE ?)"
                args += [f"%{q}%"] * 2
            if only_fav:
                sql += " AND p.favorite=1"
            rows = [dict(r) for r in con.execute(
                sql + " ORDER BY p.favorite DESC, COALESCE(p.local_cites,0) DESC, COALESCE(p.core_links,0) DESC, p.cited_by DESC LIMIT 1000", args)]
            for r in rows:
                r["favorite"] = bool(r["favorite"])
                r["pdf"] = bool(r["pdf"])
                r["status"] = STATUS_KO.get(r["status"], r["status"])
            st.caption("정렬: 후보 인용 → 핵심 연결 → 전체 인용 · ★ = 좋아하는 논문(비슷한 논문 찾기의 기준)")
            edited = st.data_editor(
                rows, key=f"ed_{slug}", hide_index=True, width="stretch", height=520,
                disabled=["id", "title", "year", "venue", "local_cites", "core_links", "cited_by", "index_tag", "pdf", "ch", "link"],
                column_config={
                    "favorite": st.column_config.CheckboxColumn("★", width="small"),
                    "status": st.column_config.SelectboxColumn("상태", options=list(KO_STATUS), width="small"),
                    "title": st.column_config.TextColumn("제목", width="large"),
                    "year": "연도", "venue": "저널",
                    "local_cites": st.column_config.NumberColumn("후보 인용", help="이 프로젝트 후보 논문 중 이 논문을 인용한 수"),
                    "core_links": st.column_config.NumberColumn("핵심 연결", help="이 논문이 인용한 핵심 논문 수 (주제 적합도)"),
                    "cited_by": st.column_config.NumberColumn("전체 인용"),
                    "index_tag": "등재", "ch": "출처", "pdf": st.column_config.CheckboxColumn("원문"),
                    "link": st.column_config.LinkColumn("링크", display_text="열기"),
                })
            if st.button("저장"):
                before = {r["id"]: r for r in rows}
                n = 0
                for r in edited:
                    b_ = before[r["id"]]
                    if r["favorite"] != b_["favorite"] or r["status"] != b_["status"]:
                        con.execute("UPDATE papers SET favorite=?, status=? WHERE id=?",
                                    (int(r["favorite"]), KO_STATUS.get(r["status"], r["status"]), r["id"]))
                        n += 1
                con.commit()
                st.success(f"{n}건 저장")
        with st.expander("초록 보기"):
            pid = st.number_input("논문 id", min_value=0, step=1, key="abs_id")
            r = con.execute("SELECT title, authors, abstract FROM papers WHERE id=?", (pid,)).fetchone()
            if r:
                st.markdown(f"**{r['title']}**  \n{r['authors'] or ''}\n\n{r['abstract'] or '(초록 없음)'}")

# ── 읽기 ─────────────────────────────────────────────────
def paper_list():
    """읽기 화면 왼쪽 고정 목록. 분석됨 / 원문 있음 / 원문 없음으로 묶고, 묶음 안에서 핵심 논문(★)이 위."""
    rows = con.execute("SELECT id, title, year, authors, status, favorite, anchor FROM papers "
                       "WHERE status IN ('shortlist','fulltext','analyzed') OR favorite=1").fetchall()
    groups = {"analyzed": "분석됨", "fulltext": "원문 있음"}
    rows = sorted(rows, key=lambda r: (list(groups).index(r["status"]) if r["status"] in groups else 2,
                                       -(r["anchor"] or 0), -r["favorite"], -(r["year"] or 0)))
    with st.sidebar:
        # 목록 항목은 버튼이지만 글줄처럼 보이게: 왼쪽 정렬, 테두리 없음, 선택한 줄만 배경
        st.markdown("<style>section[data-testid=stSidebar] .stButton button{justify-content:flex-start;"
                    "text-align:left;width:100%;padding:.3rem .5rem;min-height:0}"
                    "section[data-testid=stSidebar] .stButton button[kind=secondary]{border:none;"
                    "background:rgba(255,75,75,.1)}"
                    "section[data-testid=stSidebar] [data-testid=stVerticalBlock]{gap:.15rem}"
                    "section[data-testid=stSidebar] [data-testid=stCaptionContainer]{margin:.9rem 0 .2rem .5rem}</style>", unsafe_allow_html=True)
        st.markdown("**논문**")
        nopdf = sum(r["status"] not in groups for r in rows)
        with st.expander(f"원문 모으기 · 없음 {nopdf}편", expanded="ft_log" in st.session_state or nopdf == len(rows)):
            if st.button("무료 원문 자동으로 받기", width="stretch",
                         help="OpenAlex·Unpaywall·Semantic Scholar 가 아는 무료 원문(저자 홈페이지·기관 저장소·arXiv 등). "
                              "14일 안에 시도해 못 받은 논문은 건너뜁니다"):
                retry = ["--retry"] if st.session_state.get("ft_retry") else []
                st.session_state["ft_log"] = run_live("scripts/fulltext.py", "fetch", *P, *retry)
                st.rerun()  # 목록 묶음(원문 있음/없음)을 새로 그린다. 결과는 아래에 다시 보여준다
            st.checkbox("최근 시도한 논문도 다시", key="ft_retry",
                        help="막힌 사이트는 대개 계속 막혀 있습니다. 시간이 오래 걸립니다")
            if "ft_log" in st.session_state:
                st.code(st.session_state.pop("ft_log"))
            # 원문 없는 논문: 자동 받기 결과별로 묶고 도서관 경유 링크를 붙인다. 브라우저로 받아 아래에 한꺼번에 올린다
            miss = con.execute("SELECT id, title, year, doi, url, ft_result FROM papers WHERE pdf_path IS NULL AND "
                               "(status IN ('shortlist','fulltext','analyzed') OR favorite=1)").fetchall()
            if miss:
                order = {"접속 차단": 0, "받기 실패": 1, "무료본 없음": 2, None: 3}
                st.dataframe([{"결과": r["ft_result"] or "아직 시도 안 함",
                               "논문": f"{r['year'] or ''} {r['title']}", "열기": library_link(r["doi"], r["url"]) or None}
                              for r in sorted(miss, key=lambda r: order.get(r["ft_result"], 3))],
                             hide_index=True, height=240, width="stretch", column_order=["결과", "열기", "논문"],
                             column_config={"열기": st.column_config.LinkColumn("열기", display_text="열기", width="small"),
                                            "결과": st.column_config.TextColumn("결과", width="small")})
                st.caption("'접속 차단'은 무료본이 있지만 사이트가 프로그램 접속을 막은 논문입니다. "
                           "'열기'로 브라우저에서 받으세요(도서관 경유). 받은 PDF 는 아래에 한꺼번에 끌어다 놓으면 "
                           "DOI·제목으로 어느 논문인지 맞춰 붙입니다. 목록에 없는 논문이면 찾아서 새로 등록하고 읽을 목록에 넣습니다.")
                # 브라우저 에이전트(Aside 등)에 그대로 붙여 넣을 작업 목록. 받은 PDF 는 다운로드 폴더에서 가져온다
                todo = [r for r in miss if (r["doi"] or r["url"])]
                brief = ("아래 논문의 PDF 를 차례로 열어 다운로드 폴더에 받아 주세요.\n"
                         "- 링크는 학교 도서관을 거쳐 열립니다. 도서관 로그인이 필요하면 멈추고 알려 주세요.\n"
                         "- 사람 확인(CAPTCHA)·약관 동의 화면이 나오면 누르지 말고 멈추고 알려 주세요.\n"
                         "- PDF 가 없거나 구독이 안 되는 논문은 건너뛰고, 끝나면 받은 것과 못 받은 것을 목록으로 알려 주세요.\n\n"
                         + "\n".join(f"{i}. {r['title']} ({r['year'] or ''})\n   {library_link(r['doi'], r['url'])}"
                                      for i, r in enumerate(todo, 1)))
                st.download_button(f"브라우저 에이전트용 목록 받기 ({len(todo)}편)", brief, file_name=f"{slug}_원문받기.txt",
                                   width="stretch", help="Aside 같은 브라우저 에이전트에 이 파일 내용을 그대로 붙여 넣으면 됩니다")
            # launchd 로 상시 띄운 화면은 ~/Downloads 를 읽으면 macOS 접근 허락 창을 기다리며 멈춘다. 그때는 받은 PDF 폴더를 따로 준다
            dl = pathlib.Path(os.environ.get("PAPER_AGENT_INBOX") or pathlib.Path.home() / "Downloads").expanduser()
            recent = [f for f in dl.glob("*.pdf") if time.time() - f.stat().st_mtime < 3 * 86400] if dl.exists() else []
            if st.button(f"다운로드 폴더에서 가져오기 (최근 3일 PDF {len(recent)}개)", width="stretch", disabled=not recent,
                         help="최근 3일 사이 다운로드 폴더에 받은 PDF 를 DOI·제목으로 이 프로젝트의 논문에 맞춰 붙입니다. "
                              "맞는 논문이 없는 PDF 는 건드리지 않습니다"):
                st.session_state["ft_log"] = run("scripts/fulltext.py", "attach", *P, "--file", *map(str, recent))
                st.rerun()
            ups = st.file_uploader("PDF 여러 개", type="pdf", accept_multiple_files=True, key="bulk_pdf",
                                   label_visibility="collapsed")
            if ups and st.button(f"{len(ups)}개 등록", width="stretch"):
                tmp = db.HOME / "projects" / slug / "export" / "_upload"
                tmp.mkdir(exist_ok=True)
                files = []
                for f in ups:
                    (tmp / f.name).write_bytes(f.getvalue())
                    files.append(str(tmp / f.name))
                st.session_state["ft_log"] = run("scripts/fulltext.py", "attach", *P, "--add-new", "--file", *files)
                shutil.rmtree(tmp, ignore_errors=True)
                st.rerun()
        analysis_box(slug)
        if not rows:
            st.caption("PDF 를 위에 올리면 논문을 찾아 읽을 목록에 넣습니다.")
            return None
        q = st.text_input("찾기", key="rd_q", placeholder="제목·저자", label_visibility="collapsed").lower()
        shown = [r for r in rows if not q or q in (r["title"] + " " + (r["authors"] or "")).lower()]
        if not shown:
            st.caption("맞는 논문이 없습니다.")
            return None
        if st.session_state.get("rd") not in {r["id"] for r in shown}:
            st.session_state["rd"] = shown[0]["id"]
        def label(r):
            parts = [w for w in (r["authors"] or "").split(";")[0].replace(".", " ").split() if len(w) > 1]
            first = parts[-1:] or [""]  # 끝의 이니셜(R, J.)은 건너뛴다
            t = r["title"] if len(r["title"]) <= 48 else r["title"][:46] + "…"
            return f"{'[기준] ' if r['anchor'] else '★ ' if r['favorite'] else ''}{first[0]} {r['year'] or ''} — {t}"
        def pick(i):
            st.session_state["rd"] = i
        for g in ["analyzed", "fulltext", None]:
            items = [r for r in shown if (r["status"] if r["status"] in groups else None) == g]
            if not items:
                continue
            # 분석됨만 펼쳐 두고, 지금 보는 논문이 속한 묶음과 검색 중일 때는 펼친다
            cur = any(r["id"] == st.session_state["rd"] for r in items)
            with st.expander(f"{groups.get(g, '원문 없음')} {len(items)}", expanded=g == "analyzed" or cur or bool(q)):
                for r in items:
                    st.button(label(r), key=f"rd_{r['id']}", on_click=pick, args=(r["id"],),
                              type="secondary" if r["id"] == st.session_state["rd"] else "tertiary")
        if any(r["favorite"] for r in shown):
            st.caption("★ 핵심 논문")
        return st.session_state["rd"]


def words_in(page, rect):
    """글자 중심이 영역 안에 있는 단어만 (윗줄·아랫줄 조각 제외). [(Rect, 단어)] 읽는 순서."""
    import fitz
    out = []
    for w in sorted(page.get_text("words"), key=lambda w: (w[5], w[6], w[7])):  # 문단·줄·단어 순서
        r = fitz.Rect(w[:4])
        if rect.contains(fitz.Point((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2)):
            out.append((r, w[4]))
    return out


@st.cache_data(show_spinner=False, max_entries=64)
def render_page(path, mtime, pno, zoom, quotes, find, memos=()):
    """PDF 한 쪽을 PNG 로. 에이전트 인용은 옅은 밑줄, 검색어는 하늘색, 내 메모는 의미별 색 형광."""
    import fitz
    with fitz.open(path) as doc:
        page = doc[pno - 1]
        for q in quotes:
            rects = page.search_for(q) or page.search_for(q[:60]) or page.search_for(q[-50:])
            if rects:
                a = page.add_underline_annot(rects)
                a.set_colors(stroke=(0.85, 0.65, 0.1))
                a.update()
        for x0, y0, x1, y1, rgb in memos:
            rect = fitz.Rect(x0, y0, x1, y1)
            words = [r for r, _ in words_in(page, rect)]
            if words:
                a = page.add_highlight_annot(words)
                a.set_colors(stroke=rgb)
            else:  # 그림 영역
                a = page.add_rect_annot(rect)
                a.set_colors(stroke=rgb, fill=rgb)
                a.set_opacity(0.3)
            a.update()
        if find:
            for r in page.search_for(find):
                a = page.add_highlight_annot(r)
                a.set_colors(stroke=(0.55, 0.8, 1.0))
                a.update()
        return page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), annots=True).tobytes("png")


def goto(key, n):
    st.session_state[key] = n


@st.cache_data(show_spinner=False, max_entries=256)
def fig_png(slug_, fid, sig):
    """원문 그림·표 잘라낸 PNG. sig(좌표·회전)가 바뀌면 다시 그린다."""
    return figures.crop_png(project_con(slug_), slug_, fid)


def show_fig(f, PG, key, width="stretch"):
    st.image(fig_png(slug, f["id"], (f["x0"], f["y0"], f["x1"], f["y1"], f["rot"])), width=width)
    c1, c2 = st.columns([5, 1], vertical_alignment="center")
    c1.caption(f"**{f['label']}** · {f['note'] or f['caption'][:120]}")
    c2.button(f"p.{f['page']}", key=key, on_click=goto, args=(PG, f["page"]), help="왼쪽 PDF 를 이 쪽으로")


def glance(pid, PG, notes, npg):
    """한눈에 보기: 연구 모형 · 논증 흐름 · 원문 그림·표 · 절 목차."""
    flows = {r["step"]: r for r in con.execute("SELECT * FROM flow WHERE paper_id=?", (pid,))}
    figs = con.execute("SELECT * FROM figures WHERE paper_id=? ORDER BY page, id", (pid,)).fetchall()
    dot = diagram.to_dot(con, pid)
    outl = diagram.outline(con, pid)
    one = next((n["content"] for n in notes if n["section"] == "한 줄 요약"), None)
    if not (flows or figs or dot or outl or one):
        return
    by_label = {f["label"]: f for f in figs}
    with st.expander("한눈에 보기", expanded=True):
        if one:
            st.markdown(f"<div style='font-size:15px;font-weight:600;line-height:1.5'>{html.escape(one)}</div>",
                        unsafe_allow_html=True)
        t_model, t_flow, t_figs, t_toc = st.tabs(["연구 모형", "논증 흐름", f"원문 그림·표 {len(figs)}", "절 목차"])
        with t_model:
            model_figs = [f for f in figs if f["role"] == "연구 모형"]
            if model_figs and dot:
                c1, c2 = st.columns([3, 2], gap="large")
                with c1:
                    st.caption("원문 그림")
                    for f in model_figs:
                        show_fig(f, PG, f"m{f['id']}")
                with c2:
                    st.caption("가설 판정 반영 · 초록 지지 · 주황 부분지지 · 회색 기각 · 점선 조절·무효과")
                    st.graphviz_chart(dot, width="stretch")
            elif model_figs:
                for f in model_figs:
                    show_fig(f, PG, f"m{f['id']}")
            elif dot:
                st.graphviz_chart(dot, width="stretch")
            else:
                st.info("원문에 연구 모형 그림이 없습니다 (리뷰·질적 연구일 수 있음). 논증 흐름과 과정 그림을 참고하세요.")
                for f in [f for f in figs if f["role"] == "과정"][:1]:
                    show_fig(f, PG, f"mp{f['id']}")
        with t_flow:
            if not flows:
                st.caption("아직 논증 흐름이 없습니다. researcher 에이전트가 채웁니다.")
            for i, step in enumerate(db.FLOW):
                r = flows.get(step)
                if not r:
                    continue
                phase, color = diagram.PHASE[step]
                a, b, c = st.columns([1.5, 8, 1.2], vertical_alignment="center")
                a.markdown(f"<div style='border-left:4px solid {color};padding:2px 0 2px 8px;font-size:12px;line-height:1.2'>"
                           f"<span style='color:{color};font-weight:700'>{phase}</span><br>{step}</div>",
                           unsafe_allow_html=True)
                with b:
                    st.markdown(f"<div style='font-size:14px;line-height:1.5'>{html.escape(r['claim'])}</div>",
                                unsafe_allow_html=True)
                    if r["fig"] and r["fig"] in by_label:
                        with st.popover(f"{r['fig']} 보기"):
                            show_fig(by_label[r["fig"]], PG, f"pf{r['id']}")
                if r["page"]:
                    c.button(f"p.{r['page']}", key=f"fl{r['id']}", on_click=goto, args=(PG, r["page"]))
        with t_figs:
            roles = st.pills("역할", ["연구 모형", "주요 결과", "과정", "기타"], selection_mode="multi",
                             default=["연구 모형", "주요 결과", "과정"], key=f"roles{pid}")
            shown = [f for f in figs if f["role"] in (roles or [])]
            cols = st.columns(2, gap="large")
            for i, f in enumerate(shown):
                with cols[i % 2]:
                    st.markdown(f"<span style='font-size:11px;color:#5b6474'>{f['role']}</span>", unsafe_allow_html=True)
                    show_fig(f, PG, f"g{f['id']}")
            if not shown:
                st.caption("해당 역할의 그림·표가 없습니다.")
        with t_toc:
            for i, o in enumerate(outl):
                a, b = st.columns([1.2, 9], vertical_alignment="center")
                a.button(f"p.{o['page_start']}", key=f"ol{pid}_{i}", on_click=goto, args=(PG, o["page_start"]), width="stretch")
                b.markdown(f"<div style='font-size:13px'><b>{html.escape(o['heading'])}</b>"
                           f"<span style='color:#5b6474'> · {html.escape(o['summary'] or '')}</span></div>",
                           unsafe_allow_html=True)


def memo_form(pid, pdf, PG):
    """드래그로 고른 영역에 메모 달기."""
    pend = st.session_state.get(f"pend_{pid}")
    if not pend:
        return
    import fitz
    with fitz.open(pdf) as doc:
        page = doc[pend["page"] - 1]
        W, H = page.rect.width, page.rect.height
        rect = fitz.Rect(pend["x0"] * W, pend["y0"] * H, pend["x1"] * W, pend["y1"] * H)
        excerpt = " ".join(w for _, w in words_in(page, rect))
    with st.container(border=True):
        st.markdown(f"**p.{pend['page']} 선택한 부분**")
        st.caption(f"“{excerpt[:400]}”" if excerpt else "글자가 없는 영역 (그림·표)")
        color = st.radio("표시", list(db.MEMO_COLORS), horizontal=True, key=f"mc_{pid}")
        memo = st.text_area("내 생각", key=f"mt_{pid}", placeholder="이 부분에 대한 생각, 내 연구와의 연결, 반론 …")
        a, b = st.columns(2)
        if a.button("메모 저장", type="primary", width="stretch"):
            con.execute("INSERT INTO memos(paper_id,page,x0,y0,x1,y1,color,excerpt,memo,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (pid, pend["page"], rect.x0, rect.y0, rect.x1, rect.y1, color, excerpt, memo, db.now()))
            con.commit()
            del st.session_state[f"pend_{pid}"]
            st.session_state.pop(f"mt_{pid}", None)
            st.rerun()
        if b.button("취소", width="stretch"):
            del st.session_state[f"pend_{pid}"]
            st.rerun()


def memo_list(memos, PG=None, show_paper=False, k="r"):
    for m in memos:
        hexc = db.MEMO_COLORS.get(m["color"], db.MEMO_COLORS["중요"])[1]
        head = f"<b style='color:{hexc}'>■ {html.escape(m['color'])}</b> · p.{m['page']}"
        if show_paper:
            head += f" · <span style='color:#5b6474'>#{m['paper_id']} {html.escape(m['title'][:70])}</span>"
        st.markdown(f"<div style='font-size:13px;line-height:1.45;border-left:3px solid {hexc};padding-left:8px'>{head}<br>"
                    f"<span style='color:#5b6474'>“{html.escape((m['excerpt'] or '(그림 영역)')[:220])}”</span><br>"
                    f"{html.escape(m['memo'] or '')}</div>", unsafe_allow_html=True)
        a, b, _ = st.columns([1, 1, 3])
        if PG:
            a.button("이 쪽 보기", key=f"{k}mg{m['id']}", on_click=goto, args=(PG, m["page"]), width="stretch")
        if b.button("삭제", key=f"{k}md{m['id']}", width="stretch"):
            con.execute("DELETE FROM memos WHERE id=?", (m["id"],))
            con.commit()
            st.rerun()


def set_edge_human(rowid):
    con.execute("UPDATE edges SET verified='human' WHERE rowid=?", (rowid,))
    con.commit()


def set_note_checked(nid):
    con.execute("UPDATE notes SET checked=? WHERE id=?", (int(st.session_state[f"ck{nid}"]), nid))
    con.commit()


def role_box(pid, p):
    """내 논문에서 이 논문이 맡는 역할. 묶음(리뷰·고전…)과 달리 쓰임을 정한다. 기준 논문 지정도 여기서."""
    if p["anchor"]:
        st.button("기준 논문 해제", key=f"anc{pid}", type="tertiary", on_click=db.set_anchor, args=(con, 0),
                  help="이 연구가 출발점으로 삼는 논문입니다. 연구 설계 추천이 이 논문을 기준으로 씁니다")
    else:
        st.button("이 논문을 기준 논문으로", key=f"anc{pid}", type="tertiary", on_click=db.set_anchor, args=(con, pid),
                  help="프로젝트에 하나. 이 연구가 출발점으로 삼는 논문(설계·측정을 빌려 오고 차이를 밝힐 논문)")
    def save():
        r, note = st.session_state.get(f"kr{pid}"), st.session_state.get(f"krn{pid}", "").strip()
        con.execute("UPDATE papers SET key_role=?, key_role_note=? WHERE id=?", (r, (note or None) if r else None, pid))
        con.commit()
    if f"krn{pid}" not in st.session_state:
        st.session_state[f"krn{pid}"] = p["key_role_note"] or ""
    r = st.pills("내 논문에서의 역할", list(db.KEY_ROLES), default=p["key_role"], key=f"kr{pid}", on_change=save,
                 help="\n".join(f"- **{k}**: {v}" for k, v in db.KEY_ROLES.items()))
    if r:  # 역할을 골랐을 때만 한 줄 메모
        st.text_input("쓰임·차이 한 줄", key=f"krn{pid}", on_change=save, label_visibility="collapsed",
                      placeholder="이 논문과 내 연구는 무엇이 다른가" if r == "차별화 대상" else f"{r}: 내 논문 어디에 어떻게 쓰나")


def review_box(pid, p):
    """사람 검토: 진위 체크 + 검토 결과 + 인용 관계 확인."""
    label = p["review"] or "미검토"
    tc = p["title_check"]
    def save(choice, note=None):
        con.execute("UPDATE papers SET review=?, review_note=?, reviewed_at=? WHERE id=?",
                    (None if choice == "미검토" else choice, note, db.now(), pid))
        con.commit()
    if label == "미검토" and tc:  # 원문이 있는데 아직 안 본 논문: 한 번에 누를 수 있게 크게
        st.markdown("<style>[class*='st-key-rvok'] button,[class*='st-key-rvbad'] button{min-height:3.2rem;font-size:1.05rem}</style>",
                    unsafe_allow_html=True)
        a, b, c = st.columns([3, 2, 1], vertical_alignment="center")
        a.markdown(f"**원문을 보고 확인해 주세요** · 제목 대조 {tc}"
                   + (" ⚠ 출판 전 원고" if tc == "일치·원고본" else " ⚠ 다른 문서일 수 있음" if tc == "불일치" else ""))
        b.button("✓ 원문 확인함", key=f"rvok{pid}", type="primary", width="stretch",
                 on_click=save, args=("원문 확인함", "화면에서 확인"))
        c.button("문제 있음", key=f"rvbad{pid}", width="stretch", on_click=save, args=("문제 있음",))
    elif label != "미검토":
        st.markdown(f"<span style='color:{'#1a7f37' if label == '원문 확인함' else '#c62828'}'>"
                    f"{'✓' if label == '원문 확인함' else '⚠'} {label}</span>"
                    f"<span style='color:#5b6474'> · {(p['reviewed_at'] or '')[:10]} · {html.escape(p['review_note'] or '')}</span>",
                    unsafe_allow_html=True)
    with st.expander(f"검토 자세히 · {label}", expanded=False):
        left, right = st.columns([1, 1], gap="large")
        with left:
            st.markdown("**진위 확인**")
            st.markdown(("✓" if tc == "일치" else "⚠" if tc in ("불일치", "일치·원고본") else "·")
                        + f" PDF 첫 쪽 제목 대조: {tc or '원문 없음'} (자동)")
            if tc == "일치·원고본":
                st.caption("워킹페이퍼·프리프린트 등 출판 전 원고입니다. 쪽 번호와 문장이 출판본과 다를 수 있어, 인용 전에 출판본을 확인하세요.")
            if p["doi"]:
                st.markdown(f"· [DOI 열어 출판사 페이지와 서지 대조](https://doi.org/{p['doi']})")
            else:
                st.markdown("⚠ DOI 없음 — 출판 여부를 직접 확인")
            st.markdown(f"· 저널: {p['venue'] or '기록 없음'} — 등재(SSCI/SCI/KCI) 여부 확인")
            choice = st.radio("검토 결과", db.REVIEW, index=db.REVIEW.index(label), horizontal=True, key=f"rv{pid}")
            note = st.text_input("검토 메모", p["review_note"] or "", key=f"rvn{pid}",
                                 placeholder="예: 원문 확인. 2019 단행본 재수록본이 아닌 2006 ETP 원 논문")
            if st.button("검토 저장", key=f"rvs{pid}"):
                save(choice, note or None)
                st.rerun()
        with right:
            seeds = {r[0] for r in con.execute("SELECT id FROM papers WHERE favorite=1")}
            rel = con.execute(
                "SELECT e.rowid AS rid, e.from_id, e.to_id, e.verified, e.evidence, e.sources, a.title AS ft, b.title AS tt "
                "FROM edges e JOIN papers a ON a.id=e.from_id JOIN papers b ON b.id=e.to_id "
                "WHERE e.kind='cites' AND ? IN (e.from_id, e.to_id)", (pid,)).fetchall()
            core = [r for r in rel if (r["from_id"] in seeds) != (r["to_id"] in seeds) or pid in seeds]
            st.markdown(f"**인용 관계** · 핵심 논문과 {sum(1 for r in rel if (r['to_id'] if r['from_id'] == pid else r['from_id']) in seeds)}건")
            own = [r for r in rel if r["from_id"] == pid]
            if own:
                cnt = {k: sum(1 for r in own if r["verified"] == k) for k in db.VERIFY}
                st.caption("이 논문의 참고문헌 대조: " + " · ".join(f"{db.VERIFY[k]} {v}" for k, v in cnt.items() if v))
            for r in sorted(rel, key=lambda r: (r["verified"] != "miss", -((r["to_id"] if r["from_id"] == pid else r["from_id"]) in seeds)))[:40]:
                other_seed = (r["to_id"] if r["from_id"] == pid else r["from_id"]) in seeds
                if not other_seed and r["verified"] != "miss":
                    continue
                arrow = f"→ {r['tt'][:55]}" if r["from_id"] == pid else f"← {r['ft'][:55]}"
                a, b = st.columns([5, 1], vertical_alignment="center")
                a.markdown(f"<div style='font-size:12px'>{'★ ' if other_seed else ''}{html.escape(arrow)}<br>"
                           f"<span style='color:#5b6474'>{VERIFY_ICON.get(r['verified'], '—')}"
                           + (f" · “{html.escape(r['evidence'][:90])}”" if r["evidence"] else "")
                           + (f" · {r['sources']}" if r["sources"] else "") + "</span></div>", unsafe_allow_html=True)
                if r["verified"] != "human":
                    b.button("확인", key=f"eh{r['rid']}", on_click=set_edge_human, args=(r["rid"],),
                             help="원문 참고문헌에서 이 인용을 직접 확인했으면 누릅니다 (사람 확인으로 표시)")
            st.caption("→ 이 논문이 인용 · ← 이 논문을 인용 · ★ 핵심 논문 · ⚠ 원문 참고문헌에서 못 찾은 것은 직접 확인이 필요합니다")


def reader(pid, p, ft):
    pages = json.loads(ft["pages"])
    npg = len(pages)
    notes = con.execute("SELECT * FROM notes WHERE paper_id=? ORDER BY id", (pid,)).fetchall()
    hyps = con.execute("SELECT * FROM hypotheses WHERE paper_id=? ORDER BY id", (pid,)).fetchall()
    vars_ = con.execute("SELECT * FROM variables WHERE paper_id=? ORDER BY id", (pid,)).fetchall()
    memos = con.execute("SELECT * FROM memos WHERE paper_id=? ORDER BY page, id", (pid,)).fetchall()
    PG = f"pg_{pid}"
    st.session_state.setdefault(PG, 1)
    glance(pid, PG, notes, npg)

    left, right = st.columns([11, 9], gap="medium")

    # 왼쪽: PDF
    with left:
        c1, c2, c3, c4 = st.columns([1, 2, 1, 3])
        c1.button("◀", on_click=goto, args=(PG, max(1, st.session_state[PG] - 1)), key="prev", width="stretch")
        c2.number_input("쪽", 1, npg, key=PG, label_visibility="collapsed")
        c3.button("▶", on_click=goto, args=(PG, min(npg, st.session_state[PG] + 1)), key="next", width="stretch")
        find = c4.text_input("원문 검색", key=f"find{pid}", placeholder="원문 검색", label_visibility="collapsed")
        if find:
            hits = [i for i, t in enumerate(pages, 1) if find.lower() in t.lower()]
            if hits:
                hc = st.columns(min(len(hits), 12) + 1)
                hc[0].caption(f"{len(hits)}쪽")
                for i, h in enumerate(hits[:12], 1):
                    hc[i].button(str(h), key=f"hit{h}", on_click=goto, args=(PG, h))
            else:
                st.caption("결과 없음")
        pg = st.session_state[PG]
        quotes = tuple(n["quote"] for n in notes if n["quote"] and n["page"] == pg)
        my = tuple((m["x0"], m["y0"], m["x1"], m["y1"], db.MEMO_COLORS.get(m["color"], db.MEMO_COLORS["중요"])[0])
                   for m in memos if m["page"] == pg)
        pdf = db.HOME / "projects" / slug / p["pdf_path"]
        if pdf.exists():
            memo_form(pid, pdf, PG)
            st.caption("드래그해서 영역을 고르면 형광펜 메모를 남길 수 있습니다 · 밑줄 = 에이전트 분석 인용")
            png = render_page(str(pdf), pdf.stat().st_mtime, pg, 2.0, quotes, find, my)
            with st.container(height=900, border=True):
                sel = highlighter(img="data:image/png;base64," + base64.b64encode(png).decode(), key=f"hl_{pid}_{pg}", default=None)
            if sel and sel.get("nonce") != st.session_state.get(f"nonce_{pid}"):
                st.session_state[f"nonce_{pid}"] = sel["nonce"]
                st.session_state[f"pend_{pid}"] = {"page": pg, **{k: sel[k] for k in ("x0", "y0", "x1", "y1")}}
                st.rerun()
        else:
            with st.container(height=900, border=True):
                st.text(pages[pg - 1])
        with st.expander(f"p.{pg} 텍스트 (복사용)"):
            st.code(pages[pg - 1], language=None, wrap_lines=True)

    # 오른쪽: 분석
    with right:
        by = {}
        for n in notes:
            by.setdefault(n["section"], []).append(n)
        done = sum(1 for s_ in db.SECTIONS if s_ in by)
        st.progress(done / len(db.SECTIONS), text=f"분석 {done}/{len(db.SECTIONS)} 항목 · 가설 {len(hyps)} · 변수 {len(vars_)}")
        with st.container(height=900, border=True):
            with st.expander(f"내 메모 {len(memos)}", expanded=bool(memos)):
                if memos:
                    memo_list(memos, PG)
                else:
                    st.caption("왼쪽 PDF 에서 드래그하면 여기에 쌓입니다.")
            if "한 줄 요약" in by:
                st.info(by["한 줄 요약"][0]["content"])
            if hyps:
                st.markdown("**가설**")
                st.dataframe([{"": h["code"], "가설": h["statement"], "결과": h["result"], "통계": h["stats"], "p": h["page"]}
                              for h in hyps], hide_index=True, width="stretch")
            if vars_:
                st.markdown("**변수·측정**")
                st.dataframe([{"역할": v["role"], "변수": v["name"], "척도 출처": v["source"], "문항": v["items"],
                               "α": v["alpha"], "p": v["page"]} for v in vars_], hide_index=True, width="stretch")
            for sec in db.SECTIONS:
                if sec == "한 줄 요약" and sec in by:
                    continue
                items = by.get(sec, [])
                with st.expander(f"{sec}" + ("" if items else "  · 미작성"), expanded=bool(items) and not sec.startswith("인용")):
                    for n in items:
                        st.markdown(n["content"])
                        if n["quote"]:
                            b1, b2 = st.columns([10, 2])
                            mark = {1: "✓ 원문 대조", 0: "⚠ 원문에서 못 찾음"}.get(n["quote_ok"], "")
                            b1.caption(f"“{n['quote']}” {mark}")
                            b1.checkbox("검토 확인", value=bool(n["checked"]), key=f"ck{n['id']}",
                                        on_change=set_note_checked, args=(n["id"],))
                            b2.button(f"p.{n['page']}", key=f"go{n['id']}", on_click=goto, args=(PG, n["page"]),
                                      help="왼쪽 PDF 를 이 쪽으로")
                        if st.button("✕", key=f"del{n['id']}", help="노트 삭제"):
                            con.execute("DELETE FROM notes WHERE id=?", (n["id"],))
                            con.commit()
                            st.rerun()
        with st.expander("노트 추가"):
            sec = st.selectbox("항목", db.SECTIONS, key="nsec")
            content = st.text_area("내용 (요약·해석)", key="ncontent")
            quote = st.text_area("원문 인용 (복사용 텍스트에서 그대로)", key="nquote")
            qpage = st.number_input("인용 쪽", 1, npg, st.session_state[PG], key="nqp")
            if st.button("노트 저장", type="primary") and content:
                con.execute("INSERT INTO notes(paper_id,section,content,quote,page,created_at) VALUES(?,?,?,?,?,?)",
                            (pid, sec, content, quote or None, qpage if quote else None, db.now()))
                con.execute("UPDATE papers SET status='analyzed' WHERE id=?", (pid,))
                con.commit()
                st.rerun()



if sec == "읽기":
    pid = paper_list()
    if pid is None:
        st.info("'찾기'에서 읽을 논문을 읽을 목록에 넣거나, 가지고 있는 논문 PDF 를 왼쪽 '원문 모으기'에 올리면 여기 목록에 나옵니다.")
    else:
        p = con.execute("SELECT * FROM papers WHERE id=?", (pid,)).fetchone()
        link = library_link(p["doi"], p["url"])
        st.markdown(f"#### {p['title']}\n{p['authors'] or ''} · {p['year']} · *{p['venue'] or ''}* · 인용 {p['cited_by']}"
                    + (f" · [원문 페이지]({link})" if link else ""))
        role_box(pid, p)
        review_box(pid, p)
        ft = con.execute("SELECT pages FROM fulltext WHERE paper_id=?", (pid,)).fetchone()
        if not ft:
            if p["oa_url"]:
                st.info(f"무료 공개 원문이 있습니다. 자동 다운로드는 사이트가 막아서, [여기]({p['oa_url']})를 평소 브라우저에서 열어 받은 뒤 올리세요.")
            st.warning("원문 없음. 위 '원문 페이지'를 **평소 쓰는 브라우저**(학교 계정으로 로그인한 Chrome 등)에서 열어 PDF 를 받은 뒤 올리세요. "
                       "자동화 브라우저에서 열면 출판사가 접속을 막을 수 있습니다."
                       + ("" if db.load_env().get("LIBRARY_PROXY") else " .env 에 LIBRARY_PROXY(학교 도서관 원격접속 주소)를 넣으면 링크가 도서관을 거쳐 열립니다."))
            f = st.file_uploader("PDF", type="pdf", key=f"pdf{pid}")
            if f and st.button("등록"):
                tmp = db.HOME / "projects" / slug / "export" / "_upload.pdf"
                tmp.write_bytes(f.getvalue())
                run("scripts/fulltext.py", "attach", *P, "--paper", str(pid), "--file", str(tmp))
                tmp.unlink(missing_ok=True)
        else:
            if p["status"] == "fulltext" and not analysis_running(slug) and st.button("이 논문 심층 분석", key=f"an{pid}"):
                start_analysis(slug, [pid])
                st.rerun()
            reader(pid, p, ft)

        rel = con.execute(
            "SELECT e.kind, p.id, p.title, p.year, p.cited_by FROM edges e JOIN papers p"
            " ON p.id = CASE WHEN e.from_id=? THEN e.to_id ELSE e.from_id END"
            " WHERE ? IN (e.from_id, e.to_id) ORDER BY p.cited_by DESC LIMIT 200", (pid, pid)).fetchall()
        if rel:
            with st.expander(f"연결된 논문 {len(rel)}편"):
                st.dataframe([dict(r) for r in rel], hide_index=True, width="stretch")

# ── 모아보기 ─────────────────────────────────────────────
if sec == "모아보기":
    st.subheader("문헌 점검")
    ck = db.checkup(con)
    if not ck["n"]:
        st.caption("읽을 목록이 생기면 연도·국내 문헌·키논문 역할의 빈칸을 여기서 점검합니다.")
    else:
        st.caption(f"읽을 목록 {ck['n']}편 · 최근 5년 {ck['recent']}편 · 국내 {ck['ko']}편 · 연도 "
                   + " · ".join(f"{k} {v}" for k, v in ck["years"].items()))
        for w in ck["warn"]:
            st.warning(w, icon="⚠️")
        st.dataframe([{"역할": k, "편수": len(rs), "논문": " / ".join(f"#{r['id']} {(r['title'] or '')[:40]}" for r in rs) or "—",
                       "뜻": db.KEY_ROLES[k]} for k, rs in ck["roles"].items()], hide_index=True, width="stretch")
        st.caption("역할은 읽기 탭 제목 아래에서 정합니다. 가장 가까운 선행연구 찾기는 Claude 에게 `/paper-agent:start 차별화` 를 입력하세요.")
    st.divider()
    st.subheader("내 메모")
    colors = st.pills("표시", list(db.MEMO_COLORS), selection_mode="multi", default=list(db.MEMO_COLORS), key="mm_colors")
    allm = [m for m in con.execute("SELECT m.*, p.title FROM memos m JOIN papers p ON p.id=m.paper_id ORDER BY m.paper_id, m.page, m.id")
            if m["color"] in (colors or [])]
    if allm:
        memo_list(allm, show_paper=True, k="all")
    else:
        st.caption("읽기 탭에서 PDF 를 드래그해 남긴 메모가 논문을 가로질러 여기에 모입니다.")

    st.divider()
    st.subheader("연구 아이디어 · 연구 설계")
    gdir = db.HOME / "projects" / slug / "gaps"
    n_an = con.execute("SELECT COUNT(*) FROM papers WHERE status='analyzed'").fetchone()[0]
    st.caption(f"분석한 논문 {n_an}편과 내 메모·역할을 근거로, 분석 에이전트가 백그라운드에서 씁니다(10~30분). "
               "갭·가설은 15편, 연구 설계는 8편 이상부터 씁니다.")
    if analysis_running(slug):
        job = job_files(slug)[1].read_text().strip()
        st.info(f"{JOB_LABEL.get(job, '논문 심층 분석')} 진행 중 · 시작 후 {job_minutes(slug)}분. "
                "추천은 분석 노트 전체를 읽고 한 번에 쓰므로 끝날 때 한꺼번에 여기에 나옵니다(보통 10~30분).")
        st.button("진행 새로고침", key="job_refresh")
    else:
        a, b = st.columns(2)
        if a.button("연구 설계 추천 받기 (이론·방법론)", type="primary", disabled=n_an < 8, width="stretch",
                    help="어떤 이론과 방법론(설계·자료·측정·분석)으로, 어떤 순서로 진행할지 2~3안과 추천 조합을 근거 논문과 함께 씁니다"):
            start_analysis(slug, [], "설계")
            st.rerun()
        if b.button("갭·가설 찾기", disabled=n_an < 15, width="stretch",
                    help="분석 노트와 저자들의 향후 연구 제안, 내 메모로 연구 갭과 가설 후보를 찾습니다"):
            start_analysis(slug, [], "갭")
            st.rerun()
    titles = {"design": "연구 설계 추천", "candidates": "갭·가설 후보", "matrix": "증거 매트릭스", "frontier": "탑저널 후속제언 지도", "frontier_future": "탑저널 후속제언 목록(논문별)"}
    files = sorted(gdir.glob("*.md"), key=lambda f: (list(titles).index(f.stem) if f.stem in titles else 9, f.stem))
    for f in files:
        with st.expander(titles.get(f.stem, f.stem), expanded=f.stem == "design"):
            st.markdown(f.read_text())

    st.divider()
    st.subheader("보고서")
    st.caption("논문별 한눈에 보기·분석·내 메모를 HTML 한 파일로 만듭니다. Claude 에게 '보고서 게시해줘'라고 하면 아티팩트로 올립니다.")
    if st.button("HTML 보고서 만들기"):
        run("scripts/export_html.py", *P)

# ── 연구 주제 설정 ───────────────────────────────────────
BRIEF_FIELDS = [
    ("분야", "예: 창업학"),
    ("주제 씨앗", "영문 검색 키워드, 쉼표로 구분 (5~10개)"),
    ("국문 키워드", "DBpia 등 국내 검색용, 쉼표로 구분"),
    ("제외 키워드", "제목에 이 단어가 있으면 수집하지 않음"),
    ("연도 범위", "예: 2016–2026"),
    ("검색 분야", "키워드 단독 검색을 이 분야로 제한. 비우면 경영·의사결정과학·경제·심리·사회과학. "
               "공학·컴퓨터과학·의학 등을 더하거나 '전체'. 두 키워드를 묶은 교차 검색은 늘 전체 분야"),
    ("연구 유형", "양적 / 질적 / 혼합 / 미정"),
    ("대상 저널", "투고 목표 저널. 비우면 수집 결과로 후보를 제안"),
    ("이론 후보", "쓰고 싶은 이론"),
    ("지도교수 지침", "받은 방향이 있으면"),
    ("목표 노트 수", "분석할 논문 수 목표"),
]
BRIEF_WATCH = ["연구 주제", "연구 유형", "주제 씨앗", "이론 후보"]  # 바뀌면 읽을 목록을 다시 나눠야 하는 칸
BRIEF_SYS = """당신은 사회과학(SSCI/SCI) 논문을 준비하는 연구자의 연구 주제 정리를 돕는 지도 선배입니다.
사용자는 생각이 덜 정리된 채로 대충 말합니다. 대화하면서 연구 주제 칸을 채워 갑니다.
- 한국어 존댓말. 답은 짧게. 한 번에 질문은 1~2개만, 고르기 쉽게 예시를 붙입니다.
- 쉬운 말로 씁니다. 전문용어를 꼭 써야 하면 괄호 안에 쉬운 말로 풀어 줍니다.
- 사용자의 말을 다른 뜻으로 바꿔 읽지 않습니다. 뜻이 둘 이상으로 읽히는 말(예: '미션'이 사회적 미션인지 회사 미션인지)은
  칸을 채우기 전에 먼저 어느 뜻인지 묻습니다. 받칠 문헌이 많다는 이유로 주제를 옆으로 옮기지 않습니다.
- 사용자의 말에서 알 수 있는 칸은 바로 채우고, 추측으로 채운 것은 reply 에서 '이렇게 넣어봤다'고 알립니다.
- 주제 씨앗은 학술 DB 검색에 쓸 영문 키워드 5~10개(쉼표 구분), 국문 키워드는 국내 DB 검색용.
  첫 키워드는 연구의 중심 개념이나 방법으로 둡니다. 첫 키워드와 다음 키워드들을 묶은 교차 검색이 자동으로 돕니다.
- 검색 분야: 기본은 '경영, 의사결정과학, 경제, 심리, 사회과학'. 방법이나 데이터가 공학·컴퓨터과학·의학 쪽에서 왔고
  그쪽 논문도 봐야 하면 더합니다(예: '경영, 의사결정과학, 경제, 공학, 컴퓨터과학'). 이유를 reply 에 한 줄로 알립니다.
- fields 에는 이번에 새로 채우거나 고칠 칸만 넣습니다. 바꿀 게 없으면 빈 객체.
- 칸이 거의 다 찼으면 '찾기' 탭에서 핵심 논문을 정하러 가자고 안내합니다."""


def brief_chat(history, cur):
    """대화 기록과 지금 칸 값을 Claude(사용자 구독의 claude CLI)에 넘겨 답과 칸 제안을 받는다."""
    keys = ["연구 주제"] + [k for k, _ in BRIEF_FIELDS]
    schema = {"type": "object", "required": ["reply", "fields"], "properties": {
        "reply": {"type": "string"},
        "fields": {"type": "object", "additionalProperties": False, "properties": {k: {"type": "string"} for k in keys}}}}
    talk = "\n".join(f"{'사용자' if m['role'] == 'user' else '나'}: {m['content']}" for m in history)
    prompt = f"지금 칸 값:\n{json.dumps(cur, ensure_ascii=False)}\n\n대화:\n{talk}"
    try:
        r = subprocess.run(["claude", "-p", prompt, "--system-prompt", BRIEF_SYS, "--tools", "",
                            "--no-session-persistence", "--model", "claude-opus-5-5", "--output-format", "json",
                            "--json-schema", json.dumps(schema, ensure_ascii=False)],
                           capture_output=True, text=True, timeout=180, stdin=subprocess.DEVNULL)
        res = json.loads(r.stdout)
        out = res.get("structured_output")
        if res.get("is_error") or not out:  # 로그인 만료·사용량 초과 등은 이유가 result 에 온다
            why = str(res.get("result") or r.stderr or "").strip()
            if "authenticate" in why or "OAuth" in why or "log in" in why.lower() or "login" in why.lower():
                return ("Claude Code 로그인이 풀려 답을 받지 못했습니다. 터미널에서 `claude auth login` 으로 "
                        "다시 로그인한 뒤 같은 말을 다시 보내 주세요."), {}
            return f"답을 받지 못했습니다. Claude 가 알려 준 이유: {why[:300] or '알 수 없음'}", {}
        return out["reply"], {k: v for k, v in out["fields"].items() if k in keys}
    except FileNotFoundError:
        return "claude 명령을 찾지 못했습니다. Claude Code 가 설치된 컴퓨터에서 화면을 여세요.", {}
    except subprocess.TimeoutExpired:
        return "3분 안에 답이 오지 않았습니다. 잠시 뒤 다시 보내 주세요.", {}
    except Exception as e:  # 예상하지 못한 출력
        return f"답을 받지 못했습니다. 잠시 뒤 다시 보내 주세요. ({type(e).__name__})", {}


if sec == "연구 주제 설정":
    bf = db.HOME / "projects" / slug / "brief.md"
    chat_f = db.HOME / "projects" / slug / "brief_chat.json"
    title = bf.read_text().splitlines()[0].lstrip("# ").strip()
    cur = db.read_brief(slug)
    hints = dict(BRIEF_FIELDS)
    fk = lambda k: f"bf_{slug}_{k}"  # noqa: E731  칸 위젯 key

    def save_brief(how):
        v = lambda k: " ".join(st.session_state[fk(k)].split())  # noqa: E731
        old = db.read_brief(slug)
        old["연구 주제"] = bf.read_text().splitlines()[0].lstrip("# ").strip()
        bf.write_text(f"# {v('연구 주제')}\n" + "".join(f"- {k}: {v(k)}\n" for k, _ in BRIEF_FIELDS))
        # 연구 방향이 바뀌면 결정 기록에 남기고, 이미 고른 문헌을 다시 나누라고 알린다
        blank = lambda x: not x or x.startswith(("(", "{")) or x == dict(BRIEF_FIELDS).get("연구 유형")  # noqa: E731
        changed = [(k, old.get(k, "")) for k in BRIEF_WATCH if not blank(old.get(k, "")) and old.get(k, "") != v(k)]
        if changed:
            cell = lambda x: x.replace("|", "/")  # noqa: E731
            with (db.HOME / "projects" / slug / "decisions.md").open("a") as f:
                for k, was in changed:
                    f.write(f"| {db.now()[:10]} | 연구 방향 변경 — {k}: {cell(v(k))} | 화면 연구 주제 설정({how}) | {cell(was)} |\n")
            if con.execute("SELECT 1 FROM papers WHERE tier IS NOT NULL OR key_role IS NOT NULL LIMIT 1").fetchone():
                st.session_state[f"redir_{slug}"] = [k for k, _ in changed]
    if fk("연구 주제") not in st.session_state:  # 처음 열 때 brief.md 값으로. 템플릿 자리표시는 빈칸
        st.session_state[fk("연구 주제")] = "" if title.startswith("{") else title
        for k, hint in BRIEF_FIELDS:
            v = cur.get(k, "")
            st.session_state[fk(k)] = "" if v.startswith("(") or v == hint else v
    history = json.loads(chat_f.read_text()) if chat_f.exists() else []

    talk, form = st.columns([1, 1], gap="large")
    with talk:
        st.markdown("**대화로 정하기**")
        box = st.container(height=560)
        with box:
            with st.chat_message("assistant"):
                st.markdown("어떤 게 궁금하신지 편하게 말씀해 주세요. 정리가 안 됐어도 괜찮습니다. "
                            "예: *'애 키우면서 창업한 엄마들이 왜 그만두는지 궁금해요'*\n\n"
                            "이야기하면서 오른쪽 칸을 같이 채워 가겠습니다.")
            for m in history:
                with st.chat_message(m["role"]):
                    st.markdown(m["content"])
        msg = st.chat_input("생각나는 대로 적어 주세요")
        if msg:
            history.append({"role": "user", "content": msg})
            with box:
                with st.chat_message("user"):
                    st.markdown(msg)
                with st.chat_message("assistant"), st.spinner("생각하는 중… (10~30초)"):
                    now = {"연구 주제": st.session_state[fk("연구 주제")],
                           **{k: st.session_state[fk(k)] for k, _ in BRIEF_FIELDS}}
                    reply, fields = brief_chat(history, now)
            if fields:
                reply += "\n\n✎ 채운 칸: " + ", ".join(fields)
            history.append({"role": "assistant", "content": reply})
            chat_f.write_text(json.dumps(history, ensure_ascii=False, indent=1))
            for k, v in fields.items():  # 칸 위젯이 그려지기 전이라 바로 바꿀 수 있다
                st.session_state[fk(k)] = v
            if fields:
                save_brief("대화")  # 대화로 채운 칸은 바로 저장
            st.rerun()
        if history and st.button("대화 처음부터", type="tertiary"):
            chat_f.unlink()
            st.rerun()

    with form:
        st.markdown("**연구 주제 정리**")
        st.caption("에이전트가 논문을 검색하고 분석할 때 기준으로 씁니다. 대화로 채운 칸은 바로 저장되고, 직접 고친 뒤에는 저장을 누르세요.")
        with st.form("brief", border=False):
            st.text_input("연구 주제 (한 줄)", key=fk("연구 주제"))
            for k, hint in BRIEF_FIELDS:
                (st.text_area if k in ("주제 씨앗", "국문 키워드", "지도교수 지침") else st.text_input)(
                    k, key=fk(k), help=hint, placeholder=hint)
            if st.form_submit_button("저장", type="primary"):
                save_brief("직접 수정")
                st.success("저장했습니다. 다음 검색부터 반영됩니다.")
        if st.session_state.get(f"redir_{slug}"):
            st.info(f"연구 방향이 바뀌었습니다 ({', '.join(st.session_state[f'redir_{slug}'])}). 결정 기록에 남겼습니다. "
                    "이미 고른 읽을 목록·키논문 역할이 새 방향에 맞는지 다시 나누려면 Claude 에게 "
                    "`/paper-agent:start 재분류` 를 입력하세요. 빠질 것·남을 것·새로 찾을 것을 표로 보여줍니다.")
            st.button("알겠습니다", key=f"redir_ok_{slug}", type="tertiary",
                      on_click=lambda: st.session_state.pop(f"redir_{slug}", None))
