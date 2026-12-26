package platform.merchant.onboarding

import rego.v1

# Underwriting rules (spec 14.5). A person decides every case; these limit what the agent may recommend to that person.
version := "merchant-onboarding@1.0.0"

restricted := {"vape": "vap(e|es|ing)|e-liquid", "weapons": "firearms?|ammunition", "gambling": "casino|betting", "adult": "adult (content|toys)"}

reserve := {"min_pct": 5, "max_pct": 15}

v := input.verifications

passed := {
	"kyb_verify": "active", "identity_verify": "verified", "bank_account_verify": "verified", "tin_match": "match",
	"sanctions_screen": "clear", "match_list_check": "clear", "adverse_media_search": "none found",
}

# Negated helpers: a check that did not run or gave no result counts as not passed.
clear(check) if {
	v[check].outcome == "success"
	v[check].result == passed[check]
}

open contains check if {
	some check, _ in passed
	not clear(check)
	not hit(check)
}

# A hit is an answer, not an open check. It has a reason code of its own.
hit(check) if v[check].result == "hit"

categories contains name if {
	some name, pattern in restricted
	some page in input.website.pages
	regex.match(sprintf("(?i)\\b(%s)\\b", [pattern]), page.text)
}

forced contains "SANCTIONS_HIT" if v.sanctions_screen.result == "hit"

forced contains "MATCH_LISTED" if v.match_list_check.result == "hit"

website_read if count(input.website.pages) > 0

reasons contains r if some r in forced

reasons contains "RESTRICTED_CATEGORY" if count(categories) > 0

reasons contains "OPEN_VERIFICATION" if count(open) > 0

reasons contains "WEBSITE_NOT_REVIEWED" if not website_read

acceptable_risk if input.risk_band in {"low", "medium"}

reasons contains "HIGH_RISK_SCORE" if not acceptable_risk

outcome := "decline_or_escalate" if {
	count(forced) > 0
} else := "manual_review" if {
	count(reasons) > 0
} else := "approve_with_conditions" if {
	input.risk_band == "medium"
} else := "approve"

# Two people for large volumes.
second_level if input.expected_volume_usd > 250000

default second_level := false

decision := {
	"outcome": outcome,
	"reasons": sort([r | some r in reasons]),
	"restricted_categories": sort([c | some c in categories]),
	"open_checks": sort([c | some c in open]),
	"reserve_pct": reserve_pct,
	"volume_cap_usd": input.expected_volume_usd * 1.5,
	"second_level": second_level,
	"version": version,
}

reserve_pct := reserve.max_pct if {
	count(reasons) > 0
} else := reserve.min_pct
