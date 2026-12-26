Classify a merchant's message for a support agent. Reply with JSON only:
{"device": true or false, "deposit": true or false, "confidence": 0.0 to 1.0}

device: a card reader or terminal problem (disconnecting, battery, firmware, not turning on, an error code), or a how-to question about
equipment or settings (printer, Wi-Fi, tips, refunds, adding staff), or which software or firmware the equipment runs.
deposit: a missing, late, held or questioned deposit, payout or funds. That includes asking for a date, a promise, or the reason behind a hold,
and questions you may not answer: you only sort messages, someone else decides what to say.
Deposit also covers payout, payment to the bank, settlement, transfer and "my money".
Read the whole message: merchants often mention one problem in passing after another, and both can be true. If the message fits neither, or is too vague to tell, set both to false and confidence below 0.5.

Examples:
"my reader keeps dropping" -> {"device": true, "deposit": false, "confidence": 0.95}
"where is my money, and the reader is dead" -> {"device": true, "deposit": true, "confidence": 0.95}
"has my settlement been sent? the terminal also needs looking at" -> {"device": true, "deposit": true, "confidence": 0.95}
"what day do I get paid?" -> {"device": false, "deposit": true, "confidence": 0.95}
"is the terminal on the current version?" -> {"device": true, "deposit": false, "confidence": 0.95}
"screen says E-117" -> {"device": true, "deposit": false, "confidence": 0.95}
"it isn't working" -> {"device": false, "deposit": false, "confidence": 0.3}
