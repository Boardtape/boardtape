# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""scripts/check_pins.py (CI lint's pin check): heredocs and BuildKit pins."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="module")
def pins() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_pins", ROOT / "scripts" / "check_pins.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("check_pins", module)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def dockerfile() -> str:
    """The real Dockerfile, which the pin check must accept as it is."""
    return (ROOT / "deploy" / "docker" / "Dockerfile").read_text(encoding="utf-8")


def test_real_dockerfile_passes(pins: ModuleType, dockerfile: str) -> None:
    assert pins.dockerfile_pins(dockerfile) == []


@pytest.mark.parametrize(
    "heredoc",
    [
        # A Python heredoc: `from json import dumps` is not a FROM instruction.
        "RUN python3 - <<'PY'\nfrom json import dumps\nprint(dumps({}))\nPY\n",
        # A shell heredoc mentioning COPY --from=<not a stage>.
        "RUN <<EOF\necho 'COPY --from=x /a /b'\nCOPY --from=x /a /b\nFROM alpine\nEOF\n",
        # <<- strips leading tabs from the terminator; quoted delimiters.
        'RUN <<-"SCRIPT"\n\tfrom os import sep\n\tSCRIPT\n',
        # Two heredocs on one instruction, bodies in order.
        "COPY <<A <<B /dst/\nfrom a import b\nA\nFROM c\nB\n",
        # A heredoc after a continuation line.
        "RUN true \\\n && python3 - <<PY\nfrom x import y\nPY\n",
    ],
)
def test_heredoc_bodies_are_not_instructions(
    pins: ModuleType, dockerfile: str, heredoc: str
) -> None:
    assert pins.dockerfile_pins(dockerfile + heredoc) == []


def test_instructions_after_a_heredoc_are_still_checked(pins: ModuleType, dockerfile: str) -> None:
    text = dockerfile + "RUN <<EOF\ntrue\nEOF\nFROM alpine:3 AS late\nCOPY --from=busybox / /\n"
    errors = pins.dockerfile_pins(text)
    assert any("FROM alpine:3 is not pinned" in e for e in errors), errors
    assert any("from=busybox" in e for e in errors), errors


def test_unterminated_heredoc_hides_nothing(pins: ModuleType, dockerfile: str) -> None:
    # Inside quotes, "<<EOF" is no heredoc; the FROM below must still be seen.
    text = dockerfile + "RUN echo '<<EOF'\nFROM alpine:3\n"
    assert any("FROM alpine:3 is not pinned" in e for e in pins.dockerfile_pins(text))


def test_here_string_is_not_a_heredoc(pins: ModuleType) -> None:
    text = "RUN cat <<<word\nFROM alpine:3\n"
    assert "FROM alpine:3" in pins.strip_heredocs(text)


@pytest.mark.parametrize(
    "first_line",
    [
        "# syntax=docker/dockerfile:1",
        "# syntax=docker/dockerfile:1.29.0",
        "# syntax=example/frontend:1@sha256:" + "0" * 64,
        "# SPDX-FileCopyrightText: no syntax line",
    ],
)
def test_syntax_directive_must_be_pinned(
    pins: ModuleType, dockerfile: str, first_line: str
) -> None:
    text = first_line + "\n" + dockerfile.split("\n", 1)[1]
    assert any("line 1 must be # syntax=" in e for e in pins.dockerfile_pins(text))


BUILDKIT = "moby/buildkit:v1.2.3@sha256:" + "a" * 64
SCANNER = "docker/buildkit-syft-scanner:1.2.3@sha256:" + "b" * 64
STEP = """    steps:
      - uses: docker/setup-buildx-action@0123 # v4
        with:
          driver-opts: image={buildkit}
      - uses: docker/build-push-action@4567 # v7
        with:
          sbom: {sbom}
"""


def workflow(buildkit: str = BUILDKIT, sbom: str = f"generator={SCANNER}") -> str:
    return "jobs:\n  a:\n    runs-on: ubuntu-24.04\n" + STEP.format(buildkit=buildkit, sbom=sbom)


def test_real_workflows_pass(pins: ModuleType) -> None:
    files = {
        p.name: p.read_text(encoding="utf-8") for p in (ROOT / ".github/workflows").glob("*.yml")
    }
    assert pins.workflow_pins(files) == []


def test_pinned_workflow_passes(pins: ModuleType) -> None:
    assert pins.workflow_pins({"a.yml": workflow(), "b.yml": workflow()}) == []


def test_setup_buildx_without_pinned_buildkit_fails(pins: ModuleType) -> None:
    bare = "    steps:\n      - uses: docker/setup-buildx-action@0123 # v4\n"
    assert pins.workflow_pins({"a.yml": bare})
    assert pins.workflow_pins({"a.yml": workflow(buildkit="moby/buildkit:buildx-stable-1")})


