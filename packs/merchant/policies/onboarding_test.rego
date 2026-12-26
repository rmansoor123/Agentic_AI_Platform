package platform.merchant.onboarding_test

import rego.v1

import data.platform.merchant.onboarding as p

ok(x) := {"outcome": "success", "result": x}

good := {
	"expected_volume_usd": 60000, "risk_band": "low", "website": {"pages": [{"text": "Bread and cakes"}]},
	"verifications": {
		"kyb_verify": ok("active"), "identity_verify": ok("verified"), "bank_account_verify": ok("verified"),
		"tin_match": ok("match"), "sanctions_screen": ok("clear"), "match_list_check": ok("clear"),
		"adverse_media_search": ok("none found"),
	},
}

with_(ops) := d if {
	d := p.decision with input as json.patch(good, ops)
}

test_clean_is_approve if with_([]).outcome == "approve"

test_medium_has_conditions if with_([{"op": "replace", "path": "/risk_band", "value": "medium"}]).outcome == "approve_with_conditions"

test_sanctions_is_forced if {
	d := with_([{"op": "replace", "path": "/verifications/sanctions_screen/result", "value": "hit"}])
	d.outcome == "decline_or_escalate"
	"SANCTIONS_HIT" in d.reasons
}

test_match_is_forced if with_([{"op": "replace", "path": "/verifications/match_list_check/result", "value": "hit"}]).outcome == "decline_or_escalate"

test_restricted_goods_need_a_person if {
	d := with_([{"op": "replace", "path": "/website/pages/0/text", "value": "Tacos. Vape pens and e-liquid"}])
	d.outcome == "manual_review"
	d.restricted_categories == ["vape"]
	d.reserve_pct == 15
}

test_a_check_that_did_not_run_is_not_passed if {
	d := with_([{"op": "replace", "path": "/verifications/sanctions_screen", "value": {"outcome": "unavailable"}}])
	d.outcome == "manual_review"
	d.open_checks == ["sanctions_screen"]
}

test_nothing_known_is_never_approved if {
	d := p.decision with input as {"expected_volume_usd": 1}
	d.outcome == "manual_review"
	"HIGH_RISK_SCORE" in d.reasons
	"WEBSITE_NOT_REVIEWED" in d.reasons
}

test_large_volume_needs_two_people if {
	with_([{"op": "replace", "path": "/expected_volume_usd", "value": 300000}]).second_level
	not with_([]).second_level
}

test_a_hit_is_not_also_an_open_check if {
	d := p.decision with input as {"verifications": {"sanctions_screen": {"outcome": "success", "result": "hit"}}, "website": {"pages": []}, "risk_band": "low", "expected_volume_usd": 1}
	not "sanctions_screen" in d.open_checks
	"kyb_verify" in d.open_checks
}
