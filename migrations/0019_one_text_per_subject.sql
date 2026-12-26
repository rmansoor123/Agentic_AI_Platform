-- Several conversations can wait for the same decision. The person gets one message about it.
ALTER TABLE notifications ADD COLUMN subject_key text;
CREATE UNIQUE INDEX one_message_per_subject ON notifications (org_id, user_id, channel, subject_key);
