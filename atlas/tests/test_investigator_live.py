"""Integration tests for B4: the MCP gateway as a real subprocess, and (opt-in) one tiny
call to the Foundry deployment to prove Entra sign-in and the deployment name.

    atlas/.venv/bin/python -m pytest atlas/tests/test_investigator_live.py -v
    ATLAS_FOUNDRY_INTEGRATION=1 atlas/.venv/bin/python -m pytest atlas/tests/test_investigator_live.py -k foundry -v

The Foundry test costs a fraction of a cent (about 40 input and 5 output tokens).
Needs: the model deployed (B6 guide), ATLAS_FOUNDRY_RESOURCE and ATLAS_MODEL_DEPLOYMENT
in the root .env, `az login`, and a role that may call the deployment.
"""

import os

import pytest

from atlas.common.settings import load_settings

pytestmark = pytest.mark.integration


def test_the_mcp_gateway_lists_and_calls_tools_over_stdio(tmp_path):
    from atlas.agents.gateway import McpGateway
    gateway = McpGateway(extra_env={"ATLAS_AUDIT_DIR": str(tmp_path)})
    try:
        names = {d["name"] for d in gateway.definitions()}
        assert {"knowledge_search", "blocking_chains"} <= names and "log_analytics_query" not in names
        text, is_error = gateway.call("knowledge_search", {"query": "restore test"})
        assert not is_error and '"tool":"knowledge_search"' in text
        text, is_error = gateway.call("index_list", {"database": "master"})
        assert is_error and text.startswith("REFUSED")
    finally:
        gateway.close()


@pytest.mark.skipif(os.environ.get("ATLAS_FOUNDRY_INTEGRATION") != "1",
                    reason="set ATLAS_FOUNDRY_INTEGRATION=1 (one tiny paid call to your Foundry deployment)")
def test_foundry_sign_in_and_deployment():
    from atlas.agents.model import model_client
    from atlas.common.store.cost import cost_usd
    settings = load_settings()
    client = model_client(settings)
    reply = client.create(system="Reply with the single word OK.", messages=[{"role": "user", "content": "Ready?"}],
                          tools=[], max_tokens=5)
    assert reply.text.strip() and reply.usage.input_tokens > 0
    print(f"model {reply.model}, {reply.usage.total_tokens} tokens, "
          f"${cost_usd(settings.model_id, reply.usage, settings.price_multiplier)}")
