"""Run Verilator lint; accept only explicitly reviewed, source-bound diagnostics."""
import argparse
import json
import re
from pathlib import Path
from evidence import EvidenceError, nonempty, run_command, sha256, write_json

ROOT = Path(__file__).resolve().parents[2]
REVIEWS = Path(__file__).with_name("lint_reviews.json")
WARNING = re.compile(r"^%Warning-([A-Z0-9_]+): (.*?):(\d+):(\d+): (.*)$", re.M)


def audit(text, reviews, root=ROOT, argv=()):
    diagnostics = []
    used_reviews = {}
    parsed = list(WARNING.finditer(text))
    if len(parsed) != len(re.findall(r"^%Warning", text, re.M)):
        raise EvidenceError("unparsed lint warning; cannot apply a review")
    for match in parsed:
        code, path, line, column, message = match.groups()
        path = Path(path).resolve()
        warning = {"code": code, "path": str(path), "line": int(line), "column": int(column), "message": message}
        accepted = []
        for review in reviews.get("reviews", []):
            if (code, str(path), int(line), int(column), message) != (
                    review.get("code"), str((root / review.get("path", "")).resolve()),
                    review.get("line"), review.get("column"), review.get("message")):
                continue
            if not review.get("id") or not review.get("reason") or not review.get("reviewer"):
                raise EvidenceError("lint review lacks ID/reviewer/rationale")
            if not set(review.get("required_flags", [])) <= set(argv):
                continue
            for rel, digest in review.get("source_sha256", {}).items():
                if sha256(nonempty(root / rel)) != digest:
                    raise EvidenceError("stale lint review source hash: " + rel)
            if review.get("path") not in review.get("source_sha256", {}):
                raise EvidenceError("lint warning source not bound to review")
            accepted.append(review["id"])
        if len(accepted) != 1:
            raise EvidenceError(f"unreviewed/ambiguous lint warning: {warning}")
        warning["review_id"] = accepted[0]
        used_reviews[accepted[0]] = used_reviews.get(accepted[0], 0) + 1
        review = next(r for r in reviews["reviews"] if r["id"] == accepted[0])
        if used_reviews[accepted[0]] > review.get("max_count", 1):
            raise EvidenceError("lint diagnostic exceeds reviewed count: " + accepted[0])
        diagnostics.append(warning)
    return diagnostics


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--reviews", type=Path, default=REVIEWS)
    parser.add_argument("argv", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    argv = args.argv[1:] if args.argv[:1] == ["--"] else args.argv
    if not argv or "--lint-only" not in argv:
        raise EvidenceError("expected actual lint command")
    # Collect every warning, then classify it ourselves; never treat rc0 alone
    # as PASS under -Wno-fatal. Errors and unreviewed warnings remain failures.
    argv += ["-Wno-fatal"]
    args.out.mkdir(parents=True, exist_ok=False)
    reviews = json.loads(nonempty(args.reviews).read_text())
    before = {str(Path(x).resolve()): sha256(x) for x in argv
              if Path(x).suffix in {".v", ".sv"} and Path(x).is_file()}
    result = run_command(argv, ROOT, args.out / "lint.log", 300)
    result.update(scope="SIMULATION_ONLY digital lint; no SVA/formal/STA waiver", reviews_sha256=sha256(args.reviews),
                  source_sha256=before)
    try:
        if result["exit_code"]:
            raise EvidenceError(f"lint command exit={result['exit_code']}")
        if any(not Path(p).is_file() or sha256(p) != h for p, h in before.items()):
            raise EvidenceError("source changed during lint")
        result["reviewed_warnings"] = audit((args.out / "lint.log").read_text(), reviews, argv=argv)
        result["status"] = "PASS"
    except (EvidenceError, OSError) as exc:
        result.update(status="FAIL", reason=str(exc))
    write_json(args.out / "lint.json", result)
    print(f"Lint {result['status']}: {args.out / 'lint.json'}; {result.get('reason', 'all remaining warnings explicitly reviewed')}")
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (EvidenceError, OSError, ValueError) as exc:
        print(f"FAIL: {exc}")
        raise SystemExit(1)
