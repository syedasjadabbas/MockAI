# Builds the MockAI LinkedIn carousel. Run: python build.py
import subprocess, pathlib, tempfile
from PIL import Image
here = pathlib.Path(__file__).resolve().parent
img = here.parents[1] / "docs" / "images"
for name, src, box in [("goal", "goal.jpg", (300, 272, 1300, 772)), ("score", "results.jpg", (728, 300, 1572, 652)), ("plan", "feedback.jpg", (30, 335, 1050, 722))]:
    Image.open(img / src).crop(box).save(here / f"crop_{name}.png")

def rows(items): return '<div class="tbl">' + "".join(f'<div><span>{a}</span><b class="{c}">{b}</b></div>' for a, b, c in items) + "</div>"
def bar(label, w, got, full, note): return f'<div class="bar"><div class="bl"><span>{label}</span><b class="{"g" if got else "m"}">{note}</b></div><div class="tr" style="width:{w}%"><i style="width:{got/full*100}%"></i></div></div>'
def box(t, s="", hl=False): return f'<div class="box{" hl" if hl else ""}"><b>{t}</b><small>{s}</small></div>'
def step(n, t, s, hl=False): return f'<div class="step{" hl" if hl else ""}"><em>{n}</em><div><b>{t}</b><small>{s}</small></div></div>'

S = []
S.append(("CASE STUDY", "", '<h1 class="xl">Look calm.<br>Say nothing.<br><u>Score 14 at most.</u></h1>',
 '<p>How we built MockAI, an AI interview coach that explains every score, and the rules that keep those scores fair.</p>'
 '<div class="card">' + bar("What you said", 100, 0, 50, "0 / 50") + bar("How you said it", 60, 0, 30, "0 / 30") + bar("On camera", 40, 14, 20, "14 / 20") + '</div>'
 '<div class="chips"><i class="on">Final Year Project</i><i>FastAPI</i><i>React</i><i>MongoDB</i><i>DistilBERT</i><i>FERPlus</i></div>'))
S.append(("THE PROBLEM", "WHY WE BUILT IT", "<h1>Practice is easy. <u>Useful feedback isn't.</u></h1>",
 "<p>An interviewer hears your answer, notices how you deliver it and sees how you come across. Practising alone gives you none of that back.</p>"
 + rows([("Practising alone", "no feedback", "m"), ("Checking only the text", "misses delivery", "m"), ("A score with no reason", "nothing to fix", "m")]) +
 '<div class="quote">So the goal was never just a number. It was a number <u>you can question.</u></div>'))
S.append(("THE PRODUCT", "WHAT IT DOES", "<h1>Name the job. Answer. <u>See why.</u></h1>",
 '<p>Tell the assistant what you\'re preparing for. It finds your field and sets up a short interview.</p><img src="crop_goal.png">'
 '<div class="stats"><div><b>16</b><small>career fields, from software to nursing and law</small></div><div><b>248</b><small>questions, rotated between sessions</small></div><div><b>3</b><small>ways to answer: video, voice or text</small></div></div>'))
S.append(("ARCHITECTURE", "SYSTEM DESIGN", "<h1>Two portals, one API, <u>one worker</u></h1>",
 '<div class="g2">' + box("Candidate app", "React + Vite") + box("Admin portal", "questions, users, audit log") + '</div><div class="ar">↓ <span>JWT + role checks</span></div>'
 + box("FastAPI backend", "accounts, interviews, uploads, reports", True) + '<div class="g2 gap"><div><div class="ar">↓</div>' + box("Storage", "MongoDB + encrypted recordings") + '</div><div><div class="ar">↓</div>' + box("Evaluation worker", "runs the AI in the background", True) + '</div></div>'
 '<div class="ar">↓ <span>each answer separately</span></div><div class="g3">' + box("Content", "DistilBERT") + box("Delivery", "pace, pauses, fillers") + box("Camera", "YuNet + FERPlus") + '</div>'
 '<p class="note">The interview never waits for a model to finish.</p>'))
