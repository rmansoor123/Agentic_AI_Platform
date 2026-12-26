-- One open case per subject: a held deposit has one review, however often the merchant asks about it.
ALTER TABLE mock_cases ADD COLUMN subject text;
CREATE UNIQUE INDEX one_open_case ON mock_cases (org_id, subtenant_id, kind, subject) WHERE status = 'open';
ALTER TABLE sandbox.mock_cases ADD COLUMN subject text;
CREATE UNIQUE INDEX one_open_case ON sandbox.mock_cases (org_id, subtenant_id, kind, subject) WHERE status = 'open';
