# Manuscript: Shared STFT–CNN FPGA Prototype

IEEE conference draft for submission to **AWRIS 2026** / **DEFI 2026**.

## Files
- `main.tex` — complete IEEEtran (conference) manuscript.
- `figures.md` — Mermaid source + drawing instructions for Figs. 1–4.
- `Shared_STFT_CNN_FPGA_Prototype_IEEE_Draft.docx` — editable Word draft
  without final figure images.
- `Shared_STFT_CNN_FPGA_Prototype_IEEE_Draft_with_Figures.docx` — editable
  Word draft with Figs. 1–4 inserted.
- `figures/fig1_arch.png` ... `figures/fig4_verif.png` — high-resolution
  deterministic diagram assets used in the Word draft.

## Building
No LaTeX toolchain is bundled with the repository; build with a standard TeX
installation or on Overleaf.

1. Get the IEEE template (provides `IEEEtran.cls`):
   https://www.ieee.org/conferences/publishing/templates — or just upload
   `main.tex` to Overleaf and pick the *IEEE Conference* template; the class
   is preinstalled there.
2. Compile:
   ```
   pdflatex main.tex && pdflatex main.tex
   ```
   (run twice so cross-references/labels resolve).
3. The architecture PNG under `figures/` is included directly by all current
   manuscript variants. Replace or convert the deterministic PNG assets only
   if the target venue requires vector artwork.

## Page budget
Targeted at the 8-page IEEE limit. Because the source was not compiled
here, verify the actual page count after your first build. If it runs long,
the cheapest trims are: drop Table V (class label sets) to inline text, or
shorten Related Work. If short, enlarge the figures.

## Data-integrity notes for the authors
- **Every number** in the manuscript comes from the project brief; nothing
  was invented. Items still unmeasured (board power, latency, HDMI capture,
  ILA traces, baseline comparison) are written as future work, not as
  results.
- **Functional coverage:** the manuscript uses **170/170 (100%)**, matching
  the current `verification/reports/functional_coverage.md` report. Re-run
  the suite before submission and update Table IV / the abstract if the
  regenerated report changes.
- **STFT claim** is backed by byte-exact RTL/software vectors after correcting
  Hamming width, synchronous twiddle latency, sample ordering, and magnitude
  normalization.
- **AI numbers** are framed throughout as a *controlled synthetic
  benchmark*; do not relabel as clinical accuracy.
- Fill in author block, affiliation, and (if the venue requires) the
  copyright/PID footer before submission.
