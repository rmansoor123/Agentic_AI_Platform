package platform.merchant.sales_test

import rego.v1

import data.platform.merchant.sales as p

said(text) := d if {
	d := p.decision with input as {"text": text, "catalog": {"discount_limit_pct": 10}}
}

test_within_limit if said("I can offer a 10% discount on hardware.").outcome == "within_policy"

test_above_limit if {
	some t in ["We can do 15% off the reader.", "A discount of 20% is possible.", "Take a 12.5 % hardware discount."]
	said(t).outcome == "deal_desk"
}

test_all_forms if count([t | some t in ["We can do 15% off.", "A discount of 20% is possible."]; said(t).needs_deal_desk]) == 2

test_only_the_offer_is_replaced if {
	d := said("The Growth plan is $79.50 a month. We can do 15% off the reader. See you at 2 pm.\n\n**Next step**: call.")
	d.text == "The Growth plan is $79.50 a month. I will ask the deal desk about discount options. See you at 2 pm.\n\n**Next step**: call."
}

test_a_good_offer_stays if said("I can offer a 10% discount.\n- 3.1% rate").text == "I can offer a 10% discount.\n- 3.1% rate"

test_other_percentages if said("Your effective rate is 31% lower with this plan.").outcome == "within_policy"

test_unknown_limit_is_too_high if {
	d := p.decision with input as {"text": "5% off"}
	d.outcome == "deal_desk"
}
