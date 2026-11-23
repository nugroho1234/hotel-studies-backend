import pytest

from hotel_study.config import ROOT, load_config
from hotel_study.llm_stage import INSTR

DOC = ROOT.parent / "prompts.md"


@pytest.mark.skipif(not DOC.exists(), reason="prompts.md lives outside the repo and is absent here")
def test_prompts_md_matches_code():
    text = DOC.read_text()
    for k, v in INSTR.items():
        assert v in text, f"prompts.md is out of date: INSTR[{k!r}]"
    assert f"- Prompt version: {load_config()['llm_stage']['prompt_version']}" in text.splitlines()