S.append(("PIPELINE", "ONE ANSWER, START TO FINISH", "<h1>From a recording <u>to a reason</u></h1>",
 step("1", "Record and upload", "Each answer is sent as soon as it's finished, with consent for the microphone and camera.") + step("2", "Clean the media", "FFmpeg turns the recording into audio and video the models can read.")
 + step("3", "Turn speech into text", "Google Speech-to-Text writes the transcript.") + step("4", "Analyse three signals", "Content, delivery and camera are each scored on their own.")
 + step("5", "Combine and explain", "One score, with a “Why?” behind every part of it.", True)
 + '<p class="note">If an evaluation is interrupted, it\'s picked up again automatically.</p>'))
S.append(("SCORING", "THREE SIGNALS, ONE SCORE", "<h1>What you say <u>counts most</u></h1>",
 '<div class="stack"><i style="flex:50">50%</i><i style="flex:30">30%</i><i style="flex:20">20%</i></div>'
 + '<div class="sig"><b>50</b><div><strong>What you said</strong><small>Meaning, key points covered, relevance and depth, compared with a strong answer</small></div></div>'
 + '<div class="sig"><b>30</b><div><strong>How you said it</strong><small>Speaking pace, long pauses and filler words like “um”</small></div></div>'
 + '<div class="sig"><b>20</b><div><strong>How you came across</strong><small>Visible composure and whether your face stays in view</small></div></div>'
 '<p class="note">The camera only sees expressions. It can\'t tell what someone actually feels, so it gets the smallest share.</p>'))
S.append(("FAIRNESS RULE 1", "THE SILENT ANSWER", "<h1>Calm can't replace <u>an answer</u></h1>",
 "<p>If missing signals simply passed their weight on, a silent candidate with a calm face could still get a good score.</p>"
 '<div class="vs"><div><small>Weight passed on</small><b class="m">70</b><span>70 × 100%</span></div><div class="hl"><small>MockAI</small><b>14</b><span>70 × 20%</span></div></div>'
 + rows([("Content", "0", "m"), ("Delivery", "0", "m"), ("Camera weight", "stays at 20%", "")]) +
 '<p class="note">Nothing is said, and the camera gives its highest score: 70 out of 100.</p>'))
S.append(("FAIRNESS RULE 2", "NO CAMERA, NO PROBLEM", "<h1>A missing device <u>isn't a bad answer</u></h1>",
 "<p>If you choose not to use a camera or microphone, its weight is shared between the signals you did use.</p>"
 '<table><tr><th>Answer type</th><th>Content</th><th>Delivery</th><th>Camera</th></tr><tr><td>Video</td><td>50%</td><td>30%</td><td>20%</td></tr><tr class="hl"><td>Voice only</td><td>62.5%</td><td>37.5%</td><td>–</td></tr><tr><td>Typed</td><td>100%</td><td>–</td><td>–</td></tr><tr><td>Typed + camera</td><td>71.4%</td><td>–</td><td>28.6%</td></tr></table>'
 '<div class="quote">And when there isn\'t enough evidence, the report says <u>“Not Assessed”.</u> It doesn\'t invent a number.</div>'))
S.append(("FAIRNESS RULE 3", "THE SKIPPED QUESTION", "<h1>Skipping can't <u>raise your score</u></h1>",
 "<p>Harder questions weigh more, and a skipped one scores zero but keeps its weight.</p>"
 '<table><tr><th>Question</th><th>Weight</th><th>Score</th></tr><tr><td>Easy</td><td>× 1.0</td><td>90</td></tr><tr><td>Medium</td><td>× 1.25</td><td>80</td></tr><tr class="hl"><td>Hard, skipped</td><td>× 1.5</td><td>0</td></tr></table>'
 '<div class="vs"><div><small>If skips were ignored</small><b class="m">84.4</b><span>190 ÷ 2.25</span></div><div class="hl"><small>MockAI</small><b>50.7</b><span>190 ÷ 3.75</span></div></div>'
 '<p class="note">Example scores, using the real weights.</p>'))
