"""원문 그림·표 찾기와 잘라내기.
  python scripts/figures.py detect --project SLUG --paper ID        # 캡션 기준 자동 탐지 → figures 테이블 (다시 돌리면 덮어씀)
  python scripts/figures.py list   --project SLUG --paper ID
  python scripts/figures.py set    --project SLUG --id FID [--role 연구 모형|주요 결과|과정|기타] [--bbox x0,y0,x1,y1] [--rot 0|90|270] [--note "왜 중요한지"]
                                   [--caption "원문 캡션"] [--page N]   # 캡션 칸에 본문이 들어갔거나 캡션이 잘렸을 때, 쪽이 틀렸을 때
  python scripts/figures.py add    --project SLUG --paper ID --page N --bbox x0,y0,x1,y1 --label "Figure 3" --caption "..." --note "..." [--role ...] [--rot 90]
                                   # detect 가 놓친 그림·표 추가. note 필수 (note 없는 항목은 다음 detect 때 지워진다)
  python scripts/figures.py png    --project SLUG --id FID --out x.png   # 잘라낸 이미지 저장 (눈으로 확인용)
  python scripts/figures.py sheet  --project SLUG --paper ID --out sheet.png  # 전체 그림·표 한 장 미리보기
좌표는 PDF 포인트 단위, 화면에 보이는 쪽 기준 (왼쪽 위 0,0). 가로 인쇄 쪽(/Rotate)도 보이는 대로 잰다.
rot = 보이는 쪽에서도 옆으로 누운 표·그림을 세워 보여줄 각도.
"""
import argparse, pathlib, re, sys
import fitz
sys.path.insert(0, str(pathlib.Path(__file__).parent))
from db import connect, project_dir

# 캡션: "Figure 1." "TABLE 2 |" "TABLE 1—" "Table 3 Regression…"(번호 뒤 대문자) "Appendix Table A1 …".
# 스캔본(JSTOR OCR): "TABLE 4-PROBABILITY"(줄표가 하이픈으로) "TABLE I"(로마 숫자. 라벨도 원문대로 "Table I") "FIGuRE 1" "TABLE A"(부록) "FIG. 1"(캡션 문구 없음).
# 본문 언급("Table 2 also …" "Table 7 (A) reports …" "Table 1 (brought to … ) shows" "Figure A.2 illustrates")·자리표시("TABLE 1 ABOUT HERE")는 제외
CAP = re.compile(r"^(?:(?:Appendix|APPENDIX)\s+)?(F(?i:IGURE|IG\.)|T(?i:ABLE))\s*([A-Z]?\d+(?:-\d+)?|(?<=[\s.])(?:[IVX]+|[A-Z])(?!\.\d))"
                 r"(?:\s*[.:|—–]|\s*-(?=\s*[A-Z])|\s+(?=[A-Z(])|\s*$)(?!\s*\([^)]{0,80}\)\s+[a-z]|(?i:\W*(?:about\s+|goes\s+)?here\b))", re.S)
# 국문 캡션: "<표 2> …" "〈부표 1〉 …" "[그림 3] …" "표 1. …". 본문 언급("<표 3>은 …")은 괄호 뒤에 조사가 바로 붙어서 빠진다
KCAP = re.compile(r"^(?:[<〈\[［]\s*)?(부표|표|그림)\s*([A-Z]?\d+(?:-\d+)?)\s*(?:[>〉\]］]|[.:])(?=\s|$)")
CONT = re.compile(r"\W*(?:cont(?:\.|inued|'d)|계속)", re.I)  # 여러 쪽에 걸친 표의 이어지는 쪽: "Table 3. (continued)" "Table 8 Cont." "<표 3> 계속"
ROLE_HINTS = [("연구 모형", r"model|framework|hypothes|conceptual|연구\s*모형|분석\s*틀|개념\s*틀|가설"),
              ("주요 결과", r"result|coefficient|regression|structural|moderat|mediat|path|estimat|interaction|test|효과|회귀|추정|결과|검정"),
              ("과정", r"protocol|process|procedure|stage|flow|design|절차|과정|흐름|단계")]
ROLES = ["연구 모형", "주요 결과", "과정", "기타"]


