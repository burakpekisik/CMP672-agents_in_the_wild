import pytest

from agents_in_the_wild.heuristics.build_ci import classify_path, match_path


@pytest.mark.parametrize(
    "path, expected",
    [
        ("pom.xml", "build"),
        ("module-a/sub/pom.xml", "build"),  # pom.xml in a sub-module
        (".github/workflows/ci.yml", "ci"),
        ("build.gradle.kts", "build"),
        ("app/build.gradle", "build"),
        ("gradle/libs.versions.toml", "build"),
        ("gradle/wrapper/gradle-wrapper.properties", "build"),
        (".mvn/wrapper/maven-wrapper.properties", "build"),
        ("go.mod", "build"),
        ("tools/go.work", "build"),
        ("Makefile", "build"),
        ("scripts/common.mk", "build"),
        ("Dockerfile", "build"),
        ("deploy/Dockerfile.prod", "build"),
        ("api.Dockerfile", "build"),
        ("docker-compose.override.yml", "build"),
        (".github/actions/setup/action.yml", "ci"),
        (".circleci/config.yml", "ci"),
        ("Jenkinsfile", "ci"),
        ("docs/Makefile.md", None),
        ("go.sum", None),
        ("sub/go.sum", None),
        ("src/main/java/App.java", None),
        ("docs/.github/workflows/x.yml", None),  # workflows only at the root
        ("gradle/libs.versions.toml.bak", None),
    ],
)
def test_classify_path(path, expected):
    assert classify_path(path) == expected


@pytest.mark.parametrize("path", ["gradlew", "mvnw.cmd", ".goreleaser.yaml", "compose.yaml"])
def test_extension_patterns_flagged(path):
    hits = match_path(path)
    assert hits and all(h.extension for h in hits)


def test_paper_patterns_not_flagged_as_extension():
    assert not any(h.extension for h in match_path("pom.xml"))
