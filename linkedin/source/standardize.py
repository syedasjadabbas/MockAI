# Rewrites the carousel as a plain PDF 1.4-style file: every page 810 x 1012.5 pt from origin 0,0.
# Run: uv run --no-project --with pymupdf python standardize.py
import pathlib, pymupdf
d = pathlib.Path(__file__).resolve().parents[1]
src = pymupdf.open(d / "MockAI_case_study_carousel.pdf"); out = pymupdf.open()
for i in range(len(src)):
    p = out.new_page(width=810, height=1012.5); p.show_pdf_page(p.rect, src, i)
out.set_metadata({"title": "MockAI: Building an AI Interview Coach", "author": "Syed Asjad Abbas"})
f = d / "MockAI_case_study_LinkedIn.pdf"
out.save(f, garbage=4, deflate=True, use_objstms=0)
c = pymupdf.open(f); print(len(c), {tuple(p.mediabox) for p in c}, c.needs_pass, c.is_repaired, f.stat().st_size, c.metadata["format"])