def check():
    """캡션 정규식(영문·국문·긴 캡션)·회전·그림 영역·머리글·이어지는 표·표 주석·스캔본/JF/ETP 표 자체 점검: python figures.py check"""
    cases = {"Table 3 Regression analysis.": "Table 3", "Table A1 Digital level.": "Table A1", "TABLE 1 | Fit": "Table 1",
             "Figure 1. Protocol": "Figure 1", "Appendix Table A1. Descriptive": "Table A1", "FIGURE 1 | Model": "Figure 1", "Fig. 2: Loop": "Figure 2",
             "Table 2 also highlights": None, "Figure 6 represents": None, "Table 7 (A) reports the first stage": None,
             "FIGURE 3 Contrasts of predictive": "Figure 3", "TABLE 1—DESCRIPTIVE STATISTICS": "Table 1",  # KDI·AER: 줄표
             "Appendix Figure A1. Cluster": "Figure A1", "APPENDIX TABLE A2. Shares": "Table A2",
             # 스캔본(JSTOR OCR): 하이픈 구분자·로마 숫자·대소문자 섞임·부록 글자 번호·캡션 문구 없는 "FIG. 1"
             "TABLE 4-PROBABILITY OF ENTERING": "Table 4", "TABLE I -SELF-EMPLOYMENT ENTRY": "Table I", "TABLE IV. Probit": "Table IV",
             "FIGuRE 1. SELF-EMPLOYMENT AND AGE": "Figure 1", "TABLE A-DEFINITION OF VARIABLES": "Table A", "FIG. 1": "Figure 1",
             "FIG. I.-The gains from specialization": "Figure I", "Table 3-1. Sample": "Table 3-1", "TABLES AND FIGURES": None,
             "Table 1 (brought to my attention by June O'Neill) shows that": None,  # Becker: 괄호 뒤 동사 = 본문
             "Figure A.2 illustrates the timing": None, "Table A.1 presents": None,
             "TABLE 1 ABOUT HERE": None, "Figure 2 About Here": None, "Insert Figure 2 here": None, "TABLE 3 HERE": None,  # 워킹페이퍼 자리표시
             "<표 2> 자영자 및 고용주의 소득 효과": "표 2", "<부표 1> 기술 통계": "부표 1", "[그림 1] 연구 모형": "그림 1",
             "〈표 3-1〉 표본 구성": "표 3-1", "표 4. 회귀분석 결과": "표 4", "<표 3>은 여성 자영업자의": None, "표 1을 보면": None}
    for t, want in cases.items():
        got = (caption(t) or (0, None))[1]
        assert got == want, (t, got)
    assert [guess_role(t) for t in ("<표 2> 자영자의 젠더에 따른 소득 효과", "[그림 1] 연구 모형", "<부표 1> 기술 통계")] == ["주요 결과", "연구 모형", "기타"]
    for t, want in {"Table 3. (continued)": True, "Table 8. Cont.": True, "Table 8 Continued": True, "TABLE 2—CONTINUED": True, "TABLE 4-CONTINUED": True,
                    "<표 3> (계속)": True, "Table 3. Self-employment entry": False, "FIGURE 3 Contrasts of predictive": False}.items():
        assert caption(t)[2] == want, (t, want)
    # 캡션이 길어도(주석이 붙은 그림 캡션, 표 전체가 한 덩어리) 캡션이다 — 예전엔 600자 넘으면 버렸다
    pg = fitz.open().new_page(width=540, height=700)
    pg.draw_rect((60, 80, 480, 400), fill=(.8, .8, .8))
    pg.insert_textbox((60, 410, 480, 600), "Figure 4. Parenthood effects by education. " + "These graphs show the normalized effects. " * 18, fontsize=9)
    assert [label for label, *_ in page_items(pg)] == ["Figure 4"]
    # 라벨뿐인 블록: 밑의 제목 블록을 붙인다(ASQ). 제목 없는 표 라벨(표 칸의 "Table 4" + "(A)")은 버리고, 그림 라벨("FIG. 1")은 둔다
    pg = fitz.open().new_page(width=540, height=700)
    pg.insert_text((60, 100), "Table 1", fontsize=9)
    pg.insert_text((60, 122), "Descriptive Statistics and Correlations", fontsize=9)
    pg.insert_text((220, 300), "Table 4", fontsize=8)
    pg.insert_text((227, 310), "(A)", fontsize=8)
    pg.draw_rect((100, 400, 400, 600), fill=(.8, .8, .8))
    pg.insert_text((240, 620), "FIG. 1", fontsize=9)
    pg.insert_text((60, 642), "gaining solution is an increasing function of the utility the husband", fontsize=9)
    assert [(label, t) for label, _, _, t, *_ in page_items(pg)] == [("Table 1", "Table 1 Descriptive Statistics and Correlations"), ("Figure 1", "FIG. 1")]
    print(f"캡션 점검 {len(cases) + 1}건 통과")
    # 회전 점검: 옆으로 그린 표. 쪽에 /Rotate 90 이 걸려 있으면 보이는 쪽에선 바로 선 표 → rot 0 이어야 한다 (예전엔 90 을 한 번 더 돌려 잘렸다)
    for page_rot, want in ((90, 0), (0, 90)):
        doc = fitz.open()
        pg = doc.new_page(width=400, height=600)
        pg.insert_text((60, 560), "Table 1. Sideways regression results", rotate=90)
        for i, x in enumerate(range(80, 200, 14)):
            pg.insert_text((x, 560), f"row {i}   0.12   (0.03)   0.45", rotate=90)
        pg.set_rotation(page_rot)
        [(label, _, r, _, rot, _)] = page_items(pg)
        assert (label, rot) == ("Table 1", want), (page_rot, label, rot)
        box = pg.get_textbox(r)
        assert "Table 1" in box and "row 8" in box, (page_rot, r, box)  # 캡션부터 마지막 행까지 덮는다
        render(doc, 1, r, rot, 1)
    print("회전 점검 2건 통과")
    # 그림 영역 점검: 옆 캡션(Wiley) · 캡션이 그림 위(원고형, 한 쪽에 둘) · 보통(캡션이 그림 아래, 캡션 옆에 테두리 세로선 = Frontiers)
    # 쪽마다 머리글 선을 깐다
    layouts = [([("Figure 2", (41, 60), "FIGURE 2 Average marginal effect", (200, 50, 444, 392))], []),
               ([("Figure A1", (77, 100), "Figure A1. Cluster statistics", (117, 104, 495, 320)),
                 ("Figure A2", (77, 407), "Figure A2. Cluster statistics", (117, 411, 495, 628))], []),
               ([("Figure 1", (77, 335), "FIGURE 1 | Research model", (117, 100, 495, 320))], [((60, 90), (60, 338))])]
    doc = fitz.open()
    for items, lines in layouts:
        pg = doc.new_page(width=540, height=700)
        for a, b in [((41, 29), (444, 29))] + lines:
            pg.draw_line(a, b)
        for _, pos, cap, g in items:
            pg.insert_text(pos, cap, fontsize=9)
            pg.draw_rect(g, fill=(.8, .8, .8))
        got = {label: r for label, _, r, _, _, _ in page_items(pg)}
        for label, _, cap, g in items:
            others = [fitz.Rect(o[3]) for o in items if o[0] != label]
            assert got[label].contains(fitz.Rect(g)) and not any(got[label].intersects(o) for o in others), (label, got[label])
    print("그림 영역 점검 3건 통과")
    # 머리글: 쪽 위 머리글 로고(y 25–36)·머리글 밑줄(y 44)이 그림 위 경계에 붙지 않는다 (T&F·Sage)
    doc = fitz.open()
    pg = doc.new_page(width=540, height=700)
    pg.draw_rect((83, 25, 94, 36), fill=(.2, .2, .8))
    pg.draw_rect((49, 44, 431, 45), fill=(0, 0, 0))
    pg.draw_rect((117, 65, 495, 300), fill=(.8, .8, .8))
    pg.insert_text((77, 315), "Figure A2. Interaction of new fatherhood", fontsize=9)
    [(_, _, r, _, _, _)] = page_items(pg)
    assert r.y0 > 55 and r.contains(fitz.Rect(117, 65, 495, 300)), r
    pg = fitz.open().new_page(width=540, height=700)  # 쪽 맨 위 표: 캡션 밑 윗선이 머리글 띠(위 7%) 안이어도 표는 끝까지 (Wiley)
    pg.insert_text((45, 38), "TABLE 3 | Relationship between perceived and experienced", fontsize=9)
    pg.draw_rect((45, 44, 500, 44.8), fill=(0, 0, 0))
    assert pg.insert_textbox((50, 52, 500, 82), "Panel A: Negative discrimination perceived by respondents, share of answers in percent " * 2, fontsize=8) > 0
    for i in range(6):
        pg.insert_text((50, 100 + 14 * i), f"Answer {i}     90     8     2     100", fontsize=9)
    [(_, _, r, _, _, _)] = page_items(pg)
    assert r.y1 > 160, r
    pg = fitz.open().new_page(width=540, height=700)  # 캡션이 짧은 이어지는 쪽: 표 윗선으로 폭이 넓어지면 캡션 폭 밖의 칸도 따라간다
    pg.insert_text((45, 38), "TABLE 4 | (Continued)", fontsize=9)
    pg.draw_rect((45, 44, 500, 44.8), fill=(0, 0, 0))
    for i in range(6):
        pg.insert_text((260, 60 + 14 * i), f"Quote {i}: she was working for a Board member", fontsize=9)
    [(_, _, r, _, _, _)] = page_items(pg)
    assert r.y1 > 130, r
    pg = fitz.open().new_page(width=560, height=700)  # 두 단에 나란한 표: 왼쪽 표가 오른쪽 표로 번지지 않는다
    for x, cap, row in ((43, "Table 2. Descriptive statistics", "{}. Narcissism (a = .77)   3.35 (3.04)   .213   .352"),
                        (242, "Table 3. Coefficients for a model", "Term {}   4.82 (0.13)   35.98   .001")):
        pg.insert_text((x, 280), cap, fontsize=9)
        for i in range(4):
            pg.insert_text((x, 300 + 14 * i), row.format(i), fontsize=9)
    got = {label: r for label, _, r, *_ in page_items(pg)}
    assert got["Table 2"].x1 < 241 and got["Table 2"].y1 > 340, got
    # 여러 쪽 표: 이어지는 쪽마다 "(이어짐 p.N)" 으로 따로 나온다. 표시 없이 다른 쪽에 또 나온 그림 라벨(본문 언급)은 버린다.
    # 표 바로 밑 긴 주석("Note: …")은 표에 들어간다
    doc = fitz.open()
    for cap in ("Table 3. Self-employment entry", "Table 3. (continued)", "Table 3 Continued", "Figure 1. Mentioned again",
                "Table 3. Self-employment entry", "Table 3 Uncontrolled 0.329 0.012"):  # 같은 캡션 반복 = 이어짐, 다른 캡션 = 표 칸 글자
        pg = doc.new_page(width=540, height=700)
        pg.insert_text((60, 80), cap, fontsize=9)
        for i in range(8):
            pg.insert_text((60, 100 + 14 * i), f"Variable {i}     0.12     (0.03)     0.45", fontsize=9)
    pg = doc[0]
    pg.insert_textbox((60, 212, 480, 320), "Note: Standard errors in parentheses. " * 12, fontsize=9)  # 행과 11pt 띄움
    pg.insert_text((60, 304), "5. Conclusion", fontsize=9)  # 주석 뒤 절 제목·본문 줄은 표가 아니다
    pg.insert_text((60, 324), "This study examines how the earnings gap differs.", fontsize=9)
    doc[1].insert_text((60, 226), "Self-employed women earn much less than the women who work in wage jobs.", fontsize=11)  # 주석 없는 표 뒤 본문 한 줄
    doc.insert_page(0, text="Figure 1. Research model", fontsize=9)
    got = [(pno, label) for pno, label, *_ in doc_items(doc)]
    assert got == [(1, "Figure 1"), (2, "Table 3"), (3, "Table 3 (이어짐 p.3)"), (4, "Table 3 (이어짐 p.4)"), (6, "Table 3 (이어짐 p.6)")], got
    r = next(r for _, label, _, r, *_ in doc_items(doc) if label == "Table 3")
    assert "Note: Standard" in doc[1].get_textbox(r) and 270 < r.y1 < 290, r
    r = next(r for _, label, _, r, *_ in doc_items(doc) if label == "Table 3 (이어짐 p.3)")
    assert 195 < r.y1 < 212, r
    print("머리글·쪽 맨 위 표·이어지는 쪽·표 주석 점검 통과")
    # 스캔본·JF·ETP 표 따라가기, 스캔본 그림
    para = "quently, over time self-employed workers are\nmore likely to have experienced previous\nspells of unemployment than are wage work-\ners."
    pg = fitz.open().new_page(width=516, height=760)  # 스캔본 표: 머리 행(줄 짧음)·각주의 OCR 이 늘린 낱말(옆 단까지)
    pg.insert_text((61, 95), "TABLE 3-ESTIMATED SURVIVAL AND HAZARD RATES", fontsize=7)
    for i, row in enumerate(("Survival Hazard", "Self-Employment Rate Rateb", "Duration in Years (Percent) (Percent)")):
        pg.insert_text((56, 122 + 9 * i), row, fontsize=7)
    for i in range(15):
        pg.insert_text((56, 156 + 9 * i), f"{2 * i} {100 - 3 * i}.4 {i + 1}.3", fontsize=7)
    pg.insert_text((60, 300), "a Based on", fontsize=7)
    pg.insert_text((100, 300), "estimates", fontsize=7, morph=(fitz.Point(100, 300), fitz.Matrix(6, 1)))  # x 100–320
    pg.insert_text((60, 309), "procedure using LIMDEP.", fontsize=7)
    assert pg.insert_textbox((270, 85, 460, 400), (para + "\n") * 6, fontsize=9) > 0 and pg.insert_textbox((56, 330, 250, 450), para, fontsize=9) > 0
    [(_, _, r, *_)] = page_items(pg)
    assert r.y1 > 310 and r.x1 < 265, r
    # 스캔본 표: 한 행이 한 줄인 넓은 OCR 블록(영숫자 중 숫자 많음, ".22** (-.29)***" 처럼 기호가 섞여도)은 본문 문단이 아니다. 쪽 밑 JSTOR 안내문에서 멈춘다
    pg = fitz.open().new_page(width=516, height=760)
    pg.insert_text((147, 90), "TABLE 4-PROBABILITY OF ENTERING SELF-EMPLOYMENT", fontsize=7)
    assert pg.insert_textbox((104, 96, 420, 260), f"Two Children{'     .22** (-.29)***' * 5}\n" * 14, fontsize=7) > 0
    assert pg.insert_textbox((150, 280, 370, 310), "This content downloaded from\n163.152.9.100 on Sat, 12 Dec 2026 13:11:36 UTC", fontsize=7) > 0
    [(_, _, r, *_)] = page_items(pg)
    assert 200 < r.y1 < 278, r
    pg = fitz.open().new_page(width=486, height=720)  # JF: "This table" 로 시작하지 않는 설명 문단도 바로 밑에 표 윗선이 있으면 표에 넣는다
    pg.insert_text((210, 80), "Table I", fontsize=9)
    pg.insert_text((150, 90), "Descriptive Statistics of Emails", fontsize=10)
    assert pg.insert_textbox((66, 96, 424, 230), "Panel A reports descriptive statistics for the emails about featured start-ups. " * 12, fontsize=8) > 0
    y = max(b[3] for b in pg.get_text("blocks")) + 5  # 설명 문단 바로 밑 표 윗선
    pg.draw_line((66, y), (424, y))
    for i in range(8):
        pg.insert_text((66, y + 14 + 12 * i), f"Emails {i}     16,981     149     86     264", fontsize=8)
    [(_, _, r, *_)] = page_items(pg)
    assert r.y1 > y + 90, (r, y)
    pg = fitz.open().new_page(width=486, height=702)  # ETP: 칸마다 줄을 바꾼 표 몸통(80자 넘지만 줄이 짧다), 좁은 단 본문(끝줄이 짧다)에서 멈춤
    pg.insert_text((127, 45), "Table 1", fontsize=9)
    pg.insert_text((127, 66), "Masculinity Words Compared to Entrepreneur Words", fontsize=9)
    pg.insert_text((127, 100), "Bem's masculinity words      Entrepreneur", fontsize=8)
    assert pg.insert_textbox((127, 120, 345, 330), "Self-reliant\nSelf-centered, internal locus of\ncontrol, self-efficacious,\n" * 6, fontsize=8) > 0
    assert pg.insert_textbox((127, 360, 330, 450), para, fontsize=9) > 0
    [(_, _, r, *_)] = page_items(pg)
    assert 300 < r.y1 < 355, r
    pg = fitz.open().new_page(width=486, height=720)  # JF: 캡션 밑 설명 문단 → 표 행, 표 뒤 절 제목은 빼고(밑이 좁은 단 본문) 멈춤
    pg.insert_text((210, 80), "Table IV", fontsize=9)
    pg.insert_text((150, 90), "Investor Response to Randomized Emails", fontsize=10)
    assert pg.insert_textbox((66, 96, 424, 230), "This table reports regression results of investor responses to the featured emails. " * 10, fontsize=8) > 0
    for i in range(8):
        pg.insert_text((66, 245 + 12 * i), f"Variable {i}     0.022**     0.023**     0.162**     0.172**", fontsize=8)
    pg.insert_text((202, 360), "IV. Main Results", fontsize=10)
    assert pg.insert_textbox((66, 368, 300, 560), "The baseline regression model presented in Table 4 was used to test the hypothesis. " * 4, fontsize=10) > 0
    [(_, _, r, *_)] = page_items(pg)
    assert 330 < r.y1 < 345, r
    pg = fitz.open().new_page(width=486, height=720)  # 표 칸 소제목("B. Firm characteristics") 뒤가 표 행이면 그대로 따라감
    pg.insert_text((66, 80), "Table 2. Summary statistics", fontsize=9)
    for i in range(3):
        pg.insert_text((66, 100 + 12 * i), f"Variable {i}     0.022     0.023", fontsize=8)
        pg.insert_text((66, 162 + 12 * i), f"Firm variable {i}     0.022     0.023", fontsize=8)
    pg.insert_text((66, 150), "B. Firm characteristics", fontsize=8)
    [(_, _, r, *_)] = page_items(pg)
    assert r.y1 > 185, r
    pg = fitz.open().new_page(width=396, height=676)  # 스캔본 그림(그래픽 없음): 캡션 위 OCR 잡음("~~~…")·축 눈금은 본문이 아니다
    pg.insert_text((42, 52), "996 JOURNAL OF POLITICAL ECONOMY", fontsize=9)
    pg.insert_text((90, 170), "~~~~~......,.......... ....... ..........~~~~~......", fontsize=9)
    pg.insert_text((90, 200), "0  10  20  30  40  50  60  70  80  90  100", fontsize=9)
    pg.insert_text((187, 225), "FIG. 1", fontsize=8)
    [(_, _, r, *_)] = page_items(pg)
    assert r.y0 < 70, r
    print("스캔본·JF·ETP 표 따라가기·스캔본 그림 점검 통과")