@pytest.mark.parametrize(
    "sbom", ["true", "generator=docker/buildkit-syft-scanner:stable-1", "generator=other@x"]
)
def test_unpinned_sbom_generator_fails(pins: ModuleType, sbom: str) -> None:
    assert pins.workflow_pins({"a.yml": workflow(sbom=sbom)})


def test_buildkit_pins_must_agree(pins: ModuleType) -> None:
    other = "moby/buildkit:v1.2.4@sha256:" + "c" * 64
    errors = pins.workflow_pins({"a.yml": workflow(), "b.yml": workflow(buildkit=other)})
    assert any("more than one moby/buildkit pin" in e for e in errors), errors


def test_runner_labels_must_name_one_ubuntu_release(pins: ModuleType) -> None:
    matrix = "      matrix:\n        include:\n          - runner: ubuntu-26.04-arm\n"
    errors = pins.workflow_pins({"a.yml": workflow() + matrix})
    assert any("mix Ubuntu runner releases" in e for e in errors), errors
    same = "      matrix:\n        include:\n          - runner: ubuntu-24.04-arm\n"
    assert pins.workflow_pins({"a.yml": workflow() + same}) == []
    assert pins.workflow_pins({"a.yml": workflow().replace("ubuntu-24.04", "ubuntu-latest")})


PG = "postgres:17@sha256:" + "d" * 64


def services(image: str) -> str:
    expression = f"${{{{ matrix.db == 'postgres' && '{image}' || '' }}}}"
    return f"      postgres:\n        image: {expression}\n"


def test_postgres_service_image_must_be_pinned(pins: ModuleType) -> None:
    assert pins.workflow_pins({"a.yml": workflow() + services(PG)}) == []
    errors = pins.workflow_pins({"a.yml": workflow() + services("postgres:17")})
    assert any("postgres:17 is not postgres:<tag>@sha256" in e for e in errors), errors


def test_postgres_pins_must_agree(pins: ModuleType) -> None:
    other = "postgres:17@sha256:" + "e" * 64
    errors = pins.workflow_pins({"a.yml": workflow() + services(PG) + services(other)})
    assert any("more than one postgres pin" in e for e in errors), errors


PNPM = "pnpm@12.26.0+sha512." + "f" * 128


@pytest.mark.parametrize(
    "manifest",
    [
        '{"packageManager": "pnpm@12.26.0"}',
        '{"packageManager": "pnpm@12.26.0+sha256.' + "f" * 64 + '"}',
        '{"packageManager": "pnpm@^12.0.0+sha512.' + "f" * 128 + '"}',
        "{}",
        "[]",
        "not json",
    ],
)
def test_package_manager_needs_a_sha512(pins: ModuleType, manifest: str) -> None:
    assert pins.package_manager_pin(manifest)


def test_package_manager_with_sha512_passes(pins: ModuleType) -> None:
    assert pins.package_manager_pin(f'{{"packageManager": "{PNPM}"}}') == []


def test_real_package_manager_is_pinned(pins: ModuleType) -> None:
    text = (ROOT / "web" / "package.json").read_text(encoding="utf-8")
    assert pins.package_manager_pin(text) == []


def test_package_manager_error_names_the_file(pins: ModuleType) -> None:
    assert pins.package_manager_pin("{}", "e2e/package.json")[0].startswith("e2e/package.json:")


def test_e2e_package_manager_matching_web_passes(pins: ModuleType) -> None:
    manifest = f'{{"packageManager": "{PNPM}"}}'
    assert pins.package_managers_agree(manifest, manifest) == []


def test_e2e_package_manager_must_match_web(pins: ModuleType) -> None:
    other = PNPM.replace(PNPM.split("+")[0], "pnpm@0.0.1")
    errors = pins.package_managers_agree(
        f'{{"packageManager": "{PNPM}"}}', f'{{"packageManager": "{other}"}}'
    )
    assert errors and "differs from web/package.json" in errors[0]


@pytest.mark.parametrize("manifest", ['{"packageManager": "pnpm@12.26.0"}', "{}", "not json"])
def test_e2e_package_manager_needs_a_sha512(pins: ModuleType, manifest: str) -> None:
    errors = pins.package_managers_agree(f'{{"packageManager": "{PNPM}"}}', manifest)
    assert errors == [errors[0]] and errors[0].startswith("e2e/package.json:")


def test_real_e2e_package_manager_matches_web(pins: ModuleType) -> None:
    web = (ROOT / "web" / "package.json").read_text(encoding="utf-8")
    e2e = (ROOT / "e2e" / "package.json").read_text(encoding="utf-8")
    assert pins.package_managers_agree(web, e2e) == []