S.append(("THE REPORT", "WHAT THE CANDIDATE SEES", "<h1>Every score <u>answers “Why?”</u></h1>",
 '<img src="crop_score.png"><p class="cap">A voice-only interview: the camera shows “Not scored”, not zero.</p><img src="crop_plan.png"><p class="cap">Then a practice plan built from the candidate\'s own answers.</p>'))
S.append(("STATUS", "THE HONEST PART", "<h1>Built and tested. <u>Not yet compared with people.</u></h1>",
 '<div class="stats two"><div><b>866</b><small>checks passed, 0 failed, in our last full recorded run</small></div><div><b>23</b><small>test suites, covering all 36 functional requirements</small></div></div>'
 + rows([("Candidate and admin portals", "built", "ok"), ("AI evaluation pipeline", "built &amp; tested", "ok"), ("Comparison with human raters", "next", ""), ("Public launch", "not live yet", "m")]) +
 '<p class="note">Tests prove the system follows its rules. They don\'t prove it agrees with a human interviewer. Until that study is done, MockAI is a practice coach, not a hiring tool.</p>'))
S.append(("TEAM &amp; CODE", "", '<h1 class="xl2">The code is <u>open</u></h1>',
 '<p>The app, scoring rules, tests and documentation are all in the repository.</p><div class="link">github.com/syedasjadabbas/MockAI</div>'
 '<div class="lbl">BUILT BY</div><div class="g2">' + box("Syed Asjad Abbas", "Architecture, backend and full-stack integration") + box("Syed Hassan Ali Kazmi", "Group leader, AI/ML and computer vision") + '</div>'
 '<div class="lbl">SUPERVISED BY</div><div class="g2">' + box("Ms. Fareeha Iftikhar", "Supervisor") + box("Ms. Gull Bano Anwar", "Co-supervisor") + '</div>'
 '<p class="note">Final Year Project, BS Computer Science<br>COMSATS University Islamabad, Lahore Campus</p>'))

