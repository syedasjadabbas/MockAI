import sys
src, dst = sys.argv[1], sys.argv[2]
s = open(src, encoding='utf8').read()
css = r"""
  /* ===== Light theme ===== */
  :root { --bg: #FFFFFF; --card: #F7F4F1; --line: #E3DDD7; --text: #161616; --text2: #454545; --muted: #6A6A6A; --accent: #FF6B35; --accent-dk: #E4561E; }
  .glow { background: radial-gradient(ellipse at center, rgba(255,107,53,.07) 0%, rgba(255,107,53,0) 60%); }
  .uni .c, .lane .k .a, .team .lab, .sdg .k, .p .r b { color: var(--accent-dk); }
  .fyp { border-color: rgba(0,0,0,.14); background: #FFFFFF; box-shadow: 0 6px 24px rgba(0,0,0,.06); }
  .tab .lbl { color: #FFFFFF; }
  .lid { box-shadow: 0 30px 60px rgba(0,0,0,.18); }
  .base { background: linear-gradient(180deg, #4a4a4a, #222); }
  .arch { background: #FAF8F6; border-color: var(--line); }
  .lane { background: #FFFFFF; border-color: #E6E0DA; }
  .lane .k { border-right-color: #E6E0DA; }
  .lane.ai { background: #FFF5EF; border-color: rgba(255,107,53,.65); }
  .lane.ai .k { border-right-color: rgba(255,107,53,.35); }
  .bx { background: #FFFFFF; border-color: #D8D2CC; box-shadow: 0 4px 14px rgba(0,0,0,.05); }
  .bx.hi { background: #FFF0E8; border-color: var(--accent); }
  .tt .lg { background: #FFFFFF; border-color: var(--line); box-shadow: 0 4px 14px rgba(0,0,0,.05); }
  /* Header and footer stay dark */
  .head, .foot { color: #F5F5F5; }
  .head .uni .c, .foot .sdg .k { color: #FF6B35; }
  .head .uni .d, .head .fyp .s { color: #BDBDBD; }
  .fyp { border-color: rgba(255,255,255,.22); background: rgba(255,255,255,.04); box-shadow: none; }
  .foot .tl .b { color: #9A9A9A; }
  .g { background: rgba(255,255,255,.06); border-color: rgba(255,255,255,.16); }
"""
s = s.replace('</style>', css + '</style>', 1)
open(dst, 'w', encoding='utf8').write(s)
