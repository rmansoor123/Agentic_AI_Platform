-- Bank details arrive as a token and the last four digits. The number itself is never stored here (TRUST-F22).
ALTER TABLE mock_deposits ADD COLUMN bank_token text, ADD COLUMN bank_last4 text CHECK (bank_last4 ~ '^\d{4}$');
