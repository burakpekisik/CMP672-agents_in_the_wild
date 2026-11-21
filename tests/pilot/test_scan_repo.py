from agents_in_the_wild.common.git import git
from agents_in_the_wild.pilot.scan.scan_repo import commit_details


def test_merge_paths_are_diffed_against_first_parent(tmp_path):
    def run(*args):
        return git(list(args), cwd=tmp_path).strip()

    run("init", "-b", "main")
    run("config", "user.name", "Pilot Test")
    run("config", "user.email", "pilot@example.test")
    run("commit", "--allow-empty", "-m", "Base")
    run("switch", "-c", "topic")
    (tmp_path / "pom.xml").write_text("<project/>\n")
    run("add", "pom.xml")
    run("commit", "-m", "Topic build change")
    run("switch", "main")
    (tmp_path / "README.md").write_text("Main branch documentation\n")
    run("add", "README.md")
    run("commit", "-m", "Update documentation")
    first_parent = run("rev-parse", "HEAD")
    run("merge", "--no-ff", "-m", "Merge topic", "topic")
    merge = run("rev-parse", "HEAD")

    details = commit_details(tmp_path, [first_parent, merge], set())

    assert details[first_parent]["paths"] == ["README.md"]
    assert details[merge]["parent_count"] == 2
    assert details[merge]["paths"] == ["pom.xml"]