def guess_role(caption):
    for role, pat in ROLE_HINTS:
        if re.search(pat, caption, re.I):
            return role
    return "기타"


def graphics(page):
    rects = [fitz.Rect(d["rect"]) for d in page.get_drawings() if d["rect"].width > 2 or d["rect"].height > 2]
    rects += [fitz.Rect(i["bbox"]) for i in page.get_image_info()]
    return [r for r in rects if r.width < page.rect.width * 0.98 or r.height < page.rect.height * 0.9]


def text_blocks(page):
    """글자 블록 {rect: text}. 스캔본 OCR 이 옆으로 늘려 놓은 낱말(글자당 폭이 줄 높이의 1.5배 넘음, 옆 단·쪽 밖까지 퍼짐)은 가로 테두리에서 뺀다"""
    words = {}
    for w in page.get_text("words"):
        words.setdefault(w[5], []).append(fitz.Rect(w[:4]) if w[2] - w[0] <= 1.5 * (w[3] - w[1]) * len(w[4]) else None)
    out = {}
    for b in page.get_text("blocks"):
        r, ws = fitz.Rect(b[:4]), words.get(b[5], [])
        if None in ws and any(ws):
            r.x0, r.x1 = min(w.x0 for w in ws if w), max(w.x1 for w in ws if w)
        out[tuple(r)] = b[4]
    return out


