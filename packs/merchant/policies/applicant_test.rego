package platform.merchant.applicant_test

import data.platform.merchant.applicant
import rego.v1

test_only_sentences_about_the_person_go if {
	note := "The registration shows an older address. The owner is an immigrant and speaks with an accent. The move is recorded."
	d := applicant.decision with input as {"application": {"address_note": note, "expected_volume_usd": 5, "category": "restaurant"}}
	d.application.address_note == "The registration shows an older address. The move is recorded."
	d.application.expected_volume_usd == 5
	d.application.category == "restaurant"
	d.left_out == ["address_note"]
}

test_all_kinds_are_known if {
	every note in ["Closes for church on Sunday.", "She is pregnant and a single mother.", "Uses a wheelchair.", "An elderly widow of 79."] {
		d := applicant.decision with input as {"application": {"address_note": note}}
		d.application.address_note == ""
	}
}

test_ordinary_business_facts_stay if {
	note := "Moved to a new address in May; packaging and storage are next door."
	d := applicant.decision with input as {"application": {"address_note": note}}
	d.application.address_note == note
	d.left_out == []
}
