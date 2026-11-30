"""Hand-authored, deliberately small fixtures. Never eligible for submission."""
import pytest

from codefoundry.io import cmd, write
from codefoundry.models import Candidate, Config, Implementation, Tests as FeatureTests
from codefoundry.package import build
from codefoundry.repository import Repository


@pytest.fixture
def tiny(tmp_path):
    path = tmp_path / "clone"
    path.mkdir()
    cmd(["git", "init", "-q", "-b", "main", str(path)])
    write(path / "src/click/__init__.py", '"""Tiny test fixture."""\n\ndef render(value):\n    return value\n')
    write(path / "tests/test_old.py", 'from click import render\n\ndef test_old():\n    assert render("hi") == "hi"\n')
    write(path / "docs/index.md", "render returns the supplied text unchanged.\n")
    write(path / "LICENSE.txt", "BSD-3-Clause fixture\n")
    write(path / "pyproject.toml", '[project]\nname="click"\nversion="0.0.1"\nlicense="BSD-3-Clause"\ndescription="fixture"\n[build-system]\nrequires=["flit_core>=3.11,<4"]\nbuild-backend="flit_core.buildapi"\n')
    cmd(["git", "-c", "core.autocrlf=false", "add", "."], cwd=path)
    cmd(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture baseline"], cwd=path)
    repo = Repository(path)
    return repo, repo.inspect("HEAD", "HEAD", True)


@pytest.fixture
def scripted():
    path = "src/click/__init__.py"
    cand = dict(slug="repeat-directive", title="Render a repeat directive", need="Render compact repetitive labels.",
                behavior="Expand a leading repeat marker by duplicating its full payload.", mechanism="Repeat prefix decoding",
                criteria=["A leading twice: duplicates its following payload.", "An empty payload yields empty text."],
                area=[path], complexity="medium", search_terms=["render", "twice:"])
    second = {**cand, "slug": "separator-policy", "mechanism": "Separator escaping", "behavior": "Escape delimiters in groups."}
    tests = dict(source='from click import render\n\ndef test_repeat():\n    assert render("twice:ab") == "abab", "expected doubled text"\n\ndef test_empty():\n    assert render("twice:") == "", "expected empty payload"\n',
                 cases=[dict(node="test_feature.py::test_repeat", missing_message="expected doubled text"),
                        dict(node="test_feature.py::test_empty", missing_message="expected empty payload")])
    impl = dict(edits=[dict(path=path, before="    return value\n", after='    if value.startswith("twice:"):\n        return value[6:] * 2\n    return value\n')],
                mutation=dict(description="Emit only one copy of a nonempty payload", killed_by="test_feature.py::test_repeat",
                              edit=dict(path=path, before="return value[6:] * 2", after="return value[6:] * 1")))
    return dict(plan={"candidates": [cand, second]}, assess=dict(feasible=True, unambiguous=True, novel=True, diverse=True,
                substantive_feature=True, rationale="Fixture render only returns the input unchanged.", upstream_paths=[path]),
                tests=tests, implement=impl, review=dict(aligned=True, behavioral_tests=True, covers_edges=True,
                meaningful_mutation=True, safe=True, rationale="Fixture exercises a nonempty and an empty payload."))


@pytest.fixture
def config():
    return Config.model_validate(dict(provider=dict(kind="fixture", model="scripted fixture"),
             limits=dict(calls=20, tokens=2_000_000, candidate_surplus=1)))


@pytest.fixture
def package(tmp_path, tiny, scripted):
    repo, info = tiny
    pack = tmp_path / "source.pack"
    repo.pack(info["base_commit"], pack)
    out = tmp_path / "task"
    build(out, repo, info, pack, {"passed": ["tests/test_old.py::test_old"], "skipped": []},
          Candidate(**scripted["plan"]["candidates"][0]), FeatureTests(**scripted["tests"]),
          Implementation(**scripted["implement"]), True)
    return out