CSS = """
@page{size:1080px 1350px;margin:0}*{box-sizing:border-box;margin:0;padding:0}
body{font-family:Inter;color:#f4f6fb;-webkit-print-color-adjust:exact;background:#081022}
section{width:1080px;height:1350px;position:relative;overflow:hidden;padding:0 84px;background:linear-gradient(215deg,#191c25 0%,#081022 32%);break-after:page;display:flex;flex-direction:column}
section:last-child{break-after:auto}
header{display:flex;justify-content:space-between;padding-top:60px;font:500 23px 'JetBrains Mono';letter-spacing:2px;color:#93a0b8}header b{color:#e6b447;font-weight:500}
main{flex:1;display:flex;flex-direction:column;justify-content:center;padding:20px 0 10px}
footer{flex:none;height:140px;display:flex;justify-content:space-between;align-items:center;font-size:21px;color:#93a0b8}footer b{display:block;color:#fff;font-size:26px;font-weight:600;margin-bottom:4px}footer>span{color:#e6b447;font-weight:600;font-size:26px}
header{flex:none}.t main{padding:34px 0 0}.t h1{font-size:76px;margin-bottom:24px}.t p{margin-bottom:24px}.t .step{padding:19px 26px;margin-bottom:13px}.t p.note{margin-top:14px}.t p.cap{margin:12px 0 20px}.t p.cap:last-child{margin-bottom:0}.t td{padding:20px 30px}.t .vs div{padding:22px 32px}.t .vs b{font-size:88px}.t .stats{margin-top:20px}.t .stats div{padding:22px}.t .k{margin-bottom:12px}.prog{position:absolute;left:0;bottom:0;height:12px;background:#e6b447}
.k{font:500 23px 'JetBrains Mono';letter-spacing:2px;color:#e6b447;margin-bottom:18px}
h1{font-size:84px;line-height:1.07;letter-spacing:-3.5px;font-weight:800;margin-bottom:32px;text-wrap:balance}u{text-decoration:none;color:#e6b447}h1.xl{font-size:112px;letter-spacing:-5px;line-height:1.03}h1.xl2{font-size:108px;letter-spacing:-4px}
p{font-size:34px;line-height:1.42;color:#d3dae8;margin-bottom:34px;text-wrap:pretty}
p.note{font-size:27px;color:#9ba8c0;margin:30px 0 0}p.cap{font-size:26px;color:#9ba8c0;margin:14px 0 28px}p.cap:last-child{margin-bottom:0}
.tbl,.card{background:#0f1c38;border:1.5px solid #1e2f55;border-radius:20px}.tbl div{display:flex;justify-content:space-between;align-items:center;padding:27px 32px;font-size:31px}.tbl div+div{border-top:1.5px solid #1e2f55}.tbl b{font:500 27px 'JetBrains Mono';color:#e6b447}b.m,.tbl b.m,.vs b.m{color:#93a0b8}.tbl b.ok{color:#4fd58a}
.quote{margin-top:40px;font-size:38px;line-height:1.35;font-weight:600;border-left:6px solid #e6b447;padding-left:30px}
.card{padding:32px 34px}.bar+.bar{margin-top:24px}.bl{display:flex;justify-content:space-between;font-size:29px;margin-bottom:12px}.bl b{font:500 27px 'JetBrains Mono'}.bl b.g{color:#e6b447}.tr{height:20px;border-radius:10px;background:#22345c;overflow:hidden}.tr i{display:block;height:100%;background:#e6b447;border-radius:10px}
.chips{display:flex;flex-wrap:wrap;gap:14px;margin-top:32px}.chips i{font:500 24px 'JetBrains Mono';border:1.5px solid #263a66;background:#0f1c38;border-radius:12px;padding:11px 18px;color:#d3dae8}.chips .on{background:#e6b447;color:#0a1226;border-color:#e6b447;font-weight:700}
img{width:100%;display:block;border-radius:18px;border:1.5px solid #2b3a5c}
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:18px;margin-top:28px}.stats.two{grid-template-columns:1fr 1fr;margin:0 0 24px}.stats div{background:#0f1c38;border:1.5px solid #1e2f55;border-radius:20px;padding:26px}.stats b{display:block;font-size:66px;line-height:1;color:#e6b447;font-weight:800;letter-spacing:-2px;margin-bottom:12px}.stats small{font-size:25px;line-height:1.35;color:#d3dae8;display:block}
.box{background:#0f1c38;border:1.5px solid #1e2f55;border-radius:18px;padding:24px 26px}.box b{display:block;font-size:31px;font-weight:600}.box small{display:block;font-size:24px;line-height:1.35;color:#9ba8c0;margin-top:7px}.hl{border-color:#e6b447!important}
.g2{display:grid;grid-template-columns:1fr 1fr;gap:20px}.g3{display:grid;grid-template-columns:repeat(3,1fr);gap:16px}.ar{text-align:center;color:#e6b447;font-size:32px;line-height:56px}.ar span{font:500 23px 'JetBrains Mono'}
.step{display:flex;gap:26px;background:#0f1c38;border:1.5px solid #1e2f55;border-radius:18px;padding:24px 28px;margin-bottom:16px}.step em{flex:none;width:50px;height:50px;border-radius:12px;background:#e6b447;color:#0a1226;font:700 27px/50px 'JetBrains Mono';text-align:center}.step b{font-size:32px;font-weight:600;display:block}.step small{font-size:26px;line-height:1.38;color:#a9b5cb;display:block;margin-top:5px}
.stack{display:flex;gap:8px;margin-bottom:32px}.stack i{font:700 34px 'JetBrains Mono';color:#0a1226;background:#e6b447;height:92px;line-height:92px;text-align:center;border-radius:14px}.stack i:nth-child(2){background:#b98f3a}.stack i:nth-child(3){background:#8d7136;color:#fff}
.sig{display:flex;align-items:center;gap:30px;background:#0f1c38;border:1.5px solid #1e2f55;border-radius:18px;padding:26px 30px;margin-bottom:16px}.sig>b{font-size:62px;font-weight:800;color:#e6b447;width:88px;flex:none;letter-spacing:-2px}.sig strong{font-size:33px;font-weight:600}.sig small{display:block;font-size:27px;line-height:1.38;color:#a9b5cb;margin-top:5px}
.vs{display:grid;grid-template-columns:1fr 1fr;gap:20px;margin-bottom:22px}.vs div{background:#0f1c38;border:1.5px solid #1e2f55;border-radius:20px;padding:28px 32px}.vs small{font-size:27px;color:#d3dae8}.vs b{display:block;font-size:104px;line-height:1.12;font-weight:800;letter-spacing:-4px;color:#e6b447}.vs span{font:500 25px 'JetBrains Mono';color:#9ba8c0}
table{width:100%;border-collapse:separate;border-spacing:0;background:#0f1c38;border:1.5px solid #1e2f55;border-radius:20px;overflow:hidden;font-size:30px;margin-bottom:22px}th{font:500 23px 'JetBrains Mono';color:#93a0b8;text-align:right;padding:22px 30px}td{padding:25px 30px;border-top:1.5px solid #1e2f55;text-align:right;font:500 28px 'JetBrains Mono'}th:first-child,td:first-child{text-align:left}td:first-child{font:500 30px Inter}tr.hl td{background:#2b2a28;color:#e6b447}
.link{font:500 34px 'JetBrains Mono';border:2px solid #e6b447;background:#24241f;border-radius:18px;padding:30px 32px}.lbl{font:500 23px 'JetBrains Mono';letter-spacing:2px;color:#e6b447;margin:40px 0 18px}
"""
n = len(S); out = ""
for i, (tag, kick, h, body) in enumerate(S, 1):
    role = "AI/ML Engineer · Founder &amp; Lead Engineer, Zeploy Tech" if i in (1, n) else "AI/ML Engineer"
    out += f'<section class="{"t" if i in (3, 5, 9, 10) else ""}"><header><span><b>MOCKAI</b> · {tag}</span><span>{i:02d} / {n}</span></header><main>{f"<div class=k>{kick}</div>" if kick else ""}{h}{body}</main><footer><div><b>Syed Asjad Abbas</b>{role}</div><span>{"syedasjadabbas.dev" if i == n else "Swipe →"}</span></footer><div class="prog" style="width:{i/n*100}%"></div></section>'
html = here / "carousel.html"
html.write_text(f'<!doctype html><html lang="en"><meta charset="utf-8"><title>MockAI: Case Study</title><link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&family=JetBrains+Mono:wght@500;700&display=block" rel="stylesheet"><style>{CSS}</style>{out}</html>', encoding="utf-8")
pdf = here.parent / "MockAI_case_study_carousel.pdf"
with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as t:
    subprocess.run([r"C:\Program Files\Google\Chrome\Application\chrome.exe", "--headless=new", f"--user-data-dir={t}", "--no-pdf-header-footer", "--virtual-time-budget=8000", f"--print-to-pdf={pdf}", html.as_uri()], check=True, capture_output=True, timeout=60)
# Chrome rounds the page height up, which leaves a white hairline: trim it (same byte length).
raw = pdf.read_bytes(); old = b"[0 0 810 1013.03998]"; new = b"[0 .54 810 1013.040]"
assert raw.count(old) == n and len(old) == len(new), "unexpected page box"
pdf.write_bytes(raw.replace(old, new))
print(pdf, pdf.stat().st_size)
