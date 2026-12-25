"""Run the credential-free Studio release preflight with a virtual clock."""

import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).parents[1] / ".github/workflows/studio-release.yml"
FAKES = r"""
elapsed=0
sleep() { elapsed=$((elapsed + $1)); SECONDS=$elapsed; }
gh() {
    case "$2" in
        repos/org/studio/commits/main)
            if [[ "$CASE" == moved && $SECONDS -ge 30 ]]; then echo changed; else echo abc; fi ;;
        *'head_sha=abc&branch=main&'*) ;;
        *) exit 7 ;;
    esac
    case "$2" in
        */commits/main) ;;
        */ci.yml/*)
            if (( SECONDS < 1100 )); then echo in_progress; else echo success; fi ;;
        */studio-cloud.yml/*)
            case "$CASE" in
                slow) if (( SECONDS < 1200 )); then echo queued; else echo success; fi ;;
                moved) echo success ;;
                *) echo "$CASE" ;;
            esac ;;
        *) exit 8 ;;
    esac
}
trap 'echo elapsed=$elapsed' EXIT
"""


def preflight(case: str, mode: str = "Deploy") -> subprocess.CompletedProcess[str]:
    job = yaml.safe_load(WORKFLOW.read_text())["jobs"]["release"]
    step = job["steps"][0]
    assert step["name"] == "Check the exact main revision"
    assert job["timeout-minutes"] >= 60
    return subprocess.run(
        ["/bin/bash", "-c", FAKES + step["run"]],
        env={"MODE": mode, "CASE": case, "GITHUB_REPOSITORY": "org/studio", "GITHUB_SHA": "abc"},
        text=True,
        capture_output=True,
        timeout=10,
    )


def test_both_runs_can_finish_after_the_old_timeout():
    result = preflight("slow")
    assert result.returncode == 0, result
    assert result.stdout.strip() == "elapsed=1200"


@pytest.mark.parametrize(
    ("case", "message"),
    [
        ("failure", "studio-cloud.yml did not pass"),
        ("cancelled", "studio-cloud.yml did not pass"),
        ("missing", "Run studio-cloud.yml"),
        ("waiting", "Timed out waiting for studio-cloud.yml"),
        ("moved", "Main moved"),
    ],
)
def test_release_refuses_unverified_or_stale_commits(case, message):
    result = preflight(case)
    assert result.returncode != 0
    assert message in result.stdout
    if case == "moved":
        assert result.stdout.strip().endswith("elapsed=30")


def test_read_only_verification_checks_main_without_waiting_for_builds():
    result = preflight("failure", mode="Verify")
    assert result.returncode == 0
    assert "elapsed=0" in result.stdout
