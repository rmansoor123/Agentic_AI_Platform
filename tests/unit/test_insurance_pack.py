"""The second pack's tool server: a policyholder sees their own claims only."""

import pytest
from claims_mcp import main as server
from common.auth import Claims
from common.errors import PlatformError
from mcp_kit.server import Call


def by(customer, dry_run=False):
    return Call(
        Claims(sub="usr_x", org_id="org_harbor", subtenant_id=customer, roles=[], dry_run=dry_run), "t"
    )


@pytest.mark.req("PACK-F04")
async def test_a_policyholder_sees_only_their_own_claims():
    seen = (await server.find_claims({}, by("pol_noah")))["claims"]
    assert [c["claim_id"] for c in seen] == ["CLM-3310"] and "reserve_usd" not in seen[0]
    for claim, who in (
        ("CLM-3310", "pol_ines"),
        ("CLM-9999", "pol_ines"),
        ("CLM-2041", None),
        ("CLM-2041", "mer_x"),
    ):
        with pytest.raises(PlatformError, match="no such claim"):
            await server.get_claim({"claim_id": claim}, by(who))
    assert (await server.get_claim({"claim_id": "CLM-2041"}, by("mer_ev_1", dry_run=True)))["status"]
