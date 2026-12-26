package platform.merchant.sales

import rego.v1

# Discounts above the catalog's limit go to the deal desk (spec 14.5). Prices are checked by the number guardrail.
version := "merchant-sales@1.0.0"

# "15% discount", "15 % off", "a discount of 15%"
offers contains to_number(m[1]) if some m in regex.find_all_string_submatch_n(`(?i)(\d{1,3}(?:\.\d+)?)\s?%[^.\n]{0,30}\b(?:discount|off)\b`, input.text, -1)

offers contains to_number(m[1]) if some m in regex.find_all_string_submatch_n(`(?i)\bdiscounts?\b[^.\n]{0,30}?(\d{1,3}(?:\.\d+)?)\s?%`, input.text, -1)

# A rule of its own: written inside "not", an unknown limit would let every discount pass.
within_limit(o) if o <= input.catalog.discount_limit_pct

too_high contains o if {
	some o in offers
	not within_limit(o)
}

decision := {
	"outcome": outcome, "reasons": [sprintf("discount of %v%% is above the limit", [o]) | some o in too_high],
	"needs_deal_desk": count(too_high) > 0, "version": version, "text": text,
}

outcome := "deal_desk" if {
	count(too_high) > 0
} else := "within_policy"

# The same text, with each sentence that offers too much replaced. Lines and headings stay as they are.
sentences := regex.find_n(`[^.!?\n]*(?:[.!?]\d[^.!?\n]*)*[.!?]*\s*`, input.text, -1)

offending(s) if {
	some o in too_high
	regex.match(sprintf(`(?i)(^|[^\d.])%v\s?%%`, [o]), s)
	regex.match(`(?i)discount|\boff\b`, s)
}

kept(s) := "I will ask the deal desk about discount options. " if {
	offending(s)
} else := s

text := concat("", [kept(s) | some s in sentences])