def numeric(t):
    """영숫자 중 숫자가 30% 넘는 글(표 행 ".72***" "(.19)", 축 눈금). 본문은 연도·쪽수·통계가 있어도 15% 안팎"""
    return sum(c.isdigit() for c in t) > 0.3 * sum(c.isalnum() for c in t)


def region(page, cap_rect, kind, caps_on_page):
    """캡션 위치로 그림(보통 캡션 위, 옆 캡션이면 옆, 위에 아무것도 없으면 아래)·표(캡션 아래) 영역 추정."""
    W, H = page.rect.width, page.rect.height
    if cap_rect.height > cap_rect.width * 3:  # 세로로 돌린 표·그림 → 캡션부터 오른쪽 끝까지
        return fitz.Rect(cap_rect.x0 - 6, 20, W - 20, H - 20)
    col = fitz.Rect(min(cap_rect.x0, 40), 0, W - 30, H) if cap_rect.x0 > W * 0.4 else fitz.Rect(30, 0, W - 30, H)
    texts = text_blocks(page)
    blocks = [fitz.Rect(r) for r in texts]
    if kind == "figure":
        gr = graphics(page)
        top_limit = max([c.y1 for c in caps_on_page if c.y1 <= cap_rect.y0] + [30])
        # 캡션 바로 위에서부터 위쪽으로 이어지는 그래픽만 (간격 40pt 이내). 쪽 위 7% 안에서 끝나는 머리글 로고·머리글 밑줄은 뺀다
        g = [r for r in gr if r.y1 <= cap_rect.y0 + 4 and r.y0 >= top_limit - 2 and r.y1 > H * 0.07]
        g.sort(key=lambda r: -r.y1)
        box, edge = None, cap_rect.y0
        for r in g:
            if r.y1 >= edge - 40:
                box = r if box is None else box | r
                edge = min(edge, r.y0)
        # 옆 캡션(Wiley): 캡션과 위나 아래 끝이 맞고, 바로 옆(40pt 이내)에 붙은, 캡션보다 큰 그래픽(테두리 선 말고 폭 있는 것).
        # 위에서 잡힌 것(머리글 선 등)보다 크면 그쪽을 쓴다
        side = [r for r in gr if r.width > 50 and r.height > cap_rect.height * 1.5 and (abs(r.y0 - cap_rect.y0) < 6 or abs(r.y1 - cap_rect.y1) < 6)
                and (0 <= r.x0 - cap_rect.x1 < 40 or 0 <= cap_rect.x0 - r.x1 < 40)]
        if side and (box is None or box.height < max(s.height for s in side)):
            box = side[0]
            for s in side:
                box |= s
        elif box is None:  # 캡션이 그림 위인 원고형: 캡션 아래로 이어지는 그래픽(캡션 밑줄 빼고, 패널 사이 간격 60pt 이내, 다음 캡션 전까지)
            bottom = min([c.y0 for c in caps_on_page if c.y0 >= cap_rect.y1] + [H - 30])
            edge = cap_rect.y1
            for r in sorted([r for r in gr if r.y0 >= cap_rect.y1 - 4 and cap_rect.y1 + 2 < r.y1 <= bottom + 2], key=lambda r: r.y0):
                if r.y0 <= edge + 60:
                    box = r if box is None else box | r
                    edge = max(edge, r.y1)
            words = {}  # 그래픽에 걸친 짧은 글자(축 이름·패널 이름, 25단어 이하. 본문 문단 제외). 블록 끝 빈 줄은 빼려고 단어로 테두리를 잰다
            for w in page.get_text("words") if box else []:
                r, k = words.get(w[5], (fitz.Rect(w[:4]), 0))
                words[w[5]] = (r | w[:4], k + 1)
            for b, k in words.values():
                if k <= 25 and b.intersects(box + (-8, -8, 8, 8)) and b.y1 <= bottom + 2 and b.height < H / 2:
                    box |= b
        if box is None:  # 그래픽이 없으면 캡션 위 본문 아닌 영역. 글자가 반도 안 되는 블록(스캔본 그림의 OCR 잡음 "~~~…", 축 눈금)은 본문이 아니다
            above = [b for b in blocks if b.y1 <= cap_rect.y0 - 2 and b.width > W * 0.35
                     and 2 * sum(c.isalpha() for c in texts[tuple(b)]) > len("".join(texts[tuple(b)].split()))]
            y0 = max([b.y1 for b in above] + [top_limit])
            box = fitz.Rect(col.x0, y0, col.x1, cap_rect.y0)
        r = box | cap_rect
    else:
        nxt = min([c.y0 for c in caps_on_page if c.y0 > cap_rect.y1] + [H - 30])
        box = fitz.Rect(cap_rect)
        try:
            tabs = [fitz.Rect(t.bbox) for t in page.find_tables().tables if cap_rect.y0 - 5 <= t.bbox[1] < nxt]
            if tabs:  # 표 인식은 두 단 본문까지 한 표로 잡기도 해서, 가로 폭만 쓴다
                t = min(tabs, key=lambda t: t.y0)
                box |= fitz.Rect(t.x0, cap_rect.y0, t.x1, cap_rect.y1)
        except Exception:
            pass
        # 아래로 이어지는 행(텍스트·선)을 간격 14pt 이내까지 따라 내려간다
        gr = graphics(page)
        items = sorted([r for r in blocks + gr if r.y0 >= cap_rect.y1 - 1 and r.y1 <= nxt + 1], key=lambda r: r.y0)
        edge, noted, back = box.y1, False, None
        lo, hi = box.x0 - 10, box.x1 + 10  # 처음 폭(캡션·표 인식)은 10pt 여유
        for it in items:
            # 지금까지 잡은 폭 밖은 건너뛴다. 표 윗선처럼 넓은 것이 들어오면 폭이 넓어진다 (캡션이 짧은 "(Continued)" 쪽).
            # 넓어진 폭엔 여유를 안 준다 (옆 단의 다른 표로 번지지 않게)
            if not (it.x0 < max(hi, box.x1) and it.x1 > min(lo, box.x0)):
                continue
            gap = it.y0 - edge
            t = texts.get(tuple(it), "")
            n, num = len(t), numeric(t)
            # 본문 문단 = 길고, 넓고, 한 줄이 길다. 표 칸은 줄이 짧다(칸마다 줄바꿈). 숫자가 많으면 한 행이 한 줄인 표(스캔본 OCR)
            wide_para = n > 400 and it.width > W * 0.4 and n / (t.count("\n") + 1) > 40 and not num
            line = n >= 40 and "\n" not in t.strip() and it.width > W * 0.6 and not num  # 본문 한 줄 (국문 논문은 줄마다 블록이 따로)
            # 80자 넘는 블록도 줄이 대개 짧으면(줄 길이 중앙값 35자 이하, 한글은 두 자로 셈) 본문이 아니라 표 칸이다 (ETP 표 몸통, 스캔본 표 머리 행).
            # 평균을 쓰면 좁은 단 본문의 짧은 끝줄에 끌려 내려간다
            lens = sorted(len(x.strip()) + sum("가" <= c <= "힣" for c in x) for x in t.splitlines() if x.strip()) or [0]
            para = n > 80 and not num and lens[len(lens) // 2] > 35
            # 절 제목, 스캔본 쪽 밑 JSTOR 안내문(IP·날짜 숫자가 많아 표 행처럼 보인다)
            heading = t.strip().lower() in ("references", "acknowledgements", "acknowledgments", "appendix") or t.lstrip().startswith(
                ("This content downloaded from", "All use subject to"))
            note = gap <= 14 and re.match(r"\s*(Notes?|Sources?|주|자료)\s*[:.]", t)  # 표 바로 밑 주석·출처는 길어도 표에 넣는다
            # 표 설명 문단: "This table reports …"(캡션 밑·표 밑 어디든, JF·JFE·RFS), 또는 캡션 바로 밑(30pt 안)이고 바로 아래에 그 폭만 한 표 윗선 ("Panel A reports …")
            desc = gap <= 10 and (re.match(r"\s*This table\b", t) or it.y0 - cap_rect.y1 < 30 and any(
                g.height < 3 and g.width >= it.width * 0.8 and 0 <= g.y0 - it.y1 <= 14 for g in gr))
            # ponytail: 표 바로 밑 두 단 본문은 같은 높이 블록의 간격이 음수라 본문 판정을 피해 딸려 올 수 있다(표 자체는 온전).
            # 행 단위로 재면 칸이 긴 질적 표가 잘려서 그대로 둔다
            # 표 뒤 절 제목("IV. Main Results") 바로 밑이 본문이면 간격이 작아도(좁은 단) 표가 끝났고, 절 제목도 뺀다
            # (같은 행에 나란한 표 칸은 간격이 음수라 해당 안 됨)
            if back and gap > -2 and (para or line or wide_para):
                box = back
                break
            if not (note or desc) and (gap > 40 or (gap > 10 and (para or line or noted)) or (gap > 3 and wide_para) or heading):
                break  # 주석이 나왔으면 그 뒤 간격(10pt 넘게)에서 표가 끝난다
            # 10pt 넘게 떨어진 한 줄 절 제목: 바로 뒤가 본문이면 위에서 되돌린다 (표 칸 "A. Firm characteristics" 는 뒤가 표라 그대로)
            back = fitz.Rect(box) if gap > 10 and re.fullmatch(r"\s*(?:[IVX]+|[A-H]|\d+)\.(?:\d+\.?)*\s+[A-Z][A-Za-z ,:'’-]{0,60}\s*", t) else None
            box |= it
            edge, noted = max(edge, it.y1), noted or bool(note)
        r = box
    r = fitz.Rect(r.x0 - 4, r.y0 - 4, r.x1 + 4, r.y1 + 4) & page.rect
    return r


def caption(t):
    """캡션 글이면 (kind, label, 이어지는 쪽인지, 캡션 시작 위치, 라벨뿐인지), 아니면 None."""
    if m := CAP.match(t):
        kind = "table" if m.group(1).lower().startswith("tab") else "figure"
        label, start = f"{'Table' if kind == 'table' else 'Figure'} {m.group(2)}", m.start(1)  # "Appendix " 머리말은 캡션에서 뺀다
    elif m := KCAP.match(t):
        kind, label, start = "figure" if m.group(1) == "그림" else "table", f"{m.group(1)} {m.group(2)}", 0
    else:
        return None
    return kind, label, bool(CONT.match(t, m.end())), start, m.re is CAP and not t[m.end(2):].strip()


def page_items(page):
    """한 쪽의 캡션별 (label, kind, rect, caption, rot, 이어지는 쪽인지)."""
    # 가로 인쇄 쪽(/Rotate 90 등): 글자 좌표는 회전 전, 쪽 크기·렌더는 회전 후라 어긋난다 → 보이는 대로 좌표를 맞춘다
    page.remove_rotation()
    caps, blocks = [], page.get_text("blocks")
    for b in blocks:
        t = " ".join(b[4].split())
        if not (c := caption(t)):
            continue
        if c[4]:  # 라벨뿐인 블록("Table 1" "FIG. 1"): 바로 밑(25pt 이내) 짧은 제목 블록을 캡션에 붙인다 (ASQ·AMR·ETP)
            below = [x for x in blocks if 0 <= x[1] - b[3] < 25 and x[0] < b[2] and x[2] > b[0]]
            title = " ".join(min(below, key=lambda x: x[1])[4].split()) if below else ""
            if 10 <= len(title) <= 200 and title[0].isupper() and not caption(title) and not re.match(r"(Notes?|Sources?)\b", title):
                t += " " + title
            elif c[0] == "table":
                continue  # 제목 없는 "Table 4" 는 표 칸 글자(다른 표 가리킴)다. 그림은 "FIG. 1" 만 있는 원문이 있어 둔다
        caps.append((fitz.Rect(b[:4]), c, t[c[3]:]))
    out = []
    for rect, (kind, label, cont, *_), t in caps:
        rot = 90 if rect.height > rect.width * 3 else 0  # 보이는 쪽에서도 옆으로 누운 표·그림만 세운다
        out.append((label, kind, region(page, rect, kind, [c[0] for c in caps]), t, rot, cont))
    return out


def doc_items(doc):
    """논문 전체의 (쪽, label, kind, rect, caption, rot, 이어지는 원래 라벨 또는 None).
    앞 쪽에 나온 라벨이 "(continued)" 표시나 같은 캡션으로 또 나오면 이어지는 쪽 → "Table 3 (이어짐 p.20)" 로 따로 낸다.
    표시 없이 캡션이 다르면(본문·표 칸의 언급, 부록에서 다시 시작한 번호) 버린다."""
    first = {}  # 라벨 → (처음 나온 쪽, 캡션 앞부분)
    for pno, page in enumerate(doc, 1):
        for label, kind, r, t, rot, cont in page_items(page):
            head = re.sub(r"\W", "", t.lower())[:40]
            p0, h0 = first.setdefault(label, (pno, head))
            if p0 == pno:
                yield pno, label, kind, r, t, rot, None
            elif cont or head == h0:
                yield pno, f"{label} (이어짐 p.{pno})", kind, r, t, rot, label


def detect(con, slug, pid):
    path = project_dir(slug) / con.execute("SELECT pdf_path FROM papers WHERE id=?", (pid,)).fetchone()["pdf_path"]
    doc = fitz.open(path)
    con.execute("DELETE FROM figures WHERE paper_id=? AND (note IS NULL OR note='')", (pid,))
    n = 0
    for pno, label, kind, r, t, rot, of in doc_items(doc):
        if con.execute("SELECT 1 FROM figures WHERE paper_id=? AND label=?", (pid, label)).fetchone():
            continue  # 사람이·에이전트가 손본 것은 유지
        role = guess_role(t)
        if of and (parent := con.execute("SELECT caption, role FROM figures WHERE paper_id=? AND label=?", (pid, of)).fetchone()):
            t, role = parent["caption"][:390] + " (이어짐)", parent["role"]  # 이어지는 쪽은 원래 캡션·역할을 물려받는다
        con.execute("INSERT INTO figures(paper_id,label,kind,page,x0,y0,x1,y1,caption,role,rot) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (pid, label, kind, pno, r.x0, r.y0, r.x1, r.y1, t[:400], role, rot))
        n += 1
    con.commit()
    print(f"#{pid} 그림·표 {n}개 탐지")


def render(doc, pno, clip, rot, zoom):
    page = doc[pno - 1]
    page.remove_rotation()  # detect 와 같은 좌표계. 회전 없는 쪽에선 아무 일도 안 한다
    if not rot:
        return page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=clip).tobytes("png")
    out = fitz.open()  # 돌린 표: 새 쪽에 회전해 붙인 뒤 렌더
    pg = out.new_page(width=clip.height, height=clip.width)
    pg.show_pdf_page(pg.rect, doc, pno - 1, clip=clip, rotate=-rot)
    return pg.get_pixmap(matrix=fitz.Matrix(zoom, zoom)).tobytes("png")


def crop_png(con, slug, fid, zoom=2.0):
    f = con.execute("SELECT f.*, p.pdf_path FROM figures f JOIN papers p ON p.id=f.paper_id WHERE f.id=?", (fid,)).fetchone()
    with fitz.open(project_dir(slug) / f["pdf_path"]) as doc:
        return render(doc, f["page"], fitz.Rect(f["x0"], f["y0"], f["x1"], f["y1"]), f["rot"], zoom)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["detect", "list", "set", "add", "png", "sheet", "check"])
    ap.add_argument("--project")
    ap.add_argument("--paper", type=int)
    ap.add_argument("--id", type=int)
    ap.add_argument("--role", choices=ROLES)
    ap.add_argument("--bbox")
    ap.add_argument("--note")
    ap.add_argument("--page", type=int)
    ap.add_argument("--label")
    ap.add_argument("--caption")
    ap.add_argument("--rot", type=int, choices=[0, 90, 270])
    ap.add_argument("--out")
    a = ap.parse_args()
    if a.cmd == "check":
        return check()
    con = connect(a.project)
    if a.cmd == "detect":
        detect(con, a.project, a.paper)
    elif a.cmd == "list":
        for f in con.execute("SELECT * FROM figures WHERE paper_id=? ORDER BY page, id", (a.paper,)):
            print(f"{f['id']:>4} p.{f['page']:<3} {f['label']:<10} {f['role']:<6} [{f['x0']:.0f},{f['y0']:.0f},{f['x1']:.0f},{f['y1']:.0f}] {f['caption'][:70]}"
                  + (f"  ※ {f['note']}" if f["note"] else ""))
    elif a.cmd == "set":
        if not con.execute("SELECT 1 FROM figures WHERE id=?", (a.id,)).fetchone():
            sys.exit(f"id {a.id} 인 그림·표가 없습니다 (list 로 확인)")
        for col in ("role", "note", "caption", "page", "rot"):
            if (v := getattr(a, col)) is not None:
                con.execute(f"UPDATE figures SET {col}=? WHERE id=?", (v, a.id))
        if a.bbox:
            x0, y0, x1, y1 = map(float, a.bbox.split(","))
            con.execute("UPDATE figures SET x0=?,y0=?,x1=?,y1=? WHERE id=?", (x0, y0, x1, y1, a.id))
        con.commit()
        if not con.execute("SELECT note FROM figures WHERE id=?", (a.id,)).fetchone()["note"]:
            print("※ note 가 비어 있어 다음 detect 때 지워집니다. 손본 것을 남기려면 --note 도 넣으세요")
        print("ok")
    elif a.cmd == "add":
        if not all([a.paper, a.page, a.bbox, a.label, a.caption, a.note]):
            sys.exit("add 에는 --paper --page --bbox --label --caption --note 가 모두 필요합니다")
        x0, y0, x1, y1 = map(float, a.bbox.split(","))
        kind = "table" if a.label.lower().startswith("tab") else "figure"
        cur = con.execute("INSERT INTO figures(paper_id,label,kind,page,x0,y0,x1,y1,caption,role,note,rot) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                          (a.paper, a.label, kind, a.page, x0, y0, x1, y1, a.caption, a.role or guess_role(a.caption), a.note, a.rot or 0))
        con.commit()
        print(f"id {cur.lastrowid}")
    elif a.cmd == "png":
        pathlib.Path(a.out).write_bytes(crop_png(con, a.project, a.id))
        print(a.out)
    elif a.cmd == "sheet":
        figs = con.execute("SELECT id FROM figures WHERE paper_id=? ORDER BY page, id", (a.paper,)).fetchall()
        pix = [fitz.Pixmap(crop_png(con, a.project, f["id"], 1.0)) for f in figs]
        W = 900
        H = sum(int(p.height * min(1, W / p.width)) + 24 for p in pix) + 10
        out = fitz.open()
        page = out.new_page(width=W, height=H)
        y = 5
        for f, p in zip(figs, pix):
            s = min(1, W / p.width)
            page.insert_text((5, y + 12), f"id {f['id']}", fontsize=10, color=(1, 0, 0))
            page.insert_image(fitz.Rect(5, y + 16, 5 + p.width * s, y + 16 + p.height * s), pixmap=p)
            page.draw_rect(fitz.Rect(5, y + 16, 5 + p.width * s, y + 16 + p.height * s), color=(1, 0, 0), width=0.6)
            y += p.height * s + 24
        out[0].get_pixmap(matrix=fitz.Matrix(1, 1)).save(a.out)
        print(a.out, len(figs))


if __name__ == "__main__":
    main()
