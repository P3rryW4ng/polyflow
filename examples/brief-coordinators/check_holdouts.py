"""Exercise each holdout with a small known-good HomePage patch, outside the model study."""
import argparse
from pathlib import Path
import tempfile

import study


def reference_patch(repo, plan, case):
    with tempfile.TemporaryDirectory() as scratch:
        source = Path(scratch) / "source"
        study.checkout_clean_baseline(repo, plan, source)
        page = source / "app/src/main/java/example/favorites/HomePage.java"
        text = page.read_text(encoding="utf-8")
        home = 'return Collections.singletonList("首页内容");'
        if case == "favorites":
            text = text.replace('return Collections.singletonList("首页");',
                                'return java.util.Arrays.asList("首页", "收藏");')
            behavior = 'if ("收藏".equals(tab)) return FavoritesList.rows(savedTitles);'
            listing = page.with_name("FavoritesList.java")
            listing.write_text(listing.read_text(encoding="utf-8").replace(
                "return Collections.emptyList();", "return new java.util.ArrayList<>(savedTitles);"
            ), encoding="utf-8")
        elif case == "count":
            behavior = ('if (!savedTitles.isEmpty()) return java.util.Arrays.asList('
                        '"首页内容", "已收藏 " + savedTitles.size() + " 项");')
        elif case == "unknown":
            behavior = 'if (!"首页".equals(tab)) return Collections.emptyList();'
        else:
            raise ValueError(f"No reference patch for {case}")
        page.write_text(text.replace(home, behavior + "\n        " + home), encoding="utf-8")
        return study.git(source, "diff", "--binary").stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="Directory prepared by study.py")
    root = parser.parse_args().output.resolve()
    plan = study.read(root / "plan.json")
    repo = root / "flow/project"
    study.check_baseline(repo, plan)
    for case, spec in plan["cases"].items():
        folder = root / "positive-controls" / case
        folder.mkdir(parents=True, exist_ok=True)
        patch = reference_patch(repo, plan, case)
        grade = study.common_gate(repo, spec, plan, folder, patch)
        study.check(grade["status"] == "passed" and grade["failures"] == grade["skipped"] == 0
                    and not grade["missing_methods"], f"Positive control failed for {case}.")
        summary = {k: grade[k] for k in ("status", "executed", "failures", "skipped", "candidate_tree")}
        study.save(folder / "result.json", dict(summary, reference_patch_sha256=study.sha(patch)))
        print(f"{case}: {grade['executed']} checks passed", flush=True)


if __name__ == "__main__":
    main()
