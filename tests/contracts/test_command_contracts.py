"""Contract tests for command .md files.

Verifies that every command has:
- Frontmatter with name and description
- At least one tool reference
"""

import re
from pathlib import Path

import pytest

from tests.conftest import parse_frontmatter

ROOT = Path(__file__).resolve().parents[2]
COMMANDS_DIR = ROOT / "commands"
SKILLS_DIR = ROOT / "skills"
SERVER_TOOLS = set(re.findall(r"^async def (terminalq_\w+)\(", (ROOT / "src/terminalq/server.py").read_text(), re.M))
COMMAND_FILES = sorted(COMMANDS_DIR.glob("*.md")) if COMMANDS_DIR.exists() else []


def _command_ids():
    return [f.stem for f in COMMAND_FILES]


def _load_command(name: str) -> tuple[dict, str]:
    path = COMMANDS_DIR / f"{name}.md"
    text = path.read_text()
    fm, body = parse_frontmatter(text)
    return fm, body


@pytest.fixture(params=_command_ids())
def command(request):
    name = request.param
    fm, body = _load_command(name)
    return {"name": name, "frontmatter": fm, "body": body}


class TestCommandFrontmatter:
    def test_has_name(self, command):
        assert "name" in command["frontmatter"], f"/{command['name']}: missing 'name' in frontmatter"

    def test_has_description(self, command):
        assert "description" in command["frontmatter"], f"/{command['name']}: missing 'description' in frontmatter"


# Commands that are configuration/onboarding and don't invoke MCP tools
NO_TOOL_COMMANDS = {"tq-setup"}
TOOL_COMMANDS = [name for name in _command_ids() if name not in NO_TOOL_COMMANDS]


class TestCommandBody:
    @pytest.mark.parametrize("name", TOOL_COMMANDS)
    def test_has_tool_reference(self, name):
        _, body = _load_command(name)
        refs = re.findall(r"terminalq_\w+", body)
        assert refs, f"/{name}: no tool references (terminalq_*) found"

    @pytest.mark.parametrize("name", sorted(NO_TOOL_COMMANDS))
    def test_no_tool_command_exists(self, name):
        assert name in _command_ids(), f"NO_TOOL_COMMANDS lists /{name}, but commands/{name}.md does not exist"

    @pytest.mark.parametrize("name", sorted(NO_TOOL_COMMANDS))
    def test_no_tool_command_has_no_tool_reference(self, name):
        _, body = _load_command(name)
        refs = re.findall(r"terminalq_\w+", body)
        assert not refs, f"/{name} is listed as a no-tool command but references {sorted(set(refs))}"


@pytest.mark.parametrize(
    "path",
    sorted(COMMAND_FILES) + sorted(SKILLS_DIR.glob("*/SKILL.md")),
    ids=lambda p: p.parent.name if p.name == "SKILL.md" else p.stem,
)
def test_referenced_tools_exist(path):
    """Every terminalq_* tool a command or skill names must be registered by the server."""
    referenced = set(re.findall(r"terminalq_\w+", path.read_text()))
    unknown = referenced - SERVER_TOOLS
    assert not unknown, f"{path.relative_to(ROOT)} references unknown tools: {sorted(unknown)}"


def test_server_tools_discovered():
    assert len(SERVER_TOOLS) >= 30