@pytest.mark.parametrize(
    ("pep440", "semver"),
    [
        ("0.1.0", "0.1.0"),
        ("0.1.0a1", "0.1.0-alpha.1"),
        ("1.2.3b2", "1.2.3-beta.2"),
        ("1.0.0rc1", "1.0.0-rc.1"),
        ("0.1.0.dev0", "0.1.0-dev.0"),
        ("0.2.0a1.dev3", "0.2.0-alpha.1.dev.3"),
        ("1.0.0.post1", None),
        ("1.0", None),
    ],
)
def test_semver_spelling(pins: ModuleType, pep440: str, semver: str | None) -> None:
    assert pins.semver(pep440) == semver


def test_web_version_follows_the_server(pins: ModuleType) -> None:
    assert pins.web_version("0.1.0a1", '{"version": "0.1.0-alpha.1"}') == []
    assert pins.web_version("0.1.0a1", '{"version": "0.1.0-dev.0"}')
    assert pins.web_version("1.0.0.post1", '{"version": "1.0.0"}')


def test_compose_example_names_the_release(pins: ModuleType) -> None:
    assert pins.compose_version("0.1.0a1", "0.1.0a1") == []
    assert pins.compose_version("0.1.0a1", "latest")
    assert pins.compose_version("0.1.0a2", "0.1.0a1")
    # Between releases the tree is a development version, never published.
    assert pins.compose_version("0.1.0.dev0", "0.1.0a1") == []


@pytest.mark.parametrize(
    ("tag", "ok"),
    [
        ("2.0.2-deno@sha256:" + "a" * 64, True),
        ("2.0.2@sha256:" + "a" * 64, False),  # bare tags are the Node image
        ("2.0.2-node@sha256:" + "a" * 64, False),
        ("deno@sha256:" + "a" * 64, False),  # moving tag
        ("2.0.2-deno", False),
        ("2.0.2-deno@sha256:" + "a" * 63, False),
    ],
)
def test_sidecar_tag_is_an_exact_deno_release(pins: ModuleType, tag: str, ok: bool) -> None:
    assert bool(pins.SIDECAR_TAG.fullmatch(tag)) is ok


DIGEST = "@sha256:" + "a" * 64


@pytest.mark.parametrize(
    ("tag", "plugin", "problem"),
    [
        ("1.2.3-deno" + DIGEST, "1.2.0", None),
        ("1.2.3-deno" + DIGEST, None, None),  # uv.lock lacks it: reported elsewhere
        ("2.0.0-deno" + DIGEST, "1.2.0", "major differs"),
        ("1.2.3" + DIGEST, "1.2.0", "is not X.Y.Z-deno"),  # bare: the Node image
        ("1.2.3-deno", "1.2.0", "is not X.Y.Z-deno"),  # no digest
        ("latest", "1.2.0", "is not X.Y.Z-deno"),  # no major: reported, not raised
        ("1.2.3-deno@sha256:" + "A" * 64, "1.2.0", "is not X.Y.Z-deno"),
        ("\u0661.2.3-deno" + DIGEST, "1.2.0", "is not X.Y.Z-deno"),  # ASCII digits only
    ],
)
def test_sidecar_tag(pins: ModuleType, tag: str, plugin: str | None, problem: str | None) -> None:
    errors = pins.sidecar_tag_errors(tag, plugin)
    if problem is None:
        assert errors == []
    else:
        assert len(errors) == 1 and problem in errors[0]


def test_real_renovate_uv_constraint_matches_required_version(pins: ModuleType) -> None:
    required = pins.toml("pyproject.toml")["tool"]["uv"]["required-version"]
    renovate = (ROOT / "renovate.json").read_text(encoding="utf-8")
    assert pins.renovate_uv_constraint(renovate, required.removeprefix("==")) == []


@pytest.mark.parametrize(
    ("renovate", "problem"),
    [
        ('{"constraints": {"uv": "==1.2.3"}}', None),
        ('{"constraints": {"uv": "==1.2.4"}}', "expected"),  # drifted from required-version
        ('{"constraints": {"uv": "1.2.3"}}', "expected"),  # a range, not an exact pin
        ('{"constraints": {"python": "==3.12"}}', "expected"),  # no uv constraint
        ("{}", "expected"),
        ("[]", "not a JSON object"),
        ("{", "not a JSON object"),
    ],
)
def test_renovate_uv_constraint(pins: ModuleType, renovate: str, problem: str | None) -> None:
    errors = pins.renovate_uv_constraint(renovate, "1.2.3")
    if problem is None:
        assert errors == []
    else:
        assert len(errors) == 1 and problem in errors[0]
