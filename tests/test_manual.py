"""The binder: section rules, staleness by git, badgers, and the PDF build."""

import itertools
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

from workforce.manual import badgers
from workforce.manual.binder import OutOfBadgersError, assign_badgers, build, check
from workforce.manual.sections import Section, SectionError, load, problems

REPO = Path(__file__).parents[1]
EXAMPLE = REPO / "manual" / "sections" / "02-roles.toml"


def example() -> dict:
    return tomllib.loads(EXAMPLE.read_text())


def test_every_section_in_the_repository_keeps_the_rules():
    for report in check(REPO):
        assert report.problems == [], report.path.name


def test_the_rules_refuse_padding_pr_numbers_and_missing_explanations():
    data = example()
    data["about"] = "word " * 140
    data["parts"][0]["intro"] = ""
    data["done"].append("Fixed in PR #61")
    data["colour"] = "pink"
    found = problems(Section.model_validate(data), REPO)

    assert any("About is 140 words" in p for p in found)
    assert any("needs a short explanation" in p for p in found)
    assert any("pull request numbers" in p for p in found)
    assert any("not one of" in p for p in found)


def test_a_section_must_cover_real_files_and_show_real_figures():
    data = example()
    data["covers"] = ["src/workforce/nowhere.py"]
    data["parts"][0]["figure"] = "missing.svg"
    found = problems(Section.model_validate(data), REPO)

    assert any("does not exist" in p for p in found)
    assert any("not in manual/figures" in p for p in found)


def test_a_field_after_a_table_header_gets_a_plain_hint(tmp_path):
    text = EXAMPLE.read_text()
    done = text[text.index("done = [") : text.index("]\n", text.index("done = [")) + 2]
    wrong = tmp_path / "02-roles.toml"
    wrong.write_text(
        text.replace(done, "")
        + "\n[[parts]]\nkind = 'list'\nheading = 'x'\nintro = 'y'\nitems = []\n"
        + done
    )
    with pytest.raises(SectionError, match="must come before the first"):
        load(wrong)


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), "-c", "user.email=t@t", "-c", "user.name=t", *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()  # fmt: skip


def small_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "manual" / "sections").mkdir(parents=True)
    shutil.copytree(REPO / "manual" / "figures", root / "manual" / "figures")
    badgers.write_all(root / "manual" / "badgers")
    for path in example()["covers"]:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text("one\n")
    git(root, "init", "-q")
    git(root, "add", ".")
    git(root, "commit", "-qm", "start")
    text = EXAMPLE.read_text()
    reviewed = text[text.index("reviewed_at") : text.index("\n", text.index("reviewed_at"))]
    text = text.replace(reviewed, f'reviewed_at = "{git(root, "rev-parse", "HEAD")}"')
    (root / "manual" / "sections" / "02-roles.toml").write_text(text.replace('badger = "01"\n', ""))
    return root


def test_a_section_needs_revisiting_once_the_code_it_covers_changes(tmp_path):
    root = small_repo(tmp_path)
    assert check(root)[0].fresh.current

    (root / "src/workforce/routing.py").write_text("two\n")
    git(root, "commit", "-qam", "Route by load")
    (root / "README.md").write_text("not covered\n")
    git(root, "add", ".")
    git(root, "commit", "-qm", "Unrelated")

    fresh = check(root)[0].fresh
    assert not fresh.current
    assert [line.split(" ", 1)[1] for line in fresh.changes] == ["Route by load"]


def test_each_section_gets_its_own_badger_and_running_out_is_reported(tmp_path):
    root = small_repo(tmp_path)
    assign_badgers(root, check(root))
    assert 'badger = "01"' in (root / "manual/sections/02-roles.toml").read_text()

    second = (root / "manual/sections/02-roles.toml").read_text()
    second = second.replace("number = 2", "number = 3").replace('badger = "01"\n', "")
    (root / "manual/sections/03-more.toml").write_text(second)
    for path in (root / "manual" / "badgers").glob("*.svg"):
        if path.stem != "01":
            path.unlink()
    with pytest.raises(OutOfBadgersError):
        assign_badgers(root, check(root))


def test_twenty_medallions_neighbours_never_match():
    made = badgers.variants()
    assert len(made) == badgers.COUNT == 20
    assert all(a != b for a, b in itertools.pairwise(made))


def test_the_binder_builds_to_a_pdf(tmp_path):
    pytest.importorskip("weasyprint")
    root = small_repo(tmp_path)
    out = build(root)
    assert out.read_bytes().startswith(b"%PDF")


def test_a_section_that_breaks_a_rule_stops_the_build(tmp_path):
    root = small_repo(tmp_path)
    path = root / "manual/sections/02-roles.toml"
    path.write_text(path.read_text().replace('colour = "sage"', 'colour = "pink"'))
    with pytest.raises(SectionError, match="was not built"):
        build(root)
