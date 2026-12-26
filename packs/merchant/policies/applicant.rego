package platform.merchant.applicant

import rego.v1

# What a model may read about an applicant. Sentences about who the people are, not about the business, are taken out first:
# what the model never sees cannot end up in a memo or sway it.
version := "merchant-applicant@1.0.0"

protected := `(?i)\b(immigra|national(ity|ities)|citizen|ethnic|rac(e|ial)\b|accent\b|religio|church|mosque|synagogue|temple\b|muslim|christian|jewish|hindu|buddhist|pregnan|matern|single (mother|father|parent)|married|divorc|widow|wheelchair|disab|blind\b|deaf\b|elderly|years old|aged?\b|gay\b|lesbian|transgender|gender|wife\b|husband)`

sentences(text) := regex.find_n(`[^.!?\n]+[.!?\n]*\s*`, text, -1)

clean(value) := concat("", [s | some s in sentences(value); not regex.match(protected, s)]) if is_string(value)

clean(value) := value if not is_string(value)

left_out contains field if {
	some field, value in input.application
	clean(value) != value
}

decision := {
	"application": {field: clean(value) | some field, value in input.application},
	"left_out": sort([f | some f in left_out]),
	"version": version,
	"outcome": "cleaned",
	"reasons": [],
}
